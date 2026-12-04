// The action order check (S-595): drives the page's own action wiring (S-472 wireActions), tracker
// (S-471, reached through the wiring), scheduler (S-239) and apply rules (S-590), wired as the page's
// start wires them, under S-594's simulated clock and keyed draws, with no browser. A trace carries
// presses on every action, key and screen, outcomes of each class at drawn delays, state answers with
// and without the effect reads and the effect, visibility, switches and a simulated Ship run per Ship
// press. Every read is tagged with the scheduler Kind it was sent as; only after_action reads are
// follow-ups. A reference model kept here from the tracker's rules judges each record, read through
// the wiring's control, at every instant against the 14 RULES; each batch counts the 29 CONDITIONS and
// fails when any is zero; the 4 STATIC_ASSERTIONS are made once per pass. A variant is a substitution
// in this check's own wiring of the shipped modules, never an edit to the page's source.
// Run: `bun run dashboard/check/actioncheck.ts [--variant <name>]`; one invocation runs one pass and
// exits 1 naming each failure with its batch and seed, 0 otherwise, 2 for an argument naming no variant.

import { createHash } from "node:crypto";
import { wireActions, type ActionDeps, type ActionWiring, type ScreenArrival } from "../src/actionwire";
import { ACTION_DEADLINE_MS, REFUSAL_FORMS, CONFIRM_KEYS, type RefusalForm } from "../src/outcome";
import { EFFECT_READS, CONTROL_VIEWS, shows, proposalTarget, carriesEffect, type StateParts, type Target, type Mapping } from "../src/effects";
import { BATCHES, TRACES_PER_BATCH, TRACE_LENGTH_MS, DELAY_MS } from "./schedcheck";
import { init, step, NODE_TIMEOUT_MS, SHIP_PROGRESS_INTERVAL_MS, type Kind, type Event, type Send, type State } from "../src/scheduler";
import {
  opened, switched, record, apply, recordProgress, applyProgress, pressed, unpressed,
  type Page, type Sent, type SentProgress, type RunPart,
} from "../src/apply";
import { ACTION_NAMES, type ActionName } from "../src/actions";
import { DRAWN_CONTROLS, type Fields, type PortHeld } from "../src/actionport";
import type { NetResult } from "../src/net";

export const ACTION_BATCHES = BATCHES; // 200, the scheduler check's
export const ACTION_TRACES_PER_BATCH = TRACES_PER_BATCH; // 40: ACTION_TEMPLATES first, then random traces
export const OUTCOME_CLASSES = ["confirmed", "refused", "gave_up", "dropped", "deadline", "foreign"] as const;
export const OUTCOME_DELAY_MS = [20, 7000] as const; // uniform; a deadline outcome is never answered
export const PRESSES_PER_TRACE = [1, 6] as const; // uniform, over every ActionName and two projects
export const TARGET_VARIANTS = 2; // each key draws one of two targets
export const STATE_EFFECT_SHARES = { no_fields: 20, without: 40, with: 40 } as const; // percent per state answer
export const VARIANT_FLAG = "--variant";
export const RUN_COMMAND = ["bun", "run", "dashboard/check/actioncheck.ts"] as const;

export const RULES: readonly string[] = [
  "never_done_waiting", "done_source", "never_not_applied", "progress_not_truth", "one_send_per_press",
  "unavailable_span", "pre_press_inert", "ship_sent_once", "ship_settled_once", "confirmed_once", "follow_up",
  "held_value", "no_silent_end", "ship_reads_expected",
];

export const CONDITIONS: readonly string[] = [
  "unknown_judged_without_then_with", "pre_unknown_read_with_effect_after_unknown",
  "pre_unknown_read_without_effect_after_unknown", "pre_press_lookalike_after_unknown", "no_effect_reads_after_unknown",
  "effect_while_waiting_then_confirmed", "effect_while_waiting_then_refused", "effect_while_waiting_then_unknown",
  "repeat_press_waiting", "repeat_press_not_confirmed", "second_target_then_first_effect", "press_switch_return_waiting",
  "cut_both_screens", "old_value_after_confirmation", "failed_follow_up", "confirmation_hidden",
  "confirmation_other_project", "other_caller_change", "refusal_ratify", "refusal_reject", "refusal_cut_units",
  "refusal_set_repo", "refusal_set_labels", "refusal_emit_tickets", "refusal_set_delegation",
  "refused_ship_progress_end_refresh", "unknown_ship_running_progress", "ship_admitted_after_ended",
  "repeat_press_waiting_ship",
];

export const STATIC_ASSERTIONS: readonly string[] = ["deadline_past_timeout", "views_carry_effects", "views_equal_drawn", "forms_floor"];

export const TRACKER_VARIANTS: readonly string[] = [
  "release_any_after_unknown", "judge_below_press_mark", "key_by_screen", "drop_displaced", "no_deadline_timer",
  "unchanged_on_empty", "set_labels_on_queues",
];

export const VARIANT_FAILS: { readonly [v: string]: readonly string[] } = {
  release_any_after_unknown: ["unavailable_span"],
  judge_below_press_mark: ["pre_press_inert"],
  key_by_screen: ["one_send_per_press"],
  drop_displaced: ["no_silent_end"],
  no_deadline_timer: ["no_silent_end"],
  unchanged_on_empty: ["done_source", "unavailable_span"],
  set_labels_on_queues: ["views_carry_effects", "views_equal_drawn"],
};

export const CONTROL_VARIANTS: readonly string[] = ["progress_as_follow_up"];

type OutcomeClass = (typeof OUTCOME_CLASSES)[number];
type Project = "p" | "q";
type Share = keyof typeof STATE_EFFECT_SHARES;
type ScreenCls = "parts" | "unchanged" | "preparing" | "failure";
/** A read's draw: its delay and class, and the state its answer carries. reject: the proposal shows a rejection, not a ratification. */
type ReadDraw = { delay: number; cls: ScreenCls; share: Share; variant: number; reject: boolean };
type RunSpec = { admit: number; length: number; publishDelay: number }; // admit: ms after the press
type PressSpec = {
  project: Project; action: ActionName; screen: string; variant: number; outcome: OutcomeClass; delay: number; run: RunSpec | null;
};
type TraceEvent = {
  at: number; kind: "hide" | "show" | "switch" | "refresh" | "press"; project?: Project; view?: string; press?: PressSpec;
};
export type Trace = {
  seed: number; openVisible: boolean; events: TraceEvent[]; base: Partial<ReadDraw>; forced: Map<string, Partial<ReadDraw>>;
};

const PUBLISH_LAG_MS = 300;
const RUN_LENGTH_MS = [5000, 60000] as const;
const VIEWS = ["spine", "order", "queues", "ship", "waves"];

const sha = (text: string): Buffer => createHash("sha256").update(text).digest();

/** A read's draw, keyed by the trace's seed, the read's kind and its ordinal among reads of that kind. */
function readDraw(t: Trace, kind: Kind, label: number): ReadDraw {
  const h = sha(`${t.seed}|${kind}|${label}`);
  const b = h[4] % 100;
  const cls: ScreenCls = b < 10 ? "failure" : b < 15 ? "preparing" : b < 45 ? "unchanged" : "parts";
  const s = h[6] % 100;
  const share: Share = s < STATE_EFFECT_SHARES.no_fields ? "no_fields"
    : s < STATE_EFFECT_SHARES.no_fields + STATE_EFFECT_SHARES.without ? "without" : "with";
  return {
    delay: DELAY_MS[0] + (h.readUInt32BE(0) % (DELAY_MS[1] - DELAY_MS[0] + 1)), cls, share, variant: h[7] % TARGET_VARIANTS,
    reject: h[8] % 2 === 0, ...t.base, ...(t.forced.get(`${kind}|${label}`) ?? {}),
  };
}

class Gen {
  private i = 0;
  constructor(private readonly seed: number) {}
  next(): number {
    return sha(`${this.seed}|actiongen|${this.i++}`).readUInt32BE(0);
  }
  int(range: readonly [number, number]): number {
    return range[0] + (this.next() % (range[1] - range[0] + 1));
  }
  pick<T>(xs: readonly T[]): T {
    return xs[this.next() % xs.length];
  }
}

