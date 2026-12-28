// The scheduler_sim driver (S-887): runs one scripted trace through the page's own scheduler (S-239)
// and apply rules (S-590) under a simulated monotonic clock, as dashboard/src/page.ts wires them, with
// no browser. One trace as JSON on stdin, one run as JSON on stdout; any fault (an interval below the
// minimum makes init raise) is one line on stderr and exit 1. The simulated unit answers each send
// after its keyed answer's delay and handles it halfway there, deriving the run part and the progress
// state from the trace's one run as S-594's simulated unit does.
// Run: `bun run dashboard/check/schedtrace.ts` from the repository root.

import { init, step } from "../src/scheduler";
import type { Event, Send, Kind, State } from "../src/scheduler";
import { opened, switched, record, apply, recordProgress, applyProgress, pressed, unpressed } from "../src/apply";
import type { Page, Sent, SentProgress, RunPart } from "../src/apply";
import type { NetResult } from "../src/net";

const PUBLISH_LAG_MS = 300;
const RUN_ID = "N:1";
const LIST_TOKEN = "L";
const DEFAULT_ANSWER: Answer = { delay: 50, cls: "parts", complete: true };
const EVENT_KINDS = ["hide", "show", "refresh", "action", "switch", "ship"] as const;

type Answer = { delay: number; cls: "parts" | "unchanged" | "preparing" | "failure"; complete: boolean };
type TraceEvent = { kind: (typeof EVENT_KINDS)[number]; at: number; project: string; view: string; label: number };
type SimRun = { admit_at: number; end_at: number; publish_delay: number; origin: "found" | "press" };
type Trace = {
  interval: number; open_visible: boolean; length_ms: number; events: TraceEvent[];
  answers: [string, number, Answer][]; run: SimRun | null;
};
/** The trace's run on the page's clock. */
type UnitRun = { admitAt: number; endAt: number; publishDelay: number };
type Info = { seq: number; at: number; kind: Kind; label: number; answer: Answer; sent: Sent | null; sentP: SentProgress | null };
/** At one instant: events first, then the Ship settle, then arrivals; wakes after them all. */
type Item = { at: number; cls: number; order: number; kind: "event" | "settle" | "arrival"; ref: number };

/** A send of these kinds belongs to the event (or head) that caused it and takes its label. */
const LABELLED: readonly Kind[] = ["refresh", "after_action", "head", "rest"];

const FAILED: NetResult = { kind: "answer", status: 503, body: { reason: "scripted failure" } };

function runPart(): RunPart {
  return {
    id: RUN_ID, phase: "running", step: null, stage: null, stage_done: null, stage_total: null, percent: null,
    total: null, processed: 0, created: 0, skipped: 0, failed: 0, started_at: 0,
  };
}

function screenAnswer(sent: Sent, answer: Answer, handled: number, unit: UnitRun | null): NetResult {
  if (answer.cls === "failure") return FAILED;
  const project = sent.choice.project;
  const shown = project === "p" && unit !== null && unit.admitAt + PUBLISH_LAG_MS <= handled
    && handled < unit.endAt + unit.publishDelay;
  const body: { [key: string]: unknown } = { project, list_token: LIST_TOKEN, run: shown ? runPart() : null };
  if (answer.cls === "unchanged" && sent.held !== null) {
    Object.assign(body, { status: "unchanged", token: sent.held.token });
  } else if (answer.cls === "preparing") {
    Object.assign(body, { status: "preparing" });
  } else if (sent.kind === "rest" && sent.held !== null) {
    Object.assign(body, { status: "parts", token: sent.held.token, complete: true, rest: { seq: sent.seq } });
  } else {
    Object.assign(body, {
      status: "parts", token: `t${sent.seq}`, complete: answer.complete, head: { seq: sent.seq },
      rest: answer.complete ? { seq: sent.seq } : null,
    });
  }
  return { kind: "answer", status: 200, body };
}

