// The page's wiring (S-511): start is called once by the bundle entry with the page's root element and
// the action wiring's constructor. It marks the side once, holds the one scheduler state and the
// page's apply state, delivers every event to step, records, sends and applies every screen read and
// progress ask it returns, performs its aborts and keeps one timer to its wake time. Arrivals are
// stamped with the page's monotonic clock; the wall clock only words the freshness label. The action
// wiring is reached only through the port built here, which is fed every screen send and answer and
// hands back the Ship press and confirmation events. This file imports no action module.

import { init, step, type Event, type Send, type State } from "./scheduler";
import {
  apply, applyProgress, input, opened, pressed, progressInput, record, recordProgress, switched, unpressed,
  type Choice, type Page, type Sent, type SentProgress,
} from "./apply";
import { request, PROGRESS_PATH, SCREEN_PATH, type NetResult } from "./net";
import { draw, initialLocal, type Handlers, type Local } from "./views";
import { keep, opening, remember } from "./address";
import type { ActionPort, Fields, PortArrival, PortDelivery, PortHeld, WireActions } from "./actionport";
import { markSide, mount } from "./render";

type Body = { [key: string]: unknown };

function objectOf(value: unknown): Body | null {
  return typeof value === "object" && value !== null && !Array.isArray(value) ? (value as Body) : null;
}

/** A part's fields keyed by read name, or null when the part carries none. */
function fieldsOf(part: unknown): Fields | null {
  const o = objectOf(part);
  if (o === null) return null;
  const f = objectOf(o.fields);
  return f === null ? null : (f as Fields);
}

/** The wall clock's HH:MM, for the freshness label only. */
function clock(): string {
  const d = new Date();
  return `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
}

export function start(root: Element, wire: WireActions): void {
  markSide(window);

  const open = opening();
  let sched: State = init();
  let page: Page = opened(open.choice);
  let local: Local = initialLocal(open.kept);
  const inflight = new Map<number, { sent: Sent | SentProgress; abort: AbortController }>();
  let timer: ReturnType<typeof setTimeout> | null = null;
  let updatedAt: string | null = null;

  const actions: ActionPort = wire({
    send: request,
    setTimer: (f, ms) => setTimeout(f, ms),
    clearTimer: (h) => clearTimeout(h as ReturnType<typeof setTimeout>),
    issued: () => sched.seq,
    deliver: (d: PortDelivery) => {
      const now = performance.now();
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
      redraw();
    },
    shown: () => page.choice.project,
    changed: () => redraw(),
  });

  function heldOf(sent: Sent): PortHeld {
    const screen = page.screen;
    if (sent.held === null || screen.status !== "shown" || screen.token !== sent.held.token) {
      return { head: null, rest: null };
    }
    const rest = sent.held.parts === "whole" && screen.rest !== null ? fieldsOf(screen.rest) : null;
    return { head: fieldsOf(screen.head), rest };
  }

  function arrivalOf(sent: Sent, result: NetResult): PortArrival {
    const body = result.kind === "answer" ? objectOf(result.body) ?? {} : {};
    const ok = result.kind === "answer" && result.status === 200;
    const cls = ok && body.status === "parts" ? "parts" : ok && body.status === "unchanged" ? "unchanged" : "other";
    const run = objectOf(body.run);
    return {
      cls,
      project: typeof body.project === "string" ? body.project : sent.choice.project,
      head: body.head === undefined ? null : fieldsOf(body.head),
      rest: body.rest === undefined ? null : fieldsOf(body.rest),
      run: run !== null && typeof run.id === "string" ? { id: run.id } : null,
    };
  }

  function sendOne(send: Send): void {
    const abort = new AbortController();
    if (send.kind === "progress") {
      const sp = recordProgress(page, send);
      inflight.set(sp.seq, { sent: sp, abort });
      void request("POST", PROGRESS_PATH, progressInput(sp), abort.signal).then((result) => onProgress(sp, result));
      return;
    }
    const sent = record(page, send);
    if (sent.choice.project !== null) actions.screenSent(sent.seq, sent.choice.project, heldOf(sent));
    inflight.set(sent.seq, { sent, abort });
    void request("POST", SCREEN_PATH, input(sent), abort.signal).then((result) => onResult(sent, result));
  }

  /** The one path into the scheduler. */
  function deliver(e: Event): void {
    const r = step(sched, e);
    sched = r.state;
    for (const send of r.sends) sendOne(send);
    for (const seq of r.aborts) inflight.get(seq)?.abort.abort();
    if (timer !== null) clearTimeout(timer);
    timer = null;
    if (r.wakeAt !== null) {
      timer = setTimeout(() => {
        timer = null;
        deliver({ type: "time", now: performance.now() });
      }, Math.max(0, r.wakeAt - performance.now()));
    }
  }

  function onResult(sent: Sent, result: NetResult): void {
    inflight.delete(sent.seq);
    const now = performance.now();
    const a = apply(page, sent, result, now);
    page = a.page;
    if (a.applied) updatedAt = clock();
    actions.screenAnswered(sent.seq, arrivalOf(sent, result), a.applied);
    if (a.cls !== null) {
      deliver({ type: "outcome", now, seq: sent.seq, cls: a.cls, applied: a.applied, complete: a.complete, run: a.run });
    }
    redraw();
  }

  function onProgress(sp: SentProgress, result: NetResult): void {
    inflight.delete(sp.seq);
    const now = performance.now();
    const a = applyProgress(page, sp, result, now);
    page = a.page;
    if (a.cls !== null) deliver({ type: "progress", now, seq: sp.seq, cls: a.cls, run: a.run });
    redraw();
  }

  const handlers: Handlers = {
    switchTo: (c: Choice) => {
      const projectChanged = c.project !== page.choice.project;
      page = switched(page, c, sched.epoch + 1);
      actions.switched();
      deliver({ type: "switch", now: performance.now(), projectChanged });
      // only the picker changes the project; every other switch keeps it
      if (projectChanged && c.project !== null) remember(c.project);
      redraw();
    },
    setLocal: (l: Local) => {
      local = l;
      redraw();
    },
    refresh: () => {
      deliver({ type: "refresh", now: performance.now() });
      redraw();
    },
    press: (action, screen, target, body) => {
      if (page.choice.project !== null) actions.press(page.choice.project, action, screen, target, body);
      redraw();
    },
    control: (action) => {
      if (page.choice.project !== null) return actions.control(page.choice.project, action);
      return { available: false, live: null, earlier: [], settled: [], value: undefined };
    },
    changed: () => redraw(),
  };

  function redraw(): void {
    mount(root, draw(page, local, updatedAt, handlers));
    keep(page.choice, local);
  }

  function visibility(): void {
    deliver({ type: document.visibilityState === "visible" ? "visible" : "hidden", now: performance.now() });
    redraw();
  }

  visibility();
  document.addEventListener("visibilitychange", visibility);
}
