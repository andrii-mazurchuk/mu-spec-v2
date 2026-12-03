// The one module that touches the page's own address and the browser's memory (S-512). Today's page
// keeps its view and kept selections in the hash, as #/<view>?<key>=<value>&..., and the last chosen
// project in localStorage under PROJECT_KEY; this module reads both once at page open, replaces the
// address in place as the choice or a kept selection changes, and remembers a project only when the
// person picks one. parse and format are pure; opening, keep and remember are the only reads and
// writes. A storage or address fault reads as nothing remembered and is never shown.

import type { Choice } from "./apply";
import { DEFAULT_VIEW, LAYERS, VIEW_NAMES, type Local } from "./views";

export const PROJECT_KEY: string = "mu-spec.project";
export const DEFAULT_LAYER = "B";

export type Kept = { entry?: string; find?: string; jump?: string; layer?: string; file?: string; list?: "requests" | "issues" };
export type Opening = { choice: Choice; kept: Kept };

/** Each kept selection and the hash query key today's page keeps it under, in the order it writes them. */
const KEYS: [keyof Kept, string][] = [["entry", "entry"], ["find", "q"], ["jump", "slice"], ["layer", "layer"], ["file", "file"], ["list", "list"]];

export function parse(address: string): { view: string; kept: Kept } {
  const at = address.indexOf("#");
  const hash = at < 0 ? "" : address.slice(at + 1);
  const q = hash.indexOf("?");
  const route = (q < 0 ? hash : hash.slice(0, q)).replace(/^\//, "");
  const view = (VIEW_NAMES as readonly string[]).includes(route) ? route : DEFAULT_VIEW;
  const kept: Kept = {};
  let params: URLSearchParams;
  try {
    params = new URLSearchParams(q < 0 ? "" : hash.slice(q + 1));
  } catch {
    return { view, kept };
  }
  for (const [field, key] of KEYS) {
    const v = params.get(key);
    if (v === null) continue;
    if (field === "layer" && !(LAYERS as readonly string[]).includes(v)) continue;
    if (field === "list") {
      if (v === "requests" || v === "issues") kept.list = v;
      continue;
    }
    kept[field] = v;
  }
  return { view, kept };
}

export function format(choice: Choice, local: Local): string {
  const kept: Kept = {
    entry: choice.view === "spine" ? choice.filter ?? undefined : undefined,
    find: local.find || undefined,
    jump: local.jump ?? undefined,
    layer: choice.view === "read" ? choice.filter ?? undefined : undefined,
    file: local.file ?? undefined,
    list: local.list,
  };
  const query = KEYS.flatMap(([field, key]) => {
    const v = kept[field];
    return v === undefined ? [] : [`${key}=${encodeURIComponent(v)}`];
  }).join("&");
  return `#/${choice.view}${query ? `?${query}` : ""}`;
}

export function opening(): Opening {
  let href = "";
  try {
    href = location.href;
  } catch {
    href = "";
  }
  const { view, kept } = parse(href);
  let project: string | null = null;
  try {
    project = localStorage.getItem(PROJECT_KEY);
  } catch {
    project = null;
  }
  const filter = view === "spine" ? kept.entry ?? null : view === "read" ? kept.layer ?? DEFAULT_LAYER : null;
  return { choice: { project, view, filter }, kept };
}

export function keep(choice: Choice, local: Local): void {
  const next = format(choice, local);
  try {
    if (next === location.href || new URL(next, location.href).href === location.href) return;
    history.replaceState(history.state, "", next);
  } catch {
    // an address fault is never shown
  }
}

export function remember(project: string): void {
  try {
    localStorage.setItem(PROJECT_KEY, project);
  } catch {
    // storage is a convenience
  }
}
