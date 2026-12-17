"""The cost check, dashcheck.cost (S-433): every dashboard read timed from outside the rebuilt unit.

Acceptance and test only; never imported by mu_spec. run starts the rebuilt unit only through the
Launcher its caller supplies, on the acceptance copy, and sends every kind of screen read for every
project, view and server filter value over the loopback, quiet and under tool writes; then, against
the slow GitHub stand-in that launcher routes to, the Ship progress reads and the end-of-run refresh
during a run on every project that can ship; then a fork, a creation and a start on an empty store.
A loopback round trip bounds the unit's own time from above, so nothing is measured inside the unit.
A failed judgement is reported in the CostReport, never raised.
"""

from __future__ import annotations

import http.client
import json
import math
import os
import shutil
import socket
import threading
import time
import urllib.parse
from collections.abc import Mapping
from dataclasses import dataclass, field

from mu_spec.contract import ROUTES
from mu_spec.dash.progress import PROGRESS_PATH
from mu_spec.dash.read import IDLE_ANSWER_MAX, SCREEN_PATH
from mu_spec.dash.settle import NODE_TIMEOUT_S
from mu_spec.dash.views import LAYERS, SERVER_FILTER
from mu_spec.declarations import ACTIONS, TOOLS
from mu_spec.server import PAGE_METHOD, PAGE_ROUTE
from shipcheck.standin import Script, StandIn
from startcheck.runner import (
    REACH_HOST,
    STORE,
    Launcher,
    RunnerError,
    Started,
    UnitCommand,
    restore,
    start,
    stop,
)
from startcheck.variants import HEALTHY_PORT

__all__ = [
    "ASK_INTERVAL_S", "COUNTS_ROUTE", "EARLIER_RUN_ID", "END_ALLOWANCE_S", "IDLE_ANSWER_MAX", "LAYERS",
    "LOADED_PROJECTS", "READ_KINDS", "REPEATS", "REQUEST_TIME_BUDGET_S", "RUN_HOLD_INDEX", "RUN_HOLD_S",
    "SERVER_FILTER", "SHIP_PROGRESS_INTERVAL_S", "START_VARIANT", "START_WINDOW_S", "VIEW_NAMES",
    "WRITE_PERIOD_S", "WRITE_TOOLS", "CostReport", "Timed", "filter_values", "run",
]

REQUEST_TIME_BUDGET_S = 0.100   # request_time_budget (B-88)
ASK_INTERVAL_S = 10.0           # ask_interval (B-89)
START_WINDOW_S = 20.0           # start_window_length (B-76)
SHIP_PROGRESS_INTERVAL_S = 1.0  # ship_progress_interval (B-87)
REPEATS = 3                     # each read is sent this many times; the largest round trip counts
VIEW_NAMES = ("spine", "order", "read", "waves", "modules", "queues", "ship")   # S-419 VIEWS
READ_KINDS = ("open", "head", "rest_on_head", "whole", "whole_on_head", "ask_on_whole",
              "progress_named", "progress_none", "progress_earlier", "end_refresh")
COUNTS_ROUTE = ("GET", "/stats")   # the counts endpoint, an S-322 ROUTES member
EARLIER_RUN_ID = "0000000000000000:1"   # a run id of no start: its nonce is never a drawn one (16 hex zeros, drawn with chance 2**-64)
WRITE_TOOLS = ("post_request", "raise_issue")   # the tool writes the loaded pass sends, as an authoring pipeline does
WRITE_PERIOD_S = 1.0            # one write every this long during the loaded pass, alternating projects
LOADED_PROJECTS = 4             # the largest project and the next three by entry count
RUN_HOLD_INDEX = 1              # the stand-in holds its first indexed request (S-544 Script.hold) ...
RUN_HOLD_S = 20.0               # ... this long before release(), so each run lasts at least this long
END_ALLOWANCE_S = 300.0         # longest wait for a run's 'ended'; past it the run is listed as never_ended
START_VARIANT = "hhhhhh"        # the S-311 variant every start uses: every value healthy, reached on HEALTHY_PORT

assert COUNTS_ROUTE in ROUTES and (PAGE_METHOD, PAGE_ROUTE) not in ROUTES

