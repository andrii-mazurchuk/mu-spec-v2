// The scheduler check (S-594): runs the page's own scheduler (S-239) and apply rules (S-590) under a
// simulated monotonic clock, with no browser, against a simulated unit that answers each read after
// a drawn delay and holds a simulated Ship run per trace. Every draw is keyed by the trace's seed, the
// request's kind and its label, so a trace without a press, action, switch or the whole run is the
// same world, and a correct scheduler sends every background ask at the same instant in both.
// Each trace is judged against the truth rules (1-10) and the Ship-run rules (S1-S8); each batch
// counts its coverage and fails when any counter is zero. Run: `bun run dashboard/check/schedcheck.ts`;
// it exits 1 naming each failed rule or empty counter with its batch and trace seed, 0 otherwise.

import { createHash } from "node:crypto";
import {
  init, step, waitInForce, ASK_INTERVAL_DEFAULT_MS, SHIP_PROGRESS_INTERVAL_MS, NODE_TIMEOUT_MS,
} from "../src/scheduler";
import type { Event, Send, Kind, State, ProgressClass, OutcomeClass } from "../src/scheduler";
import { opened, switched, record, apply, recordProgress, applyProgress, pressed, unpressed } from "../src/apply";
import type { Page, Sent, SentProgress, RunPart } from "../src/apply";
import type { NetResult } from "../src/net";

export const BATCHES = 200;
export const TRACES_PER_BATCH = 40; // TEMPLATES first, then random traces
export const TRACE_LENGTH_MS = 600000;
export const DELAY_MS = [20, 4000] as const; // uniform; one draw in 50 takes LONG_DELAY_MS instead
export const LONG_DELAY_MS = 15000;
export const OUTCOME_SHARES = { failure: 15, preparing: 10, unchanged: 35, parts: 40 } as const;
export const INTERVALS = { default: ASK_INTERVAL_DEFAULT_MS, mid: [10001, 60000], long: [60001, 120000] } as const;
export const RANDOM_EVENTS = [4, 12] as const;
export const RANDOM_ANCHOR_ASKS = [1, 8] as const;
export const RANDOM_OFFSET_MS = [0, 12000] as const;
export const RANDOM_FOLLOW_SWITCH_MS = [0, 3000] as const;
export const RANDOM_RUN_SHARE = 30;
export const RUN_LENGTH_MS = [5000, 60000] as const;
export const RUN_ADMIT_DELAY_MS = [0, 2000] as const;
export const RUN_PUBLISH_DELAY_MS = [0, 4000] as const;
export const PUBLISH_LAG_MS = 300;

type DrawKind = Kind | "ship_answer";
type Label = number;
type Draw = { delay: number; cls: "parts" | "unchanged" | "preparing" | "failure"; complete: boolean };
type SimRun = {
  origin: "press" | "found"; admitAt: number; endAt: number; publishDelay: number;
  next?: { admitAt: number; endAt: number; publishDelay: number };
};
type TraceEvent = {
  kind: "hide" | "show" | "press" | "action" | "switch" | "ship";
  at: { abs: number } | { ask: number; offset: number }; label: Label; project?: "p" | "q";
};
type Trace = {
  seed: number; interval: number; openVisible: boolean; events: TraceEvent[]; run: SimRun | null;
  forced: Map<string, Partial<Draw>>;
};

/** A run of the simulated unit on the page's clock. */
type UnitRun = { id: string; origin: "press" | "found"; admitAt: number; endAt: number; publishDelay: number };
type Info = {
  seq: number; at: number; kind: Kind; label: Label; epoch: number; run: string | null; draw: Draw; handledAt: number;
  sent: Sent | null; sentP: SentProgress | null; resolvedAt: number | null; cls: string | null; aborted: boolean;
};
type Cause =
  | { t: "open" } | { t: "event"; i: number; ev: TraceEvent } | { t: "arrival"; seq: number } | { t: "settle" }
  | { t: "wake" };
type ArrivalLog = { info: Info; cls: string; run: string | null; bodyRun: string | null; bodyProject: string | null };
type StepLog = {
  at: number; cause: Cause; visibleBefore: boolean; visible: boolean; sends: Send[]; aborts: number[];
  arrival: ArrivalLog | null; before: Page; after: Page; projectChanged: boolean; shipFired: boolean;
};
type Fired = { at: number; i: number; ev: TraceEvent; visible: boolean; step: StepLog | null };
type Run = {
  sends: { at: number; send: Send }[]; aborts: { at: number; seq: number }[]; outcomes: { at: number; seq: number; cls: string }[];
  pages: { at: number; page: Page }[]; visibleAt: (t: number) => boolean; runIds: string[];
  // what the judge reads beyond the above
  trace: Trace; steps: StepLog[]; fired: Fired[]; infos: Map<number, Info>; units: UnitRun[];
  changes: { at: number; visible: boolean }[];
};

const sha = (text: string): Buffer => createHash("sha256").update(text).digest();

export function draw(seed: number, kind: DrawKind, label: Label, forced: Map<string, Partial<Draw>>): Draw {
  const h = sha(`${seed}|${kind}|${label}`);
  const delay = h[5] % 50 === 0 ? LONG_DELAY_MS : DELAY_MS[0] + (h.readUInt32BE(0) % (DELAY_MS[1] - DELAY_MS[0] + 1));
  const b = h[4] % 100;
  const s = OUTCOME_SHARES;
  const cls = b < s.failure ? "failure"
    : b < s.failure + s.preparing ? "preparing"
    : b < s.failure + s.preparing + s.unchanged ? "unchanged"
    : "parts";
  return { delay, cls, complete: h[6] % 2 === 0, ...(forced.get(`${kind}|${label}`) ?? {}) };
}

/** The generator's stream: the i-th value of a trace comes from sha256(`${seed}|gen|${i}`). */
class Gen {
  private i = 0;
  constructor(private readonly seed: number) {}
  next(): number {
    return sha(`${this.seed}|gen|${this.i++}`).readUInt32BE(0);
  }
  int(range: readonly [number, number]): number {
    return range[0] + (this.next() % (range[1] - range[0] + 1));
  }
}

// ---- traces --------------------------------------------------------------------------------------

export function without(t: Trace, i: number): Trace {
  return { ...t, events: t.events.filter((_, k) => k !== i) };
}

