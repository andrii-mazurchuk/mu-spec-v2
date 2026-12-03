// The page's one drawing function (S-513): draw turns the page's state into its whole screen, the
// frame, each view's state chosen by the screen's status alone, the Ship run, the local filters and
// every person-only control, through el and mount only. Each view is drawn from the parts' reads as
// today's page draws it from its bundle. Selected markers are recomputed from the choice and the
// local filters at each call. The pre-Ship token check is the one request this module sends; it is
// no action, so it never reaches h.press.

import { el, mount, type Child, type SliceIndex } from "./render";
import type { Choice, Page, Progress, RunPart, Screen } from "./apply";
import { DRAWN_CONTROLS, proposalTarget, type ControlRecord, type ControlView, type PortTarget, type ProposalMapping } from "./actionport";
import { request, type NetResult } from "./net";

export const VIEW_NAMES = ["spine", "order", "read", "waves", "modules", "queues", "ship"] as const;
export const DEFAULT_VIEW = "spine";
export const SERVER_FILTER = { spine: "entry", order: "unit", read: "layer" } as const;
export const LAYERS = ["I", "B", "A", "S", "T"] as const;

export type Local = {
  edges: ("derives" | "depends")[]; test: string | null; search: string; find: string; jump: string | null;
  file: string | null; fold: string[]; list: "requests" | "issues"; sort: "newest" | "undecided" | "id"; request: string | null;
  horizon: "next1" | "next2" | "next3" | "next5" | "shipped" | "unit" | null; unit: string | null;
};

export function initialLocal(kept: { find?: string; jump?: string; file?: string; list?: "requests" | "issues" }): Local {
  return {
    edges: ["derives"], test: null, search: "", find: kept.find ?? "", jump: kept.jump ?? null,
    file: kept.file ?? null, fold: [], list: kept.list ?? "requests", sort: "newest", request: null,
    horizon: null, unit: null,
  };
}

export type Handlers = {
  switchTo: (c: Choice) => void;
  setLocal: (l: Local) => void;
  refresh: () => void;
  press: (action: string, screen: string, target: PortTarget, body: unknown) => void;
  control: (action: string) => ControlView;
  changed: () => void;
};

export function shownRun(page: Page): { run: RunPart; elapsed: number | null; current: boolean; progress: Progress | null } | null {
  const p = page.progress;
  if (p !== null && p.run !== null) return { run: p.run, elapsed: p.elapsed, current: p.current, progress: p };
  if (page.run === null) return null;
  const shown = { run: page.run, elapsed: null, current: true } as { run: RunPart; elapsed: number | null; current: boolean; progress: Progress | null };
  // progress is null here; kept out of the enumerable fields, as the run part alone carries no progress
  Object.defineProperty(shown, "progress", { value: null, enumerable: false });
  return shown;
}

export const SAMPLES_MIN = 4;

export function elapsedText(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds));
  return s < 60 ? `${s} s` : `${Math.floor(s / 60)} min ${s % 60} s`;
}

export function leftText(p: Progress): string {
  const r = p.run;
  if (p.state === "finishing" || r === null || r.phase !== "running") {
    return p.elapsed === null ? "" : `took ${elapsedText(p.elapsed)}`;
  }
  if (r.stage === null) return "";
  const s = p.samples?.points ?? [];
  const o = s[0];
  const n = s[s.length - 1];
  if (!r.stage_total || s.length < SAMPLES_MIN || n.done <= o.done || n.at <= o.at) return "estimating time left";
  const rate = (n.done - o.done) / ((n.at - o.at) / 1000);
  const left = (r.stage_total - n.done) / rate;
  const L = left < 60 ? "under a minute" : `about ${Math.round(left / 60)} min`;
  return r.stage === "issues" ? `${L} left on the issues at this pace; the order is timed once it starts` : `${L} left at this pace`;
}

export function timeLine(p: Progress): string | null {
  if (p.elapsed === null) return null;
  const left = leftText(p);
  return `${elapsedText(p.elapsed)} so far` + (left === "" ? "" : ` · ${left}`);
}

// ---------- the pre-Ship token check ----------

export function checkRequest(project: string): { method: "GET" | "POST"; path: string; body: unknown | undefined } {
  return { method: "GET", path: `projects/${encodeURIComponent(project)}/emit/check`, body: undefined };
}

export type ShipCheck =
  | { readonly n: number; readonly project: string; readonly status: "checking" }
  | { readonly n: number; readonly project: string; readonly status: "answered"; readonly result: NetResult };

let held: ShipCheck | null = null;

export function heldCheck(): ShipCheck | null {
  return held;
}

export function startCheck(project: string, changed: () => void): boolean {
  if (held !== null && held.status === "checking") return false;
  const n = (held === null ? 0 : held.n) + 1;
  held = { n, project, status: "checking" };
  const c = checkRequest(project);
  void request(c.method, c.path, c.body).then((result) => {
    if (held === null || held.n !== n) return;
    held = { n, project, status: "answered", result };
    changed();
  });
  return true;
}

// The page's drafts, kept across draws as today's page keeps them in state: the check whose confirmation
// was closed, the rejection note while its field is open, and the Ship settings typed but not saved.
let closedCheck = 0;
let rejecting: { project: string; note: string } | null = null;
const drafts = new Map<string, string>();

// ---------- what the reads answer (only the fields today's page reads) ----------

type Obj = { [key: string]: unknown };
type Read = { status: number; body: unknown };
type Item = { id: string; read: Read };
type SpineRow = { id: string; title: string; derives_from: string[]; depends_on: string[]; slice: string | null };
type Unit = { key: string; anchor: string; entries: string[]; modules: string[]; slices: string[]; tests: boolean };
type Projection = { units: Unit[]; edges: { [key: string]: string[] }; overlap?: { [key: string]: string[] }; waves: { wave: number; units: string[] }[] };
type Cut = Projection & { seq: number; at: number };
type Units = { cut: Cut | null; drift: { changed: { was: string[]; now: string[] }[]; edges_changed?: unknown } | null; live: Projection | null };
type Module = { path: string; implements: string[]; slices: string[]; covered_by: string[] };
type Modules = { modules: Module[]; untested: string[] };
type Message = { id: string; type: string; title: string; body?: string; status: string; at: number };
type Issue = { id: string; target: string; target_slice: string | null; kind: string; claim: string; status: string; at: number };
type SliceInfo = { slice: string; size: number; cohesion: number | null; depends_on: string[] };
type Proposal = { status: string; proposal: { [slice: string]: string[] }; note?: string; score?: { legal?: boolean; waves?: unknown[]; unassigned?: unknown[] } | null };
type Event = { at: number; kind: string; facts: Obj };
type ShipState = {
  running?: boolean; already?: Obj; shipped?: { create: string[] }; token?: boolean; identity?: { login: string } | null; build?: string | null;
};
type Data = {
  spine: SpineRow[]; gates: { sound: boolean } | null; waves: { wave: number; slices: string[] }[]; slices: SliceInfo[];
  issues: Issue[]; requests: Message[]; modules: Modules; proposal: Proposal | null; units: Units;
  cuts: { seq: number; at: number; units: number }[]; repo: string | null; labels: string[]; pickup: string[];
  emission: ShipState; delegation: boolean; ships: Event[];
};

const obj = (v: unknown): Obj => (typeof v === "object" && v !== null && !Array.isArray(v) ? (v as Obj) : {});
const list = <T>(v: unknown): T[] => (Array.isArray(v) ? (v as T[]) : []);
const okRead = (r: Read): boolean => r.status >= 200 && r.status < 300;

function fieldsOf(part: unknown): { [name: string]: Read } {
  const out: { [name: string]: Read } = {};
  for (const [name, v] of Object.entries(obj(obj(part).fields))) {
    const r = obj(v);
    if (typeof r.status === "number") out[name] = { status: r.status, body: r.body };
  }
  return out;
}

function itemsOf(part: unknown): Item[] {
  const out: Item[] = [];
  for (const v of list<unknown>(obj(part).items)) {
    const it = obj(v);
    const r = obj(it.read);
    if (typeof it.id === "string" && typeof r.status === "number") out.push({ id: it.id, read: { status: r.status, body: r.body } });
  }
  return out;
}

function reasonOf(r: Read, name: string): string {
  const b = obj(r.body);
  if (typeof b.reason === "string") return b.reason;
  if (typeof b.error === "string") return b.error;
  return `${name} answered ${r.status}`;
}

function dataOf(reads: { [name: string]: Read }): { d: Data; failed: string[] } {
  const failed: string[] = [];
  const read = (name: string): Obj | null => {
    const r = reads[name];
    if (r === undefined) return null;
    if (!okRead(r)) { failed.push(name); return null; }
    return obj(r.body);
  };
  const spine = read("spine"), gates = read("gates"), waves = read("waves"), insights = read("insights");
  const issues = read("issues"), requests = read("requests"), modules = read("modules"), proposal = read("proposal");
  const units = read("units"), cuts = read("cuts"), repo = read("repo"), labels = read("labels");
  const emission = read("emission"), delegation = read("delegation"), done = read("emitted"), broke = read("ship_failed");
  const p = proposal === null ? null : (proposal as Proposal);
  const u = units === null ? {} : units;
  return {
    failed,
    d: {
      spine: list<SpineRow>(spine?.spine).map((e) => ({ ...e, derives_from: e.derives_from ?? [], depends_on: e.depends_on ?? [], slice: e.slice ?? null })),
      gates: gates === null ? null : (gates as { sound: boolean }),
      waves: list(waves?.waves),
      slices: list(insights?.slices),
      issues: list(issues?.issues),
      requests: list(requests?.messages),
      modules: { modules: list<Module>(modules?.modules), untested: list(modules?.untested) },
      proposal: p !== null && p.status === "pending" ? { ...p, proposal: p.proposal ?? {} } : null,
      units: { cut: (u.cut as Cut | undefined) ?? null, drift: (u.drift as Units["drift"] | undefined) ?? null, live: (u.live as Projection | undefined) ?? null },
      cuts: list(cuts?.cuts),
      repo: typeof repo?.repo === "string" ? repo.repo : null,
      labels: list(labels?.labels),
      pickup: list(labels?.pickup),
      emission: emission === null ? {} : (emission as ShipState),
      delegation: obj(delegation?.delegation).enabled === true,
      ships: [...list<Event>(done?.events), ...list<Event>(broke?.events)].sort((a, b) => b.at - a.at),
    },
  };
}

