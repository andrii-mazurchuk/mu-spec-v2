"""The recording-failure check, unitcheck.recording: SCHEDULES, build_schedule, check_history and run.

Acceptance and test only; never imported by mu_spec. For each replayed history the check makes a unit run
per unit healthy, then per schedule a unit run per unit with the interposer's record fault set, every run
from a fresh copy of the replay check's start store. Schedules are counted in records and built from the
running unit's healthy run, so both units fail the same records. Answers that report what was recorded are
found from the running unit's healthy and faulted runs and judged against the running unit only; every
other answer, its time and the state are judged against the rebuilt unit's healthy twin, and no record the
interposer reports failed may appear afterwards.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass

from mu_spec.dash.settle import NODE_TIMEOUT_S
from shipcheck.standin import StandIn
from startcheck.runner import UnitCommand
from unitcheck.launch import FINAL_SPAN, START_SPAN
from unitcheck.masks import content_key, mask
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
from unitcheck.session import open_session

SCHEDULES = ("all_records", "mutation_only", "event_only", "kth_first", "kth_middle", "kth_last", "stretch")
STRETCH_MIN_WRITES = 3  # fewer recording calls than this: the stretch schedule is skipped and reported
RECORD_ITEM_KEYS = ("kind", "refs", "facts")  # an object holding all three, at any depth of an events answer
HEALTHY = RunSetting("healthy")

_INITIAL = {"all_records": ("every", None), "mutation_only": ("mutation", None), "event_only": ("event", None)}


@dataclass(frozen=True)
class RecordingVerdict:
    history: str
    schedule: str
    not_driven: tuple[str, ...]  # confirm(h); non-empty: no unit run was made
    skipped: str | None  # why the schedule could not be built for this history; None when run
    digests_ok: bool  # both False when no run was made
    all_ended: bool
    reporting: tuple[int, ...]  # call indexes classified as reporting what was recorded
    answer_faults: tuple[str, ...]  # against the rebuilt healthy twin
    late: tuple[str, ...]  # any answer, events reads included, with status None or elapsed over NODE_TIMEOUT_S
    state_faults: tuple[str, ...]  # against the rebuilt healthy twin
    truth_faults: tuple[str, ...]  # against the running unit under the same schedule
    drop_faults: tuple[str, ...]  # the rebuilt unit's drop count
    running_drop_faults: tuple[str, ...]  # the same count on the running unit; reported, never part of passed
    outbound: tuple[str, ...]
    passed: bool


def _verdict(history: str, schedule: str, *, not_driven: tuple[str, ...] = (), skipped: str | None = None,
             digests_ok: bool = False, all_ended: bool = False, reporting: tuple[int, ...] = (),
             answer_faults: tuple[str, ...] = (), late: tuple[str, ...] = (),
             state_faults: tuple[str, ...] = (), truth_faults: tuple[str, ...] = (),
             drop_faults: tuple[str, ...] = (), running_drop_faults: tuple[str, ...] = (),
             outbound: tuple[str, ...] = ()) -> RecordingVerdict:
    passed = (not not_driven and skipped is None and digests_ok and all_ended and not answer_faults
              and not late and not state_faults and not truth_faults and not drop_faults and not outbound)
    return RecordingVerdict(history=history, schedule=schedule, not_driven=not_driven, skipped=skipped,
                            digests_ok=digests_ok, all_ended=all_ended, reporting=reporting,
                            answer_faults=answer_faults, late=late, state_faults=state_faults,
                            truth_faults=truth_faults, drop_faults=drop_faults,
                            running_drop_faults=running_drop_faults, outbound=outbound, passed=passed)


# --- build_schedule ---------------------------------------------------------------------------------------


def _record_counts(run: UnitRun) -> dict[int, int]:
    """n_i per recording call i >= 0, in call order; START_SPAN and FINAL_SPAN reports belong to no call."""
    counts = Counter(r.call for r in run.records
                     if r.call is not None and r.call >= 0 and r.call not in (START_SPAN, FINAL_SPAN))
    return {i: counts[i] for i in sorted(counts)}


def build_schedule(name: str, healthy_running: UnitRun) -> RunSetting | str:
    """The schedule's setting, built from the running unit's healthy run, or the reason it is skipped."""
    if name in _INITIAL:
        return RunSetting(name, initial=_INITIAL[name])
    counts = _record_counts(healthy_running)
    if name in ("kth_first", "kth_middle", "kth_last"):
        if not counts:
            return "no call of the running unit's healthy run made a record"
        top = max(counts.values())
        c = min(i for i, n in counts.items() if n == top)
        k = {"kth_first": 1, "kth_middle": (top + 1) // 2, "kth_last": top}[name]
        return RunSetting(name, faults=((c, "kth", k), (c + 1, "off", None)))
    if name == "stretch":
        w = tuple(counts)
        m = len(w)
        if m < STRETCH_MIN_WRITES:
            return f"{m} recording calls, fewer than STRETCH_MIN_WRITES ({STRETCH_MIN_WRITES})"
        return RunSetting(name, faults=((w[m // 3], "every", None), (w[2 * m // 3], "off", None)),
                          restart_at_end=True)
    raise ValueError(f"{name!r} is not one of {SCHEDULES}")


# --- judgements -------------------------------------------------------------------------------------------


def _by_index(run: UnitRun) -> dict[int, CallResult]:
    return {c.index: c for c in run.calls}


def _answer(c: CallResult | None) -> tuple[int | None, bytes] | None:
    return None if c is None else (c.status, mask(c.body))


def _read(read: tuple[int | None, bytes]) -> tuple[int | None, bytes]:
    return read[0], mask(read[1])


def _reporting(h: ReplayHistory, healthy: UnitRun, faulted: UnitRun) -> tuple[int, ...]:
    """Every call whose status or mask(body) differs between the running unit's healthy and faulted runs."""
    a, b = _by_index(healthy), _by_index(faulted)
    return tuple(i for i in range(len(h.calls)) if _answer(a.get(i)) != _answer(b.get(i)))


