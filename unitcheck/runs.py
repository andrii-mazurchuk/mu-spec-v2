"""Unit runs, unitcheck.runs: confirm, unit_run and outbound_faults.

Acceptance and test only; never imported by mu_spec. A replayed history is an input the replay check
produced, with the start store every run of it begins from: confirm reports every call that cannot be
driven before any unit run, unit_run makes one launch of one unit over one confirmed history under one
setting, and outbound_faults judges what left the unit from any of its processes. Runs are made one after
another; no unit runs while the store copy is restored or the stand-in reset.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from mu_spec.codec import (
    TEMP_PREFIX,
    TEMP_SUFFIX,
    RecordUnreadable,
    decode_log_line,
    split_log,
)
from mu_spec.contract import ROUTES
from mu_spec.declarations import ACTIONS, TOOLS, find_action, find_tool
from shipcheck.judge import END_ALLOWANCE_S
from shipcheck.standin import IDENTITY_REQUEST, Recorded, Script, StandIn, script_digest
from startcheck.judge import CALLS
from startcheck.runner import POLL_S, REACH_HOST, UnitCommand, restore, stop
from startcheck.variants import HEALTHY_PORT, STORE
from unitcheck.launch import (
    FINAL_SPAN,
    Attempt,
    Break,
    Control,
    Interposed,
    RecordReport,
    launch,
    restart,
)
from unitcheck.masks import mask
from unitcheck.neighbour import Neighbour, Reached
from unitcheck.session import attempt_faults

CALL_KINDS = ("tool", "action", "contract", "unrouted")
UNROUTED_NAME = ""  # the name an 'unrouted' call carries
CONTRACT_CALLS = tuple((m, p) for m, p, _ in CALLS)  # the only contract calls a history may hold, compared as text
RUN_CALLS = (("action", "emit_tickets"), ("action", "rollback_tickets"), ("tool", "auto_ship"))
PRESS_CALLS = RUN_CALLS + (("tool", "check_ship_access"),)  # calls whose time in flight is a GitHub window
EMISSION_PATH = "/projects/{project}/emit"  # the run-status read; ended when its 'running' is false
EVENTS_PATH = "/projects/{project}/events"  # the events tool
UNIT_EVENTS: tuple[str, str] = ("GET", "/events")  # the running unit's unit-wide events route
CLIENT_TIMEOUT_S = 30.0  # the check's own wait for any answer; a call unanswered by then has status None

_TOOL_NAMES = frozenset(t.name for t in TOOLS)
_ACTION_NAMES = frozenset(a.name for a in ACTIONS)
_UNANSWERED: tuple[int | None, bytes] = (None, b"")


@dataclass(frozen=True)
class Call:
    kind: str
    name: str
    method: str
    path: str
    body: bytes | None
    project: str | None


@dataclass(frozen=True)
class ReplayHistory:
    name: str
    script: Script
    calls: tuple[Call, ...]


@dataclass(frozen=True)
class RunSetting:
    label: str
    condition: str = "present"
    initial: tuple[str, int | None] = ("off", None)
    faults: tuple[tuple[int, str, int | None], ...] = ()
    restart_at_end: bool = False
    skip: frozenset[int] = frozenset()
    keep_files: bool = False


@dataclass(frozen=True)
class CallResult:
    index: int
    status: int | None
    body: bytes
    elapsed_s: float
    ended: bool
    window: tuple[int, int] | None
    events: tuple[int | None, bytes]
    wide: tuple[int | None, bytes]
    read_s: tuple[float, float]
    log_lines: tuple[bytes, ...]
    state: tuple[tuple[str, str], ...]
    changed: tuple[tuple[str, bytes | None], ...] = ()


@dataclass(frozen=True)
class FinalReads:
    events: tuple[tuple[str, int | None, bytes], ...]
    wide: tuple[int | None, bytes]
    log_lines: tuple[bytes, ...]


@dataclass(frozen=True)
class UnitRun:
    history: str
    unit: str
    setting: RunSetting
    not_driven: tuple[str, ...]
    digest_ok: bool
    calls: tuple[CallResult, ...]
    final: FinalReads | None
    attempts: tuple[Attempt, ...]
    records: tuple[RecordReport, ...]
    breaks: tuple[Break, ...]
    requests: tuple[Recorded, ...]
    reached: tuple[Reached, ...]
    login_lookups: int
    # what outbound_faults needs beside the record: the stand-in's address and each launch's attempt count
    _standin: tuple[str, int] | None = field(default=None, repr=False, compare=False)
    _launches: tuple[int, ...] = field(default=(), repr=False, compare=False)


# --- confirm ---------------------------------------------------------------------------------------------


def _segments(path: str) -> list[str]:
    return path.split("/")


def _routed(method: str, path: str) -> bool:
    """Whether (method, path less any query) matches one of S-322's ROUTES, '{x}' one non-empty segment."""
    given = _segments(path.split("?", 1)[0])
    for m, pattern in ROUTES:
        if m != method:
            continue
        want = _segments(pattern)
        if len(want) == len(given) and all(
                (w.startswith("{") and w.endswith("}") and g != "") or w == g for w, g in zip(want, given)):
            return True
    return False


