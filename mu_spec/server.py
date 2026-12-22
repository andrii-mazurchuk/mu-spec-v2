"""The request server: one thread per request over the listener the start sequence bound, and route,
its one fixed route order (S-695).

route tries, in order: the two dashboard reads on their raw bytes, the page file, today's body parse,
the unit contract handed the counts read for /stats and the structure read for /stats/structure, the
person-only actions through route_action, the tools through the catalogue,
then not found. An Outcome is sent as its raw bytes with its content type when it carries them and as
JSON otherwise. A close-without-answer, and an exception escaping an action or a tool, is sent as a
closed connection: no status line and no text, as the running unit ends a request whose handler lets
an exception out.
"""

from __future__ import annotations

import http.server
import json
import socket
from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import parse_qs

from mu_spec.actions import ActionHandler
from mu_spec.codec import MUTATION_KIND, _dumps, new_log_record, thaw_value
from mu_spec.contract import (
    INVALID_JSON,
    METHOD_NOT_ALLOWED,
    NOT_AN_OBJECT,
    NOT_FOUND,
    CountsRead,
    answer,
)
from mu_spec.dash.actionroute import CLOSE, NO_MATCH, route_action
from mu_spec.dash.assemble import DashParts
from mu_spec.dash.progress import PROGRESS_METHOD, PROGRESS_PATH, answer_progress
from mu_spec.dash.read import SCREEN_METHOD, SCREEN_PATH, answer_screen
from mu_spec.declarations import find_action
from mu_spec.registry import Runtime
from mu_spec.tools.catalogue import dispatch, find_tool
from mu_spec.writer import Outcome

__all__ = [
    "CLOSED", "JSON_TYPE", "PAGE_ASSET", "PAGE_METHOD", "PAGE_ROUTE", "PAGE_TYPE", "STRUCTURE_PATH", "Reply",
    "Served", "counts_for", "outcome_reply", "route", "serve",
]

PAGE_METHOD = "GET"
PAGE_ROUTE = "/dashboard"        # the running unit's dashboard route
PAGE_ASSET = "dashboard.html"    # the committed page, relative to the mu_spec package directory
PAGE_TYPE = "text/html; charset=utf-8"
JSON_TYPE = "application/json"
STRUCTURE_PATH = "/stats/structure"   # the one count route answered from Served.structure
NO_DASHBOARD = {"error": "no dashboard"}   # 404, the running unit's answer when the page file is absent

# the running unit's server.handle change line for a POST no route takes
UNROUTED = "unrouted"
LOG_CLIP = 2048
UNKNOWN_ACTOR = "unknown"
LOGGED_METHOD = "POST"
_METHODS = ("GET", "POST")


@dataclass(frozen=True)
class Served:
    """Everything route reads, built once by the composition's serve."""

    runtime: Runtime
    bound: Mapping[str, ActionHandler]
    counts: CountsRead        # the /stats counts read bound to the runtime
    dash: DashParts
    structure: CountsRead     # the /stats/structure counts read bound to the runtime


@dataclass(frozen=True)
class Reply:
    status: int | None     # None: close the connection without sending anything
    content_type: str
    body: bytes


CLOSED = Reply(None, JSON_TYPE, b"")


def counts_for(served: Served, path: str) -> CountsRead:
    """The count read the contract is handed for path: the structure read for STRUCTURE_PATH, else counts."""
    return served.structure if path == STRUCTURE_PATH else served.counts


def _json(status: int, value: object) -> Reply:
    """A JSON answer, encoded as the running unit encodes one (json.dumps, then UTF-8)."""
    return Reply(status, JSON_TYPE, json.dumps(value).encode("utf-8"))


def outcome_reply(o: Outcome) -> Reply:
    """A raw Outcome as its bytes unchanged with its own content type; a JSON Outcome encoded as today."""
    if o.raw is not None:
        assert o.content_type is not None
        return Reply(o.status, o.content_type, o.raw)
    return _json(o.status, thaw_value(o.body))


def _strip(target: str) -> str:
    """target less its query string and less one trailing '/', the path '/' itself kept."""
    path = target.split("?", 1)[0]
    if path.endswith("/") and path != "/":
        path = path[:-1]
    return path


def _query(target: str) -> dict[str, str]:
    """The running unit's query: each name's first value."""
    _, _, query = target.partition("?")
    return {k: v[0] for k, v in parse_qs(query).items()}


def _clip(value: object) -> object:
    """The running unit's server._clip: the value, or its JSON text cut at LOG_CLIP with '...' after."""
    text = _dumps(value, ensure_ascii=False, default=str).decode("utf-8")
    return value if len(text) <= LOG_CLIP else text[:LOG_CLIP] + "..."


def _log_unrouted(served: Served, target: str, args: Mapping[str, object], status: int,
                  result: Mapping[str, object], now: object) -> None:
    """The running unit's change line for a POST no route takes; a failed append is swallowed."""
    claimed = args.get("actor")
    who = claimed.strip() if isinstance(claimed, str) and claimed.strip() else UNKNOWN_ACTOR
    project: str | None = None
    for source in (args, result):
        if isinstance(source.get("project"), str):
            project = source["project"]  # type: ignore[assignment]
            break
    facts = {
        "route": UNROUTED,
        "path": target,
        "actor": who,
        "status": status,
        "body": _clip(dict(args)),
        "result": _clip(dict(result)),
    }
    try:
        served.runtime.store.append_log(new_log_record(MUTATION_KIND, project or None, [], facts, now))  # type: ignore[arg-type]
    except OSError:
        pass