export function withoutRun(t: Trace): Trace {
  return { ...t, run: null, events: t.events.filter((e) => e.kind !== "ship") };
}

/** Labels each event by its ordinal among the events of its kind. */
function labelled(events: TraceEvent[]): TraceEvent[] {
  const n = new Map<string, number>();
  return events.map((e) => {
    const k = (n.get(e.kind) ?? 0) + 1;
    n.set(e.kind, k);
    return { ...e, label: k };
  });
}

const EVENT_KINDS = ["hide", "show", "press", "action", "switch"] as const;

function drawnEvents(g: Gen): TraceEvent[] {
  const events: TraceEvent[] = [];
  const count = g.int(RANDOM_EVENTS);
  for (let k = 0; k < count; k++) {
    const kind = EVENT_KINDS[g.int([0, 4])];
    const ask = g.int(RANDOM_ANCHOR_ASKS);
    const offset = g.int(RANDOM_OFFSET_MS);
    if (kind !== "switch") {
      events.push({ kind, at: { ask, offset }, label: 0 });
      continue;
    }
    events.push({ kind, at: { ask, offset }, label: 0, ...(g.int([0, 3]) === 0 ? { project: "q" as const } : {}) });
    if (g.next() % 2 === 0) {
      const follow = offset + g.int(RANDOM_FOLLOW_SWITCH_MS);
      events.push({ kind, at: { ask, offset: follow }, label: 0, ...(g.int([0, 3]) === 0 ? { project: "q" as const } : {}) });
    }
  }
  return events;
}

/** A random trace and the two events whose counterfactuals are run. */
export function generate(seed: number): { trace: Trace; picks: number[] } {
  const g = new Gen(seed);
  const cls = g.int([0, 2]);
  const interval = cls === 0 ? INTERVALS.default : g.int(cls === 1 ? INTERVALS.mid : INTERVALS.long);
  const openVisible = g.int([0, 99]) < 80;
  const events = drawnEvents(g);
  let run: SimRun | null = null;
  if (g.int([0, 99]) < RANDOM_RUN_SHARE) {
    const press = g.int([0, 1]) === 0;
    const length = g.int(RUN_LENGTH_MS);
    const publishDelay = g.int(RUN_PUBLISH_DELAY_MS);
    let admitAt: number;
    if (press) {
      events.push({ kind: "ship", at: { ask: g.int(RANDOM_ANCHOR_ASKS), offset: g.int(RANDOM_OFFSET_MS) }, label: 0 });
      admitAt = g.int(RUN_ADMIT_DELAY_MS);
    } else {
      admitAt = g.int([0, 60000]);
    }
    run = { origin: press ? "press" : "found", admitAt, endAt: admitAt + length, publishDelay };
    if (g.int([0, 3]) === 0) {
      const a = run.endAt + g.int([0, 5000]);
      run.next = { admitAt: a, endAt: a + g.int(RUN_LENGTH_MS), publishDelay: g.int(RUN_PUBLISH_DELAY_MS) };
    }
  }
  const trace: Trace = { seed, interval, openVisible, events: labelled(events), run, forced: new Map() };
  const cands = trace.events.flatMap((e, i) => (e.kind === "press" || e.kind === "action" || e.kind === "switch" ? [i] : []));
  const picks: number[] = [];
  while (picks.length < 2 && cands.length > 0) picks.push(cands.splice(g.next() % cands.length, 1)[0]);
  return { trace, picks: picks.sort((a, b) => a - b) };
}

const anchor = (ask: number, offset: number) => ({ ask, offset });

function forcing(entries: [DrawKind, number, number, Partial<Draw>][]): Map<string, Partial<Draw>> {
  const m = new Map<string, Partial<Draw>>();
  for (const [kind, from, to, f] of entries) {
    for (let n = from; n <= to; n++) m.set(`${kind}|${n}`, { ...(m.get(`${kind}|${n}`) ?? {}), ...f });
  }
  return m;
}

function template(n: number, t: Partial<Trace>): Trace {
  return {
    seed: n, interval: ASK_INTERVAL_DEFAULT_MS, openVisible: true, run: null, forced: new Map(),
    ...t, events: labelled(t.events ?? []),
  };
}

const EVERY_PROGRESS = 1000;
const QUICK = { cls: "parts", delay: 100 } as const;
const FAILING = forcing([["ask", 2, 6, { cls: "failure" }], ["ask", 7, 7, { cls: "parts" }]]);

