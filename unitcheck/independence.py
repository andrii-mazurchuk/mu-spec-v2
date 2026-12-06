"""The independence check, unitcheck.independence: EXCLUDED_ACTIONS, CONTRACT_HISTORY, check_history and run.

Acceptance and test only; never imported by mu_spec. For each replayed history, and for the start check's
contract calls as a history of their own, the rebuilt unit is run once per neighbour condition, present
first, every run from a fresh copy of the replay check's start store and Ship and its rollback left out.
Each other condition's run is judged against the present run on answers, each call's state, the final
reads and timing, and whatever left the unit is judged by the outbound rule. A history that cannot be
driven is reported as not driven, with no unit run.
"""

from __future__ import annotations

from dataclasses import dataclass

from mu_spec.dash.settle import NODE_TIMEOUT_S
from shipcheck.standin import Script, StandIn
from startcheck.judge import CALLS
from startcheck.runner import UnitCommand
from unitcheck.masks import mask
from unitcheck.neighbour import CONDITIONS, Neighbour
from unitcheck.runs import (
    Call,
    CallResult,
    ReplayHistory,
    RunSetting,
    UnitRun,
    confirm,
    outbound_faults,
    unit_run,
)
from unitcheck.session import open_session

EXCLUDED_ACTIONS = ("emit_tickets", "rollback_tickets")  # Ship and its rollback, left out of every history here
CONTRACT_SCRIPT = Script(issues=(), links=(), next_number=1, next_id=1, user=None, push=None,
                         refuse={}, unanswered=frozenset(), hold=None)
CONTRACT_HISTORY = ReplayHistory(
    "contract", CONTRACT_SCRIPT,
    tuple(Call("contract", path, method, path, body, None) for method, path, body in CALLS))

_BASELINE = CONDITIONS[0]  # 'present'


@dataclass(frozen=True)
class IndependenceVerdict:
    history: str
    condition: str  # in CONDITIONS other than 'present'
    not_driven: tuple[str, ...]  # confirm(h); non-empty: no unit run was made
    digests_ok: bool  # False when no run was made
    answer_faults: tuple[str, ...]  # status or mask(body) differs from the present run
    state_faults: tuple[str, ...]  # a call's state or the final reads differ from the present run
    late: tuple[str, ...]  # any answer, under this condition or under present, unanswered or over NODE_TIMEOUT_S
    outbound: tuple[str, ...]  # outbound_faults of this run and of the present run
    passed: bool


def _verdict(history: str, condition: str, *, not_driven: tuple[str, ...] = (), digests_ok: bool = False,
             answer_faults: tuple[str, ...] = (), state_faults: tuple[str, ...] = (),
             late: tuple[str, ...] = (), outbound: tuple[str, ...] = ()) -> IndependenceVerdict:
    passed = (not not_driven and digests_ok and not answer_faults and not state_faults and not late
              and not outbound)
    return IndependenceVerdict(history=history, condition=condition, not_driven=not_driven,
                               digests_ok=digests_ok, answer_faults=answer_faults, state_faults=state_faults,
                               late=late, outbound=outbound, passed=passed)


# --- judgements -------------------------------------------------------------------------------------------


def _by_index(run: UnitRun) -> dict[int, CallResult]:
    return {c.index: c for c in run.calls}


def _answer(c: CallResult) -> tuple[int | None, bytes]:
    return c.status, mask(c.body)


def _read(read: tuple[int | None, bytes]) -> tuple[int | None, bytes]:
    return read[0], mask(read[1])


def _answers(present: UnitRun, other: UnitRun) -> tuple[str, ...]:
    a, b = _by_index(present), _by_index(other)
    out: list[str] = []
    for i in sorted(set(a) | set(b)):
        want, got = a.get(i), b.get(i)
        if want is None or got is None:
            out.append(f"call {i}: answered in one run only")
        elif _answer(want) != _answer(got):
            out.append(f"call {i}: {got.status} {got.body[:200]!r}, present {want.status} {want.body[:200]!r}")
    return tuple(out)


