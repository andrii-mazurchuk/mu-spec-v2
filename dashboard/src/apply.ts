// The page's request records and the apply rules for each arriving answer (S-462). The page numbers
// every request with a rising send sequence and tags it with the switch epoch; an answer changes the
// screen only for the current epoch and a send newer than the one the screen shows (A-108). The list
// part applies by its own sequence and token test, whatever the epoch; the run part of the chosen
// project is kept and handed to the scheduler; a Ship progress answer applies by project and its own
// sequence. The page holds the stage samples a time left is derived from, stamped on arrival, and the
// elapsed origin (the page's own press, or first sight of a run it did not start) from which the
// elapsed time shown is counted on the page's monotonic clock (A-178). Nothing here sends.

import type { Kind, OutcomeClass, PartWanted, ProgressClass } from "./scheduler";
import type { NetResult } from "./net";

export type Choice = { project: string | null; view: string; filter: string | null };
export type Held = { token: string; parts: "head" | "whole" };
/** S-417 RUN_PART_FIELDS, as the unit sends them; no time left. */
export type RunPart = {
  id: string; phase: "running" | "done" | "failed"; step: string | null; stage: "issues" | "order" | null;
  stage_done: number | null; stage_total: number | null; percent: number | null; total: number | null;
  processed: number; created: number; skipped: number; failed: number; started_at: number;
};
/** At most SAMPLE_MAX points, oldest first. */
export type Samples = { run: string | null; stage: string | null; points: { at: number; done: number }[] };
/** run null while the page's own press has not yet seen its run; at in the page's monotonic milliseconds. */
export type Origin = { run: string | null; at: number };
export type Sent = {
  seq: number; epoch: number; kind: Kind; part: PartWanted; choice: Choice; fallback: boolean;
  held: Held | null; listToken: string | null;
};
export type SentProgress = { seq: number; project: string; run: string | null };
export type Screen =
  | { status: "loading" } | { status: "preparing" } | { status: "empty" } | { status: "failed"; reason: string }
  | { status: "shown"; token: string; parts: "head" | "whole"; head: unknown; rest: unknown | null };
/** elapsed: seconds the page counted from its origin when this answer applied; never the answer's own. */
export type Progress = {
  seq: number; state: "running" | "finishing"; run: RunPart | null; elapsed: number | null; current: boolean;
  samples: Samples;
};
export type Page = {
  choice: Choice; epoch: number; screen: Screen; shownSeq: number;
  /** true while choice.project is null or not yet confirmed */
  fallback: boolean;
  /** a failed ask or fill-in: shown as 'could not update' */
  couldNotUpdate: boolean;
  /** an ask answered preparing over a shown screen: a neutral 'waiting for the unit' */
  unconfirmed: boolean;
  /** the last refresh, after-action or end-of-run read */
  read: { seq: number; status: "waiting" | "failed" | "not_available"; reason?: string } | null;
  list: { names: string[]; token: string; seq: number } | null;
  /** the chosen project's run part from the latest-sent screen answer for it */
  run: RunPart | null; runSeq: number;
  /** the latest applied progress answer of the chosen project's run */
  progress: Progress | null; progressSeq: number;
  /** run ids a progress answer showed ended on this page */
  endedRuns: string[];
  /** the elapsed origin of the chosen project's run; null when none is held */
  origin: Origin | null;
};

/** Progress answers of one stage kept for the time left, as today's page keeps them. */
export const SAMPLE_MAX = 10;

const READS: readonly Kind[] = ["refresh", "after_action", "end_refresh"];

export function sampled(samples: Samples | null, latest: RunPart, now: number): Samples {
  const base = samples === null || samples.run !== latest.id || samples.stage !== latest.stage
    ? { run: latest.id, stage: latest.stage, points: [] }
    : samples;
  const points = typeof latest.stage_done === "number"
    ? [...base.points, { at: now, done: latest.stage_done }]
    : [...base.points];
  return { run: base.run, stage: base.stage, points: points.slice(-SAMPLE_MAX) };
}

export function sighted(page: Page, run: string, now: number): Page {
  if (page.endedRuns.includes(run)) return page;
  const o = page.origin;
  if (o === null) return { ...page, origin: { run, at: now } };
  if (o.run === null) return { ...page, origin: { run, at: o.at } };
  if (o.run === run) return page;
  return { ...page, origin: { run, at: now } };
}

/** The page's own Ship press for the shown project. */
export function pressed(page: Page, now: number): Page {
  return { ...page, origin: { run: null, at: now } };
}

/** The page's own press ended with no run: a press origin that never learned its run is dropped. */
export function unpressed(page: Page): Page {
  return page.origin !== null && page.origin.run === null ? { ...page, origin: null } : page;
}

/** A run ended: only that run's own origin is dropped; a press awaiting its run, or a newer run's, is kept. */
export function ended(page: Page, run: string | null): Page {
  return run !== null && page.origin !== null && page.origin.run === run ? { ...page, origin: null } : page;
}

