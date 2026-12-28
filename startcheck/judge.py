"""The differential start check: per variant, the running unit and then the rebuilt unit started in
turn through one launcher, their outcomes and exit classes compared, a failed bind's line compared
under its masks, and, where both listen, every contract call compared byte for byte under the named
masks.

Acceptance and test only; never imported by mu_spec. Every acceptance value is a parameter: the two
unit commands, the check root, the pristine copies, the own environment and the launcher arrive
already built from the callers, and this module reads no variable of the process and runs no
program.
"""

from __future__ import annotations

import http.client
import json
import os
import re
from collections.abc import Mapping
from dataclasses import replace

from mu_spec.contract import TIME_FIELDS
from startcheck.bindline import bind_match, read_bind_line
from startcheck.predict import predicted_outcome
from startcheck.runner import (
    REACH_HOST,
    Launcher,
    RunnerError,
    Started,
    UnitCommand,
    alive,
    restore,
    start,
    start_at,
    stop,
)
from startcheck.verdicts import (
    CallVerdict,
    RunReport,
    VariantVerdict,
    exit_class,
    variant_passed,
)

CALLS = (   # (method, path, body or None), in this order
    ("GET", "/health", None), ("GET", "/health/", None), ("GET", "/health?probe=1", None),
    ("GET", "/tools", None), ("GET", "/actions", None), ("GET", "/skills", None), ("GET", "/config", None),
    ("GET", "/prompts/default", None), ("GET", "/prompts/reference", None),
    ("GET", "/prompts/wayfinding", None), ("GET", "/prompts/insights", None),
    ("GET", "/prompts/nope", None), ("GET", "/prompts/it's", None),
    ("GET", "/stats", None), ("GET", "/stats/structure", None), ("GET", "/no-such-path", None),
    ("GET", "/health", b"not json"), ("GET", "/health", b"[]"),
    ("POST", "/health", b"{}"),          # last: a 405 POST writes to the change log
)
TIME_MARK = '"<time>"'
INSTALL_FIELDS = ("git_sha",)          # masked only where HOLONIC_GIT_SHA is missing or empty
INSTALL_MARK = '"<install>"'

HEALTHY_VARIANT = "hhhhhh"
SHA_INDEX = 4  # HOLONIC_GIT_SHA's code in a variant id
INSTALL_MASKED_CODES = ("m", "e")
STATS_CALL = 13  # GET /stats, whose metrics.git_sha is checked against the install commit
CALL_TIMEOUT_S = 30.0

Answer = tuple[int | None, bytes]  # (status, body); (None, b'') for a connection closed unanswered

_NUMBER = rb"-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?"
_STRING_OR_NULL = rb'"(?:[^"\\]|\\.)*"|null'


def _field(names: tuple[str, ...], value: bytes) -> re.Pattern[bytes]:
    keys = b"|".join(re.escape(json.dumps(n).encode()) for n in names)
    return re.compile(rb"(" + keys + rb")(\s*:\s*)(" + value + rb")")


_TIME_RE = _field(TIME_FIELDS, _NUMBER)
_INSTALL_RE = _field(INSTALL_FIELDS, _STRING_OR_NULL)


def _is_hex(text: str) -> bool:
    return text != "" and all(c in "0123456789abcdefABCDEF" for c in text)


def install_commit(install_root: str) -> str | None:
    """The commit an install reports when HOLONIC_GIT_SHA is missing or empty: read from the .git
    beside its mu_spec package (a hex HEAD, else the loose or packed ref HEAD names), else None."""
    git = os.path.join(install_root, ".git")
    try:
        with open(os.path.join(git, "HEAD"), encoding="utf-8") as f:
            head = f.read().strip()
        if _is_hex(head):
            return head
        if not head.startswith("ref: "):
            return None
        name = head[len("ref: "):].strip()
        loose = os.path.join(git, name)
        if os.path.isfile(loose):
            with open(loose, encoding="utf-8") as f:
                lines = f.read().splitlines()
            return lines[0].strip() if lines else ""
        with open(os.path.join(git, "packed-refs"), encoding="utf-8") as f:
            for line in f.read().splitlines():
                fields = line.split()
                if len(fields) == 2 and fields[1] == name:
                    return fields[0]
    except (OSError, UnicodeDecodeError):
        return None
    return None


def _call(port: int, method: str, path: str, body: bytes | None) -> Answer:
    conn = http.client.HTTPConnection(REACH_HOST, port, timeout=CALL_TIMEOUT_S)
    try:
        conn.request(method, path, body=body)
        resp = conn.getresponse()
        return resp.status, resp.read()
    except (http.client.HTTPException, OSError):
        return None, b""
    finally:
        conn.close()


class _Unit:
    """One unit's start in one variant: how it started, its answers and whether it was alive after."""

    def __init__(self, cmd: UnitCommand, started: Started, answers: tuple[Answer, ...],
                 was_alive: bool | None) -> None:
        self.cmd = cmd
        self.started = started
        self.answers = answers
        self.was_alive = was_alive

    @property
    def listening(self) -> bool:
        return self.started.outcome == "listening"


def _drive(cmd: UnitCommand, variant: str, check_root: str, pristine_store: str,
           pristine_prompts: str, own_env: Mapping[str, str], launcher: Launcher | None,
           healthy_port: int | None) -> _Unit:
    restore(check_root, pristine_store, pristine_prompts)
    if healthy_port is None:
        started = start(cmd, variant, check_root, own_env, launcher)
    else:
        started = start_at(cmd, variant, check_root, own_env, healthy_port, launcher)
    if started.outcome != "listening":
        return _Unit(cmd, started, (), None)
    try:
        assert started.port is not None
        answers = tuple(_call(started.port, method, path, body) for method, path, body in CALLS)
        was_alive = alive(started)
    finally:
        stop(started)
    return _Unit(cmd, started, answers, was_alive)


