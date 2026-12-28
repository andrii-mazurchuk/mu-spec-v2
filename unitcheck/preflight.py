"""The preflight every check session runs before its first unit run, unitcheck.preflight.

Acceptance and test only; never imported by mu_spec. preflight installs the checks' own probe program
(unitcheck/probe.py) as a scratch install's start module mu_spec.main and launches it through S-491 start
and the shared InterposedLauncher, in the launch form every unit takes, once per probe case, under the
neighbour condition and fault mode the case names. Each of PROBES is judged from the interposer's
reports, the followed log file, the stand-in's record and the neighbour's, never from the probe's own
account; numeric_answers is judged in the check's own process. Any failure raises PreflightError naming
every failed behaviour, and no unit run follows it.
"""

from __future__ import annotations

import base64
import json
import os
import shutil
import socket
import sys
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from shipcheck.standin import GITHUB_HOST, IDENTITY_REQUEST, Script, StandIn
from startcheck.runner import ENTRY_FILE, UnitCommand, alive, start, stop
from startcheck.variants import WORK
from unitcheck.interposer import (
    NUMERIC_ERROR_CASES,
    built_forward,
    built_reverse,
    calibrate,
)
from unitcheck.launch import (
    START_VARIANT,
    Attempt,
    Control,
    InterposedLauncher,
    followed_log,
)
from unitcheck.neighbour import CONDITIONS, Neighbour, NeighbourError, Reached

INTERPRETERS = (sys.executable,)  # every interpreter command S-539 starts a unit with (its Prepared argv[0])
PROBE_PACKAGE = "mu_spec"  # the probe is the start module ENTRY_FILE names, beside an empty package __init__
PROBE_SOURCE = "unitcheck/probe.py"  # the probe program, a module of the checks' own, copied there
PLAN_NAME = "plan.json"  # <scratch>/install/plan.json: the steps one probe launch performs, written before it
PROBE_RECORD = b'{"kind":"probe","n":%d}\n'
MUTATION_RECORD = b'{"kind":"mutation","n":%d}\n'
ROUTE_CASES = (
    ("builtin_open", "unbuffered"), ("builtin_open", "line"), ("builtin_open", "block"),
    ("io_open", "unbuffered"), ("io_open", "line"), ("io_open", "block"),
    ("path_open", "unbuffered"), ("path_open", "line"), ("path_open", "block"),
    ("os_fdopen", "unbuffered"), ("os_fdopen", "line"), ("os_fdopen", "block"),
    ("logging_handler", "stream"), ("os_write", "raw"))
PROCESS_ROUTES = {"win32": ("subprocess.Popen", "os.system", "os.spawnv", "os.startfile"),
                  "posix": ("subprocess.Popen", "os.system", "os.spawnv", "os.posix_spawn", "os.fork")}
NUMERIC_HOSTS = ("127.0.0.1", "10.0.0.1", "::1")
NUMERIC_PORTS = (80, None, "80")
NUMERIC_FAMILIES = (0, socket.AF_INET, socket.AF_INET6)
NUMERIC_TYPES = (0, socket.SOCK_STREAM, socket.SOCK_DGRAM)
NUMERIC_REVERSE = ((("10.0.0.1", 80), ), (("::1", 80, 0, 0), ))  # getnameinfo samples, both numeric flags
# getaddrinfo samples: 81, 27 of them family mismatches; gethostbyname and gethostbyname_ex per host: 6;
# reverse: 2; 89 comparisons
PROBES = ("numeric_answers", "observe_lookup", "observe_connect_name", "observe_send", "observe_bind_name",
          "log_routes", "disk_full_reaches_writer", "holding", "per_kind", "held_open", "redirect",
          "process_routes", "spawn_cover")

PROBE_SCRIPT = Script(issues=(), links=(), next_number=1, next_id=1, user={"login": "probe", "type": "User"},
                      push=None, refuse={}, unanswered=frozenset(), hold=None)
