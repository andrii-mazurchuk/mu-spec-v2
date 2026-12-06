"""The events check, unitcheck.events: check_history and run.

Acceptance and test only; never imported by mu_spec. Each replayed history the replay check drove is
confirmed drivable, then run three times from a fresh copy of the replay check's start store: twice on the
running unit for the declaration (decl1, then decl2 at least DECLARATION_GAP_S after decl1 stopped) and once
on the rebuilt unit. Running decl1 is compared against rebuilt per call over the events tool read, the
unit-wide events read and the appended log lines under the one mask; decl1 against decl2 shows every value
that varies between runs is one the mask hides. Every outcome is an EventsVerdict; a history that cannot be
driven is reported as not driven and makes no unit run.
"""

from __future__ import annotations

import json
import time
from collections.abc import Mapping
from dataclasses import dataclass

from shipcheck.standin import StandIn
from startcheck.runner import UnitCommand
from unitcheck.masks import MASK_FIELDS, declared, mask, varying
from unitcheck.neighbour import Neighbour
from unitcheck.runs import (
    CallResult,
    ReplayHistory,
    RunSetting,
    UnitRun,
    confirm,
    outbound_faults,
    unit_run,
)
from unitcheck.session import CheckSession, open_session

DECLARATION_GAP_S = 2.0  # the second running replay starts at least this long after the first has stopped, so every time-of-call value differs
SOURCES = ("events", "wide", "log")  # the three per-call record sources compared running against rebuilt
DECLARED_SOURCES = ("answer", "events", "wide", "log", "state")  # 5: every per-call source a check of this slice compares under mask, the declaration's scope

FINAL_INDEX = -1  # the call index the final reads are reported at

_UNDECODED = object()


@dataclass(frozen=True)
class EventsVerdict:
    history: str
    not_driven: tuple[str, ...]  # confirm(h); non-empty: no unit run was made
    digests_ok: bool  # digest_ok on all three runs; False when no run was made
    all_ended: bool  # every CallResult.ended on all three runs; False when no run was made
    mismatches: tuple[tuple[int, str], ...]  # (call index, source) where running and rebuilt differ after mask; index -1 for the final reads
    undeclared: tuple[str, ...]  # 'call i, source, path' for each varying path declared() rejects, source in DECLARED_SOURCES
    never_varied: tuple[str, ...]  # MASK_FIELDS keys that occurred and never differed between the two running replays; reported, never failed
    outbound: tuple[str, ...]  # outbound_faults of all three runs
    login_lookups: Mapping[str, int]  # run label -> UnitRun.login_lookups; reported, never judged
    passed: bool  # not_driven empty, digests_ok, all_ended, and mismatches, undeclared and outbound empty


# --- running against rebuilt -------------------------------------------------------------------------------


def _read_same(a: tuple[int | None, bytes], b: tuple[int | None, bytes]) -> bool:
    return a[0] == b[0] and mask(a[1]) == mask(b[1])


def _lines_same(a: tuple[bytes, ...], b: tuple[bytes, ...]) -> bool:
    return len(a) == len(b) and all(mask(x) == mask(y) for x, y in zip(a, b))


def _mismatches(running: UnitRun, rebuilt: UnitRun) -> list[tuple[int, str]]:
    out: list[tuple[int, str]] = []
    first = {c.index: c for c in running.calls}
    second = {c.index: c for c in rebuilt.calls}
    for i in sorted(set(first) | set(second)):
        a, b = first.get(i), second.get(i)
        if a is None or b is None:
            out.extend((i, s) for s in SOURCES)
            continue
        if not _read_same(a.events, b.events):
            out.append((i, "events"))
        if not _read_same(a.wide, b.wide):
            out.append((i, "wide"))
        if not _lines_same(a.log_lines, b.log_lines):
            out.append((i, "log"))
    fa, fb = running.final, rebuilt.final
    if fa is None or fb is None:
        if fa is not fb:
            out.extend((FINAL_INDEX, s) for s in SOURCES)
        return out
    if len(fa.events) != len(fb.events) or any(
            pa != pb or not _read_same((sa, ba), (sb, bb))
            for (pa, sa, ba), (pb, sb, bb) in zip(fa.events, fb.events)):
        out.append((FINAL_INDEX, "events"))
    if not _read_same(fa.wide, fb.wide):
        out.append((FINAL_INDEX, "wide"))
    if not _lines_same(fa.log_lines, fb.log_lines):
        out.append((FINAL_INDEX, "log"))
    return out


# --- the declaration, decl1 against decl2 ------------------------------------------------------------------


def _decoded(data: bytes) -> object:
    try:
        return json.loads(data)
    except ValueError:
        return _UNDECODED


def _keys(value: object, into: set[str]) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            if key in MASK_FIELDS:
                into.add(key)
            _keys(item, into)
    elif isinstance(value, list):
        for item in value:
            _keys(item, into)


def _last_key(path: tuple) -> str | None:
    return next((p for p in reversed(path) if isinstance(p, str)), None)