// ---- targets, state answers and action answers ---------------------------------------------------

const RATIFY: readonly Mapping[] = [{ a: ["E-1"], b: ["E-3"] }, { a: ["E-2"], b: ["E-3"] }];
const NOTES = ["too wide", "split b"];
const REPOS = ["o/r1", "o/r2"];
const LABELS = [{ labels: ["l1"], pickup: ["go"] }, { labels: ["l2"], pickup: ["go"] }];
const DELEGATION = [true, false];
const unitKeys = (v: number) => [`U-${v + 1}`];

function targetOf(action: ActionName, v: number): Target {
  switch (action) {
    case "ratify": return { kind: "proposal", proposal: proposalTarget(RATIFY[v], null) };
    case "reject": return { kind: "proposal", proposal: proposalTarget(RATIFY[v], NOTES[v]) };
    case "cut_units": case "emit_tickets": return { kind: "units", keys: unitKeys(v) };
    case "set_repo": return { kind: "value", value: REPOS[v] };
    case "set_labels": return { kind: "value", value: LABELS[v] };
    case "set_delegation": return { kind: "value", value: DELEGATION[v] };
  }
}

function pressBody(action: ActionName, v: number): unknown {
  switch (action) {
    case "ratify": return { actor: "dashboard" };
    case "reject": return { note: NOTES[v], actor: "dashboard" };
    case "cut_units": case "emit_tickets": return { keys: unitKeys(v) };
    case "set_repo": return { repo: REPOS[v] };
    case "set_labels": return LABELS[v];
    case "set_delegation": return { enabled: DELEGATION[v] };
  }
}

/** The stored value a confirmation carries for a value action, as the unit answers it. */
function confirmedOf(action: ActionName, v: number): unknown | undefined {
  if (action === "set_repo") return REPOS[v];
  if (action === "set_labels") return LABELS[v];
  if (action === "set_delegation") return DELEGATION[v];
  return undefined;
}

/** The effect reads of every action: none, showing no target, or showing the drawn variant's. */
function stateFields(d: ReadDraw): Fields {
  if (d.share === "no_fields") return {};
  const v = d.variant;
  const w = d.share === "with";
  const spineRows = w && !d.reject
    ? Object.entries(RATIFY[v]).flatMap(([slice, ids]) => ids.map((id) => ({ id, slice })))
    : [{ id: "E-1", slice: null }, { id: "E-2", slice: null }, { id: "E-3", slice: null }];
  return {
    proposal: !w ? { status: "pending", last_rejection: null }
      : d.reject ? { status: "none", last_rejection: { proposal: RATIFY[v], note: NOTES[v] } }
      : { status: "none", last_rejection: null },
    spine: { spine: spineRows },
    units: { cut: { units: w ? unitKeys(v).map((key) => ({ key })) : [] } },
    emission: { already: w ? Object.fromEntries(unitKeys(v).map((k) => [k, true])) : {} },
    repo: { repo: w ? REPOS[v] : null },
    labels: w ? LABELS[v] : { labels: [], pickup: [] },
    delegation: w ? { delegation: { enabled: DELEGATION[v] } } : { status: 503, body: {} },
  };
}

/** A text the form's anchored pattern accepts: each format field filled with 'x'. */
function refusalText(form: RefusalForm): string {
  return form.pattern.slice(1, -1).split("[\\s\\S]*?").map((s) => s.replace(/\\(.)/g, "$1")).join("x");
}

function actionAnswer(p: PressSpec, project: string, runId: string | null): NetResult {
  const v = p.variant;
  switch (p.outcome) {
    case "confirmed": {
      const base: { [k: string]: unknown } = { project };
      const extra: { [A in ActionName]: { [k: string]: unknown } } = {
        ratify: { ratified: true, filed: [], slices: Object.keys(RATIFY[v]) },
        reject: { rejected: true, next: null },
        cut_units: { cut: unitKeys(v), seq: 1 },
        set_repo: { repo: REPOS[v] },
        set_labels: { labels: LABELS[v].labels, pickup: LABELS[v].pickup },
        emit_tickets: { run_id: runId, started: true },
        set_delegation: { delegation: { enabled: DELEGATION[v] } },
      };
      return { kind: "answer", status: 200, body: { ...base, ...extra[p.action] } };
    }
    case "refused": {
      const form = REFUSAL_FORMS[p.action][0];
      return { kind: "answer", status: form.status, body: { [form.field]: refusalText(form) } };
    }
    case "gave_up": return { kind: "answer", status: 504, body: { error: "the node gave up waiting" } };
    case "dropped": return { kind: "no_answer", reason: "network" };
    case "foreign": return { kind: "answer", status: 200, body: { ok: true } };
    case "deadline": return { kind: "no_answer", reason: "network" }; // never given
  }
}

type UnitRun = { id: string; project: string; admitAt: number; endAt: number; publishDelay: number };

function runPart(r: UnitRun, phase: "running" | "done"): RunPart {
  return {
    id: r.id, phase, step: null, stage: null, stage_done: null, stage_total: null, percent: null, total: null,
    processed: 0, created: 0, skipped: 0, failed: 0, started_at: 0,
  };
}

// ---- the reference model, kept here from the tracker's rules -------------------------------------

type Status = "waiting" | "done" | "failed" | "nc_unavailable" | "nc_available";
type Ref = {
  press: number; project: string; action: ActionName; screen: string; variant: number; target: Target;
  pressAt: number; pressMark: number; unknownMark: number | null; confirmMark: number | null; status: Status;
  confirmed: unknown | undefined; outcome: OutcomeClass; outcomeAt: number | null; run: UnitRun | null;
  // condition bookkeeping
  sawWithout: boolean; effectWaiting: boolean; away: boolean; returned: boolean; endedWhileWaiting: number | null;
  // the deliveries its outcome makes due: settled only when it was waiting, ship_settled only for the shown project
  outcomeDue: boolean; shownAtOutcome: boolean; followUpsDue: number;
};
type RefKey = { live: Ref | null; earlier: Ref[]; settled: Ref[] };

const keyOf = (project: string, action: string) => `${project}|${action}`;
const available = (r: Ref | null) => r === null || r.status === "done" || r.status === "failed" || r.status === "nc_available";

// ---- variants: substitutions in this check's own wiring -----------------------------------------

type Variant = string | null;

/** The wiring this pass drives: the page's wireActions over the deps, with the variant's one change. */
function wiringFor(variant: Variant, deps: ActionDeps, flags: { pressing: boolean; resolving: boolean }): ActionWiring {
  const d: ActionDeps = {
    ...deps,
    issued: () => {
      if (variant === "judge_below_press_mark" && flags.pressing) return -1; // the press mark below every read
      if (variant === "release_any_after_unknown" && flags.resolving) return -1; // the unknown mark below every read
      return deps.issued();
    },
    setTimer: variant === "no_deadline_timer" ? () => ({}) : deps.setTimer,
  };
  if (variant === "key_by_screen") {
    const inner = new Map<string, ActionWiring>(Object.keys(DRAWN_CONTROLS).map((v) => [v, wireActions(d)]));
    const last = new Map<string, string>();
    const all = [...inner.values()];
    return {
      press(project, action, screen, target, body) {
        last.set(keyOf(project, action), screen);
        (inner.get(screen) ?? all[0]).press(project, action, screen, target, body);
      },
      screenSent: (seq, project, held) => all.forEach((w) => w.screenSent(seq, project, held)),
      screenAnswered: (seq, arrival, applied) => all.forEach((w) => w.screenAnswered(seq, arrival, applied)),
      switched: () => all.forEach((w) => w.switched()),
      control: (project, action) => (inner.get(last.get(keyOf(project, action)) ?? "") ?? all[0]).control(project, action),
    };
  }
  const w = wireActions(d);
  if (variant === "drop_displaced") {
    return { ...w, control: (project, action) => ({ ...w.control(project, action), earlier: [], settled: [] }) };
  }
  if (variant === "unchanged_on_empty") {
    const kept = new Map<number, string>();
    return {
      ...w,
      screenSent(seq, project, held) {
        kept.set(seq, project);
        w.screenSent(seq, project, held);
      },
      screenAnswered(seq, arrival, applied) {
        const project = kept.get(seq);
        kept.delete(seq);
        if (arrival.cls === "unchanged" && project !== undefined) w.screenSent(seq, project, { head: null, rest: null });
        w.screenAnswered(seq, arrival, applied);
      },
    };
  }
  return w;
}