export const TEMPLATES: Trace[] = [
  template(1, {
    events: [
      { kind: "hide", at: anchor(2, new Gen(1).int([0, 3000])), label: 0 },
      { kind: "show", at: anchor(2, 5000), label: 0 },
    ],
  }),
  template(2, {
    forced: forcing([["ask", 1, 3, QUICK]]),
    events: [{ kind: "hide", at: anchor(3, 1000), label: 0 }, { kind: "show", at: anchor(3, 25000), label: 0 }],
  }),
  template(3, { openVisible: false, events: [{ kind: "show", at: { abs: 7000 }, label: 0 }] }),
  template(4, { forced: FAILING }),
  template(5, { interval: 30000, forced: FAILING }),
  template(6, { interval: 90000, forced: FAILING }),
  template(7, {
    forced: forcing([
      ["ask", 2, 2, { cls: "preparing", delay: 100 }], ["head", 1, 1, { cls: "preparing", delay: 100 }],
      ["refresh", 1, 1, { cls: "preparing", delay: 100 }],
    ]),
    events: [{ kind: "switch", at: anchor(3, 2000), label: 0 }, { kind: "press", at: anchor(4, 2000), label: 0 }],
  }),
  template(8, { forced: forcing([["ask", 2, 2, { delay: 3000 }]]), events: [{ kind: "press", at: anchor(2, 1000), label: 0 }] }),
  template(9, { forced: forcing([["ask", 2, 2, { delay: 3000 }]]), events: [{ kind: "action", at: anchor(2, 1000), label: 0 }] }),
  template(10, {
    forced: forcing([["head", 1, 1, { delay: 3000, cls: "parts", complete: false }], ["head", 2, 2, { delay: 100 }]]),
    events: [{ kind: "switch", at: anchor(2, 500), label: 0 }, { kind: "switch", at: anchor(2, 1000), label: 0 }],
  }),
  template(11, {
    forced: forcing([
      ["head", 1, 1, { delay: 100, cls: "parts", complete: false }], ["rest", 1, 1, { delay: 3000 }],
      ["head", 2, 2, { delay: 200 }],
    ]),
    events: [{ kind: "switch", at: anchor(2, 500), label: 0 }, { kind: "switch", at: anchor(2, 1000), label: 0 }],
  }),
  template(12, { events: drawnEvents(new Gen(12)) }),
  template(13, {
    forced: forcing([
      ["head", 1, 1, { delay: 1000, cls: "parts", complete: true }], ["head", 2, 2, { delay: 2000, cls: "parts", complete: true }],
    ]),
    events: [{ kind: "switch", at: anchor(2, 500), label: 0 }, { kind: "switch", at: anchor(2, 1000), label: 0 }],
  }),
  template(14, {
    forced: forcing([
      ["ask", 1, 6, QUICK], ["progress", 1, EVERY_PROGRESS, { delay: 100 }], ["progress", 3, 4, { cls: "failure" }],
      ["ship_answer", 1, 1, { delay: 200 }],
    ]),
    run: { origin: "press", admitAt: 1500, endAt: 33500, publishDelay: 2500 },
    events: [{ kind: "ship", at: anchor(2, 1000), label: 0 }],
  }),
  template(15, {
    forced: forcing([["ask", 1, 6, QUICK], ["progress", 1, EVERY_PROGRESS, { delay: 100 }], ["head", 1, 2, { delay: 100 }]]),
    run: { origin: "found", admitAt: 3000, endAt: 43000, publishDelay: 1500 },
    events: [
      { kind: "hide", at: anchor(3, 500), label: 0 }, { kind: "show", at: anchor(3, 3500), label: 0 },
      { kind: "switch", at: anchor(4, 500), label: 0, project: "q" }, { kind: "switch", at: anchor(4, 3000), label: 0, project: "p" },
    ],
  }),
  template(16, {
    forced: forcing([
      ["ask", 1, 6, QUICK], ["progress", 1, EVERY_PROGRESS, { delay: 100 }], ["refresh", 1, 1, { cls: "parts", delay: 3800 }],
    ]),
    run: { origin: "found", admitAt: 2000, endAt: 22000, publishDelay: 3000, next: { admitAt: 26000, endAt: 41000, publishDelay: 1000 } },
    events: [{ kind: "press", at: { abs: 23000 }, label: 0 }],
  }),
];

export const COUNTERS: readonly string[] = [
  "hide_near_ask", "hide_end_before_wait", "hide_end_after_wait", "opened_hidden", "opened_visible",
  "fail_run_4_then_success", "preparing_ask", "preparing_head", "preparing_refresh", "interval_default",
  "interval_mid", "interval_long", "press_during_ask", "action_during_ask", "overlap_heads_in_order",
  "overlap_heads_reversed", "overlap_rest_after_newer_head", "ship_own_press_3_asks", "ship_found_3_asks",
  "progress_fail_2", "end_between_asks_finishing", "press_awaited_ended", "hide_during_run",
  "switch_away_back_during_run", "run_part_after_ended", "new_run_after_end",
];

// ---- the simulated unit --------------------------------------------------------------------------

function runPart(r: UnitRun, phase: "running" | "done"): RunPart {
  return {
    id: r.id, phase, step: null, stage: null, stage_done: null, stage_total: null, percent: null, total: null,
    processed: 0, created: 0, skipped: 0, failed: 0, started_at: 0,
  };
}

const FAILED: NetResult = { kind: "answer", status: 503, body: { reason: "drawn failure" } };

function screenAnswer(info: Info, units: UnitRun[]): NetResult {
  const sent = info.sent as Sent;
  const d = info.draw;
  if (d.cls === "failure") return FAILED;
  const h = info.handledAt;
  const project = sent.choice.project;
  const shown = project === "p" ? units.find((r) => r.admitAt + PUBLISH_LAG_MS <= h && h < r.endAt + r.publishDelay) : undefined;
  const body: { [key: string]: unknown } = {
    project, list_token: "L", run: shown === undefined ? null : runPart(shown, "running"),
    ...(info.seq % 7 === 0 ? { names: ["p", "q"] } : {}),
  };
  if (d.cls === "unchanged" && sent.held !== null) Object.assign(body, { status: "unchanged", token: sent.held.token });
  else if (d.cls === "preparing") Object.assign(body, { status: "preparing" });
  else {
    Object.assign(body, {
      status: "parts", token: `t${info.seq}`, complete: d.complete, head: { seq: info.seq }, rest: d.complete ? { seq: info.seq } : null,
    });
  }
  return { kind: "answer", status: 200, body };
}

function progressAnswer(info: Info, units: UnitRun[]): NetResult {
  const sent = info.sentP as SentProgress;
  if (info.draw.cls === "failure") return FAILED;
  const h = info.handledAt;
  if (sent.project !== "p") return { kind: "answer", status: 200, body: { state: "ended" } };
  const running = units.find((r) => r.admitAt <= h && h < r.endAt);
  if (running !== undefined && (sent.run === null || sent.run === running.id)) {
    return { kind: "answer", status: 200, body: { state: "running", run: runPart(running, "running"), elapsed: 0 } };
  }
  let last: UnitRun | null = null;
  for (const r of units) if (r.endAt <= h && (last === null || r.endAt >= last.endAt)) last = r;
  if (last !== null && h < last.endAt + last.publishDelay) {
    return { kind: "answer", status: 200, body: { state: "finishing", run: runPart(last, "done") } };
  }
  return { kind: "answer", status: 200, body: { state: "ended" } };
}

const VIEWS = ["spine", "issues", "units", "board"];

// ---- one trace -----------------------------------------------------------------------------------

type Item = { at: number; cls: number; order: number; kind: "event" | "settle" | "arrival"; ref: number };