class _Declaration:
    """The undeclared entries, the MASK_FIELDS keys seen and those seen to differ, over one history."""

    def __init__(self) -> None:
        self.undeclared: list[str] = []
        self.seen: set[str] = set()
        self.differed: set[str] = set()

    def note(self, index: int, source: str, path: tuple) -> None:
        text = f"call {index}, {source}, {path!r}"
        if text not in self.undeclared:
            self.undeclared.append(text)

    def bytes_(self, index: int, source: str, a: bytes, b: bytes, prefix: tuple = ()) -> None:
        first, second = _decoded(a), _decoded(b)
        if first is _UNDECODED or second is _UNDECODED:
            if first is not _UNDECODED:
                _keys(first, self.seen)
            if second is not _UNDECODED:
                _keys(second, self.seen)
            if a != b:
                self.note(index, source, prefix)
            return
        _keys(first, self.seen)
        _keys(second, self.seen)
        for path in varying(first, second):
            last = _last_key(path)
            if last in MASK_FIELDS:
                self.differed.add(last)
            if not declared(path, _at(first, path), _at(second, path)):
                self.note(index, source, prefix + path)

    def status_body(self, index: int, source: str, a: tuple[int | None, bytes], b: tuple[int | None, bytes]) -> None:
        if a[0] != b[0]:
            self.note(index, source, ("status",))
        self.bytes_(index, source, a[1], b[1])

    def lines(self, index: int, a: tuple[bytes, ...], b: tuple[bytes, ...]) -> None:
        if len(a) != len(b):
            self.note(index, "log", ("lines",))
            for line in a + b:
                decoded = _decoded(line)
                if decoded is not _UNDECODED:
                    _keys(decoded, self.seen)
            return
        for x, y in zip(a, b):
            self.bytes_(index, "log", x, y)

    def state(self, index: int, a: CallResult, b: CallResult) -> None:
        first, second = dict(a.changed), dict(b.changed)
        for rel in sorted(set(first) | set(second)):
            if rel not in first or rel not in second:
                self.note(index, "state", (rel,))
                continue
            x, y = first[rel], second[rel]
            if x is None or y is None:
                if x is not y:
                    self.note(index, "state", (rel,))
                continue
            self.bytes_(index, "state", x, y, (rel,))


def _at(value: object, path: tuple) -> object:
    """The value at path in a decoded JSON value, or None where the path leaves it."""
    for step in path:
        if isinstance(value, dict) and isinstance(step, str) and step in value:
            value = value[step]
            continue
        if isinstance(value, list) and isinstance(step, int) and 0 <= step < len(value):
            value = value[step]
            continue
        return None
    return value


def _declaration(decl1: UnitRun, decl2: UnitRun) -> _Declaration:
    d = _Declaration()
    first = {c.index: c for c in decl1.calls}
    second = {c.index: c for c in decl2.calls}
    for i in sorted(set(first) & set(second)):
        a, b = first[i], second[i]
        d.status_body(i, "answer", (a.status, a.body), (b.status, b.body))
        d.status_body(i, "events", a.events, b.events)
        d.status_body(i, "wide", a.wide, b.wide)
        d.lines(i, a.log_lines, b.log_lines)
        d.state(i, a, b)
    for i in sorted(set(first) ^ set(second)):
        for source in DECLARED_SOURCES:
            d.note(i, source, ())
    fa, fb = decl1.final, decl2.final
    if fa is not None and fb is not None:
        for (_, sa, ba), (_, sb, bb) in zip(fa.events, fb.events):
            d.status_body(FINAL_INDEX, "events", (sa, ba), (sb, bb))
        if len(fa.events) != len(fb.events):
            d.note(FINAL_INDEX, "events", ())
        d.status_body(FINAL_INDEX, "wide", fa.wide, fb.wide)
        d.lines(FINAL_INDEX, fa.log_lines, fb.log_lines)
    return d


# --- check_history and run ---------------------------------------------------------------------------------


def check_history(h: ReplayHistory, running: UnitCommand, rebuilt: UnitCommand, check_root, start_store,
                  pristine_prompts, own_env, standin: StandIn, neighbour: Neighbour) -> EventsVerdict:
    """The events verdict of one history: three unit runs, or none when confirm rejects a call."""
    not_driven = confirm(h)
    if not_driven:
        return EventsVerdict(history=h.name, not_driven=not_driven, digests_ok=False, all_ended=False,
                             mismatches=(), undeclared=(), never_varied=(), outbound=(), login_lookups={},
                             passed=False)
    common = (check_root, start_store, pristine_prompts, own_env, standin, neighbour)
    decl1 = unit_run(h, running, "running", RunSetting("decl1", keep_files=True), *common)
    stopped = time.monotonic()
    remaining = stopped + DECLARATION_GAP_S - time.monotonic()
    while remaining > 0:
        time.sleep(remaining)
        remaining = stopped + DECLARATION_GAP_S - time.monotonic()
    decl2 = unit_run(h, running, "running", RunSetting("decl2", keep_files=True), *common)
    healthy = unit_run(h, rebuilt, "rebuilt", RunSetting("healthy"), *common)
    runs = (decl1, decl2, healthy)

    digests_ok = all(r.digest_ok for r in runs)
    all_ended = all(c.ended for r in runs for c in r.calls)
    mismatches = tuple(_mismatches(decl1, healthy))
    d = _declaration(decl1, decl2)
    undeclared = tuple(d.undeclared)
    never_varied = tuple(k for k in MASK_FIELDS if k in d.seen and k not in d.differed)
    outbound = tuple(f for r in runs for f in outbound_faults(r))
    login_lookups = {r.setting.label: r.login_lookups for r in runs}
    passed = digests_ok and all_ended and not mismatches and not undeclared and not outbound
    return EventsVerdict(history=h.name, not_driven=(), digests_ok=digests_ok, all_ended=all_ended,
                         mismatches=mismatches, undeclared=undeclared, never_varied=never_varied,
                         outbound=outbound, login_lookups=login_lookups, passed=passed)


def run(histories: tuple[ReplayHistory, ...], running, rebuilt, check_root, start_store, pristine_prompts,
        own_env) -> tuple[EventsVerdict, ...]:
    """check_history of each history in the order given, under one session opened after its preflight."""
    session: CheckSession = open_session(own_env)
    try:
        return tuple(check_history(h, running, rebuilt, check_root, start_store, pristine_prompts, own_env,
                                   session.standin, session.neighbour) for h in histories)
    finally:
        session.close()