function controlViewsFor(variant: Variant): { [A in ActionName]: readonly string[] } {
  if (variant !== "set_labels_on_queues") return CONTROL_VIEWS;
  return { ...CONTROL_VIEWS, set_labels: ["queues"] };
}

// ---- one trace -----------------------------------------------------------------------------------

type Info = {
  seq: number; at: number; kind: Kind; label: number; draw: ReadDraw; handledAt: number; followUp: boolean;
  sent: Sent | null; sentP: SentProgress | null; held: PortHeld; resolvedAt: number | null; cls: string | null;
};
type StepLog = {
  at: number; e: Event; visibleBefore: boolean; visible: boolean; sends: Send[]; aborts: number[]; after: Page;
  arrival: { info: Info; cls: string; run: string | null; bodyRun: string | null; bodyProject: string | null } | null;
};
type Item = { at: number; cls: number; order: number; kind: "truth" | "timer" | "answer" | "arrival" | "event" | "wake"; ref: number };
type Entry = { press: number; resolve: (r: NetResult) => void; done: boolean };
export type Verdict = { failures: string[]; counts: Map<string, number> };

export function runTrace(t: Trace, variant: Variant): Verdict {
  const failures: string[] = [];
  const failed = new Set<string>();
  const fail = (rule: string, text: string) => {
    if (failed.has(rule)) return;
    failed.add(rule);
    failures.push(`${rule}: ${text}`);
  };
  const counts = new Map<string, number>(CONDITIONS.map((c) => [c, 0]));
  const count = (c: string) => counts.set(c, (counts.get(c) ?? 0) + 1);

  let sched: State = init();
  let page: Page = opened({ project: "p", view: "spine", filter: null });
  let visible = false;
  let now = 0;
  let wake: number | null = null;
  let order = 0;
  const pending: Item[] = [];
  const push = (at: number, cls: number, kind: Item["kind"], ref: number) => pending.push({ at, cls, order: order++, kind, ref });
  const infos = new Map<number, Info>();
  const labels = new Map<string, number>();
  const steps: StepLog[] = [];
  const units: UnitRun[] = [];
  const timers = new Map<number, () => void>();
  let nextTimer = 1;
  const entries: Entry[] = [];

  // the reference model and what each press did
  const refs = new Map<string, RefKey>();
  const byPress = new Map<number, Ref>();
  const presses: PressSpec[] = t.events.filter((e) => e.kind === "press").map((e) => e.press as PressSpec);
  const deliveredFor = new Map<number, { shipSent: number; shipSettled: string[]; confirmed: number; followUps: number }>();
  let current: { kind: "press" | "resolve"; press: number } | null = null;
  let followUpsOutside = 0;
  const flags = { pressing: false, resolving: false };
  const tally = (press: number) => {
    let d = deliveredFor.get(press);
    if (d === undefined) {
      d = { shipSent: 0, shipSettled: [], confirmed: 0, followUps: 0 };
      deliveredFor.set(press, d);
    }
    return d;
  };

  // ---- the page's start, as it wires the scheduler, apply rules and the action port
  const heldOf = (sent: Sent): PortHeld => {
    const screen = page.screen;
    if (sent.held === null || screen.status !== "shown" || screen.token !== sent.held.token) return { head: null, rest: null };
    const fieldsOf = (part: unknown): Fields | null => {
      const o = part as { fields?: Fields } | null;
      return o !== null && typeof o === "object" && o.fields !== undefined ? o.fields : null;
    };
    const rest = sent.held.parts === "whole" && screen.rest !== null ? fieldsOf(screen.rest) : null;
    return { head: fieldsOf(screen.head), rest };
  };

  const deliver = (e: Event, arrival: StepLog["arrival"] = null): void => {
    const visibleBefore = steps.length === 0 ? false : steps[steps.length - 1].visible;
    const r = step(sched, e);
    sched = r.state;
    for (const send of r.sends) sendOne(send);
    for (const seq of r.aborts) {
      const info = infos.get(seq);
      if (info !== undefined && info.resolvedAt === null) {
        info.resolvedAt = now;
        info.cls = "aborted";
        const k = pending.findIndex((p) => p.kind === "arrival" && p.ref === seq);
        if (k >= 0) pending.splice(k, 1);
        if (info.sent !== null) {
          wiring.screenAnswered(seq, { cls: "other", project: info.sent.choice.project, head: null, rest: null, run: null }, false);
        }
      }
    }
    wake = r.wakeAt !== null && r.wakeAt > now ? r.wakeAt : null;
    steps.push({ at: now, e, visibleBefore, visible, sends: r.sends, aborts: r.aborts, after: page, arrival });
  };

  const sendOne = (send: Send): void => {
    const label = (labels.get(send.kind) ?? 0) + 1;
    labels.set(send.kind, label);
    const d = readDraw(t, send.kind, label);
    // progress_as_follow_up tags Ship progress asks as follow-ups too; no judgement reads this tag
    const followUp = send.kind === "after_action" || (variant === "progress_as_follow_up" && send.kind === "progress");
    const info: Info = {
      seq: send.seq, at: now, kind: send.kind, label, draw: d, handledAt: now + Math.floor(d.delay / 2), followUp,
      sent: null, sentP: null, held: { head: null, rest: null }, resolvedAt: null, cls: null,
    };
    if (send.kind === "progress") info.sentP = recordProgress(page, send);
    else {
      const sent = record(page, send);
      info.sent = sent;
      info.held = heldOf(sent);
      if (sent.choice.project !== null) wiring.screenSent(sent.seq, sent.choice.project, info.held);
    }
    // the follow-up rule counts reads by the Kind they were sent as, never by the wiring's own tag
    if (send.kind === "after_action") {
      if (current !== null && current.kind === "resolve") tally(current.press).followUps += 1;
      else followUpsOutside += 1;
    }
    infos.set(send.seq, info);
    push(now + d.delay, 3, "arrival", send.seq);
  };

  const deps: ActionDeps = {
    send: ((_method: string, _path: string, _body: unknown, signal?: AbortSignal) => {
      const press = current === null ? -1 : current.press;
      let cb: ((r: NetResult) => void) | null = null;
      let result: NetResult | null = null;
      const entry: Entry = {
        press, done: false,
        resolve: (r: NetResult) => {
          if (entry.done) return;
          entry.done = true;
          result = r;
          if (cb !== null) cb(r);
        },
      };
      entries.push(entry);
      signal?.addEventListener("abort", () => resolveEntry(entry, { kind: "no_answer", reason: "aborted" }));
      const p = presses[press];
      if (p !== undefined && p.outcome !== "deadline" && p.delay < ACTION_DEADLINE_MS) push(now + p.delay, 2, "answer", entries.length - 1);
      return {
        then(f: (r: NetResult) => void) {
          cb = f;
          if (result !== null) f(result);
          return this;
        },
      } as unknown as Promise<NetResult>;
    }) as ActionDeps["send"],
    setTimer: (f, ms) => {
      const h = nextTimer++;
      timers.set(h, f);
      push(now + ms, 1, "timer", h);
      return h;
    },
    clearTimer: (h) => {
      timers.delete(h as number);
      const k = pending.findIndex((p) => p.kind === "timer" && p.ref === h);
      if (k >= 0) pending.splice(k, 1);
    },
    issued: () => sched.seq,
    deliver: (d) => {
      const press = current === null ? -1 : current.press;
      if (d.type === "ship_sent") {
        if (current !== null && current.kind === "press") tally(press).shipSent += 1;
        else fail("ship_sent_once", `ship_sent for ${d.project} at ${now} outside a press`);
        if (d.project === page.choice.project) {
          page = pressed(page, now);
          deliver({ type: "ship_sent", now });
        }
      } else if (d.type === "action_confirmed") {
        if (current !== null && current.kind === "resolve") tally(press).confirmed += 1;
        else fail("confirmed_once", `action_confirmed for ${d.project} at ${now} outside an outcome`);
        if (d.project === page.choice.project) deliver({ type: "action_confirmed", now });
      } else {
        if (current !== null && current.kind === "resolve") tally(press).shipSettled.push(d.outcome);
        else fail("ship_settled_once", `ship_settled for ${d.project} at ${now} outside an outcome`);
        if (d.outcome === "failed" || d.outcome === "not_confirmed") page = unpressed(page);
        deliver({ type: "ship_settled", now });
      }
    },
    shown: () => page.choice.project,
    changed: () => {},
  };
  const wiring = wiringFor(variant, deps, flags);

  const resolveEntry = (entry: Entry, r: NetResult) => {
    if (entry.done) return;
    const before = current;
    current = { kind: "resolve", press: entry.press };
    flags.resolving = true;
    entry.resolve(r);
    flags.resolving = false;
    current = before;
  };

  // ---- the reference model's events
  const refKey = (project: string, action: string): RefKey => {
    const k = keyOf(project, action);
    let rk = refs.get(k);
    if (rk === undefined) {
      rk = { live: null, earlier: [], settled: [] };
      refs.set(k, rk);
    }
    return rk;
  };

  const refOutcome = (r: Ref) => {
    const cls = r.outcome;
    r.outcomeAt = now;
    if (r.status !== "waiting") return;
    if (r.effectWaiting) count(`effect_while_waiting_then_${cls === "confirmed" ? "confirmed" : cls === "refused" ? "refused" : "unknown"}`);
    if (cls === "confirmed") {
      r.status = "done";
      r.confirmMark = sched.seq;
      r.confirmed = confirmedOf(r.action, r.variant);
      if (!visible) count("confirmation_hidden");
      if (page.choice.project !== r.project) count("confirmation_other_project");
    } else if (cls === "refused") {
      r.status = "failed";
      count(`refusal_${r.action}`);
    } else {
      r.status = "nc_unavailable";
      r.unknownMark = sched.seq;
    }
  };

  const refState = (project: string, seq: number, parts: StateParts, applied: boolean) => {
    for (const [, rk] of refs) {
      const all = [...(rk.live === null ? [] : [rk.live]), ...rk.earlier];
      for (const r of all) {
        if (r.project !== project) continue;
        const carries = carriesEffect(r.action, parts);
        const showsIt = carries && shows(r.action, r.target, parts);
        const nc = r.status === "nc_unavailable" || r.status === "nc_available";
        // conditions, on the record as it stands when the answer arrives
        if (r.status === "waiting" && showsIt) r.effectWaiting = true;
        if (nc && r.unknownMark !== null) {
          if (carries && seq > r.unknownMark && !showsIt) r.sawWithout = true;
          if (carries && seq > r.unknownMark && showsIt && r.sawWithout) count("unknown_judged_without_then_with");
          if (r.status === "nc_unavailable" && carries && seq > r.pressMark && seq <= r.unknownMark) {
            count(showsIt ? "pre_unknown_read_with_effect_after_unknown" : "pre_unknown_read_without_effect_after_unknown");
          }
          if (carries && showsIt && seq <= r.pressMark) count("pre_press_lookalike_after_unknown");
          if (!carries) count("no_effect_reads_after_unknown");
          if (showsIt && seq > r.pressMark && r.outcome === "dropped") count("other_caller_change");
          if (showsIt && seq > r.pressMark && rk.earlier.includes(r) && rk.live !== null && rk.live.variant !== r.variant) {
            count("second_target_then_first_effect");
          }
        }
        if (r.status === "done" && r.confirmMark !== null && r.confirmed !== undefined && carries && !showsIt && seq <= r.confirmMark) {
          count("old_value_after_confirmation");
        }
        // the judging
        if (nc && seq > r.pressMark && carries) {
          if (showsIt) r.status = "done";
          else if (r.status === "nc_unavailable" && r.unknownMark !== null && seq > r.unknownMark) r.status = "nc_available";
        }
        if (r === rk.live && r.status === "done" && r.confirmed !== undefined && applied && r.confirmMark !== null && seq > r.confirmMark) {
          r.confirmed = undefined;
        }
      }
      const still: Ref[] = [];
      for (const r of rk.earlier) (r.status === "done" ? rk.settled : still).push(r);
      rk.earlier = still;
    }
  };

  // ---- the simulated unit's answers
  const screenAnswer = (info: Info): NetResult => {
    const sent = info.sent as Sent;
    const d = info.draw;
    if (d.cls === "failure") return { kind: "answer", status: 503, body: { reason: "drawn failure" } };
    const project = sent.choice.project;
    const h = info.handledAt;
    const shown = units.find((r) => r.project === project && r.admitAt + PUBLISH_LAG_MS <= h && h < r.endAt + r.publishDelay);
    const body: { [k: string]: unknown } = { project, list_token: "L", run: shown === undefined ? null : runPart(shown, "running") };
    if (d.cls === "unchanged" && sent.held !== null) Object.assign(body, { status: "unchanged", token: sent.held.token });
    else if (d.cls === "preparing") Object.assign(body, { status: "preparing" });
    else Object.assign(body, { status: "parts", token: `t${info.seq}`, complete: true, head: { fields: stateFields(d) }, rest: null });
    return { kind: "answer", status: 200, body };
  };

  const progressAnswer = (info: Info): NetResult => {
    const sent = info.sentP as SentProgress;
    if (info.draw.cls === "failure") return { kind: "answer", status: 503, body: { reason: "drawn failure" } };
    const h = info.handledAt;
    const mine = units.filter((r) => r.project === sent.project);
    const running = mine.find((r) => r.admitAt <= h && h < r.endAt);
    if (running !== undefined && (sent.run === null || sent.run === running.id)) {
      return { kind: "answer", status: 200, body: { state: "running", run: runPart(running, "running"), elapsed: 0 } };
    }
    let last: UnitRun | null = null;
    for (const r of mine) if (r.endAt <= h && (last === null || r.endAt >= last.endAt)) last = r;
    if (last !== null && h < last.endAt + last.publishDelay) {
      return { kind: "answer", status: 200, body: { state: "finishing", run: runPart(last, "done") } };
    }
    return { kind: "answer", status: 200, body: { state: "ended" } };
  };

  const arrivalOf = (sent: Sent, result: NetResult): ScreenArrival => {
    const body = result.kind === "answer" && typeof result.body === "object" && result.body !== null ? (result.body as { [k: string]: unknown }) : {};
    const ok = result.kind === "answer" && result.status === 200;
    const cls = ok && body.status === "parts" ? "parts" : ok && body.status === "unchanged" ? "unchanged" : "other";
    const run = body.run as { id?: unknown } | null | undefined;
    const fields = (part: unknown): Fields | null => (part as { fields?: Fields } | null)?.fields ?? null;
    return {
      cls, project: typeof body.project === "string" ? body.project : sent.choice.project,
      head: body.head === undefined ? null : fields(body.head), rest: body.rest === undefined ? null : fields(body.rest),
      run: run !== null && run !== undefined && typeof run.id === "string" ? { id: run.id } : null,
    };
  };

  // ---- judging, at the end of every instant
  const controlOf = (project: string, action: string) => wiring.control(project, action);
  const judgeNow = () => {
    for (const [, rk] of refs) {
      const r = rk.live;
      if (r === null) continue;
      const c = controlOf(r.project, r.action);
      const where = `${r.action} on ${r.project} (press ${r.press + 1}) at ${now}`;
      const cs = c.live?.status ?? null;
      if (cs === null) fail("no_silent_end", `${where}: no record drawn, ${r.status} expected`);
      if (cs === "done" && r.status !== "done") {
        fail("done_source", `${where}: drawn done, ${r.status} by the rules`);
        if (r.status === "waiting") fail("never_done_waiting", `${where}: drawn done while waiting`);
      }
      if (cs === "failed" && r.status !== "failed") fail("never_not_applied", `${where}: drawn failed with no refusal`);
      if (cs === "waiting" && r.status !== "waiting") fail("no_silent_end", `${where}: still waiting past its outcome (${r.status})`);
      if ((cs === "nc_unavailable" || cs === "nc_available") && r.status === "done") {
        fail("no_silent_end", `${where}: still 'not confirmed' after a judged answer showed it done`);
      }
      if (c.available !== available(r)) fail("unavailable_span", `${where}: drawn ${c.available ? "available" : "unavailable"} while ${r.status}`);
      const st = (xs: readonly { status: string }[]) => xs.map((x) => x.status).join(",");
      if (st(c.earlier) !== st(rk.earlier) || c.settled.length !== rk.settled.length) {
        fail("no_silent_end", `${where}: earlier [${st(c.earlier)}] settled ${c.settled.length}, by the rules [${st(rk.earlier)}] settled ${rk.settled.length}`);
      }
      const want = r.status === "done" ? r.confirmed : undefined;
      if (JSON.stringify(c.value) !== JSON.stringify(want)) {
        fail("held_value", `${where}: value ${JSON.stringify(c.value)} drawn, ${JSON.stringify(want)} held`);
      }
    }
    // each press's deliveries, once its outcome is due
    for (const r of byPress.values()) {
      if (r.outcomeAt === null) continue;
      const d = tally(r.press);
      const where = `${r.action} on ${r.project} (press ${r.press + 1})`;
      const confirmed = r.outcome === "confirmed";
      if (d.confirmed !== (confirmed ? 1 : 0)) fail("confirmed_once", `${where}: ${d.confirmed} action_confirmed for a ${r.outcome} outcome`);
      if (r.action === "emit_tickets" && r.outcomeDue) {
        const want = confirmed ? "done" : r.outcome === "refused" ? "failed" : "not_confirmed";
        const exp = r.shownAtOutcome ? [want] : [];
        if (d.shipSettled.join(",") !== exp.join(",")) fail("ship_settled_once", `${where}: ship_settled [${d.shipSettled}] for [${exp}]`);
      }
      if (d.followUps > r.followUpsDue) fail("follow_up", `${where}: ${d.followUps} after_action reads, ${r.followUpsDue} due`);
      if (d.followUps < r.followUpsDue) fail("follow_up", `${where}: ${d.followUps} after_action reads at a visible confirmation`);
    }
    if (followUpsOutside > 0) fail("follow_up", `${followUpsOutside} after_action reads sent outside a confirmation by ${now}`);
  };

  // ---- the run
  const doSwitch = (project: Project, view: string) => {
    const projectChanged = project !== page.choice.project;
    const from = page.choice.project;
    page = switched(page, { project, view, filter: null }, sched.epoch + 1);
    wiring.switched();
    deliver({ type: "switch", now, projectChanged });
    if (projectChanged) {
      for (const [, rk] of refs) {
        const r = rk.live;
        if (r === null || r.status !== "waiting") continue;
        if (r.project === from) r.away = true;
        else if (r.project === project && r.away && !r.returned) {
          r.returned = true;
          count("press_switch_return_waiting");
        }
      }
    }
  };

  const doPress = (index: number, p: PressSpec) => {
    if (!visible) return;
    if (page.choice.project !== p.project || page.choice.view !== p.screen) doSwitch(p.project, p.screen);
    const rk = refKey(p.project, p.action);
    const live = rk.live;
    if (live !== null) {
      if (live.status === "waiting" && live.screen === p.screen) count("repeat_press_waiting");
      if (live.status === "nc_unavailable" || live.status === "nc_available") count("repeat_press_not_confirmed");
      if (p.action === "cut_units" && (live.status === "waiting" || live.status === "nc_unavailable") && live.screen !== p.screen) count("cut_both_screens");
      if (p.action === "emit_tickets" && live.status === "waiting") count("repeat_press_waiting_ship");
    }
    const sends = available(live);
    const r: Ref | null = sends ? {
      press: index, project: p.project, action: p.action, screen: p.screen, variant: p.variant, target: targetOf(p.action, p.variant),
      pressAt: now, pressMark: sched.seq, unknownMark: null, confirmMark: null, status: "waiting", confirmed: undefined,
      outcome: p.outcome === "deadline" || p.delay >= ACTION_DEADLINE_MS ? "deadline" : p.outcome, outcomeAt: null, run: null,
      sawWithout: false, effectWaiting: false, away: false, returned: false, endedWhileWaiting: null,
      outcomeDue: false, shownAtOutcome: false, followUpsDue: 0,
    } : null;
    if (r !== null) {
      rk.earlier = live !== null && live.status === "nc_available" ? [...rk.earlier, live] : rk.earlier;
      rk.live = r;
      rk.settled = [];
      byPress.set(index, r);
      if (r.outcome === "deadline") push(now + ACTION_DEADLINE_MS, 0, "truth", index);
      if (p.action === "emit_tickets" && p.run !== null && r.outcome !== "refused" && r.outcome !== "dropped") {
        const admitAt = now + p.run.admit;
        const u: UnitRun = { id: `N:${units.length + 1}`, project: p.project, admitAt, endAt: admitAt + p.run.length, publishDelay: p.run.publishDelay };
        units.push(u);
        r.run = u;
      }
    }
    const sendsBefore = entries.length;
    current = { kind: "press", press: index };
    flags.pressing = true;
    wiring.press(p.project, p.action, p.screen, targetOf(p.action, p.variant), pressBody(p.action, p.variant));
    flags.pressing = false;
    current = null;
    const sent = entries.length - sendsBefore;
    const where = `${p.action} on ${p.project} from ${p.screen} (press ${index + 1}) at ${now}`;
    if (sent !== (sends ? 1 : 0)) fail("one_send_per_press", `${where}: ${sent} actions sent on ${sends ? "an available" : "an unavailable"} key`);
    const d = tally(index);
    const shipWant = sends && p.action === "emit_tickets" ? 1 : 0;
    if (d.shipSent !== shipWant) fail("ship_sent_once", `${where}: ${d.shipSent} ship_sent, ${shipWant} due`);
  };

  /** The reference outcome of a press: classified as drawn, then its deliveries due. */
  const outcomeDue = (r: Ref) => {
    if (r.outcomeAt !== null) return;
    const wasWaiting = r.status === "waiting";
    refOutcome(r);
    r.outcomeDue = wasWaiting;
    r.shownAtOutcome = page.choice.project === r.project;
    r.followUpsDue = wasWaiting && r.outcome === "confirmed" && visible && page.choice.project === r.project ? 1 : 0;
  };

  if (t.openVisible) {
    visible = true;
    deliver({ type: "visible", now: 0 });
  }
  t.events.forEach((e, i) => push(e.at, 4, "event", i));
  const pressIndex = new Map<number, number>();
  let pi = 0;
  t.events.forEach((e, i) => {
    if (e.kind === "press") pressIndex.set(i, pi++);
  });

  for (;;) {
    let k = -1;
    for (let j = 0; j < pending.length; j++) {
      const a = pending[j];
      const b = k < 0 ? null : pending[k];
      if (b === null || a.at < b.at || (a.at === b.at && (a.cls < b.cls || (a.cls === b.cls && a.order < b.order)))) k = j;
    }
    const nextAt = k < 0 ? Infinity : pending[k].at;
    if (wake !== null && wake < nextAt) {
      if (wake >= TRACE_LENGTH_MS) break;
      now = wake;
      deliver({ type: "time", now });
    } else {
      if (k < 0 || nextAt >= TRACE_LENGTH_MS) break;
      const item = pending.splice(k, 1)[0];
      now = item.at;
      if (item.kind === "truth") {
        const r = byPress.get(item.ref);
        if (r !== undefined) outcomeDue(r);
      } else if (item.kind === "timer") {
        const f = timers.get(item.ref);
        timers.delete(item.ref);
        if (f !== undefined) f();
      } else if (item.kind === "answer") {
        const entry = entries[item.ref];
        const r = byPress.get(entry.press);
        if (r !== undefined && entry === entries.find((x) => x.press === entry.press)) outcomeDue(r);
        const p = presses[entry.press];
        resolveEntry(entry, actionAnswer(p, p.project, r?.run?.id ?? null));
      } else if (item.kind === "arrival") {
        const info = infos.get(item.ref) as Info;
        info.resolvedAt = now;
        if (info.sentP !== null) {
          const snap = [...refs.values()].map((rk) => (rk.live === null ? "" : JSON.stringify(controlOf(rk.live.project, rk.live.action))));
          const result = progressAnswer(info);
          const o = applyProgress(page, info.sentP, result, now);
          page = o.page;
          info.cls = o.cls;
          if (o.cls === "ended") {
            for (const r of byPress.values()) {
              if (r.action === "emit_tickets" && r.status === "waiting" && r.project === info.sentP.project && r.endedWhileWaiting === null) r.endedWhileWaiting = now;
            }
          }
          if (o.cls !== null) {
            deliver({ type: "progress", now, seq: info.seq, cls: o.cls, run: o.run },
              { info, cls: o.cls, run: o.run, bodyRun: o.run, bodyProject: info.sentP.project });
          }
          const after = [...refs.values()].map((rk) => (rk.live === null ? "" : JSON.stringify(controlOf(rk.live.project, rk.live.action))));
          if (snap.join("\n") !== after.join("\n")) fail("progress_not_truth", `progress answer #${info.seq} (${o.cls}) at ${now} changed a record`);
        } else {
          const sent = info.sent as Sent;
          const result = screenAnswer(info);
          const a = apply(page, sent, result, now);
          page = a.page;
          info.cls = a.cls;
          if (info.kind === "after_action" && a.cls === "failure") count("failed_follow_up");
          const arrival = arrivalOf(sent, result);
          // the parts the answer carries: its own, or for an unchanged answer those held at its send
          const parts: StateParts | null = arrival.cls === "parts" ? { head: arrival.head, rest: arrival.rest, run: arrival.run }
            : arrival.cls === "unchanged" ? { head: info.held.head, rest: info.held.rest, run: arrival.run } : null;
          // live records the answer's read predates: an earlier record on the key may still be judged by it
          const inert = parts === null ? [] : [...refs.values()].flatMap((rk) => {
            const r = rk.live;
            return r !== null && r.project === arrival.project && info.seq <= r.pressMark ? [r] : [];
          });
          const look = (r: Ref) => {
            const c = controlOf(r.project, r.action);
            return `${c.available}|${c.live?.status}`;
          };
          const before = inert.map(look);
          wiring.screenAnswered(info.seq, arrival, a.applied);
          inert.forEach((r, j) => {
            if (look(r) !== before[j]) fail("pre_press_inert", `answer #${info.seq} at ${now}, sent before press ${r.press + 1} (mark ${r.pressMark}), changed ${r.action} on ${r.project}`);
          });
          if (parts !== null && arrival.project !== null) refState(arrival.project, info.seq, parts, a.applied);
          const body = result.kind === "answer" ? (result.body as { [k: string]: unknown }) : {};
          const part = body.run as RunPart | null | undefined;
          if (a.cls !== null) {
            deliver({ type: "outcome", now, seq: info.seq, cls: a.cls, applied: a.applied, complete: a.complete, run: a.run }, {
              info, cls: a.cls, run: a.run, bodyRun: part ? part.id : null, bodyProject: typeof body.project === "string" ? body.project : null,
            });
          }
        }
      } else if (item.kind === "event") {
        const ev = t.events[item.ref];
        if (ev.kind === "hide" || ev.kind === "show") {
          const to = ev.kind === "show";
          if (visible !== to) {
            visible = to;
            deliver({ type: to ? "visible" : "hidden", now });
          }
        } else if (ev.kind === "switch") {
          doSwitch(ev.project ?? "p", ev.view ?? "spine");
        } else if (ev.kind === "refresh") {
          deliver({ type: "refresh", now });
        } else {
          doPress(pressIndex.get(item.ref) as number, ev.press as PressSpec);
        }
      }
    }
    // judge once every item of this instant is done
    let k2 = -1;
    for (let j = 0; j < pending.length; j++) if (k2 < 0 || pending[j].at < pending[k2].at) k2 = j;
    const following = Math.min(k2 < 0 ? Infinity : pending[k2].at, wake ?? Infinity);
    if (following > now) judgeNow();
  }
  judgeNow();

  // the Ship conditions
  for (const r of byPress.values()) {
    if (r.action !== "emit_tickets") continue;
    if (r.run !== null && r.endedWhileWaiting !== null && r.run.admitAt > r.endedWhileWaiting) count("ship_admitted_after_ended");
    const after = (kind: Kind, from: number, to = Infinity) => steps.some((s) => s.at > from && s.at <= to && s.sends.some((x) => x.kind === kind));
    if (r.outcome === "refused" && r.outcomeAt !== null) {
      const ended = steps.find((s) => s.at > r.pressAt && s.arrival !== null && s.arrival.cls === "ended" && s.sends.some((x) => x.kind === "end_refresh"));
      if (ended !== undefined && after("progress", r.pressAt, ended.at)) count("refused_ship_progress_end_refresh");
    }
    if (r.run !== null && r.outcomeAt !== null && r.status !== "waiting" && r.outcome !== "confirmed" && r.outcome !== "refused"
      && r.run.admitAt <= r.outcomeAt && r.outcomeAt < r.run.endAt && after("progress", r.outcomeAt, r.run.endAt)) {
      count("unknown_ship_running_progress");
    }
  }
  shipReads(steps, fail);
  return { failures, counts };
}

