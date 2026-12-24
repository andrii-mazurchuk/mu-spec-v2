// The classification of a person-only action's answer (S-765): confirmed only on the unit's own
// success form for that action, refused only on one of its own catalogue refusals for that action,
// the text kept exactly as given, and unknown for everything else: the node giving up, a dropped
// connection, the page's own deadline and any answer not in the unit's form. No Outcome claims what
// was or was not written.

import type { ActionName } from "./actions";
import type { NetResult } from "./net";
import { NODE_TIMEOUT_MS } from "./scheduler";

export const ACTION_MARGIN_MS = 2000;
export const ACTION_DEADLINE_MS = NODE_TIMEOUT_MS + ACTION_MARGIN_MS; // 7000: the page stops waiting for an action's answer here

export type UnknownWhy = "gave_up" | "dropped" | "deadline" | "foreign";

export type Outcome =
  | { kind: "confirmed"; body: { [k: string]: unknown } }
  | { kind: "refused"; status: number; message: string }
  | { kind: "unknown"; why: UnknownWhy };

/** Per action, the top-level keys every success answer of the running unit to it carries (S-566, S-585). */
export const CONFIRM_KEYS: { [A in ActionName]: readonly string[] } = {
  ratify: ["project", "ratified", "filed", "slices"],
  reject: ["project", "rejected", "next"],
  cut_units: ["project", "cut", "seq"],
  set_repo: ["project", "repo"],
  set_labels: ["project", "labels", "pickup"],
  emit_tickets: ["project", "run_id", "started"],
  set_delegation: ["project", "delegation"],
};

export type RefusalForm = { name: string; status: number; field: "error" | "reason"; pattern: string };

/** The anchored pattern source of a catalogue template, by REFUSAL_PATTERN_RULE. */
function patternOf(template: string): string {
  let out = "";
  let literal = "";
  const flush = () => {
    out += literal.replace(/[\\^$.*+?()[\]{}|/]/g, "\\$&");
    literal = "";
  };
  let i = 0;
  while (i < template.length) {
    const c = template[i];
    if ((c === "{" || c === "}") && template[i + 1] === c) {
      literal += c;
      i += 2;
    } else if (c === "{") {
      // a format field, its format spec possibly holding nested fields
      let depth = 1;
      i++;
      while (i < template.length && depth > 0) {
        if (template[i] === "{") depth++;
        else if (template[i] === "}") depth--;
        i++;
      }
      flush();
      out += "[\\s\\S]*?";
    } else {
      literal += c;
      i++;
    }
  }
  flush();
  return `^${out}$`;
}

// S-723 CATALOGUE members (name, status, template) as the templates read now, and the names S-739
// REASON_FORM answers under 'reason'; a changed template rebuilds every pattern built from it
const REASON_FORM: readonly string[] = [
  "SHIP_BUILD_MISMATCH", "SHIP_DEAD_END", "SHIP_UNIT_CYCLE", "DELEGATED_REFUSED", "DELEGATED_CUT_REFUSED",
  "CUT_UNSOUND", "CUT_NO_MODULES", "PLAN_UNSOUND", "AMENDMENT_BROKEN_EDGE", "AMENDMENT_BREAKS_SLICES",
  "SPLIT_BREAKS_SLICES",
];