def _install_values_ok(unit: _Unit) -> bool:
    """The unit's unmasked metrics.git_sha in its GET /stats answer equals its own install's commit,
    as JSON; an absent key or an unreadable answer fails. /stats/structure is not read for this."""
    _, body = unit.answers[STATS_CALL]
    try:
        doc = json.loads(body)
    except ValueError:
        return False
    metrics = doc.get("metrics") if isinstance(doc, dict) else None
    if not isinstance(metrics, dict) or "git_sha" not in metrics:
        return False
    return bool(metrics["git_sha"] == install_commit(unit.cmd.install_root))


def _masked(body: bytes, install_masked: bool) -> bytes:
    body = _TIME_RE.sub(lambda m: m.group(1) + m.group(2) + TIME_MARK.encode(), body)
    if install_masked:
        body = _INSTALL_RE.sub(lambda m: m.group(1) + m.group(2) + INSTALL_MARK.encode(), body)
    return body


def judge_variant(variant: str, running: UnitCommand, rebuilt: UnitCommand, check_root: str,
                  pristine_store: str, pristine_prompts: str, own_env: Mapping[str, str],
                  launcher: Launcher | None = None,
                  healthy_port: int | None = None) -> VariantVerdict:
    """Start the running unit, then the rebuilt unit, on one variant and judge the pair; with
    healthy_port an int, both start at that healthy port, else at the fixed HEALTHY_PORT."""
    predicted = predicted_outcome(variant)
    rest = (variant, check_root, pristine_store, pristine_prompts, own_env, launcher, healthy_port)
    r = _drive(running, *rest)
    b = _drive(rebuilt, *rest)

    running_outcome, rebuilt_outcome = r.started.outcome, b.started.outcome
    running_exit_class = exit_class(r.started.exit_code)
    rebuilt_exit_class = exit_class(b.started.exit_code)
    running_bind_line = (running_outcome == "exited"
                         and read_bind_line(r.started.stderr) is not None)
    bind = bind_match(r.started.stderr, b.started.stderr) if running_bind_line else None

    both_listening = r.listening and b.listening
    install_values_checked = both_listening and variant[SHA_INDEX] in INSTALL_MASKED_CODES
    install_values_ok = True
    calls: tuple[CallVerdict, ...] = ()
    health_answered = False
    both_alive = None
    if both_listening:
        if install_values_checked:
            install_values_ok = _install_values_ok(r) and _install_values_ok(b)
        calls = tuple(
            CallVerdict(i, rs == bs,
                        _masked(rbody, install_values_checked) == _masked(bbody, install_values_checked))
            for i, ((rs, rbody), (bs, bbody)) in enumerate(zip(r.answers, b.answers, strict=True))
        )
        health_answered = r.answers[0][0] == 200 and b.answers[0][0] == 200
        both_alive = bool(r.was_alive) and bool(b.was_alive)

    verdict = VariantVerdict(
        variant=variant,
        predicted=predicted,
        running_outcome=running_outcome,
        rebuilt_outcome=rebuilt_outcome,
        running_exit_class=running_exit_class,
        rebuilt_exit_class=rebuilt_exit_class,
        outcome_match=running_outcome == rebuilt_outcome and running_outcome != "hung",
        exit_class_match=running_exit_class == rebuilt_exit_class,
        prediction_fault=predicted != running_outcome,
        running_bind_line=running_bind_line,
        bind_match=bind,
        install_values_checked=install_values_checked,
        install_values_ok=install_values_ok,
        health_answered=health_answered,
        calls=calls,
        both_alive=both_alive,
        passed=False,
    )
    return replace(verdict, passed=variant_passed(verdict))


def run(variants: tuple[str, ...], running: UnitCommand, rebuilt: UnitCommand, check_root: str,
        pristine_store: str, pristine_prompts: str, own_env: Mapping[str, str],
        launcher: Launcher | None = None, healthy_port: int | None = None) -> RunReport:
    """Judge each id in the order given through the one launcher, at healthy_port when given; a
    RunnerError halts the run and every id left without a verdict is reported missing."""
    if HEALTHY_VARIANT not in variants:
        raise ValueError(f"the variants hold no {HEALTHY_VARIANT!r}, so the run has no floor")
    if launcher is None:
        raise ValueError("no launcher given: a judged run never starts a unit directly")
    verdicts: list[VariantVerdict] = []
    for variant in variants:
        try:
            verdicts.append(judge_variant(variant, running, rebuilt, check_root, pristine_store,
                                          pristine_prompts, own_env, launcher=launcher,
                                          healthy_port=healthy_port))
        except RunnerError:
            break
    judged = {v.variant for v in verdicts}
    missing = tuple(v for v in variants if v not in judged)
    healthy_listened = any(
        v.variant == HEALTHY_VARIANT and v.running_outcome == "listening"
        and v.rebuilt_outcome == "listening"
        for v in verdicts
    )
    listening = sum(1 for v in verdicts
                    if v.running_outcome == "listening" and v.rebuilt_outcome == "listening")
    prediction_faults = tuple(v.variant for v in verdicts if v.prediction_fault)
    passed = not missing and healthy_listened and all(v.passed for v in verdicts)
    return RunReport(
        verdicts=tuple(verdicts),
        missing=missing,
        healthy_listened=healthy_listened,
        listening=listening,
        prediction_faults=prediction_faults,
        passed=passed,
    )
