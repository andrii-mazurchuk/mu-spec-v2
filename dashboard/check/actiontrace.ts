// The action_sim driver (S-916): runs one scripted trace of presses, outcomes and state answers through
// the page's own action wiring (S-472 wireActions, its tracker S-471 reached through it), scheduler
// (S-239) and apply rules (S-590), wired as the action order check wires them, under a simulated
// monotonic clock: events and wakes are delivered in time order and nothing waits. The page opens on
// project 'p', view 'ship'. One ActionTrace as JSON on stdin, one ActionRun as JSON on stdout. A trace
// the driver refuses (REFUSED) is one line on stderr naming its member, and exit 1.
// Run: `bun run dashboard/check/actiontrace.ts` from the repository root.

import { wireActions, type ActionDeps, type ScreenArrival } from "../src/actionwire";
import type { Rec } from "../src/tracker";
import { init, step, type Event, type Send, type Kind, type State } from "../src/scheduler";
import {
  opened, switched, record, apply, recordProgress, applyProgress, pressed, unpressed,
  type Page, type Sent, type SentProgress, type RunPart,
} from "../src/apply";
import { CONTROL_VIEWS, proposalTarget, type Mapping, type Target } from "../src/effects";
import { ACTION_DEADLINE_MS, CONFIRM_KEYS, REFUSAL_FORMS, type RefusalForm } from "../src/outcome";
import { ACTION_NAMES, type ActionName } from "../src/actions";
import type { Fields, PortHeld } from "../src/actionport";
import type { NetResult } from "../src/net";

export const DRIVER_FILE = "dashboard/check/actiontrace.ts";
export const REFUSED = ["two_presses_one_key", "screen_not_offered", "delay_not_below_deadline"] as const;

const OUTCOMES = ["confirmed", "refused", "gave_up", "dropped", "deadline", "foreign"] as const;
const SIM_EVENTS = ["switch", "hide", "show", "refresh"] as const;
const PUBLISH_LAG_MS = 300;
const RUN_ID = "N:1";
const LIST_TOKEN = "L";

type OutcomeCls = (typeof OUTCOMES)[number];
type ScreenCls = "parts" | "unchanged" | "preparing" | "failure";
type Press = { at: number; action: ActionName; project: string; screen: string; target: number };
type Outcome = { cls: OutcomeCls; delay: number; message: string };
type StateAnswer = { delay: number; cls: ScreenCls; fields: boolean; shows: number[] };
type SimEvent = { kind: (typeof SIM_EVENTS)[number]; at: number; project: string; view: string };
type SimRun = { admit_at: number; end_at: number; publish_delay: number; origin: "found" | "press" };
/** outcomes: [press index, Outcome] pairs or an object keyed by press index; answers: [Kind, ordinal, StateAnswer] triples. */
export type ActionTrace = {
  interval: number; open_visible: boolean; length_ms: number; presses: Partial<Press>[];
  outcomes?: [number, Partial<Outcome>][] | { [index: string]: Partial<Outcome> };
  events?: Partial<SimEvent>[]; answers?: [string, number, Partial<StateAnswer>][]; run?: SimRun | null;
};

/** A trace the driver refuses: its message names exactly one REFUSED member. */
class Refused extends Error {
  constructor(member: (typeof REFUSED)[number], text: string) {
    super(`${member}: ${text}`);
  }
}

/** The trace's run on the page's clock. */
type UnitRun = { admitAt: number; endAt: number; publishDelay: number };
type Info = { seq: number; at: number; kind: Kind; answer: StateAnswer; sent: Sent | null; sentP: SentProgress | null; held: PortHeld };
/** At one instant: deadline timers, then action answers, then read answers, then trace events; wakes after them all. */
type Item = { at: number; cls: number; order: number; kind: "timer" | "answer" | "arrival" | "event" | "press"; ref: number };
type Entry = { press: number; resolve: (r: NetResult) => void; done: boolean };

const DEFAULT_OUTCOME: Outcome = { cls: "confirmed", delay: 50, message: "" };
const DEFAULT_ANSWER: StateAnswer = { delay: 50, cls: "parts", fields: true, shows: [] };
const FAILED: NetResult = { kind: "answer", status: 503, body: { reason: "scripted failure" } };

// ---- each key's two targets, the press body that asks for them, and the state that shows them -----