export function opened(choice: Choice): Page {
  return {
    choice, epoch: 0, screen: { status: "loading" }, shownSeq: 0, fallback: true,
    couldNotUpdate: false, unconfirmed: false, read: null, list: null,
    run: null, runSeq: 0, progress: null, progressSeq: 0, endedRuns: [], origin: null,
  };
}

export function switched(page: Page, choice: Choice, epoch: number): Page {
  const next: Page = {
    ...page, choice, epoch, screen: { status: "loading" }, fallback: choice.project === null,
    couldNotUpdate: false, unconfirmed: false, read: null,
  };
  if (choice.project !== page.choice.project) return { ...next, run: null, progress: null, origin: null };
  return next;
}

/** A refresh, after_action or end_refresh send sets the page's read to waiting for its seq. */
export function record(page: Page, send: { seq: number; epoch: number; kind: Kind; part: PartWanted }): Sent {
  let held: Held | null = null;
  if (send.kind === "rest") {
    held = page.screen.status === "shown" ? { token: page.screen.token, parts: "head" } : null;
  } else if (send.kind === "ask" || READS.includes(send.kind)) {
    held = page.screen.status === "shown" ? { token: page.screen.token, parts: page.screen.parts } : null;
  }
  if (READS.includes(send.kind)) page.read = { seq: send.seq, status: "waiting" };
  return {
    seq: send.seq, epoch: send.epoch, kind: send.kind, part: send.part, choice: page.choice,
    fallback: page.fallback, held, listToken: page.list === null ? null : page.list.token,
  };
}

/** The S-420 input. */
export function input(sent: Sent): object {
  return {
    project: sent.choice.project, fallback: sent.fallback, view: sent.choice.view, filter: sent.choice.filter,
    part: sent.part, held: sent.held, list_token: sent.listToken,
  };
}

export function recordProgress(page: Page, send: { seq: number; run: string | null }): SentProgress {
  return { seq: send.seq, project: page.choice.project as string, run: send.run };
}

/** The S-421 input. */
export function progressInput(sent: SentProgress): object {
  return { project: sent.project, run: sent.run };
}

type Body = { [key: string]: unknown };

function bodyOf(result: NetResult): Body {
  if (result.kind !== "answer") return {};
  const b = result.body;
  return typeof b === "object" && b !== null && !Array.isArray(b) ? (b as Body) : {};
}

function reasonOf(result: NetResult, body: Body): string {
  if (typeof body.reason === "string") return body.reason;
  if (typeof body.error === "string") return body.error;
  return result.kind === "answer" ? `the unit answered ${result.status}` : "no answer from the unit";
}

function runOf(value: unknown): RunPart | null {
  return typeof value === "object" && value !== null && typeof (value as Body).id === "string"
    ? (value as RunPart)
    : null;
}

function withList(page: Page, sent: Sent, body: Body): Page {
  if (typeof body.list_token !== "string") return page;
  if (!Array.isArray(body.names)) return page;
  if (page.list !== null && sent.seq <= page.list.seq) return page;
  return { ...page, list: { names: (body.names as unknown[]).map(String), token: body.list_token, seq: sent.seq } };
}

function withScreen(page: Page, sent: Sent, cls: OutcomeClass, body: Body, noProject: boolean, complete: boolean, reason: string): Page | null {
  if (sent.epoch !== page.epoch || sent.seq <= page.shownSeq) return null;
  const isRead = READS.includes(sent.kind);
  const screen = page.screen;
  let p = page;
  if (cls !== "failure" && !noProject && sent.fallback) {
    const project = typeof body.project === "string" ? body.project : sent.choice.project;
    p = { ...p, choice: { ...p.choice, project }, fallback: project === null };
  }
  const settled = (next: Page): Page => (isRead ? { ...next, read: null } : next);
  if (noProject) {
    return settled({
      ...page, screen: { status: "empty" }, shownSeq: sent.seq, choice: { ...page.choice, project: null },
      fallback: true, couldNotUpdate: false, unconfirmed: false,
    });
  }
  const token = typeof body.token === "string" ? body.token : null;
  if (cls === "parts") {
    if (body.head !== undefined) {
      if (token === null) return null;
      return settled({
        ...p, screen: { status: "shown", token, parts: complete ? "whole" : "head", head: body.head, rest: body.rest ?? null },
        shownSeq: sent.seq, couldNotUpdate: false, unconfirmed: false,
      });
    }
    if (screen.status !== "shown" || screen.token !== token || screen.parts !== "head") return null;
    return settled({
      ...p, screen: { ...screen, parts: "whole", rest: body.rest ?? null },
      shownSeq: sent.seq, couldNotUpdate: false, unconfirmed: false,
    });
  }
  if (cls === "unchanged") {
    if (screen.status !== "shown" || sent.held === null) return null;
    if (screen.token !== sent.held.token || screen.token !== token || screen.parts !== sent.held.parts) return null;
    return settled({ ...p, couldNotUpdate: false, unconfirmed: false });
  }
  if (cls === "preparing") {
    if (sent.kind === "head" || (sent.kind === "ask" && screen.status !== "shown")) {
      return { ...p, screen: { status: "preparing" }, shownSeq: sent.seq };
    }
    if (sent.kind === "ask") return { ...p, unconfirmed: true };
    if (isRead) return { ...p, read: { seq: sent.seq, status: "not_available" } };
    return null;
  }
  // failure
  if (sent.kind === "head" || (sent.kind === "ask" && screen.status !== "shown")) {
    return { ...page, screen: { status: "failed", reason }, shownSeq: sent.seq };
  }
  if (sent.kind === "rest" || sent.kind === "ask") return { ...page, couldNotUpdate: true };
  if (isRead) return { ...page, read: { seq: sent.seq, status: "failed", reason } };
  return null;
}