/** The Ship-run rules S1, S2, S4 and S5 of the scheduler check (A-137), kept here from A-136's rules. */
function shipReads(steps: StepLog[], fail: (rule: string, text: string) => void): void {
  const R = "ship_reads_expected";
  const ref = {
    on: false, run: null as string | null, pressAwaited: false, outstanding: null as { seq: number; deadline: number } | null,
    due: null as number | null, ended: new Set<string>(), awaitedEnded: false,
  };
  const stop = () => {
    ref.on = false;
    ref.run = null;
    ref.pressAwaited = false;
    ref.outstanding = null;
    ref.due = null;
  };
  const stoppedRuns = new Set<string>();
  let visible = false;
  const lazy = (tm: number) => {
    if (visible && ref.on && ref.outstanding === null && ref.due !== null && ref.due < tm) {
      fail(R, `progress ask due at ${ref.due} was not sent`);
      ref.due = null;
    }
  };
  for (const st of steps) {
    lazy(st.at);
    const e = st.e;
    const own = e.type === "progress" && ref.outstanding !== null && e.seq === ref.outstanding.seq;
    if (ref.outstanding !== null && st.at >= ref.outstanding.deadline && !own) {
      const o = ref.outstanding;
      ref.outstanding = null;
      ref.due = o.deadline + SHIP_PROGRESS_INTERVAL_MS;
    }
    let endRefreshes = 0;
    if (e.type === "visible") {
      if (st.visible && !st.visibleBefore && ref.on && ref.outstanding === null) ref.due = st.at;
    } else if (e.type === "switch") {
      if (e.projectChanged) stop();
    } else if (e.type === "ship_sent") {
      if (!ref.on) {
        ref.on = true;
        ref.run = null;
        ref.due = st.at + SHIP_PROGRESS_INTERVAL_MS;
      }
      ref.pressAwaited = true;
    } else if (e.type === "ship_settled") {
      ref.pressAwaited = false;
    } else if (e.type === "outcome" && st.arrival !== null) {
      const r = st.arrival.bodyRun;
      if (r !== null && st.arrival.bodyProject === st.after.choice.project) {
        if (ref.ended.has(r)) {
          if (st.sends.some((x) => x.kind === "end_refresh" || x.kind === "progress")) fail(R, `a run part naming ended ${r} at ${st.at} sent a request`);
        } else if (!ref.on) {
          ref.on = true;
          ref.run = r;
          ref.due = st.at;
        } else if (ref.run === null) {
          ref.run = r;
        }
      }
    } else if (own && st.arrival !== null) {
      const a = st.arrival;
      ref.outstanding = null;
      if (a.cls === "running" || a.cls === "finishing") {
        ref.run = a.run ?? ref.run;
        ref.due = st.at + SHIP_PROGRESS_INTERVAL_MS;
      } else if (a.cls === "failure") {
        ref.due = st.at + SHIP_PROGRESS_INTERVAL_MS;
      } else if (!ref.pressAwaited) {
        if (ref.run !== null) {
          ref.ended.add(ref.run);
          stoppedRuns.add(ref.run);
        }
        stop();
        endRefreshes = visible ? 1 : 0;
      } else {
        if (ref.run !== null) ref.ended.add(ref.run);
        ref.run = null;
        ref.due = st.at + SHIP_PROGRESS_INTERVAL_MS;
        ref.awaitedEnded = true;
      }
    }
    visible = st.visible;
    const ends = st.sends.filter((x) => x.kind === "end_refresh").length;
    if (ends !== endRefreshes) fail(R, `${ends} end-of-run refreshes at ${st.at}, ${endRefreshes} due`);
    const progress = st.sends.filter((x) => x.kind === "progress");
    for (const x of progress) if (x.run !== null && stoppedRuns.has(x.run)) fail(R, `progress ask #${x.seq} at ${st.at} names ended ${x.run}`);
    const expected = visible && ref.on && ref.outstanding === null && ref.due !== null && ref.due <= st.at ? 1 : 0;
    if (progress.length > 0 && !ref.on) fail(R, `progress ask #${progress[0].seq} at ${st.at} with no run tracked`);
    else if (progress.length !== expected) fail(R, `${progress.length} progress asks at ${st.at}, ${expected} due`);
    if (progress.length > 0) {
      ref.outstanding = { seq: progress[0].seq, deadline: st.at + NODE_TIMEOUT_MS };
      ref.awaitedEnded = false;
      ref.due = null;
    } else if (expected === 1) {
      ref.due = null;
    }
  }
}