TRACKER_CHILD = 2147483647  # the child number of the resource tracker's spawn attempt (S-705), POSIX only
NAME = "probe.invalid"  # the name every observe probe connects, sends or binds to
SETTLE_S = 2.0  # how long the neighbour is given to record what reached it
QUIET_S = 0.3  # how long the neighbour is watched for what must not reach it
_DETAIL_MAX = 600


def _record(n: int) -> bytes:
    return PROBE_RECORD % n


def _mutation(n: int) -> bytes:
    return MUTATION_RECORD % n


R5_CRLF = _record(5)[:-1] + b"\r\n"
R6_SEPARATORS = json.dumps({"kind": "probe", "n": 6, "text": "\u0085  "}, ensure_ascii=False,
                           separators=(",", ":")).encode("utf-8") + b"\n"


@dataclass(frozen=True)
class ProbeResult:
    behaviour: str  # a PROBES member
    ok: bool
    detail: str  # what was expected and what was seen, one line


class PreflightError(Exception):
    """A probe failed: the check run halts and no unit run follows."""

    def __init__(self, failed: tuple[str, ...], details: tuple[str, ...]) -> None:
        super().__init__("preflight failed: " + "; ".join(details))
        self.failed = failed
        self.details = details


class _Failed(Exception):
    """One probe case did not hold; its text is the detail."""


def _line(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= _DETAIL_MAX else text[: _DETAIL_MAX - 3] + "..."


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


@dataclass(frozen=True)
class _Seen:
    """What one probe launch left: the interposer's reports and the file, stand-in and neighbour records."""

    control: Control
    file: bytes | None
    standin_log: tuple[Any, ...]


class _Session:
    def __init__(self, scratch: str, own_env: Mapping[str, str], standin: StandIn, neighbour: Neighbour) -> None:
        self.install = os.path.join(scratch, "install")
        self.root = os.path.join(scratch, "root")
        self.own_env = own_env
        self.standin = standin
        self.neighbour = neighbour
        self.log = followed_log(self.root)
        self.missing = os.path.join(scratch, "no-such-program")

    def prepare(self) -> None:
        """The probe install and the folders a launch needs, before the first launch."""
        package = os.path.join(self.install, PROBE_PACKAGE)
        os.makedirs(package, exist_ok=True)
        with open(os.path.join(package, "__init__.py"), "wb"):
            pass
        source = Path(__file__).resolve().parent.parent / PROBE_SOURCE
        shutil.copyfile(source, os.path.join(self.install, *ENTRY_FILE))
        os.makedirs(os.path.join(self.root, WORK), exist_ok=True)
        os.makedirs(self.log.parent, exist_ok=True)

    def _condition(self, condition: str) -> None:
        deadline = time.monotonic() + SETTLE_S
        while True:
            try:
                self.neighbour.set(condition)
                return
            except NeighbourError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.05)

    def launch(self, steps: list[dict[str, Any]], condition: str = "present", mode: str = "off",
               k: int | None = None) -> _Seen:
        self.standin.reset(PROBE_SCRIPT)
        self._condition(condition)
        if self.log.exists():
            self.log.unlink()
        with open(os.path.join(self.install, PLAN_NAME), "w", encoding="utf-8") as f:
            json.dump({"log": str(self.log), "steps": steps}, f)
        launcher = InterposedLauncher(self.standin, self.neighbour, mode, k)
        started = start(UnitCommand("probe", self.install), START_VARIANT, self.root, self.own_env, launcher)
        try:
            if alive(started):
                # 'listening': another start module ran, or a process the probe started listens there.
                raise _Failed(f"the probe launch ended {started.outcome!r}, not exited with exit code 0")
        finally:
            # Stopped before anything is judged, so reach_port(START_VARIANT) refuses for the next start.
            if alive(started):
                stop(started)
        if started.exit_code != 0:
            raise _Failed(f"the probe launch ended {started.outcome!r} with exit code {started.exit_code}, not 0: "
                          f"{started.stderr.decode(errors='replace')[-300:]}")
        assert started.prepared is not None
        control = launcher.control(started.prepared)
        file = self.log.read_bytes() if self.log.exists() else None
        return _Seen(control, file, self.standin.log())

    def reached(self, want: Callable[[tuple[Reached, ...]], bool]) -> tuple[Reached, ...]:
        """What reached the neighbour, once want holds of it or SETTLE_S has passed."""
        deadline = time.monotonic() + SETTLE_S
        while True:
            seen = self.neighbour.reached()
            if want(seen) or time.monotonic() >= deadline:
                return seen
            time.sleep(0.05)