function progressAnswer(sent: SentProgress, answer: Answer, handled: number, unit: UnitRun | null): NetResult {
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

function snapshot(page: Page): object {
  return {
    screen: page.screen, shownSeq: page.shownSeq, couldNotUpdate: page.couldNotUpdate, run: page.run,
    progress_elapsed: page.progress === null ? null : page.progress.elapsed,
  };
}

export function runTrace(t: Trace) {
  let sched: State = init(t.interval);
  let page: Page = opened({ project: "p", view: "spine", filter: null });
  let visible = false;
  let wake: number | null = null;
  let unit: UnitRun | null = null;
  if (t.run !== null && t.run.origin === "found") {
    unit = { admitAt: t.run.admit_at, endAt: t.run.end_at, publishDelay: t.run.publish_delay };
  }
  const answers = new Map<string, Answer>();
  for (const [kind, n, a] of t.answers) answers.set(`${kind}|${n}`, { ...DEFAULT_ANSWER, ...a });
  const answerOf = (kind: string, n: number): Answer => answers.get(`${kind}|${n}`) ?? DEFAULT_ANSWER;
  const counts = new Map<Kind, number>();
  const pending: Item[] = [];
  const infos = new Map<number, Info>();
  const out = {
    sends: [] as { at: number; seq: number; epoch: number; kind: Kind; part: string; run: string | null }[],
    aborts: [] as [number, number][],
    outcomes: [] as [number, number, string][],
    pages: [] as [number, object][],
  };

  for (const [i, e] of t.events.entries()) {
    if (!EVENT_KINDS.includes(e.kind)) throw new Error(`event ${i} has unknown kind ${JSON.stringify(e.kind)}`);
    pending.push({ at: e.at, cls: 0, order: i, kind: "event", ref: i });
  }

  /** The one path into the scheduler, as page.ts's deliver. */
  const deliver = (e: Event, label: number | null): void => {
    const r = step(sched, e);
    sched = r.state;
    for (const s of r.sends) sendOne(s, e.now, label);
    for (const seq of r.aborts) {
      const k = pending.findIndex((p) => p.kind === "arrival" && p.ref === seq);
      if (k >= 0) pending.splice(k, 1);
      out.aborts.push([e.now, seq]);
    }
    wake = r.wakeAt !== null && r.wakeAt > e.now ? r.wakeAt : null;
  };

  const sendOne = (s: Send, now: number, label: number | null): void => {
    let n: number;
    if (LABELLED.includes(s.kind) && label !== null) n = label;
    else {
      n = (counts.get(s.kind) ?? 0) + 1;
      counts.set(s.kind, n);
    }
    const answer = answerOf(s.kind, n);
    const progress = s.kind === "progress";
    infos.set(s.seq, {
      seq: s.seq, at: now, kind: s.kind, label: n, answer,
      sent: progress ? null : record(page, s), sentP: progress ? recordProgress(page, s) : null,
    });
    out.sends.push({ at: now, seq: s.seq, epoch: s.epoch, kind: s.kind, part: s.part, run: s.run });
    pending.push({ at: now + answer.delay, cls: 2, order: s.seq, kind: "arrival", ref: s.seq });
  };

  deliver({ type: t.open_visible ? "visible" : "hidden", now: 0 }, null);
  visible = t.open_visible;

  for (;;) {
    let k = -1;
    for (let j = 0; j < pending.length; j++) {
      const a = pending[j];
      const b = k < 0 ? null : pending[k];
      if (b === null || a.at < b.at || (a.at === b.at && (a.cls < b.cls || (a.cls === b.cls && a.order < b.order)))) k = j;
    }
    const nextAt = k < 0 ? Infinity : pending[k].at;
    if (wake !== null && wake < nextAt) {
      if (wake >= t.length_ms) break;
      deliver({ type: "time", now: wake }, null);
      continue;
    }
    if (k < 0 || nextAt >= t.length_ms) break;
    const item = pending.splice(k, 1)[0];
    const now = item.at;

    if (item.kind === "settle") {
      // a press that admitted no run ends with no run
      if (item.ref === 0) page = unpressed(page);
      deliver({ type: "ship_settled", now }, null);
      continue;
    }

    if (item.kind === "arrival") {
      const info = infos.get(item.ref) as Info;
      const handled = info.at + Math.floor(info.answer.delay / 2);
      if (info.sentP !== null) {
        const o = applyProgress(page, info.sentP, progressAnswer(info.sentP, info.answer, handled, unit), now);
        page = o.page;
        out.pages.push([now, snapshot(page)]);
        if (o.cls === null) continue;
        out.outcomes.push([now, info.seq, o.cls]);
        deliver({ type: "progress", now, seq: info.seq, cls: o.cls, run: o.run }, info.label);
      } else {
        const sent = info.sent as Sent;
        const o = apply(page, sent, screenAnswer(sent, info.answer, handled, unit), now);
        page = o.page;
        out.pages.push([now, snapshot(page)]);
        if (o.cls === null) continue;
        out.outcomes.push([now, info.seq, o.cls]);
        deliver({ type: "outcome", now, seq: info.seq, cls: o.cls, applied: o.applied, complete: o.complete, run: o.run }, info.label);
      }
      continue;
    }

    const ev = t.events[item.ref];
    if (ev.kind === "hide" || ev.kind === "show") {
      const to = ev.kind === "show";
      if (visible === to) continue;
      visible = to;
      deliver({ type: to ? "visible" : "hidden", now }, null);
    } else if (ev.kind === "refresh") {
      deliver({ type: "refresh", now }, ev.label);
    } else if (ev.kind === "action") {
      deliver({ type: "action_confirmed", now }, ev.label);
    } else if (ev.kind === "switch") {
      const choice = { project: ev.project, view: ev.view, filter: null };
      const projectChanged = choice.project !== page.choice.project;
      page = switched(page, choice, sched.epoch + 1);
      deliver({ type: "switch", now, projectChanged }, ev.label);
    } else {
      const delay = answerOf("ship_answer", ev.label).delay;
      let admitted = false;
      if (t.run !== null && t.run.origin === "press" && unit === null) {
        unit = { admitAt: now + t.run.admit_at, endAt: now + t.run.end_at, publishDelay: t.run.publish_delay };
        admitted = true;
      }
      page = pressed(page, now);
      deliver({ type: "ship_sent", now }, ev.label);
      const settleAt = (admitted ? (unit as UnitRun).endAt : now) + delay;
      pending.push({ at: settleAt, cls: 1, order: item.ref, kind: "settle", ref: admitted ? 1 : 0 });
    }
  }
  return out;
}

export async function main(): Promise<number> {
  try {
    const t = JSON.parse(await Bun.stdin.text()) as Trace;
    process.stdout.write(JSON.stringify(runTrace(t)));
    return 0;
  } catch (e) {
    const text = e instanceof Error ? `${e.name}: ${e.message}` : String(e);
    process.stderr.write(`schedtrace: ${text.replace(/\s+/g, " ").trim()}\n`);
    return 1;
  }
}

if (import.meta.main) process.exitCode = await main();