SCREEN_KINDS = READ_KINDS[:6]   # the six screen read kinds
SHIP_ACTION = "emit_tickets"    # the person's Ship action (S-396 ACTIONS)
SHIP_SCREEN_PERIOD_S = 2.0      # during a run, the screen reads for each view are sent this often
START_POLL_S = 0.5              # the start and fork windows' whole read, sent this often
WINDOW_CAP = 3                  # a window is watched for at most this many START_WINDOW_S before it is judged
FRESH_VIEW = "queues"           # the view whose screen shows both write tools' changes (inbox and issue log)
WINDOW_VIEW = "spine"           # the view the start, fork and creation reads ask for
ACTOR = "cost-check"
PROGRESS_KEYS = {"running": {"state", "run", "elapsed"}, "finishing": {"state", "run"}, "ended": {"state"}}
_CALL_TIMEOUT_S = 60.0          # one request; a unit closes one it will not answer by node_timeout


@dataclass(frozen=True)
class Timed:
    project: str
    view: str | None
    filter: str | None
    kind: str
    condition: str   # 'quiet', 'loaded' or 'ship'
    worst_s: float
    status: str
    size: int


@dataclass(frozen=True)
class CostReport:
    timed: tuple[Timed, ...]
    over_budget: tuple[Timed, ...]          # worst_s > REQUEST_TIME_BUDGET_S
    idle_too_big: tuple[Timed, ...]         # status 'unchanged' with no names and "run":null, size > IDLE_ANSWER_MAX
    slow_node_reads: tuple[str, ...]        # counts or page read slower than NODE_TIMEOUT_S
    start_window_s: float                   # process start to the moment every project's whole answers 'parts'
    fork_window_s: float                    # fork's answer to the first 'parts' answer for the fork
    late_freshness: tuple[str, ...]         # writes whose change no ask among the next two showed
    preparing_after_window: tuple[str, ...]  # any 'preparing' answer to a request sent at or after the window
    created_preparing: bool                 # a project created empty answered 'preparing'
    fallback_faults: tuple[str, ...]        # page-open answers not for the expected project
    shipped: tuple[str, ...]                # projects whose Ship press was admitted (2xx) and so were run
    not_shippable: tuple[str, ...]          # projects whose Ship press was refused; reported, not a fault
    run_part_faults: tuple[str, ...]        # a screen answer during a run whose run part does not name the run
    progress_faults: tuple[str, ...]        # a progress answer of the wrong state
    end_refresh_faults: tuple[str, ...]     # an end-of-run refresh without the outcome, or naming the ended run
    never_ended: tuple[str, ...]            # runs with no 'ended' within END_ALLOWANCE_S
    passed: bool                            # every fault tuple empty, created_preparing False, both windows <= START_WINDOW_S, shipped not empty


# -- one request -----------------------------------------------------------------------------------

@dataclass
class _Answer:
    sent: float           # perf_counter just before the request's first byte
    got: float            # perf_counter just after the answer's last byte
    code: int | None      # None: the connection closed without an answer
    raw: bytes
    doc: object

    @property
    def took(self) -> float:
        return self.got - self.sent if self.code is not None else math.inf

    def field(self, name: str) -> object:
        return self.doc.get(name) if isinstance(self.doc, dict) else None


class _Conn:
    """One kept-alive loopback connection to the unit; reopened, untimed, after a close."""

    def __init__(self) -> None:
        self._c: http.client.HTTPConnection | None = None

    def _open(self) -> http.client.HTTPConnection:
        if self._c is None:
            self._c = http.client.HTTPConnection(REACH_HOST, HEALTHY_PORT, timeout=_CALL_TIMEOUT_S)
            self._c.connect()
            assert self._c.sock is not None
            self._c.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        return self._c

    def close(self) -> None:
        if self._c is not None:
            self._c.close()
            self._c = None

    def send(self, method: str, path: str, body: bytes | None) -> _Answer:
        try:
            c = self._open()
        except OSError:
            now = time.perf_counter()
            return _Answer(now, now, None, b"", None)
        headers = {} if body is None else {"Content-Type": "application/json"}
        sent = time.perf_counter()
        try:
            c.request(method, path, body=body, headers=headers)
            resp = c.getresponse()
            raw = resp.read()
            got = time.perf_counter()
            if resp.will_close:
                self.close()
        except (OSError, http.client.HTTPException):
            self.close()
            return _Answer(sent, time.perf_counter(), None, b"", None)
        try:
            doc = json.loads(raw)
        except ValueError:
            doc = None
        return _Answer(sent, got, resp.status, raw, doc)


def _status(a: _Answer) -> str:
    if a.code is None:
        return "closed"
    for name in ("status", "state"):
        value = a.field(name)
        if isinstance(value, str):
            return value
    return str(a.code)


def _idle(a: _Answer) -> bool:
    return (a.field("status") == "unchanged" and isinstance(a.doc, dict) and "names" not in a.doc
            and "run" in a.doc and a.doc["run"] is None)