// ---------- pure derivations, as today's page makes them ----------

const LAYER_LIST: [string, string][] = [["I", "intent"], ["B", "behaviour"], ["A", "architecture"], ["S", "spec"], ["T", "tests"], ["M", "modules"]];
const LAYER_NAME: { [key: string]: string } = Object.fromEntries(LAYER_LIST);
const GRAPH_LAYERS = LAYER_LIST.filter(([k]) => k !== "T");
const layerOf = (id: string): string => (/^[A-Z][-·]\d/.test(id) ? id[0] : "M");
const isTest = (id: string): boolean => layerOf(id) === "T";
const implOf = (impl: string[]): string[] => impl.filter((i) => !isTest(i));
const plural = (n: number, one: string, many = `${one}s`): string => `${n} ${n === 1 ? one : many}`;

function countBy<T>(xs: T[], key: (x: T) => string): Map<string, number> {
  return xs.reduce((m, x) => m.set(key(x), (m.get(key(x)) ?? 0) + 1), new Map<string, number>());
}

function when(at: number | null | undefined): string {
  if (!at) return "—";
  const t = new Date(at * 1000);
  return isNaN(t.getTime()) ? "—" : t.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

type Edge = [string, string, ("derives" | "depends")?];
type Node3 = [string, string, string | undefined];

function testsBySpec(d: Data): Map<string, { id: string; title: string }[]> {
  const out = new Map<string, { id: string; title: string }[]>();
  for (const e of d.spine) {
    if (!isTest(e.id)) continue;
    for (const s of e.derives_from) {
      const row = out.get(s) ?? [];
      row.push({ id: e.id, title: e.title });
      out.set(s, row);
    }
  }
  return out;
}

function spineData(d: Data): { nodes: Node3[]; edges: Edge[] } {
  const tests = testsBySpec(d);
  const nodes: Node3[] = [], edges: Edge[] = [];
  for (const e of d.spine) {
    if (isTest(e.id)) continue;
    const n = tests.get(e.id)?.length ?? 0;
    nodes.push([e.id, layerOf(e.id) === "S" && n ? `${e.title} · ${n} test${n === 1 ? "" : "s"}` : e.title, e.slice ?? undefined]);
    for (const p of e.derives_from) edges.push([p, e.id]);
    for (const q of e.depends_on) edges.push([q, e.id, "depends"]);
  }
  for (const m of d.modules.modules) {
    const impl = implOf(m.implements);
    if (!impl.length) continue;
    nodes.push([m.path, `implements ${impl.join(", ")}`, m.slices[0]]);
    for (const s of impl) edges.push([s, m.path]);
  }
  return { nodes, edges };
}

function walk(from: string, next: Map<string, string[]>, out: Set<string>): void {
  const stack = [from];
  while (stack.length) {
    for (const n of next.get(stack.pop() as string) ?? []) {
      if (!out.has(n)) { out.add(n); stack.push(n); }
    }
  }
}

function chainOf(id: string, edges: Edge[]): Set<string> {
  const up = new Map<string, string[]>(), down = new Map<string, string[]>();
  for (const [a, b, k] of edges) {
    if ((k ?? "derives") !== "derives") continue;
    down.set(a, [...(down.get(a) ?? []), b]);
    up.set(b, [...(up.get(b) ?? []), a]);
  }
  const out = new Set([id]);
  walk(id, up, out);
  walk(id, down, out);
  return out;
}

function downFrom(id: string, edges: Edge[]): Set<string> {
  const kids = new Map<string, string[]>();
  for (const [a, b, k] of edges) if (!k || k === "derives") kids.set(a, [...(kids.get(a) ?? []), b]);
  const out = new Set<string>();
  walk(id, kids, out);
  return out;
}

function slicesOf(d: Data): [string, number][] {
  const m = countBy(d.spine.filter((e) => e.slice && "BAS".includes(layerOf(e.id))), (e) => e.slice as string);
  return [...m.entries()].sort(([a], [b]) => a.localeCompare(b));
}

/** The slice's colour as today's page assigns it: sorted names, starting at --slice-2, --slice-1 last. */
function sliceIndex(sorted: string[], s: string | undefined | null): SliceIndex | null {
  if (!s) return null;
  const i = sorted.indexOf(s);
  return i < 0 ? null : (((i % 10) + 1) % 10) as SliceIndex;
}

const unitSource = (d: Data): (Projection & Partial<Cut>) | null => d.units.cut ?? d.units.live ?? null;

function unitLabel(u: Unit | undefined, key: string): string {
  if (!u) return key;
  const files = u.modules.length ? ` + ${u.modules[0]}${u.modules.length > 1 ? ` +${u.modules.length - 1}` : ""}` : "";
  return `${u.anchor}${u.tests ? " tests" : ""}${files}`;
}

function sharedFiles(src: Projection | null): number {
  const n = countBy((src?.units ?? []).flatMap((u) => u.modules), (f) => f);
  return [...n.values()].filter((v) => v > 1).length;
}

type FileRow = { name: string; spec: number; test: number; slices: number; path: string };
type Folder = { name: string; files: FileRow[]; folders: Folder[] };

function treeOf(project: string, d: Data): Folder {
  const root: Folder = { name: `${project}/`, files: [], folders: [] };
  for (const m of [...d.modules.modules].sort((a, b) => a.path.localeCompare(b.path))) {
    const parts = m.path.split("/"), name = parts.pop() as string;
    let at = root;
    for (const p of parts) {
      let next = at.folders.find((f) => f.name === `${p}/`);
      if (next === undefined) { next = { name: `${p}/`, files: [], folders: [] }; at.folders.push(next); }
      at = next;
    }
    at.files.push({ name, path: m.path, spec: implOf(m.implements).length, test: m.implements.filter(isTest).length, slices: m.slices.length });
  }
  return root;
}

const allFiles = (dir: Folder): FileRow[] => [...dir.files, ...dir.folders.flatMap(allFiles)];
const countFiles = (dir: Folder): number => dir.files.length + dir.folders.reduce((a, x) => a + countFiles(x), 0);

function flags(f: FileRow): string[] {
  const test = /^test_/.test(f.name);
  return [
    f.slices > 1 ? `serves ${f.slices} slices` : "",
    !test && f.spec === 0 ? "no spec entries" : "",
    test && f.test === 0 ? "no test entries" : "",
  ].filter(Boolean);
}

function cutDiff(d: Data): [string, string, string][] {
  const live = d.units.live, cut = d.units.cut;
  const liveUnit = new Map((live?.units ?? []).map((u) => [u.key, u] as const));
  const cutUnit = new Map((cut?.units ?? []).map((u) => [u.key, u] as const));
  const waveOf = new Map((live?.waves ?? []).flatMap((w) => w.units.map((k) => [k, w.wave] as const)));
  return (d.units.drift?.changed ?? []).map(({ was, now }) => {
    const change = !was.length ? "new" : !now.length ? "gone" : was.length === 1 && now.length > 1 ? "split" : now.length === 1 && was.length > 1 ? "joined" : "changed";
    const name = now.length ? now.map((k) => unitLabel(liveUnit.get(k), k)).join(", ") : was.map((k) => unitLabel(cutUnit.get(k), k)).join(", ");
    const wave = now.length ? [...new Set(now.map((k) => waveOf.get(k)).filter((w) => w !== undefined))].join(", ") || "—" : "—";
    return [change, name, wave];
  });
}

function shipReady(d: Data, repo: string | null) {
  const cut = d.units.cut, dr = d.units.drift;
  const moved = dr ? dr.changed.length || (dr.edges_changed ? 1 : 0) : 0;
  return { repo: !!repo, cut: !!cut, sound: !!d.gates?.sound, fresh: !!cut && !moved, token: !!d.emission.token, moved: dr?.changed.length ?? 0, units: cut?.units.length ?? 0 };
}

type Horizon = { mode: "more"; waves: number } | { mode: "shipped" } | { mode: "one"; unit: string };

function preflight(d: Data, h: Horizon) {
  const cut = d.units.cut, keys = (cut?.units ?? []).map((u) => u.key), already = d.emission.already ?? {};
  const out = keys.filter((k) => already[k]).length;
  let create = 0, span = 0;
  if (h.mode === "one") create = h.unit && keys.includes(h.unit) && !already[h.unit] ? 1 : 0;
  else if (h.mode === "shipped") create = d.emission.shipped?.create.length ?? 0;
  else {
    const open = (cut?.waves ?? []).map((w) => w.units).filter((w) => w.some((k) => !already[k]));
    create = open.slice(0, h.waves).flat().filter((k) => !already[k]).length;
    span = Math.min(h.waves, open.length);
  }
  return { already: out, create, held: Math.max(0, keys.length - out - create), waves: span };
}

// ---------- small blocks ----------

const VIEW_TITLES: { [view: string]: string } = { spine: "Spine", order: "Order", read: "Read", waves: "Waves", modules: "Modules", queues: "Queues", ship: "Ship" };
const IDEAS: { [view: string]: string } = {
  spine: "Move around the graph and zoom in for names; search or pick an entry to focus its chain.",
  order: "Work units on the wave timeline; cut them here.",
  read: "The corpus, entry by entry, at full width; every entry stays reachable.",
  waves: "Slices by the wave they can be written in.",
  modules: "Fold and unfold folders; click a file to see it on the right.",
  queues: "Jump to Requests or Issues; each list sorts by time, status or id.",
  ship: "Step 1 cut, step 2 ship, on one page.",
};
const WHAT: { [view: string]: string } = {
  spine: "spine entries", order: "work units", read: "entries", waves: "waves", modules: "files", queues: "requests and issues", ship: "the cut preview",
};

type VState = "default" | "empty" | "error" | "partial";
type BlockState = "empty" | "loading" | "error" | "partial";
type StatusItem = { n: string; label: string; tone?: "warn" | "ok" | "down"; link?: string; go?: () => void };

const STATE_LABEL: { [s in BlockState]: string } = { empty: "Empty", loading: "Loading", error: "Couldn't load", partial: "Partial" };

function h2(...children: Child[]): HTMLElement {
  return el("h2", { cls: "h2" }, ...children);
}

function muted(text: string): HTMLElement {
  return el("p", { cls: "muted" }, text);
}

function linkButton(label: string, onClick: () => void, cls = "link"): HTMLElement {
  return el("button", { type: "button", cls, onClick }, label);
}

function tone(t: "warn" | "ok" | "down" | undefined, ...children: Child[]): HTMLElement {
  return el("span", { cls: t ? `tone tone-${t}` : "tone" }, ...children);
}

function keyValue(rows: [string, Child][]): HTMLElement {
  return el("div", { cls: "kv" }, ...rows.map(([k, v]) => el("div", { cls: "kv-row" }, el("span", { cls: "muted" }, k), " ", el("span", {}, v))));
}

function stateBlock(state: BlockState, text: Child[], action: Child = null): HTMLElement {
  return el("div", { cls: `state state-${state}`, data: { block: `state-${state}` } }, el("p", {}, el("strong", {}, STATE_LABEL[state]), " · ", ...text), action);
}

function dataTable(head: string[], rows: Child[][], num: number[] = [], selected = -1): HTMLElement {
  return el("table", { cls: "table" },
    el("thead", {}, el("tr", {}, ...head.map((x, i) => el("th", { cls: num.includes(i) ? "num" : "" }, x)))),
    el("tbody", {}, ...rows.map((r, i) => el("tr", { cls: i === selected ? "picked" : "" },
      ...r.map((c, j) => el("td", { cls: num.includes(j) ? "num" : "" }, c))))));
}

function statusLine(items: StatusItem[], loading: boolean): HTMLElement {
  return el("div", { cls: loading ? "status loading" : "status", data: { block: "status" } },
    ...items.map((x) => el("span", { cls: "status-item" },
      x.tone && !loading ? tone(x.tone) : null,
      el("strong", {}, loading ? "" : x.n), " ", x.label,
      x.link && x.go ? el("span", {}, " · ", linkButton(x.link, x.go)) : null)));
}

const zeroed = (items: StatusItem[]): StatusItem[] => items.map((x) => ({ n: /^\d/.test(x.n) ? "0" : "—", label: x.label }));

/** What a control's record says, drawn beside the control. */
function marks(c: ControlView): HTMLElement {
  const word = (r: ControlRecord): Child[] => {
    switch (r.status) {
      case "waiting": return ["waiting"];
      case "done": return ["done"];
      case "failed": return [r.reason ?? ""];
      case "nc_unavailable": return ["not confirmed"];
      default: return ["not confirmed", " · the earlier press may still land"];
    }
  };
  const said: Child[][] = [
    ...(c.live === null ? [] : [word(c.live)]),
    ...c.earlier.map((): Child[] => ["not confirmed"]),
    ...c.settled.map((): Child[] => ["done"]),
  ];
  return el("span", { cls: "marks" }, ...said.flatMap((w, i) => (i === 0 ? [" ", ...w] : [" · ", ...w])));
}

/** A control's button with its record beside it; disabled exactly when the control is unavailable. */
function control(c: ControlView, label: string, onClick: () => void): HTMLElement {
  return el("span", { cls: "control" }, el("button", { type: "button", disabled: !c.available, onClick }, label), marks(c));
}

// ---------- the context each view draws from ----------

type Ctx = {
  page: Page; local: Local; h: Handlers; project: string; view: string;
  d: Data; failed: string[]; state: VState; error: string; headOnly: boolean; items: Item[];
  narrow: boolean; ctl: (action: string) => ControlView;
  bodyOf: (id: string | undefined) => string | null | undefined;
};

type Drawn = { status?: StatusItem[]; emptyStatus?: StatusItem[]; helper?: Node; rail?: Node; body: Child[] };

function setLocal(c: Ctx, patch: Partial<Local>): void {
  c.h.setLocal({ ...c.local, ...patch });
}

function go(c: Ctx, view: string, filter: string | null = null): void {
  c.h.switchTo({ project: c.project, view, filter });
}

/** The block a state lands in, as today's page draws it. */
function target(c: Ctx, state: VState | "loading", what: string, notes: Partial<{ [s in BlockState]: { text?: Child[]; action?: Child } }>, children: Child[], handles: BlockState[] = ["empty", "loading", "error", "partial"], errorKeeps: Child = null): HTMLElement {
  const st = state !== "default" && handles.includes(state) ? state : null;
  const defaults: { [s in BlockState]: { text: Child[]; action?: Child } } = {
    empty: { text: [`No ${what} yet.`] },
    loading: { text: [`Loading ${what}; labels stay, values fill in as they arrive.`] },
    error: { text: [`${what} could not be loaded: ${c.error}.`], action: el("button", { type: "button", onClick: () => c.h.refresh() }, "Retry") },
    partial: { text: [`Some of the ${what} could not be read: ${c.failed.join(", ")}. What loaded is shown.`] },
  };
  const n = st === null ? null : { ...defaults[st], ...notes[st] };
  return el("section", { cls: "block" },
    st !== null && n !== null ? stateBlock(st, n.text, n.action ?? null) : null,
    ...(st === "empty" ? [] : st === "error" ? [errorKeeps] : children));
}

function plain(state: VState, empty: string, children: Child[]): Child[] {
  return state === "empty" || state === "error" ? [muted(empty)] : children;
}

function helperPanel(state: VState, title: Child, children: Child[], explains = false): HTMLElement {
  const blank = !explains && (state === "empty" || state === "error");
  return el("section", { cls: "helper", data: { block: "helper" } },
    h2(blank ? "Nothing selected" : title),
    ...(blank ? [muted(state === "error" ? "Nothing to show: the data behind this panel could not be loaded." : "Nothing is selected: this project has no data for this view yet.")] : children));
}

function bodyText(text: string | null | undefined): HTMLElement {
  if (text === undefined) return muted("Loading the body…");
  if (text === null) return muted("The body could not be loaded.");
  return text.trim() ? el("p", { cls: "body" }, text) : muted("no body yet");
}

function viewState(c: { d: Data; failed: string[]; spineFailed: boolean }, empty: boolean): VState {
  if (c.spineFailed) return "error";
  if (empty) return "empty";
  if (c.failed.length) return "partial";
  return "default";
}

// ---------- Spine ----------

const EDGE_KINDS: ["derives" | "depends", string][] = [["derives", "derives from"], ["depends", "depends on"]];

function spine(c: Ctx): Drawn {
  const { d, local, state } = c;
  const graph = spineData(d);
  const focus = c.page.choice.filter !== null && graph.nodes.some(([id]) => id === c.page.choice.filter) ? c.page.choice.filter : undefined;
  const titles = new Map(d.spine.map((e) => [e.id, e.title] as const));
  const sliceOf = new Map(graph.nodes.map(([id, , s]) => [id, s] as const));
  const testsOf = testsBySpec(d);
  const allTests = d.spine.filter((e) => isTest(e.id));
  const linked = focus ? chainOf(focus, graph.edges) : new Set<string>();
  const down = focus ? downFrom(focus, graph.edges) : new Set<string>();
  const tests = [...linked].filter((id) => layerOf(id) === "S").flatMap((s) => (testsOf.get(s) ?? []).map((t) => ({ ...t, verifies: s })));
  const byLayer = GRAPH_LAYERS.map(([k, n]) => [n, [...linked].filter((id) => layerOf(id) === k)] as const).filter(([, ids]) => ids.length);
  const linkedText = byLayer.map(([n, ids]) => `${ids.length} ${n}`).join(", ") || "nothing";
  const downSpec = focus ? [...down, focus].filter((id) => layerOf(id) === "S") : [];
  const downFiles = [...down].filter((id) => layerOf(id) === "M");
  const blastTests = downSpec.reduce((n, s) => n + (testsOf.get(s)?.length ?? 0), 0);
  const test = local.test !== null && tests.some((t) => t.id === local.test) ? local.test : undefined;
  const sel = tests.find((t) => t.id === test);
  const layerText = (id: string): string => `${LAYER_NAME[layerOf(id)]} · slice ${sliceOf.get(id) ?? (layerOf(id) === "I" ? "none (intent is not sliced)" : "none")}`;
  const modRow = focus && layerOf(focus) === "M" ? d.modules.modules.find((m) => m.path === focus) : undefined;
  const counts = countBy(d.spine, (e) => layerOf(e.id));
  const pending = d.requests.filter((r) => r.status === "pending").length;
  const moved = d.units.drift?.changed.length ?? 0;
  const status: StatusItem[] = [
    ...GRAPH_LAYERS.slice(0, 4).map(([k, n]) => ({ n: String(counts.get(k) ?? 0), label: n })),
    { n: String(allTests.length), label: `tests · ${plural(d.modules.untested.length, "spec entry", "spec entries")} untested` },
    d.gates ? { n: d.gates.sound ? "sound" : "unsound", label: "graph", tone: d.gates.sound ? "ok" as const : "down" as const } : { n: "—", label: "graph: gates not read" },
    d.units.cut
      ? { n: String(moved), label: `units changed since cut ${d.units.cut.seq}`, tone: moved ? "warn" as const : undefined, link: moved ? "cut and ship" : undefined, go: () => go(c, "ship") }
      : { n: "0", label: "cuts taken", link: "cut and ship", go: () => go(c, "ship") },
    { n: String(pending), label: pending === 1 ? "request waiting" : "requests waiting", tone: pending ? "warn" as const : undefined, link: pending ? "open" : undefined, go: () => { setLocal(c, { list: "requests" }); go(c, "queues"); } },
  ];
  const sorted = slicesOf(d).map(([s]) => s);
  const specState: Child[][] = slicesOf(d).map(([s]) => {
    const inSlice = d.spine.filter((e) => e.slice === s), n = (k: string) => inSlice.filter((e) => layerOf(e.id) === k).length;
    const spec = inSlice.filter((e) => layerOf(e.id) === "S"), tested = spec.filter((e) => testsOf.has(e.id)).length;
    return [s, String(n("B")), String(n("A")), String(spec.length), spec.length ? `${tested} of ${spec.length}` : "none"];
  });
  const edges = local.edges;
  const toggles = el("div", { cls: "edges", data: { block: "edges" } }, el("span", {}, "Edges:"), " ",
    ...EDGE_KINDS.map(([k, n]) => el("button", {
      type: "button", cls: edges.includes(k) ? "toggle on" : "toggle",
      onClick: () => setLocal(c, { edges: edges.includes(k) ? edges.filter((x) => x !== k) : [...edges, k] }),
    }, n)));
  const parentsOf = (id: string, kind: "derives" | "depends"): string[] => graph.edges.filter(([, b, k]) => b === id && (k ?? "derives") === kind).map(([a]) => a);
  const columns = el("div", { cls: "graph" }, ...GRAPH_LAYERS.map(([k, n]) => {
    const ids = graph.nodes.filter(([id]) => layerOf(id) === k);
    return el("div", { cls: "graph-layer" }, el("h3", {}, `${n} · ${ids.length}`),
      el("ul", {}, ...ids.map(([id, title, slice]) => el("li", { cls: id === focus ? "focus" : linked.has(id) ? "linked" : "" },
        el("button", { type: "button", cls: "node", slice: sliceIndex(sorted, slice), onClick: () => go(c, "spine", id) }, id, " · ", title),
        !slice && layerOf(id) !== "I" ? el("small", {}, " slice: none") : null,
        ...edges.map((kind) => {
          const from = parentsOf(id, kind);
          return from.length ? el("small", {}, ` · ${kind === "derives" ? "derives from" : "depends on"} ${from.join(", ")}`) : null;
        })))));
  }));
  const testsBlock = el("div", { cls: "tests", data: { block: "tests" } },
    h2(`Tests of the linked spec entries · ${tests.length}`),
    tests.length
      ? dataTable(["Test", "Verifies", "Title"], tests.map((t) => [linkButton(t.id, () => setLocal(c, { test: t.id })), t.verifies, t.title]), [], tests.findIndex((t) => t.id === test))
      : muted(focus ? `No test verifies the spec entries linked to ${focus}.` : "Pick an entry on the graph to list the tests of its chain."));
  const helper = helperPanel(state, focus ? `${focus} · ${titles.get(focus) ?? "module"}` : "Nothing selected", [
    focus
      ? el("div", {},
        keyValue([["layer", layerText(focus)], ["linked", linkedText], ["blast radius", `${downSpec.length} spec entries, ${downFiles.length} files, ${blastTests} tests`]]),
        ...(modRow
          ? [el("h3", {}, "Implements"), el("p", {}, modRow.implements.join(", ") || "nothing"), linkButton("Open in Modules", () => { setLocal(c, { file: focus }); go(c, "modules"); })]
          : [el("h3", {}, "Body"), bodyText(c.bodyOf(focus)), linkButton("Open in Read", () => { setLocal(c, { find: focus }); go(c, "read", layerOf(focus)); })]),
        sel
          ? el("div", {}, el("h3", {}, `${sel.id} · ${sel.title}`), bodyText(c.bodyOf(sel.id)), el("small", {}, `verifies ${sel.verifies}`))
          : muted("Click a test under the graph to inspect it here."))
      : muted("Click an entry on the graph, or search its id, to see its chain, body and blast radius here."),
  ]);
  return {
    status,
    emptyStatus: [...GRAPH_LAYERS.slice(0, 4).map(([, n]) => ({ n: "0", label: n })), { n: "0", label: "tests" }, { n: "0", label: "cuts taken" }],
    helper,
    body: [
      target(c, state, "spine entries", {
        empty: { text: [`The spec has no entries yet. Layers: ${GRAPH_LAYERS.slice(0, 4).map(([, n]) => n).join(", ")}, and tests beside them.`], action: linkButton("Open Queues", () => go(c, "queues")) },
        partial: { text: [`Entries with no slice are marked "slice: none". Not read: ${c.failed.join(", ")}.`] },
      }, [el("div", { cls: "graph-block" }, toggles, columns), testsBlock]),
      el("section", { cls: "block", data: { block: "state" } },
        h2("Spec state · how far each slice has reached"),
        ...plain(state, "No slices yet: nothing has been drafted.", [
          specState.length ? dataTable(["Slice", "B", "A", "S", "S tested"], specState, [1, 2, 3]) : muted("No slices yet: entries exist but none is sliced."),
        ])),
    ],
  };
}

// ---------- Order ----------

function order(c: Ctx): Drawn {
  const { d, state } = c;
  const src = unitSource(d), units = src?.units ?? [];
  const byKey = new Map(units.map((u) => [u.key, u] as const));
  const picked = c.page.choice.filter;
  const unit = picked !== null && byKey.has(picked) ? picked : units[0]?.key;
  const u = unit ? byKey.get(unit) : undefined;
  const waveOf = new Map((src?.waves ?? []).flatMap((w) => w.units.map((k) => [k, w.wave] as const)));
  const waitsOn = unit ? src?.edges[unit] ?? [] : [];
  const testsOf = testsBySpec(d);
  const titles = new Map(d.spine.map((e) => [e.id, e.title] as const));
  const mods = new Map(d.modules.modules.map((m) => [m.path, m] as const));
  const unitTests = u ? (u.tests ? u.entries.map((id) => ({ id, title: titles.get(id) ?? "" })) : u.entries.flatMap((id) => testsOf.get(id) ?? [])) : [];
  const noModules = !d.modules.modules.length;
  const recutOff = noModules ? "no modules declared" : undefined;
  const moved = d.units.drift?.changed.length ?? 0;
  const cutLine: Child[] = d.units.cut
    ? [el("span", {}, moved ? `${plural(moved, "unit")} changed since cut ${d.units.cut.seq}` : "matches the graph"), " ", el("span", { cls: "muted" }, `last cut: cut ${d.units.cut.seq}, ${when(d.units.cut.at)}`)]
    : [units.length ? el("span", { cls: "muted" }, "No cut taken: showing the live projection. Cutting is a person's decision; nothing here has been handed out.") : el("span", {}, "No cut yet: no modules are declared.")];
  const cutBlock = el("div", { cls: "cut", data: { block: "cut" } },
    !c.narrow ? cutControl(c, "order", d.units.cut ? "Re-cut work units" : "Cut work units") : null,
    recutOff && !c.narrow ? el("span", { cls: "muted" }, ` Cutting is off: ${recutOff}.`) : null,
    " ", ...cutLine);
  const helper = helperPanel(state, unitLabel(u, unit ?? ""), u ? [el("div", {},
    keyValue([
      ["wave", String(waveOf.get(u.key) ?? "—")],
      ["waits on", waitsOn.length ? waitsOn.map((k) => unitLabel(byKey.get(k), k)).join(", ") : "nothing: buildable now"],
      ["slices", u.slices.join(", ") || "none"], ["write set", u.modules.join(", ") || "none"],
    ]),
    el("div", {},
      el("h3", {}, u.tests ? "Tests" : "Implements"),
      el("p", {}, `${u.anchor} · ${titles.get(u.anchor) ?? "spec entry"}`),
      u.entries.length > 1 ? el("p", { cls: "muted" }, `with ${u.entries.filter((e) => e !== u.anchor).join(", ")}`) : null,
      bodyText(c.bodyOf(u.anchor)),
      linkButton(`Open ${u.anchor} in Read`, () => { setLocal(c, { find: u.anchor }); go(c, "read", "S"); })),
    el("div", {},
      el("h3", {}, u.modules.length === 1 ? "Module" : "Modules"),
      u.modules.length
        ? el("ul", {}, ...u.modules.map((f) => {
          const m = mods.get(f), spec = m ? m.implements.filter((i) => !isTest(i)).length : 0, t = m ? m.implements.filter(isTest).length : 0;
          return el("li", {}, f, " ", el("span", { cls: "muted" }, `· ${m ? `${spec} spec · ${t} ${t === 1 ? "test" : "tests"}` : "not declared"}`));
        }))
        : muted("No files: nothing can be handed out for this unit."),
      u.modules[0] ? linkButton("Open in Modules", () => { setLocal(c, { file: u.modules[0] }); go(c, "modules"); }) : null),
    !u.tests ? el("div", {},
      el("h3", {}, `Tests · ${unitTests.length}`),
      unitTests.length ? el("ul", {}, ...unitTests.map((t) => el("li", {}, `${t.id} · ${t.title}`))) : muted(`No test entries verify ${u.anchor} yet.`)) : null,
  )] : []);
  const timeline = el("div", { cls: "timeline", data: { variant: "units" } }, ...(src?.waves ?? []).map((w) => el("div", { cls: "wave" },
    el("h3", {}, `Wave ${w.wave} · ${plural(w.units.length, "unit")}`),
    el("div", { cls: "cards" }, ...w.units.map((k) => {
      const after = src?.edges[k] ?? [];
      const sub = `waits on ${after.length ? plural(after.length, "unit") : "nothing"}${(src?.overlap?.[k] ?? []).length ? " · shares files" : ""}`;
      return el("button", { type: "button", cls: k === unit ? "card picked" : "card", onClick: () => go(c, "order", k) },
        el("span", {}, unitLabel(byKey.get(k), k)), " ", el("span", { cls: "muted" }, sub));
    })))));
  return {
    status: [
      { n: String(units.length), label: d.units.cut ? `units in cut ${d.units.cut.seq}` : "units, live (no cut taken)" },
      ...(d.units.cut ? [{ n: String(moved), label: `units changed since cut ${d.units.cut.seq}`, tone: moved ? "warn" as const : undefined }] : []),
      { n: String(src?.waves.length ?? 0), label: "waves" }, { n: String(sharedFiles(src)), label: "shared files" },
    ],
    emptyStatus: [{ n: "0", label: "work units" }, { n: "0", label: "waves" }, { n: "0", label: "shared files" }],
    helper,
    body: [
      cutBlock,
      target(c, state, "work units", {
        empty: { text: ["No work units yet: a work unit is one spec entry and the files implementing it, so they appear once modules are declared."], action: linkButton("Open Modules", () => go(c, "modules")) },
        partial: { text: [`A unit with no test entries says so in its panel. Not read: ${c.failed.join(", ")}.`] },
      }, [timeline]),
    ],
  };
}

/** The one (project, cut_units) control, wherever it is drawn; screen names the view drawing it. */
function cutControl(c: Ctx, screen: string, label: string): HTMLElement {
  const ctl = c.ctl("cut_units");
  const keys = (c.d.units.live?.units ?? []).map((u) => u.key);
  return control(ctl, label, () => c.h.press("cut_units", screen, { kind: "units", keys }, { note: "", actor: "dashboard" }));
}

// ---------- Read ----------

type Reviewed = { id: string; title: string; body: string; slice: string | null; derives_from: string[] };

function layerEntries(screen: Screen): { entries: Reviewed[]; failed: string | null } {
  if (screen.status !== "shown") return { entries: [], failed: null };
  const reads = [...Object.values(fieldsOf(screen.head)), ...itemsOf(screen.head).map((i) => i.read)];
  const entries: Reviewed[] = [];
  let failed: string | null = null;
  for (const r of reads) {
    if (!okRead(r)) { failed ??= reasonOf(r, "the layer read"); continue; }
    for (const e of list<Reviewed>(obj(r.body).entries)) entries.push({ ...e, derives_from: e.derives_from ?? [], slice: e.slice ?? null });
  }
  return { entries, failed };
}

function readView(c: Ctx, screen: Screen): Drawn {
  const layer = c.page.choice.filter !== null && (LAYERS as readonly string[]).includes(c.page.choice.filter) ? c.page.choice.filter : "B";
  const { entries, failed } = layerEntries(screen);
  const state: VState = failed !== null && !entries.length ? "error" : !entries.length ? "empty" : failed !== null ? "partial" : "default";
  const needle = c.local.find.trim().toLowerCase();
  const groups = new Map<string, Reviewed[]>();
  for (const e of entries) {
    const g = e.slice ?? (layer === "I" ? "intent" : "no slice");
    groups.set(g, [...(groups.get(g) ?? []), e]);
  }
  const shown = [...groups.entries()].sort(([a], [b]) => a.localeCompare(b)).map(([g, es]) => ({
    slice: g, total: es.length, entries: es.filter((e) => !needle || `${e.id} ${e.title} ${e.body}`.toLowerCase().includes(needle)),
  }));
  const jumped = c.local.jump !== null && shown.some((g) => g.slice === c.local.jump) ? c.local.jump : null;
  const LN = LAYER_NAME;
  const rail = el("div", { cls: "outline", data: { block: "outline" } }, shown.length
    ? sliceList(`Outline · ${LN[layer]}`, shown.map((g) => [g.slice, g.total]), (s) => setLocal(c, { jump: s }), jumped)
    : muted("No slices in this layer yet."));
  const filter = el("div", { cls: "filter", data: { block: "filter" } },
    el("input", { type: "text", value: c.local.find, title: "Find in corpus", onChange: (v) => setLocal(c, { find: v }) }), " ",
    ...LAYERS.map((k) => el("button", { type: "button", cls: k === layer ? "toggle on" : "toggle", title: LN[k], onClick: () => go(c, "read", k) }, k)),
    " ", el("span", { cls: "muted" }, `${entries.length} entries · ${LN[layer]}`));
  const err = { ...c, error: failed ?? "" };
  return {
    rail,
    body: [
      filter,
      target(err, state, "entries", {
        empty: { text: [`No entries in the ${LN[layer]} layer yet.`], action: el("button", { type: "button", onClick: () => go(c, "read", layer === "B" ? "I" : "B") }, `Show ${layer === "B" ? "intent" : "behaviour"}`) },
        partial: { text: [`The ${LN[layer]} layer could not be read in full (${failed ?? ""}); what loaded stays readable.`] },
        error: { text: [`The ${LN[layer]} layer could not be read (${failed ?? ""}); nothing to show yet.`] },
      }, shown.map((g) => el("section", { cls: g.slice === jumped ? "slice picked" : "slice", data: { slice: g.slice } },
        h2(`${g.slice} · ${plural(g.total, `${LN[layer]} entry`, `${LN[layer]} entries`)}`),
        ...g.entries.map((e) => el("div", { cls: "entry" },
          el("h3", {}, `${e.id} · ${e.title}`),
          e.body ? el("p", {}, e.body) : muted("no body yet"),
          el("small", {}, `${e.derives_from.length ? `derives from ${e.derives_from.join(", ")}` : "derives from nothing"} · slice ${e.slice ?? "none"}`))),
        g.entries.length ? null : muted(`No entry in ${g.slice} matches "${c.local.find}".`)))),
    ],
  };
}

// ---------- Waves ----------

function waves(c: Ctx): Drawn {
  const { d, state } = c;
  const info = new Map(d.slices.map((x) => [x.slice, x] as const));
  const insightsMissing = c.failed.includes("insights");
  return {
    helper: helperPanel(state, "About Waves", [el("p", {}, "The writing order, from slice dependencies the unit projects from entry edges. Build order is in ", linkButton("Order", () => go(c, "order")), ".")], true),
    body: [target(c, state, "waves", {
      empty: { text: ["No slices yet, so there are no writing waves."], action: linkButton("Open Spine", () => go(c, "spine")) },
      partial: { text: [insightsMissing ? "Slice sizes and cohesion could not be read; each card marks them pending." : `Not read: ${c.failed.join(", ")}.`] },
    }, [el("div", { cls: "timeline", data: { variant: "slices" } }, ...d.waves.map((w) => el("div", { cls: "wave" },
      el("h3", {}, `Wave ${w.wave}`),
      el("div", { cls: "cards" }, ...w.slices.map((name) => {
        const x = info.get(name);
        const sub = x ? `${x.size} entries · after ${x.depends_on.join(", ") || "nothing"} · ${x.cohesion == null ? "cohesion n/a" : `cohesion ${x.cohesion.toFixed(2)}`}` : "size and cohesion pending";
        return el("button", { type: "button", cls: "card", onClick: () => { setLocal(c, { jump: name }); go(c, "read"); } }, el("span", {}, name), " ", el("span", { cls: "muted" }, sub));
      })))))])],
  };
}

// ---------- Modules ----------

function modules(c: Ctx): Drawn {
  const { d, state, local } = c;
  const tree = treeOf(c.project, d);
  const rows = allFiles(tree);
  const file = local.file !== null && d.modules.modules.some((m) => m.path === local.file) ? local.file : d.modules.modules[0]?.path;
  const m = d.modules.modules.find((x) => x.path === file), row = rows.find((r) => r.path === file);
  const spec = m ? m.implements.filter((i) => !isTest(i)) : [], tests = m ? m.implements.filter(isTest) : [];
  const specs = d.spine.filter((e) => layerOf(e.id) === "S").map((e) => e.id);
  const claimed = new Set(d.modules.modules.flatMap((x) => x.implements));
  const group = (folder: Folder, depth: number): HTMLElement => {
    const closed = local.fold.includes(folder.name);
    return el("div", { cls: `folder depth-${Math.min(depth, 2)}` },
      el("button", { type: "button", cls: "fold", onClick: () => setLocal(c, { fold: closed ? local.fold.filter((f) => f !== folder.name) : [...local.fold, folder.name] }) },
        closed ? "▸ " : "▾ ", depth > 0 ? el("span", { cls: "muted" }, "subfolder ") : null, folder.name, " ",
        el("span", { cls: "muted" }, `${folder.files.length} ${folder.files.length === 1 ? "file" : "files"}${folder.folders.length ? " + subfolders" : ""}`)),
      ...(closed ? [] : [
        ...folder.folders.map((f) => group(f, depth + 1)),
        el("ul", {}, ...folder.files.map((f) => el("li", { cls: f.path === file ? "picked" : "" },
          el("button", { type: "button", cls: "link", onClick: () => setLocal(c, { file: f.path }) }, f.name), " ",
          el("span", { cls: "muted" }, `${f.spec} spec · ${f.test} ${f.test === 1 ? "test" : "tests"}`),
          ...flags(f).map((x) => el("span", { cls: "badge" }, " ", x))))),
      ]));
  };
  return {
    status: [{ n: String(rows.length), label: "files" }, { n: `${specs.filter((s) => claimed.has(s)).length} / ${specs.length}`, label: "spec entries claimed" },
      { n: String(d.modules.untested.length), label: "spec entries with no test" }, { n: String(rows.filter((r) => r.slices > 1).length), label: "files serving several slices" }],
    helper: helperPanel(state, file ?? "Nothing selected", m && row ? [keyValue([
      ["slices", m.slices.join(", ") || "none"],
      ["spec entries", spec.length ? el("span", {}, ...spec.map((s) => el("span", {}, linkButton(s, () => go(c, "spine", s)), " "))) : "none"],
      ["test entries", tests.length ? tests.join(" ") : "none"],
      ["covered by", m.covered_by.length ? m.covered_by.join(", ") : "none"],
      ["flags", flags(row).length ? flags(row).join(", ") : "none"],
    ])] : []),
    body: [target(c, state, "files", {
      empty: { text: ["No files declared yet: a module is declared with the spec entries it implements."], action: el("button", { type: "button", onClick: () => c.h.refresh() }, "Refresh") },
    }, [h2(`Files · ${countFiles(tree)} `, el("span", { cls: "muted" }, "· click a folder to fold it")), group(tree, 0)])],
  };
}

// ---------- Queues ----------

const UNDECIDED = ["pending", "open", "escalated"];

function sortedBy<T extends { id: string; status: string; at: number }>(xs: T[], s: Local["sort"]): T[] {
  return [...xs].sort((a, b) => s === "newest" ? (b.at ?? 0) - (a.at ?? 0)
    : s === "undecided" ? Number(!UNDECIDED.includes(a.status)) - Number(!UNDECIDED.includes(b.status)) || (b.at ?? 0) - (a.at ?? 0)
      : a.id.localeCompare(b.id, undefined, { numeric: true }));
}

function queues(c: Ctx): Drawn {
  const { d, state, local, project } = c;
  const sort = local.sort;
  const reqs = sortedBy(d.requests, sort), iss = sortedBy(d.issues, sort);
  const req = local.request !== null && d.requests.some((x) => x.id === local.request) ? local.request : reqs[0]?.id;
  const r = d.requests.find((x) => x.id === req);
  const pending = d.requests.filter((x) => x.status === "pending").length, open = d.issues.filter((x) => UNDECIDED.includes(x.status)).length;
  const byStatus = [...countBy(d.requests, (x) => x.status).entries()];
  const prop = d.proposal, score = prop?.score;
  const proposalBlock = el("div", { cls: "proposal", data: { block: "proposal" } });
  if (!prop) {
    mount(proposalBlock, muted("No slicing proposal is waiting."));
  } else {
    const mapping: ProposalMapping = prop.proposal;
    const noteOpen = rejecting !== null && rejecting.project === project;
    const ratify = c.narrow ? null : c.ctl("ratify");
    const reject = c.narrow ? null : c.ctl("reject");
    const noteField = el("input", { type: "text", value: noteOpen && rejecting !== null ? rejecting.note : "", title: "Why is this cut wrong?", onChange: (v) => { if (rejecting !== null) rejecting = { project, note: v }; } }) as HTMLInputElement;
    const actions = ratify !== null && reject !== null ? el("span", { cls: "actions" },
      control(ratify, "Ratify: create these slices", () => c.h.press("ratify", "queues", { kind: "proposal", proposal: proposalTarget(mapping, null) }, { actor: "dashboard" })),
      " ",
      el("span", { cls: "control" }, el("button", { type: "button", disabled: !reject.available, onClick: () => { rejecting = { project, note: "" }; c.h.changed(); } }, "Reject with note"), marks(reject))) : null;
    mount(proposalBlock,
      el("div", { cls: "callout" },
        el("div", {},
          tone("warn", el("strong", {}, "A slicing proposal is waiting on you")), ` · ${plural(Object.keys(mapping).length, "slice")}`,
          score ? ` · ${score.legal === false ? "the gates would refuse this cut" : "passes every gate"} · ${plural(score.waves?.length ?? 0, "wave")} · ${score.unassigned?.length ?? 0} unassigned` : " · not scored",
          el("p", { cls: "muted" }, `${Object.entries(mapping).map(([n, ids]) => `${n} (${ids.length})`).join(", ")}. Slices split and never merge, so ratifying is close to one-way.`),
          prop.note ? el("p", { cls: "body" }, prop.note) : null),
        actions),
      noteOpen && reject !== null ? el("div", { cls: "reject" },
        el("label", {}, "Why is this cut wrong? (required: the next slicing session reads it)"), " ",
        noteField,
        el("span", {},
          el("button", { type: "button", disabled: !reject.available, onClick: () => {
            const note = noteField.value.trim();
            if (!note) return;
            rejecting = null;
            c.h.press("reject", "queues", { kind: "proposal", proposal: proposalTarget(mapping, note) }, { note, actor: "dashboard" });
            c.h.changed();
          } }, "Confirm rejection"), " ",
          el("button", { type: "button", onClick: () => { rejecting = null; c.h.changed(); } }, "Cancel"))) : null);
  }
  const requests = el("div", {},
    h2(`Requests · ${pending} pending`),
    reqs.length
      ? dataTable(["Id", "Type", "Title", "Status", "At"], reqs.map((x) => [linkButton(x.id, () => setLocal(c, { request: x.id })), x.type, x.title, tone(x.status === "pending" ? "warn" : undefined, x.status), when(x.at)]), [], reqs.findIndex((x) => x.id === req))
      : muted("No pending requests: nothing in the queue."));
  const issues = el("div", {},
    h2(`Issues · ${open} open`),
    iss.length
      ? dataTable(["Id", "Target", "Slice", "Kind", "Claim", "Status"], iss.map((x) => [x.id, linkButton(x.target, () => go(c, "spine", x.target)), x.target_slice ?? "none", x.kind, x.claim, tone(UNDECIDED.includes(x.status) ? "warn" : undefined, x.status)]))
      : muted("No open issues: none raised."));
  const switcher = el("div", { cls: "switcher" },
    el("button", { type: "button", cls: local.list === "requests" ? "toggle on" : "toggle", onClick: () => setLocal(c, { list: "requests" }) }, `Requests ${d.requests.length}`), " ",
    el("button", { type: "button", cls: local.list === "issues" ? "toggle on" : "toggle", onClick: () => setLocal(c, { list: "issues" }) }, `Issues ${d.issues.length} · ${open} open`), " ",
    el("span", { cls: "muted" }, "sort:"), " ",
    ...([["newest", "newest"], ["undecided", "undecided first"], ["id", "id"]] as [Local["sort"], string][]).map(([k, n]) =>
      el("button", { type: "button", cls: sort === k ? "toggle on" : "toggle", onClick: () => setLocal(c, { sort: k }) }, n)));
  return {
    status: [...(byStatus.length ? byStatus.map(([k, n]) => ({ n: String(n), label: k, tone: k === "pending" ? "warn" as const : undefined })) : [{ n: "0", label: "requests" }]),
      { n: String(open), label: "open issues", link: "show", go: () => setLocal(c, { list: "issues" }) }, ...(prop ? [{ n: "1", label: "slicing proposal waiting", tone: "warn" as const }] : [])],
    helper: helperPanel(state, r ? r.id : "Nothing selected", [r
      ? el("div", {}, keyValue([["type", r.type], ["status", tone(r.status === "pending" ? "warn" : undefined, r.status)], ["received", when(r.at)]]),
        el("p", {}, el("strong", {}, r.title)), r.body ? el("p", { cls: "body" }, r.body) : null)
      : muted("No request to show.")]),
    body: [
      proposalBlock,
      target(c, state, "requests and issues", {
        empty: { text: ["No pending requests. No open issues."], action: el("button", { type: "button", onClick: () => c.h.refresh() }, "Refresh") },
        partial: { text: [`An issue with no target slice shows the slice as none. Not read: ${c.failed.join(", ")}.`] },
      }, [el("div", { cls: "surface" }, switcher, local.list === "issues" ? issues : requests)]),
    ],
  };
}

// ---------- Ship ----------

const HORIZONS: [NonNullable<Local["horizon"]>, string][] = [["next1", "next wave"], ["next2", "next 2 waves"], ["next3", "next 3 waves"], ["next5", "next 5 waves"], ["shipped", "shipped so far"], ["unit", "one unit"]];
const split = (v: string): string[] => v.split(",").map((x) => x.trim()).filter(Boolean);

function stringList(v: unknown): string[] | null {
  return Array.isArray(v) && v.every((x) => typeof x === "string") ? (v as string[]) : null;
}

/** The token check's answer, read as today's page reads it. */
function checkOf(result: NetResult, project: string): { ok: boolean; reason: string; repo: string | null; login: string | null } {
  const path = checkRequest(project).path;
  if (result.kind !== "answer") return { ok: false, reason: `the check could not be made (${path}: the unit could not be reached)`, repo: null, login: null };
  const b = obj(result.body);
  const passing = result.status >= 200 && result.status < 300 && b.ok === true;
  const said = typeof b.reason === "string" && b.reason ? b.reason : typeof b.error === "string" ? b.error : null;
  const reason = result.status >= 200 && result.status < 300 ? said ?? "" : said ?? `the check could not be made (${path} answered ${result.status})`;
  return { ok: passing, reason, repo: typeof b.repo === "string" ? b.repo : null, login: typeof obj(b.identity).login === "string" ? obj(b.identity).login as string : null };
}

function ship(c: Ctx): Drawn {
  const { d, state, local, project, h } = c;
  const cutUnits = d.units.cut?.units ?? [];
  const run = shownRun(c.page);
  const running = run !== null || !!d.emission.running;
  const repoCtl = c.narrow ? null : c.ctl("set_repo");
  const labelsCtl = c.narrow ? null : c.ctl("set_labels");
  const delegationCtl = c.narrow ? null : c.ctl("set_delegation");
  const emitCtl = c.narrow ? null : c.ctl("emit_tickets");
  const repo = repoCtl !== null && repoCtl.value !== undefined ? (repoCtl.value as string | null) : d.repo;
  const labelValue = obj(labelsCtl?.value);
  const labels = labelsCtl !== null && labelsCtl.value !== undefined ? stringList(labelValue.labels) ?? d.labels : d.labels;
  const pickup = labelsCtl !== null && labelsCtl.value !== undefined && "pickup" in labelValue ? stringList(labelValue.pickup) ?? d.pickup : d.pickup;
  const delegation = delegationCtl !== null && delegationCtl.value !== undefined ? delegationCtl.value === true : d.delegation;
  const ready = shipReady(d, repo);
  const horizonKey = local.horizon ?? (Object.keys(d.emission.already ?? {}).length ? "shipped" : "next1");
  const horizon: Horizon = horizonKey === "shipped" ? { mode: "shipped" }
    : horizonKey === "unit" ? { mode: "one", unit: local.unit || cutUnits[0]?.key || "" }
      : { mode: "more", waves: Number(horizonKey.slice(4)) };
  const pf = preflight(d, horizon);
  const shipOff = running ? undefined : !ready.token ? "No GitHub token set" : !ready.repo ? "Ship · set a repository first" : !ready.cut ? "Ship · take the first cut" : !ready.sound ? "Ship · the graph is unsound" : !ready.fresh ? "Ship · take the new cut first" : !pf.create ? "Ship · nothing to create" : undefined;
  const draft = (field: string, stored: string): string => drafts.get(`${project}|${field}`) ?? stored;
  const keep = (field: string) => (v: string) => { drafts.set(`${project}|${field}`, v); };
  const drop = (field: string) => { drafts.delete(`${project}|${field}`); };
  const repoInput = el("input", { type: "text", value: draft("repo", repo ?? ""), title: "owner/name", onChange: keep("repo") }) as HTMLInputElement;
  const labelsInput = el("input", { type: "text", value: draft("labels", labels.join(", ")), title: "team:core, area:spec", onChange: keep("labels") }) as HTMLInputElement;
  const pickupInput = el("input", { type: "text", value: draft("pickup", pickup.join(", ")), title: "labels the consumer adds on pickup", onChange: keep("pickup") }) as HTMLInputElement;
  const held = heldCheck();
  const checking = held !== null && held.status === "checking";
  const answered = held !== null && held.status === "answered" && held.project === project ? held : null;
  const check = answered === null ? null : checkOf(answered.result, project);
  const confirming = answered !== null && check !== null && check.ok && closedCheck !== answered.n;
  const flash = check !== null && !check.ok ? el("p", { cls: "flash", data: { flash: "refused" } }, tone("down", "Refused"), ` · Not shipped: ${check.reason}`) : null;
  const settings: Child[] = [];
  if (repoCtl !== null && labelsCtl !== null && delegationCtl !== null) {
    const box = el("input", {
      type: "checkbox", checked: delegation, disabled: !delegationCtl.available,
      onChange: () => { const want = box.checked; h.press("set_delegation", "ship", { kind: "value", value: want }, { enabled: want, actor: "dashboard" }); },
    }) as HTMLInputElement;
    const horizonSelect = el("select", { onChange: (v) => setLocal(c, { horizon: v as Local["horizon"] }) },
      ...HORIZONS.map(([k, n]) => el("option", { value: k, selected: k === horizonKey }, n)));
    settings.push(el("div", { cls: "settings" },
      el("div", {}, el("label", {}, "Repo"), " ", repoInput, " ", control(repoCtl, "Save", () => {
        const want = repoInput.value.trim() || null;
        drop("repo");
        h.press("set_repo", "ship", { kind: "value", value: want }, { repo: want, actor: "dashboard" });
      })),
      el("div", {}, el("label", {}, "Labels"), " ", labelsInput, " ", control(labelsCtl, "Save", () => {
        const want = split(labelsInput.value);
        drop("labels");
        h.press("set_labels", "ship", { kind: "value", value: { labels: want } }, { labels: want, actor: "dashboard" });
      })),
      el("div", {}, el("label", {}, "Pickup labels"), " ", pickupInput, " ", control(labelsCtl, "Save", () => {
        const want = split(pickupInput.value);
        drop("pickup");
        h.press("set_labels", "ship", { kind: "value", value: { labels, pickup: want } }, { labels, pickup: want, actor: "dashboard" });
      })),
      el("div", {}, el("label", {}, "Horizon"), " ", horizonSelect),
      horizon.mode === "one" ? el("div", {}, el("label", {}, "Unit"), " ", el("select", { onChange: (v) => setLocal(c, { unit: v }) },
        ...cutUnits.map((u) => el("option", { value: u.key, selected: u.key === horizon.unit }, unitLabel(u, u.key))))) : null,
      el("div", {}, box, " ", el("label", {}, "Delegate to agents (S/T repairs of shipped units, every gate green)"), marks(delegationCtl))));
  }
  settings.push(el("p", { cls: "muted phone" }, `${repo ?? "no repository"} · ${HORIZONS.find(([k]) => k === horizonKey)?.[1] ?? ""}`), flash);
  const login = d.emission.identity?.login;
  const shipBody = (): unknown => {
    const body: { [key: string]: unknown } = horizon.mode === "one" ? { unit: horizon.unit } : { waves: horizon.mode === "shipped" ? "shipped" : horizon.waves };
    if (d.emission.build) body.build = d.emission.build;
    return { ...body, actor: "dashboard" };
  };
  let shipButton: Child = null;
  if (emitCtl !== null && answered !== null && confirming && check !== null) {
    const n = answered.n;
    shipButton = el("div", { cls: "confirm" },
      el("p", {}, "Checked just now: the token is live as ", el("strong", {}, check.login ?? "unknown"), " and can write to ", el("strong", {}, check.repo ?? ""), `.${check.reason ? ` ${check.reason}` : ""}`),
      el("p", {}, `Create ${pf.create} issues on GitHub?`),
      el("span", {},
        el("button", { type: "button", disabled: !emitCtl.available, onClick: () => {
          closedCheck = n;
          h.press("emit_tickets", "ship", { kind: "units", keys: cutUnits.map((u) => u.key) }, shipBody());
          h.changed();
        } }, `Ship ${pf.create} issues`), " ",
        el("button", { type: "button", onClick: () => { closedCheck = n; h.changed(); } }, "Cancel")),
      marks(emitCtl));
  } else if (emitCtl !== null) {
    shipButton = el("div", { cls: "run-button" },
      el("span", { cls: "control" },
        el("button", { type: "button", disabled: !emitCtl.available || checking, onClick: () => { if (startCheck(project, h.changed)) h.changed(); } },
          checking ? "Ship to GitHub · checking the token with GitHub…" : "Ship to GitHub"),
        marks(emitCtl)),
      shipOff ? el("p", { cls: "muted" }, shipOff) : null);
  }
  const shipSide: Child[] = [
    el("div", {},
      ...(!d.units.cut ? [el("span", {}, "Nothing to ship: no cut is taken yet.")] : [
        el("p", {}, `Ships cut ${d.units.cut.seq}: `, el("strong", {}, String(pf.create)), ` ${pf.create === 1 ? "issue" : "issues"} would be created now${horizon.mode === "more" && pf.waves ? ` (${plural(pf.waves, "wave")})` : ""}`),
        !ready.fresh ? el("p", { cls: "muted" }, `${plural(ready.moved, "unit")} changed since cut ${d.units.cut.seq}: take the new cut first.`) : null,
        el("p", {}, el("strong", {}, String(pf.already)), " already out · ", el("strong", {}, String(pf.held)), " held back"),
      ]),
      el("p", { cls: "muted" }, `${!ready.token ? "No GitHub token set (MU_SPEC_GITHUB_TOKEN in the unit's environment)" : `token: ${login ?? "unknown"}`} · build ${d.emission.build ? d.emission.build.slice(0, 7) : "unknown"}`),
      !ready.repo ? el("p", { cls: "muted" }, "No repository set.") : null,
      d.gates && !d.gates.sound ? el("p", { cls: "muted" }, "The graph is unsound: every unit is refused while that holds.") : null),
    shipButton,
  ];
  const diff = cutDiff(d);
  const ships: Child[][] = d.ships.map((e) => [when(e.at), e.facts.cut_seq != null ? `cut ${String(e.facts.cut_seq)}` : "—", e.kind === "ship_failed" ? "failed" : "done",
    String(e.facts.created ?? "—"), String(e.facts.failed ?? "—"), e.kind === "ship_failed" ? String(e.facts.error ?? e.facts.reason ?? "") : String(e.facts.repo ?? "")]);
  const stepPanel = (title: string, children: Child[], side: Child[], below: Child = null): HTMLElement =>
    el("div", { cls: "step" }, el("div", { cls: "step-main" }, h2(title), ...children), el("div", { cls: "step-side" }, ...side), below);
  const shipPanel = stepPanel("2 · Ship to GitHub", settings, shipSide, runBlock(c.page));
  const past: Child[] = c.headOnly
    ? [stateBlock("loading", ["Loading the cuts and ships; labels stay, values fill in as they arrive."])]
    : plain(state, "No cuts or ships yet.", [el("div", { cls: "history" },
      el("div", {}, el("h3", {}, "Cuts"), d.cuts.length ? dataTable(["Cut", "Taken", "Units"], [...d.cuts].reverse().map((x) => [`cut ${x.seq}`, when(x.at), String(x.units)]), [2]) : muted("No cuts yet.")),
      el("div", {}, el("h3", {}, "Ships"), ships.length ? dataTable(["Run", "Cut", "Outcome", "Created", "Failed", "Repo or reason"], ships, [3, 4]) : muted("No ships yet.")))]);
  const runPhase = run === null ? null : run.run;
  const live = d.units.live;
  return {
    status: [...(runPhase !== null ? [{ n: "shipping", label: `· ${runPhase.stage === "order" ? "order" : "issues"} ${runPhase.percent ?? 0}%` }] : []),
      { n: String(ready.units), label: d.units.cut ? `units in cut ${d.units.cut.seq}` : "units cut" }, { n: String(pf.already), label: "issues live on repo" }, { n: String(pf.create), label: "would create now" },
      { n: String(pf.held), label: "held" }, ...(d.units.cut ? [{ n: String(ready.moved), label: `units changed since cut ${d.units.cut.seq}`, tone: ready.moved ? "warn" as const : undefined }] : [])],
    emptyStatus: [{ n: "0", label: "cuts taken" }, { n: "0", label: "issues live on repo" }, { n: String(live?.units.length ?? 0), label: "units a first cut would record" }],
    helper: helperPanel(state, "What this does", [el("p", {}, "Cut records the build order the spec implies now. Ship creates one issue per new unit on the repo, with blocked-by order. Units already on the repo are skipped; a second press during a run is refused.")], true),
    body: [
      target(c, state, "the cut preview", {
        empty: { text: [`No cut yet. A first cut would record ${plural(live?.units.length ?? 0, "work unit")} in ${plural(live?.waves.length ?? 0, "wave")}.`], action: c.narrow ? null : cutControl(c, "ship", "Cut work units") },
      }, [stepPanel("1 · Cut", [
        diff.length ? dataTable([`Change since cut ${d.units.cut?.seq}`, "Unit", "Wave"], diff) : muted(d.units.cut ? "Nothing moved since the last cut." : "No cut to compare with."),
      ], [
        el("p", {}, el("strong", {}, d.units.cut ? (diff.length ? `${plural(diff.length, "change")} since cut ${d.units.cut.seq}` : `cut ${d.units.cut.seq} matches the graph`) : "no cut taken")),
        el("p", { cls: "muted" }, `last cut: ${d.units.cut ? `cut ${d.units.cut.seq}, ${when(d.units.cut.at)}` : "none"}`),
        el("p", { cls: "muted" }, d.gates ? (d.gates.sound ? "gates sound · then step 2" : "gates unsound: a cut is refused") : "gates not read"),
        c.narrow ? null : cutControl(c, "ship", "Cut work units"),
      ])], ["empty", "loading"]),
      target(c, state, "the ship", {}, [shipPanel], ["error", "partial"], shipPanel),
      el("section", { cls: "block", data: { block: "history" } }, el("div", { cls: "surface" }, h2("History"), ...past)),
    ],
  };
}

/** The Ship run as today's page draws it, from shownRun alone; nothing when there is none. */
function runBlock(page: Page): Child {
  const shown = shownRun(page);
  if (shown === null) return null;
  const r = shown.run;
  const finished = r.phase === "done", stopped = r.phase === "failed";
  const order = r.stage === "order";
  const name = order ? "Declaring order" : "Creating issues";
  const unit = order ? "dependencies" : "work units";
  const done = order ? r.stage_done ?? 0 : r.processed ?? 0;
  const total = order ? r.stage_total : r.total;
  const pct = r.percent ?? 0;
  const step = r.step ? ` · ${r.step}` : "";
  const line = total == null ? `${name}${step} · counting work units` : `${name}${step} · ${done} of ${total} ${unit}${order ? " · one GitHub call each" : ""} · ${pct}%`;
  const counts: [string, number | undefined][] = [["processed", r.processed], ["created", r.created],
    ...((r.failed ?? 0) > 0 ? [["failed", r.failed] as [string, number]] : []), ...((r.skipped ?? 0) > 0 ? [["skipped", r.skipped] as [string, number]] : [])];
  const time = shown.progress === null ? null : timeLine(shown.progress);
  return el("div", { cls: "run", data: { block: "run" } },
    el("ol", { cls: "run-steps" },
      el("li", {}, "Creating issues", finished || order ? el("span", { cls: "muted" }, ` · ${r.total ?? "?"} units`) : stopped ? el("span", { cls: "muted" }, " · stopped") : null),
      el("li", {}, "Declaring order", order && stopped ? el("span", { cls: "muted" }, " · stopped") : null),
      el("li", {}, finished ? "Done ✓" : "Done")),
    shown.current ? null : el("span", { cls: "mark" }, "not current"),
    finished ? null : el("div", { cls: stopped ? "bar stopped" : "bar", data: { pct: String(pct) }, title: line }, stopped ? "stopped" : null),
    finished ? null : el("p", {}, el("strong", {}, name), line.slice(name.length)),
    el("ul", { cls: "counts" }, ...counts.map(([k, n]) => el("li", {}, `${k} `, el("strong", {}, String(n ?? 0))), ),
      total != null ? el("li", {}, `of ${total}`) : null),
    el("p", { cls: "muted" }, time ?? ""),
    stopped ? el("p", {}, `The run stopped at ${done} of ${total ?? "?"} ${unit}. ${r.created ?? 0} issues were created before it; shipping again reuses them and ships only the rest.`) : null);
}

// ---------- the frame ----------

function sliceList(title: string, slices: [string, number][], onPick: (s: string) => void, picked: string | null = null): HTMLElement {
  const sorted = slices.map(([s]) => s).sort();
  return el("div", { cls: "slices" },
    el("h2", {}, title),
    el("ul", {}, ...slices.map(([s, n]) => el("li", {},
      el("button", { type: "button", cls: s === picked ? "slice-item picked" : "slice-item", onClick: () => onPick(s) },
        el("span", { cls: "dot", slice: sliceIndex(sorted, s) }, " "), s, " ", el("span", { cls: "muted" }, String(n)))))));
}

function viewNav(page: Page, h: Handlers): HTMLElement {
  const shown = shownRun(page);
  return el("div", { cls: "views", data: { block: "views" } }, ...VIEW_NAMES.map((v) => el("button", {
    type: "button", cls: v === page.choice.view ? "view selected" : "view",
    onClick: () => h.switchTo({ project: page.choice.project, view: v, filter: null }),
  }, VIEW_TITLES[v],
  v === "ship" && shown !== null
    ? el("span", { cls: "shipping" }, ` · ${shown.run.stage === "order" ? "order" : "issues"}${shown.run.step ? ` ${shown.run.step}` : ""} ${shown.run.percent ?? 0}%`)
    : null)));
}

function freshness(page: Page, updatedAt: string | null, h: Handlers): HTMLElement {
  const read = page.read;
  return el("span", { cls: "freshness", data: { block: "freshness" } },
    `updated ${updatedAt ?? "never"}`, " · ", linkButton("refresh", () => h.refresh()),
    page.couldNotUpdate ? el("span", { cls: "mark" }, " · could not update") : null,
    page.unconfirmed ? el("span", { cls: "mark" }, " · waiting for the unit") : null,
    read !== null && read.status === "failed" ? el("span", { cls: "mark" }, ` · ${read.reason ?? ""}`) : null,
    read !== null && read.status === "not_available" ? el("span", { cls: "mark" }, " · not yet available") : null);
}

const ENTRY_ID = /^([IBASTM])\s*[-·.]?\s*(\d{1,4})$/i;

export function draw(page: Page, local: Local, updatedAt: string | null, h: Handlers): Node {
  const choice = page.choice;
  const view = (VIEW_NAMES as readonly string[]).includes(choice.view) ? choice.view : DEFAULT_VIEW;
  const project = choice.project;
  const screen = page.screen;
  const narrow = typeof window !== "undefined" && typeof window.matchMedia === "function" && window.matchMedia("(max-width: 639px)").matches;
  const reads = screen.status === "shown" ? { ...fieldsOf(screen.head), ...fieldsOf(screen.rest) } : {};
  const items = screen.status === "shown" ? [...itemsOf(screen.rest), ...itemsOf(screen.head)] : [];
  const { d, failed } = dataOf(reads);
  const spineRead = reads.spine;
  const spineFailed = spineRead !== undefined && !okRead(spineRead);
  const names = page.list === null ? null : page.list.names;

  // the frame's top row
  const picker = names !== null && names.length === 0
    ? el("p", { cls: "muted" }, "No projects yet: a project appears once a request initiates one.")
    : el("div", { cls: "picker" }, el("label", {}, "Project"), " ",
      el("select", { disabled: names === null, onChange: (v) => h.switchTo({ project: v, view, filter: null }) },
        ...(names ?? (project !== null ? [project] : [])).map((p) => el("option", { value: p, selected: p === project }, p))),
      names === null ? el("p", { cls: "muted" }, "loading projects") : null);
  const search = el("input", {
    type: "text", value: local.search, title: "Search S-04, A-04 or a word",
    onChange: (v) => {
      const q = v.trim();
      if (!q) return;
      const m = ENTRY_ID.exec(q);
      const hit = m && d.spine.find((e) => e.id[0] === m[1].toUpperCase() && Number(e.id.slice(2)) === Number(m[2]));
      if (hit) { h.setLocal({ ...local, search: q }); h.switchTo({ project, view: "spine", filter: hit.id }); }
      else { h.setLocal({ ...local, search: q, find: q }); h.switchTo({ project, view: "read", filter: choice.view === "read" ? choice.filter : null }); }
    },
  });
  const top = el("div", { cls: "top" }, el("div", { data: { block: "project" } }, picker), el("div", { data: { block: "search" } }, search), freshness(page, updatedAt, h));
  const title = el("h1", {}, `${VIEW_TITLES[view]}${project ? ` · ${project}` : ""}`);
  const idea = el("p", { cls: "muted", data: { block: "idea" } }, IDEAS[view]);
  const slices = slicesOf(d);
  const sideSlices = el("div", { cls: "side-slices", data: { block: "slices" } }, slices.length
    ? sliceList("Slices", slices, (s) => { h.setLocal({ ...local, jump: s }); h.switchTo({ project, view: "read", filter: null }); })
    : muted("No slices yet."));

  // the view's own area, by the screen's status alone
  let area: Child[];
  let status: Child = null;
  let helper: Child = null;
  let rail: Child = null;
  const what = WHAT[view];
  if (screen.status !== "shown" || project === null) {
    if (screen.status === "empty") area = [stateBlock("empty", ["Nothing to show yet: the store holds no project."])];
    else if (screen.status === "failed") area = [stateBlock("error", [`${what} could not be loaded: ${screen.reason}.`], el("button", { type: "button", onClick: () => h.refresh() }, "Retry"))];
    else if (screen.status === "preparing") area = [stateBlock("loading", [`The unit is preparing this project; ${what}: shown here once it is ready.`])];
    else area = [stateBlock("loading", [`Loading ${what}; labels stay, values fill in as they arrive.`])];
    if (view === "ship") area.push(runBlock(page));
    if (view === "read") rail = el("div", { cls: "outline", data: { block: "outline" } }, muted("No slices in this layer yet."));
  } else {
    const controls = new Map<string, ControlView>();
    const drawn = DRAWN_CONTROLS[view] ?? [];
    const ctl = (action: string): ControlView => {
      if (!drawn.includes(action)) throw new Error(`view ${view} draws no ${action} control`);
      let c = controls.get(action);
      if (c === undefined) { c = h.control(action); controls.set(action, c); }
      return c;
    };
    const bodyOf = (id: string | undefined): string | null | undefined => {
      if (id === undefined || layerOf(id) === "M") return undefined;
      const it = items.find((x) => x.id === id);
      if (it === undefined) return undefined;
      if (!okRead(it.read)) return null;
      const b = obj(it.read.body);
      return typeof b.body === "string" ? b.body : "";
    };
    const headOnly = screen.parts === "head" && (view === "ship" || view === "waves");
    const base = { d, failed, spineFailed };
    const empties: { [v: string]: boolean } = {
      spine: !spineData(d).nodes.length, order: !(unitSource(d)?.units ?? []).length, read: false, waves: !d.waves.length,
      modules: !d.modules.modules.length, queues: !d.requests.length && !d.issues.length && !d.proposal, ship: !d.units.cut && !d.ships.length,
    };
    const ctx: Ctx = {
      page, local, h, project, view, d, failed, state: viewState(base, empties[view]),
      error: spineFailed && spineRead !== undefined ? reasonOf(spineRead, "the spine read") : "", headOnly, items, narrow, ctl, bodyOf,
    };
    const v = view === "spine" ? spine(ctx) : view === "order" ? order(ctx) : view === "read" ? readView(ctx, screen)
      : view === "waves" ? waves(ctx) : view === "modules" ? modules(ctx) : view === "queues" ? queues(ctx) : ship(ctx);
    area = v.body;
    if (v.status) status = statusLine(ctx.state === "empty" || ctx.state === "error" ? v.emptyStatus ?? zeroed(v.status) : v.status, false);
    helper = v.helper ?? null;
    rail = v.rail ?? null;
    if (headOnly && rail === null && !reads.spine) rail = el("div", { cls: "side-slices", data: { block: "slices" } }, stateBlock("loading", ["Loading the slices."]));
  }

  const main = el("div", { cls: "main" },
    el("div", { cls: "side" }, viewNav(page, h), rail ?? sideSlices),
    el("div", { cls: "area" }, status, ...area),
    helper);
  const root = el("div", { cls: "screen", data: { screen: view } });
  mount(root, top, title, idea, narrow ? muted("Phone shows status only. Actions are on the desktop view.") : null, main);
  return root;
}