export function runTrace(t: Trace): Run {
  let sched: State = init(t.interval);
  let page: Page = opened({ project: "p", view: "spine", filter: null });
  let visible = false;
  let wake: number | null = null;
  const units: UnitRun[] = [];
  const pending: Item[] = [];
  const infos = new Map<number, Info>();
  const changes: { at: number; visible: boolean }[] = [];
  const out: Run = {
    sends: [], aborts: [], outcomes: [], pages: [{ at: 0, page }], runIds: [],
    visibleAt: (tm: number) => {
      let v = false;
      for (const c of changes) if (c.at <= tm) v = c.visible;
      return v;
    },
    trace: t, steps: [], fired: [], infos, units, changes,
  };
  const counts = { ask: 0, progress: 0, end_refresh: 0 };
  const anchored = new Map<number, number[]>();
  t.events.forEach((e, i) => {
    if ("abs" in e.at) pending.push({ at: e.at.abs, cls: 0, order: i, kind: "event", ref: i });
    else anchored.set(e.at.ask, [...(anchored.get(e.at.ask) ?? []), i]);
  });
  const addUnits = (r: SimRun, base: number) => {
    units.push({ id: `N:${units.length + 1}`, origin: r.origin, admitAt: base + r.admitAt, endAt: base + r.endAt, publishDelay: r.publishDelay });
    if (r.next) {
      const n = r.next;
      units.push({ id: `N:${units.length + 1}`, origin: "found", admitAt: base + n.admitAt, endAt: base + n.endAt, publishDelay: n.publishDelay });
    }
  };
  if (t.run !== null && t.run.origin === "found") addUnits(t.run, 0);

  // record sets page.read on the page it is given, so a step keeps copies of the pages it saw
  const logAt = (at: number, cause: Cause): StepLog => ({
    at, cause, visibleBefore: visible, visible, sends: [], aborts: [], arrival: null, before: { ...page }, after: page,
    projectChanged: false, shipFired: false,
  });

  const deliver = (e: Event, log: StepLog, label: Label, hook?: (s: State) => void): void => {
    const r = step(sched, e);
    sched = r.state;
    if (hook) hook(sched);
    log.after = { ...page };
    for (const seq of r.aborts) {
      const info = infos.get(seq);
      if (info !== undefined && info.resolvedAt === null) {
        info.resolvedAt = e.now;
        info.aborted = true;
        info.cls = "failure";
      }
      const k = pending.findIndex((p) => p.kind === "arrival" && p.ref === seq);
      if (k >= 0) pending.splice(k, 1);
      out.aborts.push({ at: e.now, seq });
    }
    for (const s of r.sends) {
      const lab = s.kind === "ask" ? ++counts.ask
        : s.kind === "progress" ? ++counts.progress
        : s.kind === "end_refresh" ? ++counts.end_refresh
        : label;
      const d = draw(t.seed, s.kind, lab, t.forced);
      infos.set(s.seq, {
        seq: s.seq, at: e.now, kind: s.kind, label: lab, epoch: s.epoch, run: s.run, draw: d,
        handledAt: e.now + Math.floor(d.delay / 2),
        sent: s.kind === "progress" ? null : record(page, s), sentP: s.kind === "progress" ? recordProgress(page, s) : null,
        resolvedAt: null, cls: null, aborted: false,
      });
      out.sends.push({ at: e.now, send: s });
      pending.push({ at: e.now + d.delay, cls: 2, order: s.seq, kind: "arrival", ref: s.seq });
      if (s.kind === "ask") {
        for (const i of anchored.get(lab) ?? []) {
          const a = t.events[i].at as { ask: number; offset: number };
          pending.push({ at: e.now + a.offset, cls: 0, order: i, kind: "event", ref: i });
        }
      }
    }
    wake = r.wakeAt !== null && r.wakeAt > e.now ? r.wakeAt : null;
    log.sends = r.sends;
    log.aborts = r.aborts;
    log.visible = visible;
    out.steps.push(log);
    if (e.type === "outcome" || e.type === "progress" || e.type === "switch" || e.type === "ship_sent") {
      out.pages.push({ at: e.now, page: log.after });
    }
  };

  if (t.openVisible) {
    const log = logAt(0, { t: "open" });
    visible = true;
    changes.push({ at: 0, visible: true });
    deliver({ type: "visible", now: 0 }, log, 0);
  }

  for (;;) {
    let k = -1;
    for (let j = 0; j < pending.length; j++) {
      const a = pending[j];
      const b = k < 0 ? null : pending[k];
      if (b === null || a.at < b.at || (a.at === b.at && (a.cls < b.cls || (a.cls === b.cls && a.order < b.order)))) k = j;
    }
    const nextAt = k < 0 ? Infinity : pending[k].at;
    if (wake !== null && wake < nextAt) {
      const now = wake;
      if (now >= TRACE_LENGTH_MS) break;
      deliver({ type: "time", now }, logAt(now, { t: "wake" }), 0);
      continue;
    }
    if (k < 0 || nextAt >= TRACE_LENGTH_MS) break;
    const item = pending.splice(k, 1)[0];
    const now = item.at;

    if (item.kind === "settle") {
      // the simulated run always settles done; a failed or unconfirmed one would drop its press origin
      const outcome: "done" | "failed" | "not_confirmed" = "done";
      if (outcome !== "done") page = unpressed(page);
      deliver({ type: "ship_settled", now }, logAt(now, { t: "settle" }), 0);
      continue;
    }

    if (item.kind === "arrival") {
      const info = infos.get(item.ref) as Info;
      const log = logAt(now, { t: "arrival", seq: info.seq });
      info.resolvedAt = now;
      if (info.sentP !== null) {
        const o = applyProgress(page, info.sentP, progressAnswer(info, units), now);
        page = o.page;
        const cls = o.cls as ProgressClass;
        info.cls = cls;
        log.arrival = { info, cls, run: o.run, bodyRun: o.run, bodyProject: info.sentP.project };
        out.outcomes.push({ at: now, seq: info.seq, cls });
        deliver({ type: "progress", now, seq: info.seq, cls, run: o.run }, log, info.label);
      } else {
        const result = screenAnswer(info, units);
        const o = apply(page, info.sent as Sent, result, now);
        page = o.page;
        const cls = o.cls as OutcomeClass;
        info.cls = cls;
        const body = result.kind === "answer" ? (result.body as { [key: string]: unknown }) : {};
        const part = body.run as RunPart | null | undefined;
        log.arrival = {
          info, cls, run: o.run, bodyRun: part ? part.id : null,
          bodyProject: typeof body.project === "string" ? body.project : null,
        };
        out.outcomes.push({ at: now, seq: info.seq, cls });
        deliver({ type: "outcome", now, seq: info.seq, cls, applied: o.applied, complete: o.complete, run: o.run }, log, info.label);
      }
      continue;
    }

    const ev = t.events[item.ref];
    const fired: Fired = { at: now, i: item.ref, ev, visible, step: null };
    out.fired.push(fired);
    const log = logAt(now, { t: "event", i: item.ref, ev });
    if (ev.kind === "hide" || ev.kind === "show") {
      const to = ev.kind === "show";
      if (visible === to) continue;
      visible = to;
      changes.push({ at: now, visible: to });
      deliver({ type: to ? "visible" : "hidden", now }, log, ev.label);
    } else if (ev.kind === "press") {
      deliver({ type: "refresh", now }, log, ev.label);
    } else if (ev.kind === "action") {
      deliver({ type: "action_confirmed", now }, log, ev.label);
    } else if (ev.kind === "switch") {
      const choice = { project: ev.project ?? "p", view: VIEWS[sha(`${t.seed}|view|${ev.label}`)[0] % VIEWS.length], filter: null };
      const projectChanged = choice.project !== page.choice.project;
      log.projectChanged = projectChanged;
      deliver({ type: "switch", now, projectChanged }, log, ev.label, (s) => {
        page = switched(page, choice, s.epoch);
      });
    } else {
      if (!visible || t.run === null || t.run.origin !== "press" || units.length > 0) continue;
      addUnits(t.run, now);
      page = pressed(page, now);
      log.shipFired = true;
      pending.push({ at: now + t.run.endAt + draw(t.seed, "ship_answer", ev.label, t.forced).delay, cls: 1, order: 0, kind: "settle", ref: 0 });
      deliver({ type: "ship_sent", now }, log, ev.label);
    }
    fired.step = log;
  }
  out.runIds = units.map((u) => u.id);
  return out;
}