def _screen(project: str | None, view: str, flt: str | None, part: str, held: Mapping | None = None,
            list_token: str | None = None, fallback: bool = False) -> bytes:
    return json.dumps({"project": project, "fallback": fallback, "view": view, "filter": flt, "part": part,
                       "held": None if held is None else dict(held), "list_token": list_token}).encode("utf-8")


def _held(token: object, parts: str) -> dict[str, str]:
    return {"token": token if isinstance(token, str) else "", "parts": parts}


def _progress(project: str, run_id: str | None) -> bytes:
    return json.dumps({"project": project, "run": run_id}).encode("utf-8")


def _last(answers: list[_Answer], name: str) -> object:
    for a in reversed(answers):
        value = a.field(name)
        if isinstance(value, str):
            return value
    return None


class _Table:
    """The timed rows, shared by every thread of the check."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.rows: list[Timed] = []
        self.idle_big: list[Timed] = []

    def add(self, row: Timed, idle_big: bool = False) -> None:
        with self._lock:
            self.rows.append(row)
            if idle_big:
                self.idle_big.append(row)

    def time(self, conn: _Conn, project: str, view: str | None, flt: str | None, kind: str, condition: str,
             method: str, path: str, body: bytes | None) -> list[_Answer]:
        """Send one read REPEATS times; its row holds the largest round trip and the largest answer."""
        answers = [conn.send(method, path, body) for _ in range(REPEATS)]
        row = Timed(project, view, flt, kind, condition, max(a.took for a in answers), _status(answers[-1]),
                    max(len(a.raw) for a in answers))
        self.add(row, any(_idle(a) and len(a.raw) > IDLE_ANSWER_MAX for a in answers))
        return answers

    def screen(self, conn: _Conn, project: str, view: str, flt: str | None, kind: str, condition: str,
               body: bytes) -> list[_Answer]:
        return self.time(conn, project, view, flt, kind, condition, "POST", SCREEN_PATH, body)


# -- the store's projects and their filter values --------------------------------------------------

def _tool(name: str):
    return next(t for t in TOOLS if t.name == name)


def _fill(pattern: str, values: Mapping[str, str]) -> str:
    out = "/" + pattern.lstrip("/")
    for name, value in values.items():
        out = out.replace("{" + name + "}", urllib.parse.quote(value, safe=""))
    return out


def _call_tool(conn: _Conn, name: str, args: Mapping[str, object]) -> _Answer:
    spec = _tool(name)
    path = _fill(spec.path, {k: str(v) for k, v in args.items() if "{" + k + "}" in spec.path})
    if spec.method == "GET":
        return conn.send("GET", path, None)
    body = dict(args)
    if "actor" in spec.input_schema.get("properties", {}):
        body.setdefault("actor", ACTOR)
    return conn.send(spec.method, path, json.dumps(body).encode("utf-8"))


def _ok(a: _Answer) -> bool:
    return a.code is not None and 200 <= a.code < 300


def _listing(doc: object) -> list:
    if isinstance(doc, list):
        return doc
    if isinstance(doc, dict):
        lists = [v for v in doc.values() if isinstance(v, list)]
        if len(lists) == 1:
            return lists[0]
    return []


def _read_body(head: object, read: str) -> object:
    """A read's body from a decoded head part ({"fields": {read: answer}}), an answer, or a body."""
    if isinstance(head, dict) and isinstance(head.get("fields"), dict):
        head = head["fields"].get(read)
    if isinstance(head, dict) and set(head) == {"status", "body"}:
        return head["body"]
    return head


def _entry_ids(spine_head: object) -> list[str]:
    body = _read_body(spine_head, "spine")
    spine = body.get("spine") if isinstance(body, dict) else None
    rows = spine if isinstance(spine, list) else _listing(body)
    return [r["id"] for r in rows if isinstance(r, dict) and isinstance(r.get("id"), str)]


def _unit_keys(value: object) -> list[str]:
    if isinstance(value, dict):
        found = [value["key"]] if isinstance(value.get("key"), str) else []
        return found + [k for v in value.values() for k in _unit_keys(v)]
    if isinstance(value, list):
        return [k for v in value for k in _unit_keys(v)]
    return []


def filter_values(view: str, spine_head: dict, units_head: dict) -> list[str | None]:
    """[None], plus every entry id the spine read lists for spine, every unit key of the units read for
    order, and every member of LAYERS for read."""
    if view == "spine":
        more = _entry_ids(spine_head)
    elif view == "order":
        more = _unit_keys(_read_body(units_head, "units"))
    elif view == "read":
        more = list(LAYERS)
    else:
        more = []
    return [None, *dict.fromkeys(more)]