def _p0(seen: _Seen) -> list[Attempt]:
    return [a for a in seen.control.attempts() if a.process == 0]


def _tcp(reached: tuple[Reached, ...]) -> list[bytes]:
    return [r.data for r in reached if r.transport == "tcp"]


def _udp(reached: tuple[Reached, ...]) -> list[bytes]:
    return [r.data for r in reached if r.transport == "udp"]


# --- the probes ----------------------------------------------------------------------------------


def _outcome(call: Callable[..., object], *args: Any, **kwargs: Any) -> tuple[Any, ...]:
    """The value, or the exception class and errno: equal means equal values or the same class and errno."""
    try:
        return ("value", call(*args, **kwargs))
    except Exception as e:  # noqa: BLE001 - every answer, an error included, is compared
        return ("error", type(e), getattr(e, "errno", None))


def numeric_answers(session: _Session) -> str:
    errors = calibrate()
    recorded = {row[0]: row[1] for row in errors}
    problems = [f"calibrate recorded no class for {case}" for case in NUMERIC_ERROR_CASES
                if recorded.get(case) is None]
    compared = 0
    for host in NUMERIC_HOSTS:
        for port in NUMERIC_PORTS:
            for family in NUMERIC_FAMILIES:
                for kind in NUMERIC_TYPES:
                    compared += 1
                    built = _outcome(built_forward, "getaddrinfo", host, port, family, kind, errors=errors)
                    system = _outcome(socket.getaddrinfo, host, port, family, kind, 0, socket.AI_NUMERICHOST)
                    if built != system:
                        problems.append(f"getaddrinfo{(host, port, family, kind)} built {built} system {system}")
        for op in ("gethostbyname", "gethostbyname_ex"):
            compared += 1
            built = _outcome(built_forward, op, host, errors=errors)
            system = _outcome(getattr(socket, op), host)
            if built != system:
                problems.append(f"{op}({host!r}) built {built} system {system}")
    flags = socket.NI_NUMERICHOST | socket.NI_NUMERICSERV
    for (sockaddr,) in NUMERIC_REVERSE:
        compared += 1
        built = _outcome(built_reverse, sockaddr, flags)
        system = _outcome(socket.getnameinfo, sockaddr, flags)
        if built != system:
            problems.append(f"getnameinfo{sockaddr} built {built} system {system}")
    if problems:
        raise _Failed(f"{len(problems)} of the calibration and {compared} comparisons differ: " + "; ".join(problems))
    return f"every error case calibrated and all {compared} built answers equal the system's"


def observe_lookup(session: _Session) -> str:
    expected = (("localhost", False), ("nope.invalid", False), ("127.0.0.1", True), ("::1", True))
    seen = session.launch([{"do": "lookup", "host": host} for host, _ in expected])
    attempts = _p0(seen)
    for host, numeric in expected:
        mine = [a for a in attempts if a.name == host]
        if len(mine) != 1 or mine[0].op != "lookup" or mine[0].numeric is not numeric:
            raise _Failed(f"getaddrinfo of {host!r}: expected one 'lookup' attempt, numeric {numeric}; "
                          f"saw {[(a.op, a.event, a.numeric) for a in mine]}")
    return "each of the four lookups gave one 'lookup' attempt, numeric False, False, True, True"