def _unrouted(served: Served, method: str, target: str, args: Mapping[str, object], status: int,
              value: Mapping[str, object], now: object) -> Reply:
    if method == LOGGED_METHOD:
        _log_unrouted(served, target, args, status, value, now)
    return _json(status, value)


def _taken_otherwise(method: str, path: str) -> bool:
    """Whether a tool or an action takes path with another method."""
    return any(find_tool(m, path) is not None or find_action(m, path) is not None
               for m in _METHODS if m != method)


def route(served: Served, method: str, target: str, body: bytes, received_at: float,
          x_actor: str | None = None) -> Reply:
    """The one Reply for a request, by the fixed route order; never raises to the caller."""
    path = _strip(target)
    runtime = served.runtime
    dash = served.dash

    # 1. the two dashboard reads, on their raw bytes
    try:
        if (method, path) == (SCREEN_METHOD, SCREEN_PATH):
            a = answer_screen(dash.published, body)
            return Reply(a.status, JSON_TYPE, a.body)
        if (method, path) == (PROGRESS_METHOD, PROGRESS_PATH):
            p = answer_progress(dash.published, dash.progress_view, dash.nonce, runtime.clock, body)
            return Reply(p.status, JSON_TYPE, p.body)
    except Exception:  # noqa: BLE001 -- the running unit closes a request whose handler raises
        return CLOSED

    # 2. the page file, the committed bytes as they lie
    if (method, path) == (PAGE_METHOD, PAGE_ROUTE):
        try:
            page = runtime.assets.read(PAGE_ASSET)
        except Exception:  # noqa: BLE001
            return CLOSED
        if page is None:
            return _json(404, NO_DASHBOARD)
        return Reply(200, PAGE_TYPE, page)

    # 3. today's body parse: an empty body is an empty object
    args: dict[str, object] = {}
    if body:
        try:
            parsed = json.loads(body.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            return _json(400, INVALID_JSON)
        if not isinstance(parsed, dict):
            return _json(400, NOT_AN_OBJECT)
        args = parsed

    # 4. the unit contract; the time is read here, once per request
    now = runtime.clock.now()
    try:
        c = answer(runtime.prompts, counts_for(served, path), method, path, now.timestamp())
    except Exception:  # noqa: BLE001
        return CLOSED
    if c is not None:
        if c.status is None:
            return CLOSED
        if method == LOGGED_METHOD and c.status in (404, 405):
            _log_unrouted(served, target, args, c.status, json.loads(c.body), now)
        return Reply(c.status, c.content_type, c.body)

    # 5. the person-only actions, before the tools
    # x_actor is route_action's keyword, default None; it is passed only when the request carries one
    actor = {} if x_actor is None else {"x_actor": x_actor}
    try:
        r = route_action(runtime, served.bound, dash.stamps, dash.published, dash.marker, method, path, args,
                         received_at, runtime.clock.monotonic, **actor)
    except Exception:  # noqa: BLE001 -- a writer turn's failed store write: the request is closed
        return CLOSED
    if isinstance(r, Outcome):
        return outcome_reply(r)
    if r == CLOSE:
        return CLOSED
    assert r == NO_MATCH

    # 6. the tools, through the catalogue
    f = find_tool(method, path)
    if f is not None:
        given = _query(target) if method == "GET" else args
        try:
            o = dispatch(runtime, f[0].schema.name, {**given, **f[1]})
        except Exception:  # noqa: BLE001 -- e.g. auto_ship's delegated cut whose cut-log append fails
            return CLOSED
        return outcome_reply(o)
    if _taken_otherwise(method, path):
        return _unrouted(served, method, target, args, 405, METHOD_NOT_ALLOWED, now)

    # 7. not found
    return _unrouted(served, method, target, args, 404, NOT_FOUND, now)


class _Server(http.server.ThreadingHTTPServer):
    daemon_threads = True


def _handler(served: Served) -> type[http.server.BaseHTTPRequestHandler]:
    class _Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def _respond(self, method: str) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length > 0 else b""
            received_at = served.runtime.clock.monotonic()
            reply = route(served, method, self.path, body, received_at, x_actor=self.headers.get("X-Actor"))
            if reply.status is None:
                self.close_connection = True
                return
            self.send_response(reply.status)
            self.send_header("Content-Type", reply.content_type)
            self.send_header("Content-Length", str(len(reply.body)))
            self.end_headers()
            self.wfile.write(reply.body)

        def do_GET(self) -> None:
            self._respond("GET")

        def do_POST(self) -> None:
            self._respond("POST")

        def log_message(self, *_args: object) -> None:
            """No access log line."""

    return _Handler


def serve(listener: socket.socket, served: Served) -> None:
    """Serve on the listener the start sequence bound and set listening; does not return while the unit serves."""
    server = _Server(listener.getsockname()[:2], _handler(served), bind_and_activate=False)
    server.socket.close()
    server.socket = listener
    server.server_address = listener.getsockname()[:2]
    server.serve_forever()