export function apply(
  page: Page, sent: Sent, result: NetResult, now?: number,
): { page: Page; cls: OutcomeClass | null; applied: boolean; complete: boolean; run: string | null } {
  if (result.kind === "no_answer" && result.reason === "aborted") {
    return { page, cls: null, applied: false, complete: true, run: null };
  }
  const body = bodyOf(result);
  const ok = result.kind === "answer" && result.status === 200;
  const status = ok ? body.status : undefined;
  const noProject = status === "no_project";
  const cls: OutcomeClass = noProject ? "parts"
    : status === "parts" || status === "unchanged" || status === "preparing" ? status
    : "failure";
  const complete = cls === "parts" && !noProject ? body.complete === true : true;

  // the list part, whatever the epoch
  let p = withList(page, sent, body);

  // the screen part
  const screened = withScreen(p, sent, cls, body, noProject, complete, reasonOf(result, body));
  const applied = screened !== null;
  if (screened !== null) p = screened;
  else if (READS.includes(sent.kind) && p.read !== null && p.read.seq === sent.seq) p = { ...p, read: null };

  // the run part, whatever the epoch
  let run: string | null = null;
  if (ok && "run" in body) {
    const project = typeof body.project === "string" ? body.project : sent.choice.project;
    if (project === p.choice.project) {
      const part = runOf(body.run);
      if (sent.seq > p.runSeq) {
        p = { ...p, run: part !== null && p.endedRuns.includes(part.id) ? null : part, runSeq: sent.seq };
      }
      if (part !== null && !p.endedRuns.includes(part.id) && now !== undefined) p = sighted(p, part.id, now);
      run = part === null ? null : part.id;
    }
  }
  return { page: p, cls, applied, complete, run };
}

export function applyProgress(
  page: Page, sent: SentProgress, result: NetResult, now: number,
): { page: Page; cls: ProgressClass | null; run: string | null } {
  if (result.kind === "no_answer" && result.reason === "aborted") return { page, cls: null, run: null };
  const body = bodyOf(result);
  const ok = result.kind === "answer" && result.status === 200;
  const state = ok ? body.state : undefined;
  const cls: ProgressClass = state === "running" || state === "finishing" || state === "ended" ? state : "failure";
  const part = runOf(body.run);
  const run = (cls === "running" || cls === "finishing") && part !== null ? part.id : null;
  if (sent.project !== page.choice.project || sent.seq <= page.progressSeq) return { page, cls, run };

  let p: Page = { ...page, progressSeq: sent.seq };
  const counted = (q: Page): number | null => (q.origin === null ? null : (now - q.origin.at) / 1000);
  if (cls === "running" && part !== null) {
    p = sighted(p, part.id, now);
    const samples = sampled(p.progress === null ? null : p.progress.samples, part, now);
    p = { ...p, progress: { seq: sent.seq, state: "running", run: part, elapsed: counted(p), current: true, samples } };
  } else if (cls === "finishing" || cls === "running") {
    if (part !== null) p = sighted(p, part.id, now);
    const held = p.progress;
    p = {
      ...p,
      progress: {
        seq: sent.seq, state: cls, run: part ?? (held === null ? null : held.run), elapsed: counted(p), current: true,
        samples: held === null ? { run: null, stage: null, points: [] } : held.samples,
      },
    };
  } else if (cls === "ended") {
    const gone = sent.run;
    p = ended({
      ...p,
      endedRuns: gone !== null && !p.endedRuns.includes(gone) ? [...p.endedRuns, gone] : p.endedRuns,
      progress: null,
      run: gone !== null && p.run !== null && p.run.id === gone ? null : p.run,
    }, gone);
  } else if (p.progress !== null) {
    p = { ...p, progress: { ...p.progress, current: false } };
  }
  return { page: p, cls, run };
}
