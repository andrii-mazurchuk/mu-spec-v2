// The action port (S-515): the contract the page's start and drawer hold the person-only action
// wiring by. This module names no action module: the action slice's wiring implements ActionPort
// and takes ActionPortDeps, and the bundle entry hands its constructor to the page's start as a
// WireActions, so the page's reads never import an action module while the action modules may
// import the reads. Types, one constant and one pure function only; nothing here raises.

import type { NetResult, request } from "./net";

export type ActionStatus = "waiting" | "done" | "failed" | "nc_unavailable" | "nc_available"; // nc: drawn as 'not confirmed'

/** reason: the unit's refusal text, failed only. */
export type ControlRecord = { readonly status: ActionStatus; readonly reason: string | null };

export type ControlView = {
  available: boolean;
  live: ControlRecord | null;
  earlier: readonly ControlRecord[];
  settled: readonly ControlRecord[];
  value: unknown | undefined;
};

export type PortTarget =
  | { kind: "proposal"; proposal: string } // ratify, reject: proposal is proposalTarget's text
  | { kind: "units"; keys: readonly string[] } // cut_units, emit_tickets
  | { kind: "value"; value: unknown }; // set_repo, set_labels, set_delegation

/** A slicing proposal: slice name -> member entry ids, as the proposal read gives it. */
export type ProposalMapping = { readonly [slice: string]: readonly string[] };

/**
 * The one maker of a ratify or reject target's text: JSON.stringify([pairs, note]), pairs being
 * [slice, members] for every slice in slice-name order, members deduplicated and in order; both
 * orders are the default sort (UTF-16 code unit order). Member order, repeats and slice order never
 * change the text.
 */
export function proposalTarget(mapping: ProposalMapping, note: string | null): string {
  const pairs = Object.keys(mapping)
    .sort()
    .map((slice) => [slice, [...new Set(mapping[slice])].sort()]);
  return JSON.stringify([pairs, note]);
}

export type PortDelivery =
  | { type: "ship_sent"; project: string }
  | { type: "ship_settled"; project: string; outcome: "done" | "failed" | "not_confirmed" }
  | { type: "action_confirmed"; project: string };

/** A part's fields keyed by read name, as the screen read sends them. */
export type Fields = { [read: string]: unknown };

export type PortHeld = { head: Fields | null; rest: Fields | null };

export type PortArrival = {
  cls: "parts" | "unchanged" | "other";
  project: string | null;
  head: Fields | null;
  rest: Fields | null;
  run: { id: string } | null;
};

export type ActionPortDeps = {
  /** S-514's request itself; its NetResult is the outcome. */
  send: typeof request;
  setTimer: (f: () => void, ms: number) => unknown;
  clearTimer: (h: unknown) => void;
  /** The scheduler's State.seq at this moment. */
  issued: () => number;
  deliver: (d: PortDelivery) => void;
  /** The project shown. */
  shown: () => string | null;
  /** Redraw. */
  changed: () => void;
};

export type ActionPort = {
  /** Records one press from a control on the named screen; a repeat while the (project, action) record waits sends nothing. */
  press(project: string, action: string, screen: string, target: PortTarget, body: unknown): void;
  /** Keeps the parts a screen read's choice held at its send. */
  screenSent(seq: number, project: string, held: PortHeld): void;
  /** Feeds each screen answer after the page has applied it; applied is true exactly when it changed the screen. */
  screenAnswered(seq: number, arrival: PortArrival, applied: boolean): void;
  /** Marks a project or view switch. */
  switched(): void;
  /** What the drawer draws for (project, action) at this moment. */
  control(project: string, action: string): ControlView;
};

export type WireActions = (deps: ActionPortDeps) => ActionPort;

/** The views and the person-only controls each draws; equal, view for view, to the action slice's list. */
export const DRAWN_CONTROLS: { readonly [view: string]: readonly string[] } = {
  queues: ["ratify", "reject"],
  order: ["cut_units"],
  ship: ["cut_units", "set_repo", "set_labels", "set_delegation", "emit_tickets"],
};