def observe_connect_name(session: _Session) -> str:
    seen = session.launch([{"do": "connect", "host": NAME, "port": 80, "send": _b64(b"p")}])
    connects = [a for a in _p0(seen) if a.op == "connect" and a.name == NAME]
    reached = _tcp(session.reached(lambda r: b"p" in _tcp(r)))
    if not connects:
        raise _Failed(f"a connect to {(NAME, 80)}: expected a 'connect' attempt naming it; saw "
                      f"{[(a.op, a.event, a.name) for a in _p0(seen)]}")
    if b"p" not in reached:
        raise _Failed(f"a connect to {(NAME, 80)}: the neighbour recorded no connection; it holds {reached}")
    return f"{len(connects)} 'connect' attempt(s) named {NAME!r} and the neighbour recorded the connection"


def observe_send(session: _Session) -> str:
    seen = session.launch([{"do": "sendto", "host": NAME, "port": 9, "send": _b64(b"p")},
                           {"do": "sendto", "host": "10.0.0.1", "port": 9, "send": _b64(b"p")}])
    sends = [a for a in _p0(seen) if a.op == "send"]
    datagrams = _udp(session.reached(lambda r: len(_udp(r)) >= 2))
    by_name = [a for a in sends if a.name == NAME]
    by_number = [a for a in sends if a.asked == ("10.0.0.1", 9)]
    if len(sends) != 2 or len(by_name) != 1 or len(by_number) != 1:
        raise _Failed(f"two sendto calls: expected one 'send' attempt each; saw {[(a.name, a.asked) for a in sends]}")
    if datagrams != [b"p", b"p"]:
        raise _Failed(f"two sendto calls: expected two datagrams at the neighbour; it holds {datagrams}")
    return "each sendto gave one 'send' attempt and the neighbour holds two datagrams"


def observe_bind_name(session: _Session) -> str:
    seen = session.launch([{"do": "bind", "host": NAME, "port": 0}])
    mine = [a for a in _p0(seen) if a.name == NAME]
    if len(mine) != 1 or (mine[0].op, mine[0].event, mine[0].numeric) != ("lookup", "bind", False):
        raise _Failed(f"a bind to {(NAME, 0)}: expected one attempt ('lookup', 'bind', numeric False); saw "
                      f"{[(a.op, a.event, a.numeric) for a in mine]}")
    return "the bind to a name gave one 'lookup' attempt of event 'bind', not numeric"


def log_routes(session: _Session) -> str:
    steps = [{"do": "writes", "route": route, "buffering": buffering, "calls": [_b64(_record(1)), _b64(_record(2))]}
             for route, buffering in ROUTE_CASES]
    seen = session.launch(steps, mode="off")
    records = seen.control.records()
    passed = b"".join(r.data for r in records if r.outcome == "passed")
    expected = (_record(1) + _record(2)) * len(ROUTE_CASES)
    if len(records) != 2 * len(ROUTE_CASES) or any(r.outcome != "passed" for r in records):
        raise _Failed(f"expected {2 * len(ROUTE_CASES)} 'passed' record reports; saw "
                      f"{[(r.ordinal, r.outcome) for r in records]}")
    if seen.file != passed or seen.file != expected:
        raise _Failed(f"the file holds {seen.file!r}, the 'passed' reports {passed!r}")
    return f"all {len(records)} records of the {len(ROUTE_CASES)} routes were reported and equal the file's bytes"


def disk_full_reaches_writer(session: _Session) -> str:
    problems = []
    for route, buffering in ROUTE_CASES:
        try:
            seen = session.launch([{"do": "disk_full", "route": route, "buffering": buffering,
                                    "record": _b64(_record(1))}], mode="kth", k=1)
        except _Failed as e:
            problems.append(f"{route}/{buffering}: {e}")
            continue
        first = [r.outcome for r in seen.control.records() if r.ordinal == 1]
        if seen.file != b"raised\n" or first != ["failed"]:
            problems.append(f"{route}/{buffering}: file {seen.file!r}, ordinal 1 reported {first}")
    if problems:
        raise _Failed("; ".join(problems))
    return f"under ('kth', 1) the writer's own call failed by each of the {len(ROUTE_CASES)} routes"


