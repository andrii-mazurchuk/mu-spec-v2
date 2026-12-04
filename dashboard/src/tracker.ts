// The pure action tracker (S-471): track(state, event) -> the actions to send, the scheduler
// deliveries and the records. One live record and an earlier list per (project, action) key,
// whatever screen a press comes from; a press on a key whose live record waits or is not confirmed
// and unavailable sends nothing. Marks are numbers in the page's one send sequence (the scheduler's
// State.seq), so a read was sent after the press, the unknown or the confirmation exactly when its
// number exceeds that mark. The tracker never sends a read. Pure; nothing here raises.

import { ACTION_ROUTES, type ActionName } from "./actions";
import { carriesEffect, shows, type StateParts, type Target } from "./effects";
import type { NetResult } from "./net";
import { ACTION_DEADLINE_MS, classifyAction } from "./outcome";

export type Status = "waiting" | "done" | "failed" | "nc_unavailable" | "nc_available"; // nc: shown as 'not confirmed'

export type Rec = {
  readonly id: number; readonly project: string; readonly action: ActionName; readonly screen: string;
  readonly target: Target; readonly body: unknown;
  readonly pressMark: number; // the page's send sequence's last issued number at the press
  readonly unknownMark: number | null; // its last issued number when the outcome became unknown
  readonly confirmMark: number | null; // its last issued number at the confirmation
  readonly status: Status; readonly reason: string | null; // reason: the unit's refusal text, failed only
  readonly confirmed: unknown | undefined; // set_repo, set_labels, set_delegation: the stored value from the confirmation's body
};

export type KeyRecs = { readonly live: Rec | null; readonly earlier: readonly Rec[]; readonly settled: readonly Rec[] };

/** key: JSON.stringify([project, action]) */
export type TrackerState = { readonly nextId: number; readonly keys: ReadonlyMap<string, KeyRecs> };

export type TrackerEvent =
  | { type: "press"; project: string; action: ActionName; screen: string; target: Target; body: unknown; issued: number }
  | { type: "outcome"; id: number; result: NetResult; issued: number }
  | { type: "state"; project: string; seq: number; parts: StateParts; applied: boolean }
  | { type: "switch" };

export type ActionSend = { id: number; method: "POST"; path: string; body: unknown; deadlineMs: number };

export type Delivery =
  | { type: "ship_sent"; project: string }
  | { type: "ship_settled"; project: string; outcome: "done" | "failed" | "not_confirmed" }
  | { type: "action_confirmed"; project: string };

export type Track = { state: TrackerState; sends: ActionSend[]; deliveries: Delivery[] };

/** Assignable to the action port's ControlView: each Rec carries the status and reason a ControlRecord holds. */
export type Control = { available: boolean; live: Rec | null; earlier: readonly Rec[]; settled: readonly Rec[]; value: unknown | undefined };

const NONE: KeyRecs = { live: null, earlier: [], settled: [] };

const keyOf = (project: string, action: ActionName): string => JSON.stringify([project, action]);

type Obj = { [key: string]: unknown };
const obj = (v: unknown): Obj => (typeof v === "object" && v !== null && !Array.isArray(v) ? (v as Obj) : {});
const list = (v: unknown): unknown[] => (Array.isArray(v) ? v : []);

/** The stored value a confirmation's body carries, read where today's page reads it (views.ts dataOf). */
function confirmedValue(action: ActionName, body: Obj): unknown | undefined {
  switch (action) {
    case "set_repo":
      return typeof body.repo === "string" ? body.repo : null;
    case "set_labels":
      return { labels: list(body.labels), pickup: list(body.pickup) };
    case "set_delegation":
      return obj(body.delegation).enabled === true;
    default:
      return undefined;
  }
}

export function initTracker(): TrackerState {
  return { nextId: 1, keys: new Map() };
}

function withKey(s: TrackerState, key: string, k: KeyRecs, nextId = s.nextId): TrackerState {
  const keys = new Map(s.keys);
  keys.set(key, k);
  return { nextId, keys };
}