// ---- traces --------------------------------------------------------------------------------------

/** A random trace: S-594's visibility, switch and refresh events, then the drawn presses. */
export function generate(seed: number, variant: Variant = null): Trace {
  const views = controlViewsFor(variant);
  const g = new Gen(seed);
  const events: TraceEvent[] = [];
  const n = g.int([2, 8]);
  for (let k = 0; k < n; k++) {
    const kind = g.pick(["hide", "show", "switch", "refresh"] as const);
    const at = g.int([0, 90000]);
    if (kind === "switch") events.push({ at, kind, project: g.int([0, 2]) === 0 ? "q" : "p", view: g.pick(VIEWS) });
    else events.push({ at, kind });
  }
  const count = g.int(PRESSES_PER_TRACE);
  let prev: PressSpec | null = null;
  let prevAt = 0;
  for (let k = 0; k < count; k++) {
    const again = prev !== null && g.int([0, 2]) === 0;
    const action: ActionName = again && prev !== null ? prev.action : g.pick(ACTION_NAMES);
    const project: Project = again && prev !== null ? prev.project : g.int([0, 2]) === 0 ? "q" : "p";
    const at = again ? prevAt + g.int([0, 9000]) : g.int([0, 90000]);
    const outcome = g.pick(OUTCOME_CLASSES);
    const delay = g.int(OUTCOME_DELAY_MS);
    let run: RunSpec | null = null;
    if (action === "emit_tickets") {
      const admit = g.int([0, 1]) === 0 ? g.int([0, 2000]) : delay + g.int([0, 3000]);
      run = { admit, length: g.int(RUN_LENGTH_MS), publishDelay: g.int([0, 4000]) };
    }
    const press: PressSpec = { project, action, screen: g.pick(views[action]), variant: g.int([0, TARGET_VARIANTS - 1]), outcome, delay, run };
    events.push({ at, kind: "press", press });
    prev = press;
    prevAt = at;
  }
  events.sort((a, b) => a.at - b.at);
  return { seed, openVisible: g.int([0, 99]) < 85, events, base: {}, forced: new Map() };
}