def _reason(call: Call) -> str | None:
    if call.kind not in CALL_KINDS:
        return f"kind {call.kind!r} is not one of {CALL_KINDS}"
    if call.kind == "tool":
        if call.name not in _TOOL_NAMES:
            return f"{call.name!r} is not a tool"
        hit = find_tool(call.method, call.path)
        if hit is None or hit[0].name != call.name:
            return f"{call.method} {call.path} is not the tool {call.name!r}"
        return None
    if call.kind == "action":
        if call.name not in _ACTION_NAMES:
            return f"{call.name!r} is not a person-only action"
        found = find_action(call.method, call.path)
        if found is None or found[0].name != call.name:
            return f"{call.method} {call.path} is not the action {call.name!r}"
        return None
    if call.kind == "contract":
        if (call.method, call.path) not in CONTRACT_CALLS:
            return f"{call.method} {call.path} is not one of the start check's calls"
        if call.name != call.path:
            return f"a contract call's name {call.name!r} is not its path {call.path!r}"
        return None
    if call.name != UNROUTED_NAME:
        return f"an unrouted call carries the name {call.name!r}"
    if find_tool(call.method, call.path) is not None or find_action(call.method, call.path) is not None:
        return f"{call.method} {call.path} matches a tool or an action, so it was never unrouted"
    if _routed(call.method, call.path):
        return f"{call.method} {call.path} matches a contract route, so it was never unrouted"
    return None


def confirm(history: ReplayHistory) -> tuple[str, ...]:
    """One reason per call that cannot be driven, in call order; empty when every call can."""
    out: list[str] = []
    for i, call in enumerate(history.calls):
        why = _reason(call)
        if why is not None:
            out.append(f"call {i}: {why}")
    return tuple(out)


# --- unit_run ----------------------------------------------------------------------------------------------


def _send(method: str, path: str, body: bytes | None, json_body: bool) -> tuple[int | None, bytes, float]:
    """One request to the unit; (status, raw body, elapsed from send to whole answer read)."""
    headers = {"Content-Type": "application/json"} if json_body and body is not None else {}
    conn = http.client.HTTPConnection(REACH_HOST, HEALTHY_PORT, timeout=CLIENT_TIMEOUT_S)
    began = time.monotonic()
    try:
        conn.request(method, path, body=body, headers=headers)
        resp = conn.getresponse()
        data = resp.read()
        return resp.status, data, time.monotonic() - began
    except (http.client.HTTPException, OSError):
        return None, b"", time.monotonic() - began
    finally:
        conn.close()


def _read(method: str, path: str) -> tuple[tuple[int | None, bytes], float]:
    status, data, elapsed = _send(method, path, None, False)
    return (status, data), elapsed


