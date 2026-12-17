"""The forwarding stand-in between the framed page and the rebuilt unit, dashcheck.forward (S-374).

Acceptance and test only; never imported by mu_spec. The stand-in listens on REACH_HOST and relays
PREFIX + p to the unit's /p, so the stand-in, not the unit, decides the answer the page gets for an
action: per action it answers, commits then gives up, drops, or gives up then commits late. Every
request from the page is logged with its kind, view, arrival, relay to the unit and answers, and
received(action) counts the action requests the page sent, which is what one press is held to in
every mode. A fault reaching the unit is never raised to the page: the entry's unit_answer stays None.
"""

from __future__ import annotations

import http.client
import http.server
import json
import threading
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from dashcheck.browser import PREFIX
from mu_spec.dash.progress import PROGRESS_PATH
from mu_spec.dash.read import SCREEN_PATH
from mu_spec.dash.settle import NODE_TIMEOUT_S
from mu_spec.declarations import ACTIONS, find_action
from startcheck.runner import REACH_HOST

__all__ = ["KINDS", "MODES", "NODE_GIVE_UP", "Forwarded", "ForwardingStandIn"]

MODES = ("answer", "commit_give_up", "drop", "give_up_commit_late")
# the node's own answer when it gives up on a unit at node_timeout (the page's outcome tests name it)
NODE_GIVE_UP: tuple[int, bytes] = (504, b'{"error": "upstream timed out"}')
KINDS = ("action", "screen", "progress", "page")

_MODED = tuple(a.name for a in ACTIONS if a.name != "rollback_tickets")
_RELAY_TIMEOUT_S = 60.0     # one relay; the unit itself closes an action it will not answer by node_timeout
_JSON = "application/json"


@dataclass(frozen=True)
class Forwarded:
    n: int                                 # arrival order from the page, from 1
    at: float                              # time.monotonic() at arrival
    method: str
    path: str                              # path with PREFIX removed
    kind: str                              # one of KINDS
    action: str | None                     # the action name for kind 'action'
    view: str | None                       # for kind 'screen', the view its input's choice names
    relayed_at: float | None               # when sent on to the unit; None when never sent
    answered: tuple[int, bytes] | None     # status and body returned to the page; None when closed without one
    answered_at: float | None
    unit_answer: tuple[int, bytes] | None  # the unit's own answer when one was read, kept even when withheld


def _view(body: bytes) -> str | None:
    """The view a screen read's input names, read as answer_screen reads it."""
    try:
        req = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    view = req.get("view") if isinstance(req, dict) else None
    return view if isinstance(view, str) else None


@dataclass
class _Late:
    """An action given up in give_up_commit_late, waiting for the first control-view screen read after it."""
    index: int                  # its entry in the log
    action: str
    method: str
    target: str                 # the unit's path, query included
    body: bytes
    ctype: str | None
    given_up_at: float