const RATIFY: readonly Mapping[] = [{ a: ["E-1"], b: ["E-3"] }, { a: ["E-2"], b: ["E-3"] }];
const NOTES = ["too wide", "split b"];
const CUT = [["U-1"], ["U-2"]];
const EMIT = [["U-3"], ["U-4"]];
const REPOS = ["o/r1", "o/r2"];
const LABELS = [{ labels: ["l1"], pickup: ["go"] }, { labels: ["l2"], pickup: ["go"] }];
const DELEGATION = [true, false];
const SPINE_IDS = ["E-1", "E-2", "E-3"];

function targetOf(action: ActionName, v: number): Target {
  switch (action) {
    case "ratify": return { kind: "proposal", proposal: proposalTarget(RATIFY[v], null) };
    case "reject": return { kind: "proposal", proposal: proposalTarget(RATIFY[v], NOTES[v]) };
    case "cut_units": return { kind: "units", keys: CUT[v] };
    case "emit_tickets": return { kind: "units", keys: EMIT[v] };
    case "set_repo": return { kind: "value", value: REPOS[v] };
    case "set_labels": return { kind: "value", value: LABELS[v] };
    case "set_delegation": return { kind: "value", value: DELEGATION[v] };
  }
}

function pressBody(action: ActionName, v: number): { [k: string]: unknown } {
  switch (action) {
    case "ratify": return { actor: "dashboard" };
    case "reject": return { note: NOTES[v], actor: "dashboard" };
    case "cut_units": return { keys: CUT[v] };
    case "emit_tickets": return { keys: EMIT[v] };
    case "set_repo": return { repo: REPOS[v] };
    case "set_labels": return { ...LABELS[v] };
    case "set_delegation": return { enabled: DELEGATION[v] };
  }
}

/** Every EFFECT_READS name, showing exactly the listed presses' targets (all of the answered project); without fields, the spine read alone. */
function stateFields(listed: Press[], withFields: boolean): Fields {
  const proposal: { [k: string]: unknown } = { status: "pending", last_rejection: null };
  const slices = new Map<string, string | null>(SPINE_IDS.map((id) => [id, null]));
  const cut: string[] = [];
  const already: { [k: string]: boolean } = {};
  let repo: unknown = { repo: null };
  let labels: unknown = { labels: [], pickup: [] };
  let delegation: unknown = { status: 503, body: {} }; // a failed read: shows neither true nor false
  for (const p of listed) {
    const v = p.target;
    switch (p.action) {
      case "ratify":
        Object.assign(proposal, { status: "none", last_rejection: null });
        for (const [slice, ids] of Object.entries(RATIFY[v])) for (const id of ids) slices.set(id, slice);
        break;
      case "reject":
        Object.assign(proposal, { status: "none", last_rejection: { proposal: RATIFY[v], note: NOTES[v] } });
        break;
      case "cut_units": cut.push(...CUT[v]); break;
      case "emit_tickets": for (const k of EMIT[v]) already[k] = true; break;
      case "set_repo": repo = { repo: REPOS[v] }; break;
      case "set_labels": labels = LABELS[v]; break;
      case "set_delegation": delegation = { delegation: { enabled: DELEGATION[v] } }; break;
    }
  }
  const spine = { spine: [...slices].map(([id, slice]) => ({ id, slice })) };
  if (!withFields) return { spine };
  return {
    proposal, spine, units: { cut: { units: cut.map((key) => ({ key })) } }, emission: { already },
    repo, labels, delegation,
  };
}

/** A text the form's anchored pattern accepts: each format field filled with 'x'. */
function refusalText(form: RefusalForm): string {
  return form.pattern.slice(1, -1).split("[\\s\\S]*?").map((s) => s.replace(/\\(.)/g, "$1")).join("x");
}

function actionAnswer(p: Press, o: Outcome): NetResult {
  switch (o.cls) {
    case "confirmed": {
      const body = pressBody(p.action, p.target);
      const keys = Object.fromEntries(CONFIRM_KEYS[p.action].map((k) => [k, k in body ? body[k] : null]));
      return { kind: "answer", status: 200, body: keys };
    }
    case "refused": {
      const form = REFUSAL_FORMS[p.action][0];
      return { kind: "answer", status: form.status, body: { [form.field]: o.message !== "" ? o.message : refusalText(form) } };
    }
    case "gave_up": return { kind: "answer", status: 504, body: { error: "upstream timed out" } };
    case "foreign": return { kind: "answer", status: 409, body: { error: "foreign" } };
    case "dropped": case "deadline": return { kind: "no_answer", reason: "network" };
  }
}