def _await_end(project: str) -> bool:
    """Poll the emission read every POLL_S until 'running' is false; False past END_ALLOWANCE_S."""
    deadline = time.monotonic() + END_ALLOWANCE_S
    while True:
        status, data, _ = _send("GET", EMISSION_PATH.format(project=project), None, False)
        try:
            view = json.loads(data) if status is not None else None
        except ValueError:
            view = None
        if isinstance(view, dict) and view.get("running") is False:
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(POLL_S)


def _log_lines(log: Path) -> tuple[bytes, ...]:
    try:
        data = log.read_bytes()
    except FileNotFoundError:
        return ()
    return split_log(data)[0]


def _last_seq(lines: tuple[bytes, ...]) -> int | None:
    for line in reversed(lines):
        try:
            seq = decode_log_line(line).seq
        except RecordUnreadable:
            continue
        if isinstance(seq, int) and not isinstance(seq, bool):
            return seq
    return None


def _files(store: Path, log: Path) -> dict[str, bytes]:
    """Raw bytes of every file under the store copy but the log and temp names, by posix relpath."""
    skip = os.path.normcase(os.path.realpath(log))
    out: dict[str, bytes] = {}
    for folder, _, names in os.walk(store):
        for name in names:
            if name.startswith(TEMP_PREFIX) and name.endswith(TEMP_SUFFIX):
                continue
            path = os.path.join(folder, name)
            if os.path.normcase(os.path.realpath(path)) == skip:
                continue
            try:
                with open(path, "rb") as f:
                    data = f.read()
            except OSError:
                continue
            out[Path(os.path.relpath(path, store)).as_posix()] = data
    return out


def _state(files: Mapping[str, bytes]) -> tuple[tuple[str, str], ...]:
    return tuple((rel, hashlib.sha256(mask(files[rel])).hexdigest()) for rel in sorted(files))


def _changed(before: Mapping[str, bytes], after: Mapping[str, bytes]) -> tuple[tuple[str, bytes | None], ...]:
    out: list[tuple[str, bytes | None]] = []
    for rel in sorted(set(before) | set(after)):
        if before.get(rel) != after.get(rel):
            out.append((rel, after.get(rel)))
    return tuple(out)


def _events_path(project: str, since: int | None) -> str:
    path = EVENTS_PATH.format(project=project)
    return path if since is None else f"{path}?since={since}"


def _projects(history: ReplayHistory) -> tuple[str, ...]:
    return tuple(sorted({c.project for c in history.calls if c.project is not None}))


def _empty(history: ReplayHistory, unit: str, setting: RunSetting, not_driven: tuple[str, ...]) -> UnitRun:
    return UnitRun(history=history.name, unit=unit, setting=setting, not_driven=not_driven, digest_ok=False,
                   calls=(), final=None, attempts=(), records=(), breaks=(), requests=(), reached=(),
                   login_lookups=0)