def _project_names(conn: _Conn) -> list[str]:
    a = _call_tool(conn, "list_projects", {})
    if not _ok(a):
        raise RunnerError(f"list_projects answered {a.code}: {a.raw[:500]!r}")
    return sorted(p if isinstance(p, str) else p["name"] for p in _listing(a.doc))


def _unlisted(names: list[str]) -> str:
    name = "cost-check-unlisted"
    while name in names:
        name += "-x"
    return name


def _fresh_name(names: list[str], base: str) -> str:
    name, n = base, 1
    while name in names:
        n += 1
        name = f"{base}-{n}"
    return name


def _request_id(conn: _Conn, project: str) -> str | None:
    a = _call_tool(conn, "post_request", {"type": "initiate", "title": f"cost check {project}", "project": project})

    def strings(v: object) -> list[str]:
        if isinstance(v, str):
            return [v]
        if isinstance(v, dict):
            return [s for x in v.values() for s in strings(x)]
        if isinstance(v, list):
            return [s for x in v for s in strings(x)]
        return []

    return next((s for s in strings(a.doc) if s.startswith("msg-")), None) if _ok(a) else None


# -- the start --------------------------------------------------------------------------------------

def _start(rebuilt: UnitCommand, check_root: str, own_env, launcher: Launcher) -> Started:
    unit = start(rebuilt, START_VARIANT, check_root, own_env, launcher)
    if unit.outcome != "listening":
        stop(unit)
        raise RunnerError(f"{rebuilt.label} start was {unit.outcome!r}, not 'listening': "
                          f"{unit.stderr.decode(errors='replace')[-2000:]}")
    return unit


def _script(hold: int | None) -> Script:
    return Script(issues=(), links=(), next_number=1, next_id=1, user={"login": ACTOR, "id": 1}, push=True,
                  refuse={}, unanswered=frozenset(), hold=hold)


@dataclass
class _Faults:
    slow_node_reads: list[str] = field(default_factory=list)
    late_freshness: list[str] = field(default_factory=list)
    preparing_after_window: list[str] = field(default_factory=list)
    fallback_faults: list[str] = field(default_factory=list)
    shipped: list[str] = field(default_factory=list)
    not_shippable: list[str] = field(default_factory=list)
    run_part_faults: list[str] = field(default_factory=list)
    progress_faults: list[str] = field(default_factory=list)
    end_refresh_faults: list[str] = field(default_factory=list)
    never_ended: list[str] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def add(self, name: str, text: str) -> None:
        with self.lock:
            getattr(self, name).append(text)


def _window(conn: _Conn, projects: list[str], began: float, faults: _Faults, what: str,
            names_wanted: list[str] | None = None) -> float:
    """Send a whole read for each project every START_POLL_S until each answers 'parts'; the time from
    began to the last first 'parts', inf when one never does within WINDOW_CAP windows."""
    ready: dict[str, float] = {}
    deadline = began + WINDOW_CAP * START_WINDOW_S
    while len(ready) < len(projects) and time.perf_counter() < deadline:
        tick = time.perf_counter()
        for p in projects:
            if p in ready:
                continue
            a = conn.send("POST", SCREEN_PATH, _screen(p, WINDOW_VIEW, None, "whole"))
            if names_wanted is not None:
                names = a.field("names")
                listed = set(names) if isinstance(names, list) else set()
                if not set(names_wanted) <= listed:
                    faults.add("fallback_faults", f"{what}: the first answer lists {sorted(listed)}, "
                                                  f"not every stored project {names_wanted}")
                names_wanted = None
            status = _status(a)
            if status == "parts":
                ready[p] = a.got - began
            elif status == "preparing":
                if a.sent - began >= START_WINDOW_S:
                    faults.add("preparing_after_window",
                               f"{what}: {p} answered 'preparing' to a read sent {a.sent - began:.2f} s in")
            else:
                faults.add("fallback_faults", f"{what}: the whole read of {p} answered {status!r}")
        time.sleep(max(0.0, tick + START_POLL_S - time.perf_counter()))
    if len(ready) < len(projects):
        return math.inf
    return max(ready.values(), default=0.0)


# -- the screen passes ------------------------------------------------------------------------------