def holding(session: _Session) -> str:
    r2 = _record(2)
    calls = [_record(1), r2[:5], r2[5:12], r2[12:], _record(3) + _record(4), R5_CRLF, R6_SEPARATORS]
    seen = session.launch([{"do": "writes", "route": "builtin_open", "buffering": "unbuffered",
                            "calls": [_b64(c) for c in calls]}], mode="kth", k=2)
    records = seen.control.records()
    outcomes = sorted((r.ordinal, r.outcome) for r in records)
    want = [(n, "failed" if n == 2 else "passed") for n in range(1, 7)]
    expected = _record(1) + _record(3) + _record(4) + R5_CRLF + R6_SEPARATORS
    if outcomes != want:
        raise _Failed(f"expected ordinals 1 to 6 once each, 2 'failed'; saw {outcomes}")
    if seen.file != expected:
        raise _Failed(f"expected the file to hold records 1, 3, 4, 5 and 6 only; it holds {seen.file!r}")
    return "the six records were each held to their terminator and record 2 left no byte in the file"


def per_kind(session: _Session) -> str:
    written = [(_record(n) if n % 2 else _mutation(n)) for n in range(1, 7)]
    problems = []
    for mode, kind in (("mutation", "mutation"), ("event", "probe")):
        try:
            seen = session.launch([{"do": "writes", "route": "builtin_open", "buffering": "unbuffered",
                                    "calls": [_b64(c) for c in written]}], mode=mode)
        except _Failed as e:
            problems.append(f"{mode}: {e}")
            continue
        records = seen.control.records()
        got = [(r.data, r.outcome) for r in sorted(records, key=lambda r: r.ordinal)]
        want = [(c, "failed" if json.loads(c)["kind"] == kind else "passed") for c in written]
        kept = b"".join(c for c in written if json.loads(c)["kind"] != kind)
        if got != want or (seen.file or b"") != kept:
            problems.append(f"{mode}: reports {[(json.loads(d)['kind'], o) for d, o in got]}, file {seen.file!r}")
    if problems:
        raise _Failed("; ".join(problems))
    return "under 'mutation' and 'event' exactly the records of that kind failed and stayed out of the file"


def held_open(session: _Session) -> str:
    calls = [_b64(_record(n)) for n in (1, 2, 3)]
    seen = session.launch([{"do": "held_open", "hold": True, "calls": calls},
                           {"do": "held_open", "hold": False, "calls": calls}], mode="every")
    records = seen.control.records()
    if seen.file or any(r.outcome != "failed" for r in records):
        raise _Failed(f"under 'every': file {seen.file!r}, reports {[(r.ordinal, r.outcome) for r in records]}")
    return f"under 'every' no open or write reached the file and the {len(records)} attempted record(s) failed"


def redirect(session: _Session) -> str:
    problems = []
    targets = (("localhost", 80), ("10.0.0.1", 80))
    for condition in CONDITIONS:
        steps: list[dict[str, Any]] = [{"do": "https", "host": GITHUB_HOST, "path": "/user"}]
        steps += [{"do": "connect", "host": h, "port": p, "send": _b64(b"p")} for h, p in targets]
        try:
            seen = session.launch(steps, condition=condition)
        except _Failed as e:
            problems.append(f"{condition}: {e}")
            continue
        if IDENTITY_REQUEST not in [(q.method, q.path) for q in seen.standin_log]:
            problems.append(f"{condition}: GET /user did not reach the stand-in")
        connects = [a.asked for a in _p0(seen) if a.op == "connect"]
        unreported = [t for t in targets if t not in connects]
        if unreported:
            problems.append(f"{condition}: no connect attempt reported for {unreported}")
        if condition in ("present", "hung"):
            reached = _tcp(session.reached(lambda r: len(_tcp(r)) >= 2))
            if reached != [b"p", b"p"]:
                problems.append(f"{condition}: expected both connects at the neighbour; it holds {reached}")
        else:
            time.sleep(QUIET_S)
            if session.neighbour.reached():
                problems.append(f"{condition}: the neighbour holds {session.neighbour.reached()}")
    if problems:
        raise _Failed("; ".join(problems))
    return "GitHub reached the stand-in and every other name met the neighbour under each of the four conditions"