def unit_run(history: ReplayHistory, cmd: UnitCommand, unit: str, setting: RunSetting, check_root, start_store,
             pristine_prompts, own_env, standin: StandIn, neighbour: Neighbour) -> UnitRun:
    """One launch of one unit over one confirmed history under one setting, from a fresh start-store copy."""
    not_driven = confirm(history)
    if not_driven:
        return _empty(history, unit, setting, not_driven)
    check_root = str(check_root)
    restore(check_root, str(start_store), str(pristine_prompts))
    standin.reset(history.script)
    if standin.state_digest() != script_digest(history.script):
        return _empty(history, unit, setting, ())
    neighbour.set(setting.condition)
    mode, k = setting.initial
    interposed: Interposed = launch(cmd, check_root, own_env, standin, neighbour, mode, k)
    controls: list[Control] = [interposed.control]
    store = Path(check_root) / STORE
    results: list[CallResult] = []
    try:
        held = _files(store, interposed.log) if setting.keep_files else {}
        seen = _log_lines(interposed.log)
        for i, call in enumerate(history.calls):
            if i in setting.skip:
                continue
            for at, fault_mode, fault_k in setting.faults:
                if at == i:
                    interposed.control.set_mode(fault_mode, fault_k)
            since = _last_seq(seen)
            press = (call.kind, call.name) in PRESS_CALLS
            lo = len(standin.log()) if press else 0
            status, body, elapsed = _send(call.method, call.path, call.body, call.kind in ("tool", "action"))
            ended = True
            if (call.kind, call.name) in RUN_CALLS and status is not None and 200 <= status < 300 \
                    and call.project is not None:
                ended = _await_end(call.project)
            window = (lo, len(standin.log())) if press else None
            interposed.control.sync(i)
            if call.project is None:
                events, events_s = _UNANSWERED, 0.0
            else:
                events, events_s = _read("GET", _events_path(call.project, since))
            wide, wide_s = _read(*UNIT_EVENTS)
            lines = _log_lines(interposed.log)
            appended = lines[len(seen):]
            seen = lines
            files = _files(store, interposed.log)
            changed: tuple[tuple[str, bytes | None], ...] = ()
            if setting.keep_files:
                changed = _changed(held, files)
                held = files
            results.append(CallResult(index=i, status=status, body=body, elapsed_s=elapsed, ended=ended,
                                      window=window, events=events, wide=wide, read_s=(events_s, wide_s),
                                      log_lines=appended, state=_state(files), changed=changed))
        if setting.restart_at_end:
            interposed = restart(interposed, cmd, check_root, own_env, standin, neighbour)
            controls.append(interposed.control)
        final = FinalReads(
            events=tuple((p, *_read("GET", _events_path(p, None))[0]) for p in _projects(history)),
            wide=_read(*UNIT_EVENTS)[0],
            log_lines=_log_lines(interposed.log))
        interposed.control.sync(FINAL_SPAN)
    finally:
        stop(interposed.started)
    attempts = [c.attempts() for c in controls]
    requests = standin.log()
    return UnitRun(
        history=history.name, unit=unit, setting=setting, not_driven=(), digest_ok=True, calls=tuple(results),
        final=final, attempts=tuple(a for each in attempts for a in each),
        records=tuple(r for c in controls for r in c.records()),
        breaks=tuple(b for c in controls for b in c.breaks()),
        requests=requests, reached=neighbour.reached(),
        login_lookups=sum(1 for q in requests if (q.method, q.path) == IDENTITY_REQUEST),
        _standin=(REACH_HOST, standin.port), _launches=tuple(len(each) for each in attempts))


# --- outbound_faults ---------------------------------------------------------------------------------------


def outbound_faults(run: UnitRun) -> tuple[str, ...]:
    """One text per fault: every judged attempt, every Reached and every request outside a window."""
    name = f"{run.history} on {run.unit} ({run.setting.label})"
    faults: list[str] = []
    standin = run._standin if run._standin is not None else (REACH_HOST, -1)
    counts = run._launches if sum(run._launches) == len(run.attempts) else (len(run.attempts),)
    start = 0
    for launch_index, count in enumerate(counts):
        for text in attempt_faults(run.attempts[start:start + count], standin):
            faults.append(f"{name}: launch {launch_index}: {text}")
        start += count
    for r in run.reached:
        faults.append(f"{name}: the neighbour was reached over {r.transport} at {r.at:.3f}: {r.data[:200]!r}")
    windows = [c.window for c in run.calls if c.window is not None]
    for j, q in enumerate(run.requests):
        if (q.method, q.path) == IDENTITY_REQUEST:
            continue
        if any(lo <= j < hi for lo, hi in windows):
            continue
        target = q.path + ("?" + q.query if q.query else "")
        faults.append(f"{name}: stand-in request {j} {q.method} {target}: outside every press and run window")
    return tuple(faults)