function press(s: TrackerState, e: Extract<TrackerEvent, { type: "press" }>): Track {
  const key = keyOf(e.project, e.action);
  const k = s.keys.get(key) ?? NONE;
  if (k.live !== null && (k.live.status === "waiting" || k.live.status === "nc_unavailable")) {
    return { state: s, sends: [], deliveries: [] };
  }
  const earlier = k.live !== null && k.live.status === "nc_available" ? [...k.earlier, k.live] : k.earlier;
  const id = s.nextId;
  const live: Rec = {
    id, project: e.project, action: e.action, screen: e.screen, target: e.target, body: e.body,
    pressMark: e.issued, unknownMark: null, confirmMark: null, status: "waiting", reason: null, confirmed: undefined,
  };
  const route = ACTION_ROUTES[e.action];
  return {
    state: withKey(s, key, { live, earlier, settled: [] }, id + 1),
    sends: [{ id, method: route.method, path: route.path(e.project), body: e.body, deadlineMs: ACTION_DEADLINE_MS }],
    deliveries: e.action === "emit_tickets" ? [{ type: "ship_sent", project: e.project }] : [],
  };
}

function outcome(s: TrackerState, e: Extract<TrackerEvent, { type: "outcome" }>): Track {
  for (const [key, k] of s.keys) {
    const r = k.live;
    if (r === null || r.id !== e.id) continue;
    if (r.status !== "waiting") break;
    const o = classifyAction(r.action, e.result);
    const ship = r.action === "emit_tickets";
    const deliveries: Delivery[] = [];
    let next: Rec;
    if (o.kind === "confirmed") {
      next = { ...r, status: "done", confirmMark: e.issued, confirmed: confirmedValue(r.action, o.body) };
      deliveries.push({ type: "action_confirmed", project: r.project });
      if (ship) deliveries.push({ type: "ship_settled", project: r.project, outcome: "done" });
    } else if (o.kind === "refused") {
      next = { ...r, status: "failed", reason: o.message };
      if (ship) deliveries.push({ type: "ship_settled", project: r.project, outcome: "failed" });
    } else {
      next = { ...r, status: "nc_unavailable", unknownMark: e.issued };
      if (ship) deliveries.push({ type: "ship_settled", project: r.project, outcome: "not_confirmed" });
    }
    return { state: withKey(s, key, { ...k, live: next }), sends: [], deliveries };
  }
  return { state: s, sends: [], deliveries: [] };
}

/** A not-confirmed record judged by one state answer: done, released, or unchanged. */
function judge(r: Rec, e: Extract<TrackerEvent, { type: "state" }>): Rec {
  if (r.status !== "nc_unavailable" && r.status !== "nc_available") return r;
  if (!(e.seq > r.pressMark && carriesEffect(r.action, e.parts))) return r;
  if (shows(r.action, r.target, e.parts)) return { ...r, status: "done" };
  if (r.status === "nc_unavailable" && r.unknownMark !== null && e.seq > r.unknownMark) return { ...r, status: "nc_available" };
  return r;
}

function state(s: TrackerState, e: Extract<TrackerEvent, { type: "state" }>): Track {
  let keys: Map<string, KeyRecs> | null = null;
  for (const [key, k] of s.keys) {
    if (k.live?.project !== e.project && !k.earlier.some((r) => r.project === e.project)) continue;
    let live = k.live === null ? null : judge(k.live, e);
    if (live !== null && live.status === "done" && live.confirmed !== undefined && e.applied
        && live.confirmMark !== null && e.seq > live.confirmMark) {
      live = { ...live, confirmed: undefined };
    }
    const earlier: Rec[] = [];
    const settled = [...k.settled];
    for (const r of k.earlier) {
      const j = judge(r, e);
      if (j.status === "done") settled.push(j);
      else earlier.push(j);
    }
    const changed = live !== k.live || settled.length !== k.settled.length || earlier.some((r, i) => r !== k.earlier[i]);
    if (!changed) continue;
    keys ??= new Map(s.keys);
    keys.set(key, { live, earlier, settled });
  }
  return { state: keys === null ? s : { nextId: s.nextId, keys }, sends: [], deliveries: [] };
}

export function track(s: TrackerState, e: TrackerEvent): Track {
  switch (e.type) {
    case "press":
      return press(s, e);
    case "outcome":
      return outcome(s, e);
    case "state":
      return state(s, e);
    case "switch":
      return { state: s, sends: [], deliveries: [] };
  }
}

export function control(s: TrackerState, project: string, action: ActionName): Control {
  const k = s.keys.get(keyOf(project, action)) ?? NONE;
  const live = k.live;
  const available = live === null || live.status === "done" || live.status === "failed" || live.status === "nc_available";
  return { available, live, earlier: k.earlier, settled: k.settled, value: live?.confirmed };
}