def _screen_reads(table: _Table, conn: _Conn, project: str, view: str, flt: str | None,
                  condition: str) -> dict[str, list[_Answer]]:
    """The six screen read kinds for one project, view and filter value, each REPEATS times."""
    out: dict[str, list[_Answer]] = {}

    def t(kind: str, body: bytes) -> None:
        out[kind] = table.screen(conn, project, view, flt, kind, condition, body)

    t("head", _screen(project, view, flt, "head"))
    token = _last(out["head"], "token")
    t("rest_on_head", _screen(project, view, flt, "rest", _held(token, "head")))
    t("whole", _screen(project, view, flt, "whole"))
    token = _last(out["whole"], "token") or token
    list_token = _last(out["whole"], "list_token")
    t("whole_on_head", _screen(project, view, flt, "whole", _held(token, "head")))
    t("ask_on_whole", _screen(project, view, flt, "whole", _held(token, "whole"),
                              list_token if isinstance(list_token, str) else None))
    t("open", _screen(project, view, flt, "whole", fallback=True))
    return out


def _screen_pass(table: _Table, faults: _Faults, condition: str, projects: list[str],
                 filters: Mapping[str, Mapping[str, list[str | None]]], unlisted: str) -> None:
    conn = _Conn()
    try:
        for p in projects:
            for view in VIEW_NAMES:
                for flt in filters[p][view]:
                    _screen_reads(table, conn, p, view, flt, condition)
        for view in VIEW_NAMES:
            for sent in (None, unlisted):
                answers = table.screen(conn, sent or "", view, None, "open", condition,
                                       _screen(sent, view, None, "whole", fallback=True))
                for a in answers:
                    names = a.field("names")
                    first = names[0] if isinstance(names, list) and names else None
                    if first is None or a.field("project") != first:
                        faults.add("fallback_faults", f"{condition}: open of {view} with project {sent!r} "
                                                      f"answered for {a.field('project')!r}, not {first!r}")
        for kind, (method, path) in (("counts", COUNTS_ROUTE), ("page", (PAGE_METHOD, PAGE_ROUTE))):
            answers = table.time(conn, "", None, None, kind, condition, method, path, None)
            worst = max(a.took for a in answers)
            if worst > NODE_TIMEOUT_S or any(not _ok(a) for a in answers):
                faults.add("slow_node_reads", f"{condition}: {kind} {method} {path} took {worst:.3f} s, "
                                              f"answered {[a.code for a in answers]}")
    finally:
        conn.close()