const QUIET: Partial<ReadDraw> = { cls: "parts", delay: 100, share: "no_fields" };

function forcing(entries: [Kind, number, Partial<ReadDraw>][]): Map<string, Partial<ReadDraw>> {
  const m = new Map<string, Partial<ReadDraw>>();
  for (const [kind, label, f] of entries) m.set(`${kind}|${label}`, { ...(m.get(`${kind}|${label}`) ?? {}), ...f });
  return m;
}

const press = (at: number, project: Project, action: ActionName, screen: string, variant: number, outcome: OutcomeClass, delay: number,
  run: RunSpec | null = null): TraceEvent => ({ at, kind: "press", press: { project, action, screen, variant, outcome, delay, run } });

function template(seed: number, events: TraceEvent[], forced: [Kind, number, Partial<ReadDraw>][] = [], base: Partial<ReadDraw> = QUIET): Trace {
  return { seed, openVisible: true, events, base, forced: forcing(forced) };
}

const WITH = (variant = 0, reject = false): Partial<ReadDraw> => ({ share: "with", variant, reject });
const WITHOUT: Partial<ReadDraw> = { share: "without" };
const NO_FIELDS: Partial<ReadDraw> = { share: "no_fields" };

/** One per CONDITIONS member, in CONDITIONS order, each guaranteeing it. */
export const ACTION_TEMPLATES: Trace[] = [
  // unknown_judged_without_then_with: the judged answer without the effect is an unchanged one at a held head
  template(1, [press(1000, "p", "set_repo", "ship", 0, "gave_up", 500)],
    [["head", 1, WITHOUT], ["ask", 2, { cls: "unchanged" }], ["ask", 3, WITH(0)]]),
  // pre_unknown_read_with_effect_after_unknown: ask 2, sent after the press, answers with the effect after the unknown
  template(2, [press(9000, "p", "set_repo", "ship", 0, "dropped", 1500)], [["ask", 2, { ...WITH(0), delay: 3000 }]]),
  // pre_unknown_read_without_effect_after_unknown
  template(3, [press(9000, "p", "set_repo", "ship", 0, "dropped", 1500)], [["ask", 2, { ...WITHOUT, delay: 3000 }]]),
  // pre_press_lookalike_after_unknown: ask 2, sent before the press, answers late with what looks like the effect
  template(4, [press(11000, "p", "set_repo", "ship", 0, "gave_up", 500)], [["ask", 2, { ...WITH(0), delay: 3000 }]]),
  // no_effect_reads_after_unknown
  template(5, [press(1000, "p", "cut_units", "order", 0, "foreign", 500)], [["ask", 2, NO_FIELDS]]),
  // effect_while_waiting_then_confirmed
  template(6, [press(9500, "p", "set_labels", "ship", 0, "confirmed", 2000)], [["ask", 2, WITH(0)]]),
  // effect_while_waiting_then_refused
  template(7, [press(9500, "p", "set_labels", "ship", 0, "refused", 2000)], [["ask", 2, WITH(0)]]),
  // effect_while_waiting_then_unknown
  template(8, [press(9500, "p", "set_labels", "ship", 0, "deadline", 0)], [["ask", 2, WITH(0)]]),
  // repeat_press_waiting
  template(9, [press(1000, "p", "set_delegation", "ship", 0, "confirmed", 3000), press(2000, "p", "set_delegation", "ship", 1, "confirmed", 100)]),
  // repeat_press_not_confirmed
  template(10, [press(1000, "p", "ratify", "queues", 0, "gave_up", 300), press(3000, "p", "ratify", "queues", 1, "confirmed", 100)]),
  // second_target_then_first_effect: released by a judged answer without, a second target pressed, then the first's effect
  template(11, [press(1000, "p", "set_repo", "ship", 0, "dropped", 300), press(12000, "p", "set_repo", "ship", 1, "deadline", 0)],
    [["ask", 2, WITHOUT], ["ask", 3, WITH(0)]]),
  // press_switch_return_waiting
  template(12, [press(1000, "p", "reject", "queues", 0, "confirmed", 4000), { at: 2000, kind: "switch", project: "q", view: "spine" },
    { at: 3000, kind: "switch", project: "p", view: "queues" }]),
  // cut_both_screens
  template(13, [press(1000, "p", "cut_units", "order", 0, "confirmed", 3000), press(2000, "p", "cut_units", "ship", 0, "confirmed", 100)]),
  // old_value_after_confirmation: ask 2, sent before the confirmation, answers the old value after it
  template(14, [press(9500, "p", "set_repo", "ship", 0, "confirmed", 1000)],
    [["ask", 2, { ...WITHOUT, delay: 3000 }], ["after_action", 1, { ...WITH(0), delay: 4000 }]]),
  // failed_follow_up
  template(15, [press(1000, "p", "cut_units", "order", 1, "confirmed", 500)], [["after_action", 1, { cls: "failure" }]]),
  // confirmation_hidden
  template(16, [press(1000, "p", "set_delegation", "ship", 1, "confirmed", 3000), { at: 2000, kind: "hide" }, { at: 6000, kind: "show" }]),
  // confirmation_other_project
  template(17, [press(1000, "p", "set_labels", "ship", 1, "confirmed", 3000), { at: 2000, kind: "switch", project: "q", view: "ship" }]),
  // other_caller_change: a dropped press, then another caller's change exactly as pressed
  template(18, [press(1000, "p", "cut_units", "ship", 1, "dropped", 300)], [["ask", 2, WITH(1)]]),
  template(19, [press(1000, "p", "ratify", "queues", 0, "refused", 400)]),
  template(20, [press(1000, "q", "reject", "queues", 1, "refused", 400)]),
  template(21, [press(1000, "p", "cut_units", "order", 0, "refused", 400)]),
  template(22, [press(1000, "p", "set_repo", "ship", 1, "refused", 400)]),
  template(23, [press(1000, "q", "set_labels", "ship", 0, "refused", 400)]),
  template(24, [press(1000, "p", "emit_tickets", "ship", 0, "refused", 2500, null)]),
  template(25, [press(1000, "p", "set_delegation", "ship", 0, "refused", 400)]),
  // refused_ship_progress_end_refresh: progress asks after the refused press, an 'ended' and its end-of-run refresh
  template(26, [press(1000, "p", "emit_tickets", "ship", 1, "refused", 3500, null)]),
  // unknown_ship_running_progress: the outcome is unknown while the press's own run is in progress
  template(27, [press(1000, "p", "emit_tickets", "ship", 0, "gave_up", 5000, { admit: 500, length: 20000, publishDelay: 1000 })]),
  // ship_admitted_after_ended: an 'ended' while the press is awaited, its run admitted only after it
  template(28, [press(1000, "p", "emit_tickets", "ship", 1, "confirmed", 4000, { admit: 3000, length: 15000, publishDelay: 500 })]),
  // repeat_press_waiting_ship
  template(29, [press(1000, "p", "emit_tickets", "ship", 0, "confirmed", 3000, { admit: 200, length: 8000, publishDelay: 500 }),
    press(2000, "p", "emit_tickets", "ship", 0, "confirmed", 100, null)]),
];