function runPart(): RunPart {
  return {
    id: RUN_ID, phase: "running", step: null, stage: null, stage_done: null, stage_total: null, percent: null,
    total: null, processed: 0, created: 0, skipped: 0, failed: 0, started_at: 0,
  };
}

function progressAnswer(sent: SentProgress, answer: StateAnswer, handled: number, unit: UnitRun | null): NetResult {
  if (answer.cls === "failure") return FAILED;
  if (sent.project !== "p" || unit === null || handled < unit.admitAt) {
    return { kind: "answer", status: 200, body: { state: "ended" } };
  }
  if (handled < unit.endAt && (sent.run === null || sent.run === RUN_ID)) {
    return { kind: "answer", status: 200, body: { state: "running", run: runPart(), elapsed: 0 } };
  }
  if (unit.endAt <= handled && handled < unit.endAt + unit.publishDelay) {
    return { kind: "answer", status: 200, body: { state: "finishing", run: { ...runPart(), phase: "done" } } };
  }
  return { kind: "answer", status: 200, body: { state: "ended" } };
}

// ---- the trace, with its defaults and refusals ----------------------------------------------------

type Parsed = {
  interval: number; openVisible: boolean; length: number; presses: Press[]; outcomes: Map<number, Outcome>;
  events: SimEvent[]; answers: Map<string, StateAnswer>; run: SimRun | null;
};

function parse(t: ActionTrace): Parsed {
  const presses: Press[] = t.presses.map((p, i) => {
    const action = p.action as ActionName;
    if (!ACTION_NAMES.includes(action)) throw new Error(`press ${i} names no action: ${JSON.stringify(p.action)}`);
    const screen = p.screen === undefined || p.screen === "" ? CONTROL_VIEWS[action][0] : p.screen;
    if (!CONTROL_VIEWS[action].includes(screen)) {
      throw new Refused("screen_not_offered", `press ${i} (${action}) from ${JSON.stringify(screen)}, offered on ${CONTROL_VIEWS[action].join(", ")}`);
    }
    return { at: p.at as number, action, project: p.project ?? "p", screen, target: p.target ?? 0 };
  });
  const pairs: [number, Partial<Outcome>][] = Array.isArray(t.outcomes) ? t.outcomes
    : Object.entries(t.outcomes ?? {}).map(([k, o]) => [Number(k), o]);
  const outcomes = new Map<number, Outcome>();
  for (const [i, o] of pairs) {
    const full: Outcome = { ...DEFAULT_OUTCOME, ...o };
    if (!OUTCOMES.includes(full.cls)) throw new Error(`press ${i}'s outcome has unknown class ${JSON.stringify(full.cls)}`);
    if (full.cls !== "deadline" && !(full.delay < ACTION_DEADLINE_MS)) {
      throw new Refused("delay_not_below_deadline", `press ${i}'s ${full.cls} outcome after ${full.delay} ms, the deadline ${ACTION_DEADLINE_MS} ms`);
    }
    outcomes.set(Number(i), full);
  }
  const events: SimEvent[] = (t.events ?? []).map((e, i) => {
    const kind = e.kind as SimEvent["kind"];
    if (!SIM_EVENTS.includes(kind)) throw new Error(`event ${i} has unknown kind ${JSON.stringify(e.kind)}`);
    return { kind, at: e.at as number, project: e.project ?? "p", view: e.view ?? "ship" };
  });
  const answers = new Map<string, StateAnswer>();
  for (const [kind, n, a] of t.answers ?? []) {
    const full: StateAnswer = { ...DEFAULT_ANSWER, ...a, shows: [...(a.shows ?? [])] };
    const keys = new Map<string, number>();
    for (const i of full.shows) {
      const p = presses[i];
      if (p === undefined) continue;
      const key = JSON.stringify([p.project, p.action]);
      const other = keys.get(key);
      if (other !== undefined && other !== i) {
        throw new Refused("two_presses_one_key", `answer (${kind}, ${n}) lists presses ${other} and ${i} of ${p.action} on ${p.project}`);
      }
      keys.set(key, i);
    }
    answers.set(`${kind}|${n}`, full);
  }
  return {
    interval: t.interval, openVisible: t.open_visible, length: t.length_ms, presses, outcomes, events, answers,
    run: t.run ?? null,
  };
}