// ---- the judge -----------------------------------------------------------------------------------

type Segment = { start: number; end: number; origin: "press" | "found" };
type Verdict = { failures: string[]; counters: Map<string, number> };

const PAGE_PROGRESS_KEYS = new Set(["progress", "progressSeq", "endedRuns", "run", "origin"]);

function askTimes(run: Run): number[] {
  return run.sends.filter((s) => s.send.kind === "ask").map((s) => s.at);
}

function firstDifference(a: number[], b: number[]): string {
  for (let k = 0; k < Math.max(a.length, b.length); k++) {
    if (a[k] !== b[k]) return `ask ${k + 1} at ${a[k] ?? "none"}, ${b[k] ?? "none"} without it`;
  }
  return "";
}

function judge(run: Run): Verdict {
  const t = run.trace;
  const fail: string[] = [];
  const counters = new Map<string, number>(COUNTERS.map((n) => [n, 0]));
  const bump = (n: string) => counters.set(n, (counters.get(n) ?? 0) + 1);
  const infoOf = (seq: number) => run.infos.get(seq) as Info;
  const asks = run.sends.filter((s) => s.send.kind === "ask").map((s) => infoOf(s.send.seq));
  const nextShow = (tm: number): number => {
    const c = run.changes.find((x) => x.visible && x.at > tm);
    return c === undefined ? Infinity : c.at;
  };

  // 1. the first visible moment
  const first = run.steps.find((s) => s.visible && !s.visibleBefore);
  if (first !== undefined) {
    const s = first.sends;
    const sent = s.length === 1 ? infoOf(s[0].seq).sent : null;
    if (run.sends.length === 0 || run.sends[0].at !== first.at || s.length !== 1 || s[0].kind !== "ask" || s[0].part !== "whole"
      || s[0].seq !== 1 || sent === null || sent.held !== null || !sent.fallback) {
      fail.push(`rule 1: the first visible moment at ${first.at} sent ${s.map((x) => `${x.kind}#${x.seq} ${x.part}`).join(", ") || "nothing"}`);
    }
  }

  // 2-5. the background rhythm
  let failures = 0;
  for (let k = 1; k < asks.length; k++) {
    const prev = asks[k - 1];
    const cur = asks[k];
    if (prev.resolvedAt === null || cur.at < prev.resolvedAt) {
      fail.push(`rule 2: ask ${k + 1} at ${cur.at} sent while ask ${k} (sent ${prev.at}) was outstanding`);
      break;
    }
    if (cur.at - prev.at < t.interval) fail.push(`rule 3: asks ${k} and ${k + 1} at ${prev.at} and ${cur.at}, under ${t.interval} apart`);
    failures = prev.cls === "failure" ? failures + 1 : 0;
    const due = Math.max(prev.at + waitInForce(t.interval, failures), prev.resolvedAt);
    if (cur.at !== due && (run.visibleAt(due) || cur.at !== nextShow(due))) {
      fail.push(`rule ${failures === 0 ? 5 : 4}: ask ${k + 1} at ${cur.at}, due at ${due} after ${failures} failures`);
    }
  }
  const last = asks[asks.length - 1];
  if (last !== undefined && last.resolvedAt !== null && !fail.some((f) => f.startsWith("rule 2"))) {
    const fl = last.cls === "failure" ? failures + 1 : 0;
    const due = Math.max(last.at + waitInForce(t.interval, fl), last.resolvedAt);
    const expected = run.visibleAt(due) ? due : nextShow(due);
    if (expected < TRACE_LENGTH_MS) fail.push(`rule ${fl === 0 ? 5 : 4}: ask ${asks.length + 1} due at ${expected} was never sent`);
  }

  // 6. nothing sent while hidden
  for (const s of run.steps) {
    if (!s.visible && s.sends.length > 0) fail.push(`rule 6: ${s.sends.map((x) => x.kind).join(", ")} sent at ${s.at} while hidden`);
  }

  // 7, 8. presses, actions and switches
  for (const f of run.fired) {
    const st = f.step;
    if (st === null) continue;
    const reads = st.sends.filter((x) => x.kind !== "ask" && x.kind !== "progress");
    if (f.ev.kind === "press" || f.ev.kind === "action") {
      const want = f.ev.kind === "press" ? "refresh" : "after_action";
      const ok = f.visible ? reads.length === 1 && reads[0].kind === want && reads[0].part === "whole" : st.sends.length === 0;
      if (!ok) fail.push(`rule 7: ${f.ev.kind} ${f.ev.label} at ${f.at} (${f.visible ? "visible" : "hidden"}) sent ${reads.map((x) => x.kind).join(", ") || "nothing"}`);
    } else if (f.ev.kind === "switch") {
      if (f.visible) {
        const heads = st.sends.filter((x) => x.kind === "head");
        const rests = run.sends.filter((x) => x.send.kind === "rest" && x.send.epoch === st.after.epoch);
        if (heads.length !== 1 || rests.length > 1 || rests.some((x) => x.at < st.at)) {
          fail.push(`rule 8: switch ${f.ev.label} at ${f.at} sent ${heads.length} heads and ${rests.length} rests`);
        }
      } else if (st.sends.length > 0 || st.after.epoch !== st.before.epoch + 1) {
        fail.push(`rule 8: hidden switch ${f.ev.label} at ${f.at} sent ${st.sends.length} requests or kept the epoch`);
      }
    }
  }

  // 9. stale answers leave the screen
  for (const s of run.steps) {
    const a = s.arrival;
    if (a !== null && a.info.sent !== null) {
      const sent = a.info.sent;
      if ((sent.epoch !== s.before.epoch || sent.seq <= s.before.shownSeq)
        && (s.after.screen !== s.before.screen || s.after.shownSeq !== s.before.shownSeq)) {
        fail.push(`rule 9: answer #${sent.seq} (epoch ${sent.epoch}) at ${s.at} changed the screen at epoch ${s.before.epoch}, shown #${s.before.shownSeq}`);
      }
    }
    const list = s.after.list;
    if (list !== null && (list.token !== "L" || list.names.join(",") !== "p,q")) fail.push(`rule 9: list token ${list.token} held without its names at ${s.at}`);
  }

  // S1-S8: the reference track, kept here from A-136's rules
  const ref = {
    on: false, run: null as string | null, pressAwaited: false, outstanding: null as { seq: number; deadline: number } | null,
    due: null as number | null, ended: new Set<string>(), awaitedEnded: false,
  };
  const segments: Segment[] = [];
  let segStart = 0;
  let segOrigin: "press" | "found" = "press";
  const stopTrack = (at: number) => {
    if (ref.on) segments.push({ start: segStart, end: at, origin: segOrigin });
    ref.on = false;
    ref.run = null;
    ref.pressAwaited = false;
    ref.outstanding = null;
    ref.due = null;
  };
  const startTrack = (at: number, origin: "press" | "found") => {
    ref.on = true;
    segStart = at;
    segOrigin = origin;
  };
  let visible = false;
  const stoppedRuns = new Set<string>();
  const awaitedEndedAt: number[] = [];
  const hidesOn: number[] = [];
  let shipOrigin: { run: string; at: number } | null = null;
  let firstSight = new Map<string, number>();
  const progressName = (s5: boolean) => (s5 ? "S5" : "S2");
  const lazy = (tm: number) => {
    if (visible && ref.on && ref.outstanding === null && ref.due !== null && ref.due < tm) {
      fail.push(`${progressName(ref.awaitedEnded)}: progress ask due at ${ref.due} was not sent${ref.awaitedEnded ? " after an 'ended' while the press was awaited" : ""}`);
      ref.due = null;
    }
  };
  for (const st of run.steps) {
    lazy(st.at);
    const c = st.cause;
    const own = c.t === "arrival" && ref.outstanding !== null && c.seq === ref.outstanding.seq;
    if (ref.outstanding !== null && st.at >= ref.outstanding.deadline && !own) {
      const o = ref.outstanding;
      if (!run.aborts.some((x) => x.at === o.deadline && x.seq === o.seq)) fail.push(`S2: progress ask #${o.seq} not aborted at ${o.deadline}`);
      ref.outstanding = null;
      ref.due = o.deadline + SHIP_PROGRESS_INTERVAL_MS;
    }
    let endRefreshes = 0;
    if (c.t === "event") {
      if (c.ev.kind === "show" && st.visible && !st.visibleBefore && ref.on && ref.outstanding === null) ref.due = st.at;
      if (c.ev.kind === "hide" && !st.visible && st.visibleBefore && ref.on) hidesOn.push(st.at);
      if (c.ev.kind === "switch" && st.projectChanged) {
        if (ref.outstanding !== null && !st.aborts.includes(ref.outstanding.seq)) {
          fail.push(`S6: switch at ${st.at} did not abort progress ask #${ref.outstanding.seq}`);
        }
        stopTrack(st.at);
        shipOrigin = null;
        firstSight = new Map();
      }
      if (c.ev.kind === "ship" && st.shipFired) {
        if (!ref.on) {
          startTrack(st.at, "press");
          ref.run = null;
          ref.due = st.at + SHIP_PROGRESS_INTERVAL_MS;
        }
        ref.pressAwaited = true;
        if (st.before.choice.project === "p") shipOrigin = { run: run.units[0].id, at: st.at };
      }
    } else if (c.t === "settle") {
      ref.pressAwaited = false;
    } else if (c.t === "arrival" && st.arrival !== null) {
      const a = st.arrival;
      if (a.info.sent !== null) {
        const r = a.bodyRun;
        if (r !== null && a.bodyProject === st.after.choice.project) {
          if (ref.ended.has(r)) {
            if (st.sends.some((x) => x.kind === "end_refresh" || x.kind === "progress")) fail.push(`S4: a run part naming ended ${r} at ${st.at} sent a request`);
          } else if (!ref.on) {
            startTrack(st.at, "found");
            ref.run = r;
            ref.due = st.at;
          } else if (ref.run === null) {
            ref.run = r;
          }
        }
        if (r !== null && a.bodyProject === "p" && st.after.choice.project === "p" && !firstSight.has(r)) firstSight.set(r, st.at);
      } else if (own) {
        const sentP = a.info.sentP as SentProgress;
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
          stopTrack(st.at);
          endRefreshes = visible ? 1 : 0;
        } else {
          if (ref.run !== null) ref.ended.add(ref.run);
          ref.run = null;
          ref.due = st.at + SHIP_PROGRESS_INTERVAL_MS;
          ref.awaitedEnded = true;
          awaitedEndedAt.push(st.at);
        }
        // S6-S8 on the page
        const b = st.before;
        const p = st.after;
        if (sentP.project !== b.choice.project || sentP.seq <= b.progressSeq) {
          if (p.progress !== b.progress) fail.push(`S6: progress answer #${sentP.seq} at ${st.at} for ${sentP.project} changed the progress`);
        }
        for (const key of Object.keys(b) as (keyof Page)[]) {
          if (!PAGE_PROGRESS_KEYS.has(key) && JSON.stringify(b[key]) !== JSON.stringify(p[key])) {
            fail.push(`S7: progress answer #${sentP.seq} at ${st.at} changed page.${key}`);
          }
        }
        if (a.run !== null && sentP.project === "p" && b.choice.project === "p" && !firstSight.has(a.run)) firstSight.set(a.run, st.at);
        const shows = a.cls === "running" || a.cls === "finishing";
        if (shows && p.progressSeq !== b.progressSeq && p.progress !== null && p.progress.run !== null) {
          const id = p.progress.run.id;
          const origin = shipOrigin !== null && shipOrigin.run === id ? shipOrigin.at : firstSight.get(id);
          const want = origin === undefined ? null : (st.at - origin) / 1000;
          if (p.progress.elapsed !== want) fail.push(`S8: ${p.progress.state} ${id} at ${st.at} shows elapsed ${p.progress.elapsed}, not ${want}`);
        }
      }
    }
    visible = st.visible;
    const ends = st.sends.filter((x) => x.kind === "end_refresh").length;
    if (ends !== endRefreshes) {
      fail.push(`${ref.awaitedEnded && endRefreshes === 0 ? "S5" : "S4"}: ${ends} end-of-run refreshes at ${st.at}, ${endRefreshes} due`);
    }
    const progress = st.sends.filter((x) => x.kind === "progress");
    for (const x of progress) if (x.run !== null && stoppedRuns.has(x.run)) fail.push(`S4: progress ask #${x.seq} at ${st.at} names ended ${x.run}`);
    const expected = visible && ref.on && ref.outstanding === null && ref.due !== null && ref.due <= st.at ? 1 : 0;
    if (progress.length > 0 && !ref.on) fail.push(`S1: progress ask #${progress[0].seq} at ${st.at} with no run tracked`);
    else if (progress.length !== expected) {
      fail.push(`${progressName(ref.awaitedEnded && expected === 1)}: ${progress.length} progress asks at ${st.at}, ${expected} due`);
    }
    if (progress.length > 0) {
      ref.outstanding = { seq: progress[0].seq, deadline: st.at + NODE_TIMEOUT_MS };
      ref.awaitedEnded = false;
      ref.due = null;
    } else if (expected === 1) {
      ref.due = null;
    }
  }
  lazy(TRACE_LENGTH_MS);
  if (ref.on) segments.push({ start: segStart, end: TRACE_LENGTH_MS, origin: segOrigin });

  // 10. idle spans
  const limit = Math.ceil(60000 / t.interval);
  for (const a of asks) {
    const t0 = a.at;
    const t1 = t0 + 60000;
    if (!run.visibleAt(t0) || run.changes.some((x) => !x.visible && x.at > t0 && x.at < t1)) continue;
    if (run.fired.some((f) => f.at >= t0 && f.at < t1 && f.ev.kind !== "hide" && f.ev.kind !== "show")) continue;
    if (run.sends.some((s) => s.send.kind === "rest" && s.at >= t0 && s.at < t1)) continue;
    if (segments.some((g) => g.start < t1 && g.end >= t0)) continue;
    const n = run.sends.filter((s) => s.at >= t0 && s.at < t1).length;
    if (n > limit) fail.push(`rule 10: ${n} requests in [${t0}, ${t1}), over ${limit}`);
  }

  // counters, measured from the run
  const hides = run.changes.filter((c, k) => !c.visible && !(k === 0 && c.at === 0));
  for (const h of hides) if (asks.some((a) => h.at - a.at >= 0 && h.at - a.at <= 3000)) bump("hide_near_ask");
  for (let k = 1; k < run.changes.length; k++) {
    const h = run.changes[k - 1];
    const s = run.changes[k];
    if (h.visible || !s.visible || !asks.some((a) => a.at <= h.at)) continue;
    if (asks.some((a) => a.at > h.at && a.at < s.at)) continue;
    const next = asks.find((a) => a.at >= s.at);
    if (next === undefined) continue;
    bump(next.at === s.at ? "hide_end_after_wait" : "hide_end_before_wait");
  }
  const firstShow = run.changes.find((c) => c.visible);
  if (run.sends.length > 0 && firstShow !== undefined && run.sends[0].at === firstShow.at) {
    bump(t.openVisible && firstShow.at === 0 ? "opened_visible" : "opened_hidden");
  }
  let failRun = 0;
  for (const a of asks) {
    if (a.resolvedAt === null) break;
    if (a.cls === "failure") failRun += 1;
    else {
      if (failRun >= 4) bump("fail_run_4_then_success");
      failRun = 0;
    }
  }
  for (const s of run.steps) {
    const a = s.arrival;
    if (a === null || a.cls !== "preparing") continue;
    if (a.info.kind === "ask") bump("preparing_ask");
    if (a.info.kind === "head") bump("preparing_head");
    if (a.info.kind === "refresh") bump("preparing_refresh");
  }
  if (asks.length >= 2) {
    bump(t.interval === INTERVALS.default ? "interval_default" : t.interval <= INTERVALS.mid[1] ? "interval_mid" : "interval_long");
  }
  const outstandingAsk = (at: number, seq: number) => asks.some((a) => a.seq < seq && (a.resolvedAt === null || a.resolvedAt > at));
  for (const s of run.sends) {
    if (s.send.kind === "refresh" && outstandingAsk(s.at, s.send.seq)) bump("press_during_ask");
    if (s.send.kind === "after_action" && outstandingAsk(s.at, s.send.seq)) bump("action_during_ask");
  }
  const infos = [...run.infos.values()];
  const heads = infos.filter((i) => i.kind === "head" && i.resolvedAt !== null && !i.aborted);
  for (const h1 of heads) {
    for (const h2 of heads) {
      if (h1.epoch >= h2.epoch || h2.at >= (h1.resolvedAt as number)) continue;
      bump((h1.resolvedAt as number) < (h2.resolvedAt as number) ? "overlap_heads_in_order" : "overlap_heads_reversed");
    }
    for (const r of infos) {
      if (r.kind === "rest" && r.resolvedAt !== null && !r.aborted && r.epoch < h1.epoch && r.at < h1.at && r.resolvedAt > (h1.resolvedAt as number)) {
        bump("overlap_rest_after_newer_head");
      }
    }
  }
  for (const g of segments) {
    const spanned = asks.filter((a) => a.at <= g.end && (a.resolvedAt === null || a.resolvedAt >= g.start)).length;
    if (spanned >= 3) bump(g.origin === "press" ? "ship_own_press_3_asks" : "ship_found_3_asks");
  }
  const progresses = infos.filter((i) => i.kind === "progress" && i.resolvedAt !== null);
  for (let k = 1; k < progresses.length; k++) {
    if (progresses[k - 1].cls === "failure" && progresses[k].cls === "failure") bump("progress_fail_2");
  }
  const arrivals = run.steps.flatMap((s) => (s.arrival === null ? [] : [{ at: s.at, a: s.arrival }]));
  const endedFor = (id: string) => arrivals.filter((x) => x.a.info.sentP !== null && x.a.cls === "ended" && x.a.info.run === id);
  for (const u of run.units) {
    const k = asks.findIndex((a, j) => j + 1 < asks.length && a.at < u.endAt && u.endAt < asks[j + 1].at);
    if (k < 0) continue;
    const fin = arrivals.find((x) => x.a.cls === "finishing" && x.a.run === u.id);
    if (fin !== undefined && endedFor(u.id).some((x) => x.at > fin.at)) bump("end_between_asks_finishing");
  }
  for (const at of awaitedEndedAt) if (run.sends.some((s) => s.send.kind === "progress" && s.at > at)) bump("press_awaited_ended");
  for (const _ of hidesOn) bump("hide_during_run");
  const projectSwitches = run.steps.filter((s) => s.cause.t === "event" && s.projectChanged);
  for (let k = 1; k < projectSwitches.length; k++) {
    const away = projectSwitches[k - 1];
    const back = projectSwitches[k];
    if (away.before.choice.project !== "p" || back.after.choice.project !== "p") continue;
    const u = run.units.find((r) => r.admitAt <= away.at && back.at < r.endAt);
    if (u !== undefined && run.sends.some((s) => s.send.kind === "progress" && s.at >= back.at && s.at < u.endAt + u.publishDelay)) {
      bump("switch_away_back_during_run");
    }
  }
  for (const x of arrivals) {
    const r = x.a.bodyRun;
    if (x.a.info.sent !== null && r !== null && endedFor(r).some((e) => e.at < x.at)) bump("run_part_after_ended");
  }
  for (const u2 of run.units) {
    if (!run.units.some((u1) => u2.admitAt - u1.endAt >= 0 && u2.admitAt - u1.endAt <= 5000)) continue;
    if (run.sends.some((s) => s.send.kind === "progress" && s.send.run === u2.id) || arrivals.some((x) => x.a.info.sentP !== null && x.a.run === u2.id)) {
      bump("new_run_after_end");
    }
  }
  return { failures: fail, counters };
}