// ---- static assertions ---------------------------------------------------------------------------

/** S-476's HEAD, read from mu_spec.dash.views as the page's tests read it. */
function viewHeads(): { [view: string]: string[] } | string {
  const code = "import json; from mu_spec.dash.views import HEAD; print(json.dumps({k: list(v) for k, v in HEAD.items()}))";
  const r = Bun.spawnSync(["python", "-c", code]);
  if (r.exitCode !== 0) return `reading HEAD from mu_spec.dash.views failed: ${r.stderr.toString().trim()}`;
  return JSON.parse(r.stdout.toString());
}

function staticAssertions(variant: Variant): string[] {
  const out: string[] = [];
  const views = controlViewsFor(variant);
  if (!(ACTION_DEADLINE_MS > NODE_TIMEOUT_MS)) out.push(`deadline_past_timeout: ACTION_DEADLINE_MS ${ACTION_DEADLINE_MS} is not past NODE_TIMEOUT_MS ${NODE_TIMEOUT_MS}`);
  const heads = viewHeads();
  if (typeof heads === "string") out.push(`views_carry_effects: ${heads}`);
  else {
    const missing: string[] = [];
    for (const a of ACTION_NAMES) {
      for (const v of views[a]) for (const n of EFFECT_READS[a]) if (!(heads[v] ?? []).includes(n)) missing.push(`${a} in ${v} lacks ${n}`);
    }
    if (!(heads.queues ?? []).includes("spine") || !views.ratify.includes("queues")) missing.push("the queues head does not hold spine for ratify");
    if (missing.length > 0) out.push(`views_carry_effects: ${missing.join("; ")}`);
  }
  const inverted = new Map<string, Set<string>>();
  for (const a of ACTION_NAMES) for (const v of views[a]) inverted.set(v, (inverted.get(v) ?? new Set()).add(a));
  const drawn = Object.keys(DRAWN_CONTROLS);
  const same = inverted.size === drawn.length && drawn.every((v) => {
    const got = inverted.get(v);
    const want = new Set(DRAWN_CONTROLS[v]);
    return got !== undefined && got.size === want.size && [...want].every((a) => got.has(a));
  });
  if (!same) {
    const show = [...inverted].map(([v, s]) => `${v}: ${[...s].join(",")}`).join("; ");
    out.push(`views_equal_drawn: CONTROL_VIEWS inverted is {${show}}, not DRAWN_CONTROLS`);
  }
  const floor = ACTION_NAMES.filter((a) => CONFIRM_KEYS[a].length === 0 || REFUSAL_FORMS[a].length === 0);
  if (floor.length > 0) out.push(`forms_floor: ${floor.join(", ")} lack a confirm key or a refusal form`);
  return out;
}