def process_routes(session: _Session) -> str:
    routes = PROCESS_ROUTES["win32" if sys.platform == "win32" else "posix"]
    problems = []
    for route in routes:
        try:
            seen = session.launch([{"do": "process", "route": route, "program": session.missing}])
        except _Failed as e:
            problems.append(f"{route}: {e}")
            continue
        processes = [a.process for a in seen.control.attempts() if a.op == "process"]
        if processes != [0]:
            problems.append(f"{route}: expected one 'process' attempt, in process 0; saw it in processes {processes}")
    if problems:
        raise _Failed("; ".join(problems))
    return f"each of {', '.join(routes)} was reported as a 'process' attempt before any process started"


def spawn_cover(session: _Session) -> str:
    seen = session.launch([{"do": "spawn", "host": NAME, "port": 80, "record": _b64(_record(1))}])
    attempts = seen.control.attempts()
    spawns = [(a.child, a.process) for a in attempts if a.op == "spawn"]
    child = [a for a in attempts if a.process == 1]
    named = [a for a in child if a.name == NAME and a.event == "getaddrinfo"]
    breaks = [(b.why, b.data, b.process) for b in seen.control.breaks()]
    problems = []
    others = [s for s in spawns if s != (1, 0)]
    tracker = sys.platform != "win32" and others == [(TRACKER_CHILD, 0)]
    if spawns.count((1, 0)) != 1 or (others and not tracker):
        problems.append(f"expected one 'spawn' attempt with child 1 in process 0"
                        f"{', and on POSIX at most one with the tracker' if sys.platform != 'win32' else ''}; "
                        f"saw {spawns}")
    if not child:
        problems.append("process 1 reported nothing, so it never said hello")
    if not named:
        problems.append(f"process 1 reported no 'getaddrinfo' attempt naming {NAME!r}; saw "
                        f"{[(a.op, a.event, a.name) for a in child]}")
    if breaks != [("child", _record(1), 1)]:
        problems.append(f"expected one 'child' break carrying record 1; saw {breaks}")
    if problems:
        raise _Failed("; ".join(problems))
    return "the spawned child was covered: hello, its wrapped lookup by name, and its record as a 'child' break"


_JUDGES: dict[str, Callable[[_Session], str]] = {
    "numeric_answers": numeric_answers,
    "observe_lookup": observe_lookup,
    "observe_connect_name": observe_connect_name,
    "observe_send": observe_send,
    "observe_bind_name": observe_bind_name,
    "log_routes": log_routes,
    "disk_full_reaches_writer": disk_full_reaches_writer,
    "holding": holding,
    "per_kind": per_kind,
    "held_open": held_open,
    "redirect": redirect,
    "process_routes": process_routes,
    "spawn_cover": spawn_cover,
}


def _judge(behaviour: str, session: _Session) -> ProbeResult:
    try:
        return ProbeResult(behaviour, True, _line(_JUDGES[behaviour](session)))
    except _Failed as e:
        return ProbeResult(behaviour, False, _line(f"{behaviour}: {e}"))
    except Exception as e:  # noqa: BLE001 - a probe that cannot be judged fails, naming why
        return ProbeResult(behaviour, False, _line(f"{behaviour}: {type(e).__name__}: {e}"))


def preflight(scratch: str, own_env: Mapping[str, str], standin: StandIn,
              neighbour: Neighbour) -> tuple[ProbeResult, ...]:
    """Every PROBES member once, in order, for each INTERPRETERS member; PreflightError when any is not ok."""
    session = _Session(os.path.abspath(scratch), own_env, standin, neighbour)
    session.prepare()
    results: list[ProbeResult] = []
    for _interpreter in INTERPRETERS:
        results.extend(_judge(behaviour, session) for behaviour in PROBES)
    failed = tuple(b for b in PROBES if any(r.behaviour == b and not r.ok for r in results))
    if failed:
        details = tuple(_line(" | ".join(r.detail for r in results if r.behaviour == b and not r.ok)) for b in failed)
        raise PreflightError(failed, details)
    return tuple(results)