// ---- one run ---------------------------------------------------------------------------------------

export function runActions(trace: ActionTrace) {
  const t = parse(trace);
  let sched: State = init(t.interval);
  let page: Page = opened({ project: "p", view: "ship", filter: null });
  let visible = false;
  let now = 0;
  let wake: number | null = null;
  let order = 0;
  let unit: UnitRun | null = null;
  if (t.run !== null && t.run.origin === "found") {
    unit = { admitAt: t.run.admit_at, endAt: t.run.end_at, publishDelay: t.run.publish_delay };
  }
  const pending: Item[] = [];
  const push = (at: number, cls: number, kind: Item["kind"], ref: number) => pending.push({ at, cls, order: order++, kind, ref });
  const infos = new Map<number, Info>();
  const counts = new Map<Kind, number>();
  const timers = new Map<number, () => void>();
  let nextTimer = 1;
  const entries: Entry[] = [];
  let pressing: number | null = null; // the press index whose wiring.press is running
  const pressOf = new Map<number, number>(); // tracker record id -> press index
  const keys = new Map<string, { project: string; action: ActionName }>(); // keys holding a record
  const lastStatus = new Map<number, string>(); // record id -> status last reported

  const out = {
    reads: [] as [number, number, Kind][],
    actions: [] as [number, number, string][],
    ignored: [] as number[],
    statuses: [] as [number, number, string, string | null][],
    controls: [] as [number, string, string, boolean][],
    deliveries: [] as [number, string, string][],
  };

  // ---- the page's start, as it wires the scheduler, apply rules and the action port
  const fieldsOf = (part: unknown): Fields | null => {
    const o = part as { fields?: unknown } | null;
    return o !== null && typeof o === "object" && typeof o.fields === "object" && o.fields !== null ? (o.fields as Fields) : null;
  };
  const heldOf = (sent: Sent): PortHeld => {
    const screen = page.screen;
    if (sent.held === null || screen.status !== "shown" || screen.token !== sent.held.token) return { head: null, rest: null };
    const rest = sent.held.parts === "whole" && screen.rest !== null ? fieldsOf(screen.rest) : null;
    return { head: fieldsOf(screen.head), rest };
  };
  const arrivalOf = (sent: Sent, result: NetResult): ScreenArrival => {
    const body = result.kind === "answer" && typeof result.body === "object" && result.body !== null ? (result.body as { [k: string]: unknown }) : {};
    const ok = result.kind === "answer" && result.status === 200;
    const cls = ok && body.status === "parts" ? "parts" : ok && body.status === "unchanged" ? "unchanged" : "other";
    const run = body.run as { id?: unknown } | null | undefined;
    return {
      cls, project: typeof body.project === "string" ? body.project : sent.choice.project,
      head: body.head === undefined ? null : fieldsOf(body.head), rest: body.rest === undefined ? null : fieldsOf(body.rest),
      run: run !== null && run !== undefined && typeof run.id === "string" ? { id: run.id } : null,
    };
  };

  /** The one path into the scheduler. */
  const deliver = (e: Event): void => {
    const r = step(sched, e);
    sched = r.state;
    for (const send of r.sends) sendOne(send);
    for (const seq of r.aborts) {
      const k = pending.findIndex((p) => p.kind === "arrival" && p.ref === seq);
      if (k < 0) continue;
      pending.splice(k, 1);
      const info = infos.get(seq) as Info;
      if (info.sent !== null && info.sent.choice.project !== null) {
        wiring.screenAnswered(seq, { cls: "other", project: info.sent.choice.project, head: null, rest: null, run: null }, false);
      }
    }
    wake = r.wakeAt !== null && r.wakeAt > now ? r.wakeAt : null;
  };

  const sendOne = (send: Send): void => {
    const n = (counts.get(send.kind) ?? 0) + 1;
    counts.set(send.kind, n);
    const answer = t.answers.get(`${send.kind}|${n}`) ?? DEFAULT_ANSWER;
    const info: Info = { seq: send.seq, at: now, kind: send.kind, answer, sent: null, sentP: null, held: { head: null, rest: null } };
    if (send.kind === "progress") info.sentP = recordProgress(page, send);
    else {
      const sent = record(page, send);
      info.sent = sent;
      info.held = heldOf(sent);
      if (sent.choice.project !== null) wiring.screenSent(sent.seq, sent.choice.project, info.held);
    }
    infos.set(send.seq, info);
    out.reads.push([now, send.seq, send.kind]);
    push(now + answer.delay, 3, "arrival", send.seq);
  };

  const deps: ActionDeps = {
    send: ((_method: string, path: string, _body: unknown, signal?: AbortSignal) => {
      const press = pressing ?? -1;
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
      out.actions.push([now, press, path]);
      signal?.addEventListener("abort", () => entry.resolve({ kind: "no_answer", reason: "aborted" }));
      const o = t.outcomes.get(press) ?? DEFAULT_OUTCOME;
      if (o.cls !== "deadline") push(now + o.delay, 2, "answer", entries.length - 1);
      // the wiring's then runs when the answer is handed over, at its simulated time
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
      out.deliveries.push([now, d.type, d.project]);
      if (d.type === "ship_sent") {
        if (d.project === page.choice.project) {
          page = pressed(page, now);
          deliver({ type: "ship_sent", now });
        }
      } else if (d.type === "action_confirmed") {
        if (d.project === page.choice.project) deliver({ type: "action_confirmed", now });
      } else {
        if (d.outcome === "failed" || d.outcome === "not_confirmed") page = unpressed(page);
        deliver({ type: "ship_settled", now });
      }
    },
    shown: () => page.choice.project,
    changed: () => {},
  };
  const wiring = wireActions(deps);

  // ---- the simulated unit's screen answers
  const screenAnswer = (info: Info): NetResult => {
    const sent = info.sent as Sent;
    const a = info.answer;
    if (a.cls === "failure") return FAILED;
    const project = sent.choice.project;
    const handled = info.at + Math.floor(a.delay / 2);
    const shown = project === "p" && unit !== null && unit.admitAt + PUBLISH_LAG_MS <= handled
      && handled < unit.endAt + unit.publishDelay;
    const body: { [k: string]: unknown } = { project, list_token: LIST_TOKEN, run: shown ? runPart() : null };
    if (a.cls === "unchanged" && sent.held !== null) Object.assign(body, { status: "unchanged", token: sent.held.token });
    else if (a.cls === "preparing") Object.assign(body, { status: "preparing" });
    else {
      // only the answered project's presses shape its state: another project's listed press is not in it
      const listed = a.shows.flatMap((i) => (t.presses[i] === undefined || t.presses[i].project !== project ? [] : [t.presses[i]]));
      Object.assign(body, {
        status: "parts", token: `t${info.seq}`, complete: true, head: { fields: stateFields(listed, a.fields) }, rest: null,
      });
    }
    return { kind: "answer", status: 200, body };
  };

  // ---- what is reported
  const recsOf = (project: string, action: ActionName): Rec[] => {
    const c = wiring.control(project, action);
    return [...(c.live === null ? [] : [c.live]), ...c.earlier, ...c.settled] as Rec[];
  };
  const reportStatuses = () => {
    const changed: [number, string, string | null][] = [];
    for (const { project, action } of keys.values()) {
      for (const r of recsOf(project, action)) {
        if (lastStatus.get(r.id) === r.status) continue;
        lastStatus.set(r.id, r.status);
        changed.push([pressOf.get(r.id) ?? -1, r.status, r.reason]);
      }
    }
    changed.sort((a, b) => a[0] - b[0]);
    for (const [i, s, reason] of changed) out.statuses.push([now, i, s, reason]);
  };
  const reportControls = () => {
    for (const key of [...keys.keys()].sort()) {
      const { project, action } = keys.get(key) as { project: string; action: ActionName };
      if (recsOf(project, action).length === 0) continue;
      out.controls.push([now, project, action, wiring.control(project, action).available]);
    }
  };

  const doPress = (i: number) => {
    const p = t.presses[i];
    const before = entries.length;
    pressing = i;
    wiring.press(p.project, p.action, p.screen, targetOf(p.action, p.target), pressBody(p.action, p.target));
    pressing = null;
    if (entries.length === before) {
      out.ignored.push(i);
      return;
    }
    const live = wiring.control(p.project, p.action).live as Rec | null;
    if (live !== null) pressOf.set(live.id, i);
    keys.set(JSON.stringify([p.project, p.action]), { project: p.project, action: p.action });
    if (p.action === "emit_tickets" && t.run !== null && t.run.origin === "press" && unit === null) {
      unit = { admitAt: now + t.run.admit_at, endAt: now + t.run.end_at, publishDelay: t.run.publish_delay };
    }
  };

  if (t.openVisible) visible = true;
  deliver({ type: t.openVisible ? "visible" : "hidden", now: 0 });
  t.events.forEach((e, i) => push(e.at, 4, "event", i));
  t.presses.forEach((p, i) => push(p.at, 5, "press", i));

  for (;;) {
    let k = -1;
    for (let j = 0; j < pending.length; j++) {
      const a = pending[j];
      const b = k < 0 ? null : pending[k];
      if (b === null || a.at < b.at || (a.at === b.at && (a.cls < b.cls || (a.cls === b.cls && a.order < b.order)))) k = j;
    }
    const nextAt = k < 0 ? Infinity : pending[k].at;
    if (wake !== null && wake < nextAt) {
      if (wake >= t.length) break;
      now = wake;
      deliver({ type: "time", now });
      reportStatuses();
      continue;
    }
    if (k < 0 || nextAt >= t.length) break;
    const item = pending.splice(k, 1)[0];
    now = item.at;
    let applied = true;
    if (item.kind === "timer") {
      // the wiring's deadline: its abort ends the press with no answer
      const f = timers.get(item.ref);
      timers.delete(item.ref);
      if (f !== undefined) f();
    } else if (item.kind === "answer") {
      const entry = entries[item.ref];
      entry.resolve(actionAnswer(t.presses[entry.press], t.outcomes.get(entry.press) ?? DEFAULT_OUTCOME));
    } else if (item.kind === "arrival") {
      const info = infos.get(item.ref) as Info;
      const handled = info.at + Math.floor(info.answer.delay / 2);
      if (info.sentP !== null) {
        applied = false; // a progress answer is no state answer
        const o = applyProgress(page, info.sentP, progressAnswer(info.sentP, info.answer, handled, unit), now);
        page = o.page;
        if (o.cls !== null) deliver({ type: "progress", now, seq: info.seq, cls: o.cls, run: o.run });
      } else {
        const sent = info.sent as Sent;
        const result = screenAnswer(info);
        const a = apply(page, sent, result, now);
        page = a.page;
        wiring.screenAnswered(info.seq, arrivalOf(sent, result), a.applied);
        if (a.cls !== null) {
          deliver({ type: "outcome", now, seq: info.seq, cls: a.cls, applied: a.applied, complete: a.complete, run: a.run });
        }
      }
    } else if (item.kind === "event") {
      const ev = t.events[item.ref];
      if (ev.kind === "hide" || ev.kind === "show") {
        const to = ev.kind === "show";
        if (visible === to) applied = false;
        else {
          visible = to;
          deliver({ type: to ? "visible" : "hidden", now });
        }
      } else if (ev.kind === "refresh") {
        deliver({ type: "refresh", now });
      } else {
        const projectChanged = ev.project !== page.choice.project;
        page = switched(page, { project: ev.project, view: ev.view, filter: null }, sched.epoch + 1);
        wiring.switched();
        deliver({ type: "switch", now, projectChanged });
      }
    } else {
      doPress(item.ref);
    }
    reportStatuses();
    if (applied) reportControls();
  }
  return out;
}

export async function main(): Promise<number> {
  try {
    const t = JSON.parse(await Bun.stdin.text()) as ActionTrace;
    process.stdout.write(JSON.stringify(runActions(t)));
    return 0;
  } catch (e) {
    const text = e instanceof Error ? (e instanceof Refused ? e.message : `${e.name}: ${e.message}`) : String(e);
    process.stderr.write(`actiontrace: ${text.replace(/\s+/g, " ").trim()}\n`);
    return 1;
  }
}

if (import.meta.main) process.exitCode = await main();