// ---- one pass ------------------------------------------------------------------------------------

export function main(variant: Variant): number {
  const lines: string[] = [];
  const failures: string[] = [];
  const random = ACTION_TRACES_PER_BATCH - ACTION_TEMPLATES.length;
  lines.push(`actioncheck${variant === null ? "" : ` --variant ${variant}`}: ${ACTION_BATCHES} batches of ${ACTION_TRACES_PER_BATCH} traces `
    + `(${ACTION_TEMPLATES.length} templates, then ${random} random), ${TRACE_LENGTH_MS} ms each`);
  for (const f of staticAssertions(variant)) failures.push(`FAIL static ${f}`);
  // A template is a fixed trace, the same in every batch: it is run once and counted in each.
  const templates = ACTION_TEMPLATES.map((t) => runTrace(t, variant));
  templates.forEach((v, k) => {
    for (const f of v.failures) failures.push(`FAIL every batch T${k + 1} seed ${ACTION_TEMPLATES[k].seed}: ${f}`);
    if ((v.counts.get(CONDITIONS[k]) ?? 0) === 0) lines.push(`template T${k + 1} did not meet its condition ${CONDITIONS[k]}`);
  });
  for (let b = 1; b <= ACTION_BATCHES; b++) {
    const counts = new Map<string, number>(CONDITIONS.map((c) => [c, 0]));
    const add = (v: Verdict) => {
      for (const [c, n] of v.counts) counts.set(c, (counts.get(c) ?? 0) + n);
    };
    templates.forEach(add);
    for (let j = 1; j <= random; j++) {
      const seed = 200000 + b * ACTION_TRACES_PER_BATCH + j;
      const v = runTrace(generate(seed, variant), variant);
      add(v);
      for (const f of v.failures) failures.push(`FAIL batch ${b} R${j} seed ${seed}: ${f}`);
    }
    for (const c of CONDITIONS) if (counts.get(c) === 0) failures.push(`FAIL batch ${b}: condition ${c} is empty (0)`);
    if (b === 1 || b === ACTION_BATCHES) lines.push(`batch ${b}: ${CONDITIONS.map((c) => `${c} ${counts.get(c)}`).join(", ")}`);
  }
  lines.push(...failures);
  lines.push(failures.length === 0
    ? `actioncheck: every rule held at every draw, every condition was above zero in all ${ACTION_BATCHES} batches and every static assertion held`
    : `actioncheck: ${failures.length} failures`);
  console.log(lines.join("\n"));
  return failures.length === 0 ? 0 : 1;
}

/** The pass the arguments name: null for the shipped one, a variant's name, or undefined for an argument naming no variant. */
function chosen(args: string[]): { variant: Variant } | { bad: string } {
  if (args.length === 0) return { variant: null };
  if (args[0] === VARIANT_FLAG && args.length === 1) return { bad: `${VARIANT_FLAG} with no name` };
  if (args[0] !== VARIANT_FLAG || args.length !== 2) return { bad: args.join(" ") };
  const name = args[1];
  if (!TRACKER_VARIANTS.includes(name) && !CONTROL_VARIANTS.includes(name)) return { bad: name };
  return { variant: name };
}

if (import.meta.main) {
  const c = chosen(process.argv.slice(2));
  if ("bad" in c) {
    console.log(`actioncheck: ${JSON.stringify(c.bad)} names no variant of ${VARIANT_FLAG}; no pass was run`);
    process.exit(2);
  } else {
    process.exit(main(c.variant));
  }
}