def _states(present: UnitRun, other: UnitRun) -> tuple[str, ...]:
    a, b = _by_index(present), _by_index(other)
    out: list[str] = []
    for i in sorted(set(a) & set(b)):
        if a[i].state != b[i].state:
            differ = sorted({rel for rel, _ in set(a[i].state) ^ set(b[i].state)})
            out.append(f"call {i}: state differs from the present run's at {differ}")
    fa, fb = present.final, other.final
    if fa is None or fb is None:
        if fa is not fb:
            out.append("final reads made in one run only")
        return tuple(out)
    want_events = {p: (s, mask(d)) for p, s, d in fa.events}
    got_events = {p: (s, mask(d)) for p, s, d in fb.events}
    for p in sorted(set(want_events) | set(got_events)):
        if want_events.get(p) != got_events.get(p):
            out.append(f"final events read of {p} differs from the present run's")
    if _read(fa.wide) != _read(fb.wide):
        out.append("final unit-wide read differs from the present run's")
    want_log = [mask(line) for line in fa.log_lines]
    got_log = [mask(line) for line in fb.log_lines]
    if want_log != got_log:
        at = next((j for j, (x, y) in enumerate(zip(want_log, got_log)) if x != y), min(len(want_log), len(got_log)))
        out.append(f"final log line {at} differs from the present run's ({len(got_log)} lines, present {len(want_log)})")
    return tuple(out)


def _late(h: ReplayHistory, run: UnitRun) -> tuple[str, ...]:
    out: list[str] = []
    label = run.setting.label

    def judge(what: str, status: int | None, elapsed: float | None) -> None:
        if status is None:
            out.append(f"{label}: {what}: no answer")
        elif elapsed is not None and elapsed > NODE_TIMEOUT_S:
            out.append(f"{label}: {what}: answered after {elapsed:.3f} s, over {NODE_TIMEOUT_S} s")

    for c in run.calls:
        judge(f"call {c.index}", c.status, c.elapsed_s)
        if h.calls[c.index].project is not None:
            judge(f"call {c.index} events read", c.events[0], c.read_s[0])
        judge(f"call {c.index} unit-wide read", c.wide[0], c.read_s[1])
    if run.final is not None:
        for project, status, _ in run.final.events:
            judge(f"final events read of {project}", status, None)
        judge("final unit-wide read", run.final.wide[0], None)
    return tuple(out)


# --- check_history and run --------------------------------------------------------------------------------


def check_history(h: ReplayHistory, rebuilt: UnitCommand, check_root, start_store, pristine_prompts, own_env,
                  standin: StandIn, neighbour: Neighbour) -> tuple[IndependenceVerdict, ...]:
    """One verdict per CONDITIONS member other than 'present', in order."""
    others = tuple(c for c in CONDITIONS if c != _BASELINE)
    not_driven = confirm(h)
    if not_driven:
        return tuple(_verdict(h.name, c, not_driven=not_driven) for c in others)
    skip = frozenset(i for i, call in enumerate(h.calls) if call.kind == "action" and call.name in EXCLUDED_ACTIONS)

    def one(condition: str) -> UnitRun:
        return unit_run(h, rebuilt, "rebuilt", RunSetting(label=condition, condition=condition, skip=skip),
                        check_root, start_store, pristine_prompts, own_env, standin, neighbour)

    present = one(_BASELINE)
    present_late = _late(h, present)
    present_outbound = outbound_faults(present)
    out: list[IndependenceVerdict] = []
    for condition in others:
        other = one(condition)
        out.append(_verdict(
            h.name, condition,
            digests_ok=present.digest_ok and other.digest_ok,
            answer_faults=_answers(present, other),
            state_faults=_states(present, other),
            late=present_late + _late(h, other),
            outbound=outbound_faults(other) + present_outbound))
    return tuple(out)


def run(histories, rebuilt: UnitCommand, check_root, start_store, pristine_prompts,
        own_env) -> tuple[IndependenceVerdict, ...]:
    """check_history over every history in the order given and then CONTRACT_HISTORY, in one check session."""
    session = open_session(own_env)
    try:
        out: list[IndependenceVerdict] = []
        for h in (*histories, CONTRACT_HISTORY):
            out.extend(check_history(h, rebuilt, check_root, start_store, pristine_prompts, own_env,
                                     session.standin, session.neighbour))
        return tuple(out)
    finally:
        session.close()
