// The action wiring (S-472): wireActions, implementing the action port (S-515) that the page's
// start builds once. It holds the page's one TrackerState, applies each press, outcome, state and
// switch event with track, and runs the Track's outputs in order: each ActionSend through the
// port's send, aborted at its deadline; each Delivery through the port's deliver; then one
// changed. The network and timers are injected, so the order check drives this same code. Nothing
// here raises; S-514's request never throws for a network fault.

import { ACTION_NAMES, type ActionName } from "./actions";
import type {
  ActionPort, ActionPortDeps, ControlView, PortArrival, PortDelivery, PortHeld, WireActions,
} from "./actionport";
import type { StateParts, Target } from "./effects";
import type { NetResult } from "./net";
import { control, initTracker, track, type Control, type Delivery, type TrackerEvent, type TrackerState } from "./tracker";

export type ActionDeps = ActionPortDeps;
export type Held = PortHeld;
export type ScreenArrival = PortArrival;
export type ActionWiring = ActionPort;

const NO_CONTROL: ControlView = { available: false, live: null, earlier: [], settled: [], value: undefined };

const isAction = (action: string): action is ActionName => (ACTION_NAMES as readonly string[]).includes(action);

export const wireActions: WireActions = (deps: ActionDeps): ActionWiring => {
  let state: TrackerState = initTracker();
  const kept = new Map<number, { project: string; held: Held }>();

  function deliver(d: Delivery): void {
    const p: PortDelivery = d;
    if (p.type === "ship_settled" && p.project !== deps.shown()) return;
    deps.deliver(p);
  }

  function apply(e: TrackerEvent): void {
    const t = track(state, e);
    state = t.state;
    for (const s of t.sends) {
      const ctl = new AbortController();
      const timer = deps.setTimer(() => ctl.abort(), s.deadlineMs);
      deps.send(s.method, s.path, s.body, ctl.signal).then((result: NetResult) => {
        deps.clearTimer(timer);
        apply({ type: "outcome", id: s.id, result, issued: deps.issued() });
      });
    }
    for (const d of t.deliveries) deliver(d);
    deps.changed();
  }

  return {
    press(project: string, action: string, screen: string, target: Target, body: unknown): void {
      if (!isAction(action)) return;
      apply({ type: "press", project, action, screen, target, body, issued: deps.issued() });
    },
    screenSent(seq: number, project: string, held: Held): void {
      kept.set(seq, { project, held });
    },
    screenAnswered(seq: number, arrival: ScreenArrival, applied: boolean): void {
      const k = kept.get(seq);
      kept.delete(seq);
      let parts: StateParts;
      if (arrival.cls === "parts") parts = { head: arrival.head, rest: arrival.rest, run: arrival.run };
      else if (arrival.cls === "unchanged" && k !== undefined) parts = { head: k.held.head, rest: k.held.rest, run: arrival.run };
      else return;
      const project = arrival.project ?? k?.project;
      if (project === undefined) return;
      apply({ type: "state", project, seq, parts, applied });
    },
    switched(): void {
      apply({ type: "switch" });
    },
    control(project: string, action: string): ControlView {
      if (!isAction(action)) return { ...NO_CONTROL };
      const c: Control = control(state, project, action);
      return c;
    },
  };
};