class ForwardingStandIn:
    def __init__(self, unit_port: int, control_views: Mapping[str, Sequence[str]]) -> None:
        self._unit_port = unit_port
        self._control_views = {a: tuple(v) for a, v in control_views.items()}
        self._lock = threading.Lock()
        self._entries: list[Forwarded] = []
        self._modes: dict[str, str] = {}
        self._late: list[_Late] = []
        self._closed = threading.Event()
        stand_in = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def parse_request(self) -> bool:
                arrived = time.monotonic()
                if not super().parse_request():
                    return False
                self._index = stand_in._arrive(arrived, self.command, self.path)
                return True

            def log_message(self, format: str, *args: Any) -> None:
                pass

            def do_GET(self) -> None:
                stand_in._serve(self)

            def do_POST(self) -> None:
                stand_in._serve(self)

            def do_HEAD(self) -> None:
                stand_in._serve(self)

        self._server = http.server.ThreadingHTTPServer((REACH_HOST, 0), Handler)
        self._server.daemon_threads = True
        self.port: int = self._server.server_address[1]
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    # ---------- the log ----------

    def _arrive(self, at: float, method: str, target: str) -> int:
        path = target.removeprefix(PREFIX)
        bare = "/" + path.split("?", 1)[0].lstrip("/")
        found = find_action(method, bare) if target.startswith(PREFIX) else None
        if found is not None:
            kind, action = "action", found[0].name
        elif bare == SCREEN_PATH:
            kind, action = "screen", None
        elif bare == PROGRESS_PATH:
            kind, action = "progress", None
        else:
            kind, action = "page", None
        with self._lock:
            self._entries.append(Forwarded(len(self._entries) + 1, at, method, path, kind, action, None,
                                           None, None, None, None))
            return len(self._entries) - 1

    def _update(self, index: int, generation: list[Forwarded], **changes: Any) -> None:
        with self._lock:
            if self._entries is generation:     # an entry from before a reset is not written back
                self._entries[index] = replace(self._entries[index], **changes)

    def _entry(self, index: int) -> tuple[Forwarded, list[Forwarded]]:
        with self._lock:
            return self._entries[index], self._entries

    def set_mode(self, action: str, mode: str) -> None:
        if action not in _MODED:
            raise ValueError(f"no action with a mode named {action!r}")
        if mode not in MODES:
            raise ValueError(f"no mode named {mode!r}")
        with self._lock:
            self._modes[action] = mode

    def log(self) -> tuple[Forwarded, ...]:
        with self._lock:
            return tuple(self._entries)

    def received(self, action: str) -> int:
        return sum(1 for e in self.log() if e.kind == "action" and e.action == action)

    def reset(self) -> None:
        with self._lock:
            self._entries = []
            self._modes = {}
            self._late = []

    def close(self) -> None:
        self._closed.set()
        self._server.shutdown()
        self._server.server_close()

    # ---------- serving ----------

    def _relay(self, method: str, target: str, body: bytes,
               ctype: str | None) -> tuple[int, bytes, str] | None:
        conn = http.client.HTTPConnection(REACH_HOST, self._unit_port, timeout=_RELAY_TIMEOUT_S)
        try:
            headers = {"Content-Type": ctype} if ctype else {}
            conn.request(method, target, body=body or None, headers=headers)
            resp = conn.getresponse()
            return resp.status, resp.read(), resp.getheader("Content-Type") or "application/octet-stream"
        except OSError:
            return None
        finally:
            conn.close()

    @staticmethod
    def _write(handler: http.server.BaseHTTPRequestHandler, status: int, body: bytes, ctype: str) -> bool:
        try:
            handler.send_response(status)
            handler.send_header("Content-Type", ctype)
            handler.send_header("Content-Length", str(len(body)))
            handler.send_header("Cache-Control", "no-store")
            handler.end_headers()
            if handler.command != "HEAD":
                handler.wfile.write(body)
            handler.wfile.flush()
            return True
        except OSError:
            handler.close_connection = True
            return False

    def _serve(self, handler: Any) -> None:
        length = int(handler.headers.get("Content-Length") or 0)
        body = handler.rfile.read(length) if length else b""
        ctype = handler.headers.get("Content-Type")
        entry, generation = self._entry(handler._index)
        if not handler.path.startswith(PREFIX):
            self._answer(handler, entry, generation, (404, b"not served by the stand-in", "text/plain"))
            return
        if entry.kind == "action":
            assert entry.action is not None
            with self._lock:
                mode = self._modes.get(entry.action, "answer")
            serve = {"answer": self._relay_answer, "commit_give_up": self._commit_give_up,
                     "drop": self._drop, "give_up_commit_late": self._give_up_commit_late}[mode]
            serve(handler, entry, generation, body, ctype)
            return
        if entry.kind == "screen":
            self._update(handler._index, generation, view=_view(body))
            entry, generation = self._entry(handler._index)
        taken = self._take_late(entry) if entry.kind == "screen" else []
        self._update(handler._index, generation, relayed_at=time.monotonic())
        got = self._relay(entry.method, "/" + entry.path, body, ctype)
        if got is not None:
            self._update(handler._index, generation, unit_answer=got[:2])
        self._answer(handler, entry, generation, got)
        for late in taken:
            threading.Thread(target=self._commit_late, args=(late, generation), daemon=True).start()

    def _answer(self, handler: Any, entry: Forwarded, generation: list[Forwarded],
                got: tuple[int, bytes, str] | None) -> None:
        """Write got to the page, or close the connection without an answer when it is None."""
        if got is None:
            handler.close_connection = True
            return
        if self._write(handler, *got):
            self._update(entry.n - 1, generation, answered=got[:2], answered_at=time.monotonic())

    def _take_late(self, screen: Forwarded) -> list[_Late]:
        """Every waiting late commit for which this screen read is the first control-view read after its give-up."""
        with self._lock:
            taken = [w for w in self._late
                     if w.given_up_at < screen.at and screen.view in self._control_views.get(w.action, ())]
            self._late = [w for w in self._late if w not in taken]
        return taken

    def _commit_late(self, late: _Late, generation: list[Forwarded]) -> None:
        self._update(late.index, generation, relayed_at=time.monotonic())
        got = self._relay(late.method, late.target, late.body, late.ctype)
        if got is not None:
            self._update(late.index, generation, unit_answer=got[:2])

    def _give_up(self, handler: Any, entry: Forwarded, generation: list[Forwarded]) -> float | None:
        """Answer NODE_GIVE_UP at NODE_TIMEOUT_S after arrival; the time it was written, or None."""
        if self._closed.wait(max(0.0, entry.at + NODE_TIMEOUT_S - time.monotonic())):
            handler.close_connection = True
            return None
        if not self._write(handler, NODE_GIVE_UP[0], NODE_GIVE_UP[1], _JSON):
            return None
        written = time.monotonic()
        self._update(entry.n - 1, generation, answered=NODE_GIVE_UP, answered_at=written)
        return written

    def _relay_answer(self, handler: Any, entry: Forwarded, generation: list[Forwarded],
                      body: bytes, ctype: str | None) -> None:
        self._update(entry.n - 1, generation, relayed_at=time.monotonic())
        got = self._relay(entry.method, "/" + entry.path, body, ctype)
        if got is not None:
            self._update(entry.n - 1, generation, unit_answer=got[:2])
        self._answer(handler, entry, generation, got)

    def _commit_give_up(self, handler: Any, entry: Forwarded, generation: list[Forwarded],
                        body: bytes, ctype: str | None) -> None:
        def commit() -> None:
            got = self._relay(entry.method, "/" + entry.path, body, ctype)
            if got is not None:
                self._update(entry.n - 1, generation, unit_answer=got[:2])

        self._update(entry.n - 1, generation, relayed_at=time.monotonic())
        threading.Thread(target=commit, daemon=True).start()
        self._give_up(handler, entry, generation)

    def _drop(self, handler: Any, entry: Forwarded, generation: list[Forwarded],
              body: bytes, ctype: str | None) -> None:
        handler.close_connection = True

    def _give_up_commit_late(self, handler: Any, entry: Forwarded, generation: list[Forwarded],
                             body: bytes, ctype: str | None) -> None:
        written = self._give_up(handler, entry, generation)
        if written is None:
            return
        assert entry.action is not None
        with self._lock:
            if self._entries is generation:
                self._late.append(_Late(entry.n - 1, entry.action, entry.method, "/" + entry.path, body, ctype,
                                        written))