/** The trace judged, with the counterfactuals of the chosen events and of its run. */
function evaluate(t: Trace, picks: number[]): Verdict {
  const run = runTrace(t);
  const v = judge(run);
  const times = askTimes(run);
  for (const i of picks) {
    const ev = t.events[i];
    const diff = firstDifference(times, askTimes(runTrace(without(t, i))));
    if (diff !== "") {
      const f = run.fired.find((x) => x.i === i);
      const where = f === undefined ? "never fired" : `at ${f.at} (${f.visible ? "visible" : "hidden"})`;
      v.failures.push(`rule ${ev.kind === "switch" ? 8 : 7}: ${ev.kind} ${ev.label} ${where}: ${diff}`);
    }
  }
  if (t.run !== null) {
    const diff = firstDifference(times, askTimes(runTrace(withoutRun(t))));
    if (diff !== "") v.failures.push(`S3: the ask times differ without the run: ${diff}`);
  }
  return v;
}

export function main(): number {
  const lines: string[] = [];
  const failures: string[] = [];
  const random = TRACES_PER_BATCH - TEMPLATES.length;
  lines.push(`schedcheck: ${BATCHES} batches of ${TRACES_PER_BATCH} traces (${TEMPLATES.length} templates, then ${random} random), ${TRACE_LENGTH_MS} ms each`);
  // A template is a fixed trace, the same in every batch: it is run once and counted in each.
  const templates = TEMPLATES.map((t) => {
    const picks = t.events.flatMap((e, i) => (e.kind === "press" || e.kind === "action" || e.kind === "switch" ? [i] : []));
    return evaluate(t, picks);
  });
  templates.forEach((v, k) => {
    for (const f of v.failures) failures.push(`FAIL every batch T${k + 1} seed ${TEMPLATES[k].seed}: ${f}`);
  });
  for (let b = 1; b <= BATCHES; b++) {
    const counters = new Map<string, number>(COUNTERS.map((n) => [n, 0]));
    const add = (v: Verdict) => {
      for (const [n, c] of v.counters) counters.set(n, (counters.get(n) ?? 0) + c);
    };
    templates.forEach(add);
    for (let j = 1; j <= random; j++) {
      const seed = 100000 + b * TRACES_PER_BATCH + j;
      const { trace, picks } = generate(seed);
      const v = evaluate(trace, picks);
      add(v);
      for (const f of v.failures) failures.push(`FAIL batch ${b} R${j} seed ${seed}: ${f}`);
    }
    lines.push(`batch ${b}: ${COUNTERS.map((n) => `${n} ${counters.get(n)}`).join(", ")}`);
    for (const n of COUNTERS) if (counters.get(n) === 0) failures.push(`FAIL batch ${b}: counter ${n} is empty (0)`);
  }
  const shown = failures.slice(0, 300);
  lines.push(...shown);
  if (failures.length > shown.length) lines.push(`... and ${failures.length - shown.length} more failures`);
  lines.push(failures.length === 0
    ? `schedcheck: every rule held on every trace and every counter was above zero in all ${BATCHES} batches`
    : `schedcheck: ${failures.length} failures`);
  console.log(lines.join("\n"));
  return failures.length === 0 ? 0 : 1;
}

if (import.meta.main) process.exit(main());
