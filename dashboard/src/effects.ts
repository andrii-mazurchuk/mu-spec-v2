// Each action's effect (S-949): the reads its effect test reads, the views that draw its control,
// the target a press records, and the fixed per-kind test of whether a state answer shows what the
// press asked for. The proposal target's one maker is the action port's proposalTarget, re-exported
// here with its mapping type, so no second maker exists. ProposalMapping is readonly: a mapping
// formed here fills a local Record and is handed whole to proposalTarget or read from. Every fact is read from a read's answer the
// way today's page reads it to draw it (views.ts dataOf). Pure; nothing here raises.

import type { ActionName } from "./actions";
import { proposalTarget, type PortTarget, type ProposalMapping } from "./actionport";

export const EFFECT_READS: { [A in ActionName]: readonly string[] } = {
  ratify: ["proposal", "spine"], reject: ["proposal"], cut_units: ["units"],
  set_repo: ["repo"], set_labels: ["labels"], set_delegation: ["delegation"],
  emit_tickets: ["units", "emission"], // plus the answer's run part, carried by every answer for a known project
};

export const CONTROL_VIEWS: { [A in ActionName]: readonly string[] } = {
  ratify: ["queues"], reject: ["queues"], cut_units: ["order", "ship"],
  set_repo: ["ship"], set_labels: ["ship"], set_delegation: ["ship"], emit_tickets: ["ship"],
};

export type Mapping = ProposalMapping;
export { proposalTarget };
export type Target = PortTarget;

/** The answer's parts as objects keyed by read name, and its run part. */
export type StateParts = { head: { [read: string]: unknown } | null; rest: { [read: string]: unknown } | null; run: { id: string } | null };

type Obj = { [key: string]: unknown };

const obj = (v: unknown): Obj => (typeof v === "object" && v !== null && !Array.isArray(v) ? (v as Obj) : {});
const list = (v: unknown): unknown[] => (Array.isArray(v) ? v : []);
const has = (part: Obj | null, name: string): boolean => part !== null && Object.prototype.hasOwnProperty.call(part, name);

/** Every EFFECT_READS[action] name is a key of the head or the rest. */
export function carriesEffect(action: ActionName, parts: StateParts): boolean {
  return EFFECT_READS[action].every((n) => has(parts.head, n) || has(parts.rest, n));
}

/** The body of a read, the head's taking precedence; a read as sent ({status, body}) is unwrapped, a failed one is no body. */
function body(parts: StateParts, name: string): Obj | null {
  const v = has(parts.head, name) ? parts.head![name] : has(parts.rest, name) ? parts.rest![name] : undefined;
  const o = obj(v);
  if (typeof o.status === "number" && "body" in o) return o.status >= 200 && o.status < 300 ? obj(o.body) : null;
  return v === undefined || v === null ? null : o;
}

const sameList = (a: unknown[], b: unknown[]): boolean => a.length === b.length && a.every((x, i) => x === b[i]);

function sameSet(a: Iterable<unknown>, b: Iterable<unknown>): boolean {
  const x = new Set(a), y = new Set(b);
  return x.size === y.size && [...x].every((k) => y.has(k));
}

/** The keys the units read shows as cut. */
function cutKeys(units: Obj | null): Set<unknown> {
  return new Set(list(obj(units?.cut).units).map((u) => obj(u).key));
}

/** The keys the emission read shows as out ('already'). */
function outKeys(emission: Obj | null): Set<string> {
  const already = obj(emission?.already);
  return new Set(Object.keys(already).filter((k) => already[k]));
}

/** The mapping in a proposal target's text: the first element of its parsed text, each pair a slice and its members. */
function pressedMapping(text: string): Record<string, string[]> | null {
  let parsed: unknown;
  try {
    parsed = JSON.parse(text);
  } catch {
    return null;
  }
  const out: Record<string, string[]> = {};
  for (const pair of list(list(parsed)[0])) {
    const [slice, members] = list(pair);
    if (typeof slice !== "string") return null;
    out[slice] = list(members).map(String);
  }
  return out;
}

function showsRatify(text: string, parts: StateParts): boolean {
  const m = pressedMapping(text);
  const proposal = body(parts, "proposal"), spine = body(parts, "spine");
  if (m === null || proposal === null || spine === null) return false;
  if (proposal.status !== "none" || (proposal.last_rejection ?? null) !== null) return false;
  const rows = list(spine.spine).map(obj);
  for (const [s, members] of Object.entries(m)) {
    if (!sameSet(rows.filter((r) => (r.slice ?? null) === s).map((r) => r.id), members)) return false;
  }
  return true;
}

function showsReject(text: string, parts: StateParts): boolean {
  const proposal = body(parts, "proposal");
  const rejection = proposal?.last_rejection ?? null;
  if (rejection === null) return false;
  const r = obj(rejection);
  const note = typeof r.note === "string" ? r.note : "";
  const mapping: Record<string, string[]> = {};
  for (const [s, members] of Object.entries(obj(r.proposal))) mapping[s] = list(members).map(String);
  return proposalTarget(mapping, note) === text;
}

function showsValue(action: ActionName, value: unknown, parts: StateParts): boolean {
  if (action === "set_repo") {
    const repo = body(parts, "repo");
    if (repo === null) return false;
    return (typeof repo.repo === "string" ? repo.repo : null) === value;
  }
  if (action === "set_delegation") {
    const delegation = body(parts, "delegation");
    if (delegation === null) return false;
    return (obj(delegation.delegation).enabled === true) === value;
  }
  const labels = body(parts, "labels");
  if (labels === null) return false;
  if (Array.isArray(value)) return sameList(list(labels.labels), value);
  const asked = obj(value);
  const keys = ["labels", "pickup"].filter((k) => k in asked);
  return keys.length > 0 && keys.every((k) => Array.isArray(asked[k]) && sameList(list(labels[k]), asked[k] as unknown[]));
}

/** Whether the state shows what the press asked for; only called when carriesEffect is true. */
export function shows(action: ActionName, target: Target, parts: StateParts): boolean {
  switch (action) {
    case "ratify":
      return target.kind === "proposal" && showsRatify(target.proposal, parts);
    case "reject":
      return target.kind === "proposal" && showsReject(target.proposal, parts);
    case "cut_units": {
      if (target.kind !== "units") return false;
      const cut = cutKeys(body(parts, "units"));
      return target.keys.every((k) => cut.has(k));
    }
    case "emit_tickets": {
      if (parts.run !== null) return true;
      if (target.kind !== "units" || target.keys.length === 0) return false;
      const out = outKeys(body(parts, "emission"));
      return target.keys.every((k) => out.has(k));
    }
    case "set_repo":
    case "set_labels":
    case "set_delegation":
      return target.kind === "value" && showsValue(action, target.value, parts);
  }
}