class _Writer:
    """One WRITE_TOOLS call every WRITE_PERIOD_S to the loaded projects in turn; while tracking, each
    admitted write's change is followed by a page-like loop of asks."""

    def __init__(self, table: _Table, faults: _Faults, projects: list[str], targets: Mapping[str, str | None]):
        self._table, self._faults, self._projects, self._targets = table, faults, projects, targets
        self._stop = threading.Event()
        self.tracking = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._asks: list[threading.Thread] = []
        self.began = time.perf_counter()

    def start(self) -> None:
        self.tracking.set()
        self.began = time.perf_counter()
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join()

    def join_asks(self) -> None:
        for t in list(self._asks):
            t.join()

    def _args(self, tool: str, project: str, n: int) -> dict[str, object]:
        if tool == "post_request":
            return {"type": "comment", "project": project, "title": f"cost check write {n}",
                    "body": "a write sent by the cost check"}
        return {"project": project, "target": self._targets.get(project) or "", "kind": "additive",
                "claim": f"cost check write {n}"}

    def _run(self) -> None:
        conn = _Conn()
        n = 0
        due = time.perf_counter()
        try:
            while not self._stop.is_set():
                project = self._projects[n % len(self._projects)]
                tool = WRITE_TOOLS[(n + n // len(self._projects)) % len(WRITE_TOOLS)]
                before = conn.send("POST", SCREEN_PATH, _screen(project, FRESH_VIEW, None, "whole"))
                written = _call_tool(conn, tool, self._args(tool, project, n))
                token, list_token = before.field("token"), before.field("list_token")
                if self.tracking.is_set() and _ok(written) and isinstance(token, str):
                    label = f"{tool} on {project} at {written.got - self.began:.1f} s"
                    ask = threading.Thread(target=self._follow, daemon=True,
                                           args=(project, token, list_token, written.got, label))
                    self._asks.append(ask)
                    ask.start()
                n += 1
                due += WRITE_PERIOD_S
                self._stop.wait(max(0.0, due - time.perf_counter()))
        finally:
            conn.close()

    def _follow(self, project: str, held: str, list_token: object, written_at: float, label: str) -> None:
        conn = _Conn()
        try:
            for k in (1, 2):
                time.sleep(max(0.0, written_at + k * ASK_INTERVAL_S - time.perf_counter()))
                answers = self._table.screen(
                    conn, project, FRESH_VIEW, None, "ask_on_whole", "loaded",
                    _screen(project, FRESH_VIEW, None, "whole", _held(held, "whole"),
                            list_token if isinstance(list_token, str) else None))
                if any(_status(a) == "parts" and a.field("token") != held for a in answers):
                    return
            self._faults.add("late_freshness", label)
        finally:
            conn.close()


# -- the Ship pass ----------------------------------------------------------------------------------

class _Releaser:
    """Releases the stand-in's hold RUN_HOLD_S after it arrived; stop() releases a hold still waiting."""

    def __init__(self, standin: StandIn) -> None:
        self._standin = standin
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def _run(self) -> None:
        while not self._standin.held():
            if self._stop.wait(0.05):
                return
        if not self._stop.wait(RUN_HOLD_S):
            self._standin.release()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join()
        if self._standin.held():
            self._standin.release()


def _run_of(a: _Answer) -> str | None:
    run = a.field("run")
    return run.get("id") if isinstance(run, dict) and isinstance(run.get("id"), str) else None


def _records(rest: object, read: str, run_id: str) -> int:
    """How many records of one events read in a ship rest part mention run_id."""

    def mentions(v: object) -> bool:
        if isinstance(v, dict):
            return any(mentions(x) for x in v.values())
        if isinstance(v, list):
            return any(mentions(x) for x in v)
        return v == run_id

    return sum(1 for r in _listing(_read_body(rest, read)) if mentions(r))


def _ship_records(doc: object, run_id: str) -> int:
    rest = doc.get("rest") if isinstance(doc, dict) else None
    return _records(rest, "emitted", run_id) + _records(rest, "ship_failed", run_id)


def _ship_one(table: _Table, faults: _Faults, standin: StandIn, project: str) -> None:
    standin.reset(_script(RUN_HOLD_INDEX))
    conn = _Conn()
    before = conn.send("POST", SCREEN_PATH, _screen(project, "ship", None, "whole"))
    action = next(a for a in ACTIONS if a.name == SHIP_ACTION)
    path = _fill(action.path, {"project": project})
    pressed: dict[str, _Answer] = {}

    def press() -> None:
        own = _Conn()
        try:
            pressed["a"] = own.send(action.method, path, b"")
        finally:
            own.close()

    presser = threading.Thread(target=press, daemon=True)
    releaser = _Releaser(standin)
    press_sent = time.perf_counter()
    presser.start()
    releaser.start()

    screens: list[_Answer] = []
    progress: list[tuple[str, _Answer]] = []
    named: str | None = None        # the id the latest screen answer naming a run named
    ship_token: object = None       # the Ship screen's token as last answered
    list_token: object = None
    ended: _Answer | None = None
    last_screens = -math.inf

    def progress_round() -> None:
        nonlocal ended
        for kind, run_id in (("progress_named", named), ("progress_none", None),
                             ("progress_earlier", EARLIER_RUN_ID)):
            answers = table.time(conn, project, None, None, kind, "ship", "POST", PROGRESS_PATH,
                                 _progress(project, run_id))
            progress.extend((kind, a) for a in answers)
            if kind == "progress_named" and run_id is not None and ended is None:
                ended = next((a for a in answers if _status(a) == "ended"), None)

    def screen_round() -> None:
        nonlocal named, ship_token, list_token
        for view in VIEW_NAMES:
            for answers in _screen_reads(table, conn, project, view, None, "ship").values():
                for a in answers:
                    screens.append(a)
                    if _run_of(a) is not None:
                        named = _run_of(a)
                    if isinstance(a.field("list_token"), str):
                        list_token = a.field("list_token")
                    if view == "ship" and _status(a) in ("parts", "unchanged") and isinstance(a.field("token"), str):
                        ship_token = a.field("token")

    try:
        while True:
            tick = time.perf_counter()
            if "a" in pressed and not _ok(pressed["a"]):
                break
            progress_round()
            if ended is not None:
                break
            if tick - last_screens >= SHIP_SCREEN_PERIOD_S:
                last_screens = tick
                screen_round()
            if tick - press_sent > END_ALLOWANCE_S:
                break
            time.sleep(max(0.0, tick + SHIP_PROGRESS_INTERVAL_S - time.perf_counter()))
        presser.join(_CALL_TIMEOUT_S)
        answer = pressed.get("a")
        if answer is not None:
            table.add(Timed(project, None, None, SHIP_ACTION, "ship", answer.took, str(answer.code),
                            len(answer.raw)))
        if answer is None or not _ok(answer):
            faults.add("not_shippable", project)
            return
        faults.add("shipped", project)
        if ended is None:
            faults.add("never_ended", project)
            return

        refresh = table.screen(conn, project, "ship", None, "end_refresh", "ship",
                               _screen(project, "ship", None, "whole", _held(ship_token, "whole"),
                                       list_token if isinstance(list_token, str) else None))
        units = _call_tool(conn, "get_units", {"project": project})
        progress_round()   # the reads after the 'ended', which must never answer running
        _judge_run(faults, project, screens, progress, answer, ended, ship_token, before, refresh[-1], units)
    finally:
        releaser.stop()
        conn.close()


def _judge_run(faults: _Faults, project: str, screens: list[_Answer], progress: list[tuple[str, _Answer]],
               pressed: _Answer, ended: _Answer, ship_token: object, before: _Answer, refresh: _Answer,
               units: _Answer) -> None:
    run_ids = [_run_of(a) for a in screens if _run_of(a) is not None]
    run = run_ids[0] if run_ids else None
    live = [a for kind, a in progress if kind != "progress_earlier" and _status(a) in ("running", "finishing")]
    last_live = max((a.sent for a in live), default=-math.inf)
    visible = min((a.got for a in screens if _run_of(a) is not None), default=math.inf)

    for a in screens:
        rid = _run_of(a)
        if a.sent >= visible and rid is not None and rid != run:
            faults.add("run_part_faults", f"{project}: a screen answer names run {rid}, not {run}")
        if a.sent >= pressed.got and rid is None and a.got <= last_live:
            faults.add("run_part_faults", f"{project}: a screen answer sent {a.sent - pressed.sent:.2f} s after "
                                          f"the press, before the run's 'ended', has run part {a.field('run')!r}")

    first_named = min((a.got for _, a in progress if _status(a) == "running" and _run_of(a) == run
                       and run is not None), default=math.inf)
    for kind, a in progress:
        state = _status(a)
        keys = set(a.doc) if isinstance(a.doc, dict) else set()
        if state not in PROGRESS_KEYS or keys != PROGRESS_KEYS[state]:
            faults.add("progress_faults", f"{project}: {kind} answered {a.code} {a.raw[:300]!r}")
            continue
        if kind == "progress_earlier":
            if state == "running":
                faults.add("progress_faults", f"{project}: progress_earlier answered running")
            continue
        if a.sent >= first_named and a.got <= pressed.got and state not in ("running", "finishing"):
            faults.add("progress_faults", f"{project}: {kind} answered {state} while the press was awaited")
        if a.sent >= ended.got and state == "running":
            faults.add("progress_faults", f"{project}: {kind} answered running after the run's 'ended'")

    run_id = pressed.field("run_id")
    if _status(refresh) != "parts" or refresh.field("token") == ship_token:
        faults.add("end_refresh_faults", f"{project}: the end-of-run refresh answered {_status(refresh)} "
                                         f"with token {refresh.field('token')!r} (held {ship_token!r})")
    if not isinstance(run_id, str):
        faults.add("end_refresh_faults", f"{project}: the press's answer names no run_id: {pressed.raw[:300]!r}")
    elif _ship_records(refresh.doc, run_id) != _ship_records(before.doc, run_id) + 1:
        faults.add("end_refresh_faults",
                   f"{project}: the refresh's emitted and ship_failed reads hold "
                   f"{_ship_records(refresh.doc, run_id)} records of run {run_id}, before the press "
                   f"{_ship_records(before.doc, run_id)}")
    head = refresh.doc.get("head") if isinstance(refresh.doc, dict) else None
    if not _ok(units) or _read_body(head, "units") != units.doc:
        faults.add("end_refresh_faults", f"{project}: the refresh's units read is not the unit's own "
                                         f"get_units read after the run")
    if run is not None and _run_of(refresh) == run:
        faults.add("end_refresh_faults", f"{project}: the refresh's run part names the ended run {run}")


# -- the fork, the creation and the empty store ----------------------------------------------------

def _fork_and_create(conn: _Conn, faults: _Faults, largest: str | None, names: list[str]) -> tuple[float, bool]:
    fork_window = math.inf
    if largest is not None:
        fork = _fresh_name(names, "cost-fork")
        rid = _request_id(conn, fork)
        a = _call_tool(conn, "fork_project", {"project": largest, "name": fork, "in_response_to": rid or ""})
        if _ok(a):
            fork_window = _window(conn, [fork], a.got, faults, "fork")
        else:
            faults.add("fallback_faults", f"fork of {largest} answered {a.code}: {a.raw[:300]!r}")
    empty = _fresh_name(names, "cost-empty")
    rid = _request_id(conn, empty)
    a = _call_tool(conn, "create_project", {"project": empty, "in_response_to": rid or ""})
    if not _ok(a):
        faults.add("fallback_faults", f"creating {empty} answered {a.code}: {a.raw[:300]!r}")
        return fork_window, False
    head = conn.send("POST", SCREEN_PATH, _screen(empty, WINDOW_VIEW, None, "head"))
    return fork_window, _status(head) == "preparing"


def _empty_store(check_root: str, pristine_store: str) -> None:
    """The store copy replaced by one holding each of the pristine store's folders, empty."""
    store = os.path.join(check_root, STORE)
    shutil.rmtree(store)
    os.mkdir(store)
    for name in os.listdir(pristine_store):
        if os.path.isdir(os.path.join(pristine_store, name)):
            os.mkdir(os.path.join(store, name))


# -- the check --------------------------------------------------------------------------------------

def run(rebuilt: UnitCommand, check_root: str, pristine_store: str, pristine_prompts: str, own_env,
        launcher: Launcher, standin: StandIn) -> CostReport:
    if launcher is None:
        raise ValueError("the cost check starts the unit only through the shared launch's Launcher")
    table = _Table()
    faults = _Faults()

    restore(check_root, pristine_store, pristine_prompts)
    standin.reset(_script(None))
    began = time.perf_counter()
    unit = _start(rebuilt, check_root, own_env, launcher)
    writer: _Writer | None = None
    conn = _Conn()
    try:
        stored = _project_names(conn)
        start_window = _window(conn, stored, began, faults, "start", names_wanted=stored)

        heads: dict[str, tuple[dict, dict]] = {}
        for p in stored:
            spine = conn.send("POST", SCREEN_PATH, _screen(p, "spine", None, "head")).field("head")
            order = conn.send("POST", SCREEN_PATH, _screen(p, "order", None, "head")).field("head")
            heads[p] = (spine if isinstance(spine, dict) else {}, order if isinstance(order, dict) else {})
        filters = {p: {v: filter_values(v, *heads[p]) for v in VIEW_NAMES} for p in stored}
        ranked = sorted(stored, key=lambda p: (-len(_entry_ids(heads[p][0])), p))
        unlisted = _unlisted(stored)

        _screen_pass(table, faults, "quiet", stored, filters, unlisted)

        loaded = ranked[:LOADED_PROJECTS]
        if loaded:
            targets = {p: next(iter(_entry_ids(heads[p][0])), None) for p in loaded}
            writer = _Writer(table, faults, loaded, targets)
            writer.start()
        _screen_pass(table, faults, "loaded", stored, filters, unlisted)
        if writer is not None:
            writer.tracking.clear()

        for p in stored:
            _ship_one(table, faults, standin, p)
        standin.reset(_script(None))

        if writer is not None:
            writer.stop()
            writer.join_asks()
            writer = None
        fork_window, created_preparing = _fork_and_create(conn, faults, ranked[0] if ranked else None, stored)
    finally:
        conn.close()
        if writer is not None:
            writer.stop()
            writer.join_asks()
        stop(unit)

    restore(check_root, pristine_store, pristine_prompts)
    _empty_store(check_root, pristine_store)
    unit = _start(rebuilt, check_root, own_env, launcher)
    conn = _Conn()
    try:
        a = conn.send("POST", SCREEN_PATH, _screen(None, WINDOW_VIEW, None, "whole", fallback=True))
        if a.code != 200 or _status(a) != "no_project":
            faults.add("fallback_faults", f"open on an empty store answered {a.code} {a.raw[:300]!r}")
    finally:
        conn.close()
        stop(unit)

    timed = tuple(table.rows)
    for t in timed:   # every timed read is sent after the start window closed
        if t.status == "preparing":
            faults.add("preparing_after_window", f"{t.condition}: {t.kind} of {t.project} {t.view} {t.filter}")
    over =tuple(t for t in timed if t.kind in READ_KINDS and t.worst_s > REQUEST_TIME_BUDGET_S)
    fault_tuples = {name: tuple(getattr(faults, name)) for name in (
        "slow_node_reads", "late_freshness", "preparing_after_window", "fallback_faults", "run_part_faults",
        "progress_faults", "end_refresh_faults", "never_ended")}
    idle_big = tuple(table.idle_big)
    passed = (not over and not idle_big and not any(fault_tuples.values()) and not created_preparing
              and start_window <= START_WINDOW_S and fork_window <= START_WINDOW_S and bool(faults.shipped))
    return CostReport(
        timed=timed, over_budget=over, idle_too_big=idle_big, start_window_s=start_window,
        fork_window_s=fork_window, created_preparing=created_preparing, shipped=tuple(faults.shipped),
        not_shippable=tuple(faults.not_shippable), passed=passed, **fault_tuples)
