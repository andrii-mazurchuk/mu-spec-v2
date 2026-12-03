// The page's one caller of the network (S-514). Every request the page makes passes through
// request, which refuses a path that is not relative before any fetch, so one check covers origin
// and relativity for every view. It never rejects: a fetch rejection is no answer, and the node
// giving up is an answer with the node's status. No other file under dashboard/src names a member
// of NETWORK_SINKS.

/** The screen read's path (S-420 SCREEN_PATH) without its leading "/", resolved against the page's own address. */
export const SCREEN_PATH = "dash/screen";

/** The Ship progress read's path (S-421 PROGRESS_PATH) without its leading "/". */
export const PROGRESS_PATH = "dash/progress";

/** Thrown synchronously by request for a path that is not relative; never for a network fault. */
export class NotRelative extends Error {
  readonly path: string;

  constructor(path: string) {
    super(`not a relative path: ${JSON.stringify(path)}`);
    this.name = "NotRelative";
    this.path = path;
  }
}

/** True iff path is non-empty, starts with neither "/" nor "\\", and has no ":" before its first "/". */
export function isRelative(path: string): boolean {
  if (path === "" || path.startsWith("/") || path.startsWith("\\")) return false;
  const slash = path.indexOf("/");
  const head = slash === -1 ? path : path.slice(0, slash);
  return !head.includes(":");
}

export type NetResult =
  | { kind: "answer"; status: number; body: unknown }
  | { kind: "no_answer"; reason: "aborted" | "network" };

/** Sends one request on a relative path; throws NotRelative for any other path, otherwise never rejects. */
export function request(
  method: "GET" | "POST",
  path: string,
  body: unknown | undefined,
  signal?: AbortSignal,
): Promise<NetResult> {
  if (!isRelative(path)) throw new NotRelative(path);
  return send(method, path, body, signal);
}

async function send(
  method: "GET" | "POST",
  path: string,
  body: unknown | undefined,
  signal: AbortSignal | undefined,
): Promise<NetResult> {
  let response: Response;
  try {
    response = await fetch(path, {
      method,
      headers: body === undefined ? {} : { "content-type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
      credentials: "same-origin",
      cache: "no-store",
      redirect: "error",
      signal,
    });
  } catch {
    return { kind: "no_answer", reason: signal?.aborted ? "aborted" : "network" };
  }
  let parsed: unknown = null;
  try {
    parsed = JSON.parse(await response.text());
  } catch {
    parsed = null;
  }
  return { kind: "answer", status: response.status, body: parsed };
}

/** The names that reach the network; only this file may name them under dashboard/src. */
export const NETWORK_SINKS = ["fetch(", "XMLHttpRequest", "WebSocket", "EventSource", "sendBeacon", "import(", "new Image", "Worker("];