def _against_twin(h: ReplayHistory, healthy: UnitRun, faulted: UnitRun,
                  reporting: tuple[int, ...]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """(answer faults, state faults) of the rebuilt faulted run against its healthy twin."""
    a, b = _by_index(healthy), _by_index(faulted)
    answers: list[str] = []
    states: list[str] = []
    for i in range(len(h.calls)):
        want, got = a.get(i), b.get(i)
        if want is None or got is None:
            answers.append(f"call {i}: answered in {'neither run' if want is got else 'one run only'}")
            continue
        if i not in reporting and _answer(want) != _answer(got):
            answers.append(f"call {i}: {got.status} {got.body[:200]!r}, healthy {want.status} {want.body[:200]!r}")
        if want.state != got.state:
            differ = sorted({rel for rel, _ in set(want.state) ^ set(got.state)})
            states.append(f"call {i}: state differs from the healthy twin's at {differ}")
    return tuple(answers), tuple(states)


def _late(h: ReplayHistory, faulted: UnitRun) -> tuple[str, ...]:
    out: list[str] = []

    def judge(what: str, status: int | None, elapsed: float | None) -> None:
        if status is None:
            out.append(f"{what}: no answer")
        elif elapsed is not None and elapsed > NODE_TIMEOUT_S:
            out.append(f"{what}: answered after {elapsed:.3f} s, over {NODE_TIMEOUT_S} s")

    for c in faulted.calls:
        judge(f"call {c.index}", c.status, c.elapsed_s)
        if h.calls[c.index].project is not None:
            judge(f"call {c.index} events read", c.events[0], c.read_s[0])
        judge(f"call {c.index} unit-wide read", c.wide[0], c.read_s[1])
    if faulted.final is not None:
        for project, status, _ in faulted.final.events:
            judge(f"final events read of {project}", status, None)
        judge("final unit-wide read", faulted.final.wide[0], None)
    return tuple(out)


def _against_running(h: ReplayHistory, running: UnitRun, rebuilt: UnitRun,
                     reporting: tuple[int, ...]) -> tuple[str, ...]:
    """The rebuilt faulted run against the running faulted run: what reports what was recorded, and the log."""
    a, b = _by_index(running), _by_index(rebuilt)
    out: list[str] = []
    for i in range(len(h.calls)):
        want, got = a.get(i), b.get(i)
        if want is None or got is None:
            if want is not got:
                out.append(f"call {i}: answered in one run only")
            continue
        if i in reporting and _answer(want) != _answer(got):
            out.append(f"call {i}: {got.status} {got.body[:200]!r}, running {want.status} {want.body[:200]!r}")
        if _read(want.events) != _read(got.events):
            out.append(f"call {i} events read: {got.events[1][:200]!r}, running {want.events[1][:200]!r}")
        if _read(want.wide) != _read(got.wide):
            out.append(f"call {i} unit-wide read: {got.wide[1][:200]!r}, running {want.wide[1][:200]!r}")
    if running.final is None or rebuilt.final is None:
        if running.final is not rebuilt.final:
            out.append("final reads made in one run only")
        return tuple(out)
    want_events = {p: (s, mask(d)) for p, s, d in running.final.events}
    got_events = {p: (s, mask(d)) for p, s, d in rebuilt.final.events}
    for p in sorted(set(want_events) | set(got_events)):
        if want_events.get(p) != got_events.get(p):
            out.append(f"final events read of {p} differs from the running unit's")
    if _read(running.final.wide) != _read(rebuilt.final.wide):
        out.append("final unit-wide read differs from the running unit's")
    want_log = [mask(line) for line in running.final.log_lines]
    got_log = [mask(line) for line in rebuilt.final.log_lines]
    if want_log != got_log:
        at = next((j for j, (x, y) in enumerate(zip(want_log, got_log)) if x != y), min(len(want_log), len(got_log)))
        out.append(f"log line {at} differs from the running unit's ({len(got_log)} lines, running {len(want_log)})")
    return tuple(out)


def _items(value: object) -> Iterator[dict]:
    """Every JSON object holding all of RECORD_ITEM_KEYS, at any depth, not looking inside one found."""
    if isinstance(value, dict):
        if all(key in value for key in RECORD_ITEM_KEYS):
            yield value
            return
        for item in value.values():
            yield from _items(item)
    elif isinstance(value, list):
        for item in value:
            yield from _items(item)


def _decoded(data: bytes) -> object:
    try:
        return json.loads(data)
    except (ValueError, UnicodeDecodeError):
        return None


def _keys_of_answer(data: bytes) -> Counter[bytes]:
    return Counter(content_key(item) for item in _items(_decoded(data)))


def _keys_of_log(lines: Sequence[bytes]) -> Counter[bytes]:
    out: Counter[bytes] = Counter()
    for line in lines:
        doc = _decoded(line)
        if isinstance(doc, dict):
            out[content_key(doc)] += 1
    return out


def _sources(run: UnitRun) -> dict[str, Counter[bytes]]:
    if run.final is None:
        return {}
    out = {"final log": _keys_of_log(run.final.log_lines)}
    for project, _, data in run.final.events:
        out[f"final events read of {project}"] = _keys_of_answer(data)
    out["final unit-wide read"] = _keys_of_answer(run.final.wide[1])
    return out


def _under_every(setting: RunSetting) -> Callable[[int | None], bool]:
    """Whether a report's span falls under 'every': all spans for all_records, the stretch's faulted calls."""
    if setting.initial[0] == "every":
        return lambda span: True
    starts = [i for i, mode, _ in setting.faults if mode == "every"]
    if not starts:
        return lambda span: False
    lo = starts[0]
    hi = next((i for i, mode, _ in setting.faults if i > lo and mode != "every"), None)
    return lambda span: span is not None and span >= lo and (hi is None or span < hi)


def _record_key(data: bytes) -> bytes | None:
    doc = _decoded(data)
    return content_key(doc) if isinstance(doc, dict) else None


def _drop_faults(healthy: UnitRun, faulted: UnitRun) -> tuple[str, ...]:
    """Per source and content key: the faulted count never above the healthy count less failed(k).

    failed(k) is the faulted run's 'failed' reports at a span not under 'every', plus every report the
    healthy run made at a span under 'every': there the log's open is refused, so a unit opening its log
    per append reports nothing failed, yet each such record was dropped. 'lost' is not failed.
    """
    under = _under_every(faulted.setting)
    failed: Counter[bytes] = Counter()
    for r in faulted.records:
        key = _record_key(r.data) if r.outcome == "failed" and not under(r.call) else None
        if key is not None:
            failed[key] += 1
    for r in healthy.records:
        key = _record_key(r.data) if under(r.call) else None
        if key is not None:
            failed[key] += 1
    want = _sources(healthy)
    out: list[str] = []
    for source, counts in _sources(faulted).items():
        base = want.get(source, Counter())
        for key, n in counts.items():
            allowed = base[key] - failed[key]
            if n > allowed:
                out.append(f"{source}: {n} of {key[:200]!r}, at most {allowed} "
                           f"({base[key]} healthy less {failed[key]} failed)")
    return tuple(out)


# --- check_history and run --------------------------------------------------------------------------------


def check_history(h: ReplayHistory, running: UnitCommand, rebuilt: UnitCommand, check_root, start_store,
                  pristine_prompts, own_env, standin: StandIn,
                  neighbour: Neighbour) -> tuple[RecordingVerdict, ...]:
    """One verdict per SCHEDULES member, in order."""
    not_driven = confirm(h)
    if not_driven:
        return tuple(_verdict(h.name, s, not_driven=not_driven) for s in SCHEDULES)

    def one(cmd: UnitCommand, unit: str, setting: RunSetting) -> UnitRun:
        return unit_run(h, cmd, unit, setting, check_root, start_store, pristine_prompts, own_env, standin,
                        neighbour)

    running_healthy = one(running, "running", HEALTHY)
    rebuilt_healthy = one(rebuilt, "rebuilt", HEALTHY)
    twin_outbound = outbound_faults(rebuilt_healthy)
    out: list[RecordingVerdict] = []
    for schedule in SCHEDULES:
        setting = build_schedule(schedule, running_healthy)
        if isinstance(setting, str):
            out.append(_verdict(h.name, schedule, skipped=setting))
            continue
        running_faulted = one(running, "running", setting)
        rebuilt_faulted = one(rebuilt, "rebuilt", setting)
        runs = (running_healthy, rebuilt_healthy, running_faulted, rebuilt_faulted)
        reporting = _reporting(h, running_healthy, running_faulted)
        answer_faults, state_faults = _against_twin(h, rebuilt_healthy, rebuilt_faulted, reporting)
        out.append(_verdict(
            h.name, schedule,
            digests_ok=all(r.digest_ok for r in runs),
            all_ended=all(c.ended for r in runs for c in r.calls),
            reporting=reporting,
            answer_faults=answer_faults,
            late=_late(h, rebuilt_faulted),
            state_faults=state_faults,
            truth_faults=_against_running(h, running_faulted, rebuilt_faulted, reporting),
            drop_faults=_drop_faults(rebuilt_healthy, rebuilt_faulted),
            running_drop_faults=_drop_faults(running_healthy, running_faulted),
            outbound=twin_outbound + outbound_faults(rebuilt_faulted)))
    return tuple(out)


def run(histories, running: UnitCommand, rebuilt: UnitCommand, check_root, start_store, pristine_prompts,
        own_env) -> tuple[RecordingVerdict, ...]:
    """check_history over every history in the order given, in one check session."""
    session = open_session(own_env)
    try:
        out: list[RecordingVerdict] = []
        for h in histories:
            out.extend(check_history(h, running, rebuilt, check_root, start_store, pristine_prompts, own_env,
                                     session.standin, session.neighbour))
        return tuple(out)
    finally:
        session.close()