const CATALOGUE: { [name: string]: [number, string] } = {
  UNKNOWN_PROJECT: [404, "unknown project {project!r}"],
  CUT_UNSOUND: [409, "graph is unsound -- it contains orphaned entries"],
  CUT_NO_MODULES: [409,
    "no modules are declared, so there is nothing to cut. A work unit is a set of files and the entries " +
    "they implement; with no module map every entry is unimplemented and no unit has anything to write"],
  NO_PROPOSAL_WAITING: [400, "no proposal is waiting for ratification"],
  MEMBERS_NOT_LIST: [400, "members of {name!r} must be a list"],
  UNREADABLE_ID: [400, "proposal: {detail}"],
  NOT_AN_ENTRY: [400, "{id} is not an entry in {project!r}"],
  TWO_OWNERS: [400,
    "{id} is proposed for both {first!r} and {second!r}. One entry belongs to exactly one slice -- two " +
    "owners means two sessions may edit it and neither knows"],
  BREAKS_STRUCTURE: [400, "ratifying would break the slice structure: {findings}"],
  REPO_REQUIRED: [400, "'repo' is required: 'owner/name', a github.com URL to take one from, or null to clear it"],
  REPO_NOT_STRING: [400, "'repo' must be a string, or null to clear it"],
  NOT_A_REPOSITORY: [400, "{repo!r} is not a repository: expected 'owner/name', or a github.com URL to take one from"],
  LABELS_REQUIRED: [400, "'labels' is required: a list of label names, or [] to clear them"],
  LABELS_NOT_LIST: [400, "'labels' must be a list of strings"],
  LABEL_EMPTY: [400, "a label cannot be empty"],
  LABEL_TOO_LONG: [400, "{label!r} is longer than 50 characters"],
  DELEGATION_NOT_BOOL: [400, "'enabled' must be true or false"],
  SHIP_BUILD_MISMATCH: [409,
    "this press was checked against build {given}, but this process is {serving}. Reload the page, " +
    "check again, and press."],
  SHIP_DEAD_END: [400,
    "a ticket would name a superseded entry with no live successor, so nothing was written: {citations}. " +
    "Amend the citing entry, take a cut, and press again."],
  SHIP_UNIT_CYCLE: [400,
    "the work units' own edges form a cycle, so nothing was written: {path}. Every unit in it waits on " +
    "the next. Fix the graph, take a cut, and press again."],
  EMISSION_RUNNING: [409, "an emission for {project!r} is already running (run {run_id})"],
};

function forms(...names: string[]): readonly RefusalForm[] {
  return names.map((name) => {
    const [status, template] = CATALOGUE[name];
    return { name, status, field: REASON_FORM.includes(name) ? "reason" : "error", pattern: patternOf(template) };
  });
}

/** Per action, every catalogue refusal its handler (S-756) can answer, in the running unit's check order. */
export const REFUSAL_FORMS: { [A in ActionName]: readonly RefusalForm[] } = {
  ratify: forms("UNKNOWN_PROJECT", "NO_PROPOSAL_WAITING", "MEMBERS_NOT_LIST", "UNREADABLE_ID", "NOT_AN_ENTRY",
    "TWO_OWNERS", "BREAKS_STRUCTURE"),
  reject: forms("UNKNOWN_PROJECT", "NO_PROPOSAL_WAITING"),
  cut_units: forms("UNKNOWN_PROJECT", "CUT_UNSOUND", "CUT_NO_MODULES"),
  set_repo: forms("REPO_REQUIRED", "REPO_NOT_STRING", "UNKNOWN_PROJECT", "NOT_A_REPOSITORY"),
  set_labels: forms("LABELS_REQUIRED", "UNKNOWN_PROJECT", "LABELS_NOT_LIST", "LABEL_EMPTY", "LABEL_TOO_LONG"),
  emit_tickets: forms("SHIP_BUILD_MISMATCH", "UNKNOWN_PROJECT", "SHIP_DEAD_END", "SHIP_UNIT_CYCLE",
    "EMISSION_RUNNING"),
  set_delegation: forms("DELEGATION_NOT_BOOL", "UNKNOWN_PROJECT"),
};

function isObject(body: unknown): body is { [k: string]: unknown } {
  return typeof body === "object" && body !== null && !Array.isArray(body);
}

/** The one Outcome of an action's answer; never throws. */
export function classifyAction(action: ActionName, result: NetResult): Outcome {
  if (result.kind === "no_answer") {
    return { kind: "unknown", why: result.reason === "aborted" ? "deadline" : "dropped" };
  }
  const { status, body } = result;
  if (status >= 200 && status <= 299 && isObject(body)
      && CONFIRM_KEYS[action].every((k) => Object.prototype.hasOwnProperty.call(body, k))) {
    return { kind: "confirmed", body };
  }
  if (isObject(body)) {
    for (const form of REFUSAL_FORMS[action]) {
      if (form.status !== status) continue;
      const text = Object.prototype.hasOwnProperty.call(body, form.field) ? body[form.field] : undefined;
      if (typeof text === "string" && new RegExp(form.pattern).test(text)) {
        return { kind: "refused", status, message: text };
      }
    }
  }
  return { kind: "unknown", why: status === 502 || status === 504 ? "gave_up" : "foreign" };
}
