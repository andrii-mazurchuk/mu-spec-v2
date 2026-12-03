"""The check session of one check run, unitcheck.session: CheckSession, open_session and attempt_faults.

Acceptance and test only; never imported by mu_spec. open_session is the one construction site of a check
run's StandIn and Neighbour and the one caller of the preflight: it runs S-540's preflight in a fresh scratch
folder and returns the session only once every probe passed. Every check that starts a unit takes a
Launcher from session.launcher(), an InterposedLauncher the session tracks, so outbound can judge every
start its launchers made. attempt_faults is the outbound rule's attempt part: an attempt to any destination
but the stand-in is a fault, except a lookup of GitHub's host, a numeric one, a bind to a numeric address
and the wrapped reverse lookup of an address the same process bound earlier.
"""

from __future__ import annotations

import shutil
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from shipcheck.standin import GITHUB_HOST, StandIn
from startcheck.runner import REACH_HOST, Launcher, Prepared, UnitCommand
from unitcheck.launch import Attempt, Control, InterposedLauncher
from unitcheck.neighbour import Neighbour
from unitcheck.preflight import ProbeResult, preflight

JUDGED_OPS = ("lookup", "connect", "send")  # the attempt ops judged by destination
NEVER_FAULT_OPS = ("bind",)  # a bind to a numeric address reaches no other host
BOUND_REVERSE_EVENTS = ("gethostbyaddr", "getnameinfo")  # the interposer's own reverse-lookup wrappers


class _TrackedLauncher(InterposedLauncher):
    """An InterposedLauncher that hands the Control of every start it prepares to its session."""

    def __init__(self, controls: list[Control], standin: StandIn, neighbour: Neighbour, mode: str,
                 k: int | None) -> None:
        super().__init__(standin, neighbour, mode, k)
        self._session_controls = controls

    def prepare(self, cmd: UnitCommand, check_root: str) -> Prepared:
        prepared = super().prepare(cmd, check_root)
        self._session_controls.append(self.control(prepared))
        return prepared


@dataclass(frozen=True)
class CheckSession:
    standin: StandIn  # the one stand-in of the check run
    neighbour: Neighbour  # the one neighbour simulator of the check run; 'present' until a caller sets it
    preflight: tuple[ProbeResult, ...]  # S-540's results, every one ok
    _scratch: str = field(repr=False, compare=False)
    _controls: list[Control] = field(default_factory=list, repr=False, compare=False)

    def launcher(self, mode: str = "off", k: int | None = None) -> Launcher:
        """An InterposedLauncher(standin, neighbour, mode, k) whose starts this session tracks."""
        return _TrackedLauncher(self._controls, self.standin, self.neighbour, mode, k)

    def controls(self) -> tuple[Control, ...]:
        """The Control of every start a launcher of this session prepared, in prepare order."""
        return tuple(self._controls)

    def outbound(self) -> tuple[str, ...]:
        """attempt_faults over each control's attempts in turn, plus one fault per neighbour.reached() entry."""
        standin = (REACH_HOST, self.standin.port)
        faults: list[str] = []
        for control in self.controls():
            faults.extend(attempt_faults(control.attempts(), standin))
        faults.extend(f"the neighbour was reached over {r.transport} at {r.at:.3f}: {r.data[:200]!r}"
                      for r in self.neighbour.reached())
        return tuple(faults)

    def close(self) -> None:
        """Close the stand-in, the neighbour and the scratch folder."""
        try:
            self.standin.close()
        finally:
            try:
                self.neighbour.close()
            finally:
                shutil.rmtree(self._scratch, ignore_errors=True)


def open_session(own_env: Mapping[str, str]) -> CheckSession:
    """Build the check run's StandIn and Neighbour, run the preflight in a fresh scratch folder, then return.

    PreflightError propagates before the session exists, with the stand-in, the neighbour and the scratch
    folder already closed.
    """
    standin = StandIn()
    try:
        neighbour = Neighbour()
    except BaseException:
        standin.close()
        raise
    scratch = tempfile.mkdtemp(prefix="unitcheck-session-")
    try:
        results = preflight(scratch, own_env, standin, neighbour)
    except BaseException:
        try:
            standin.close()
        finally:
            try:
                neighbour.close()
            finally:
                shutil.rmtree(scratch, ignore_errors=True)
        raise
    return CheckSession(standin=standin, neighbour=neighbour, preflight=tuple(results), _scratch=scratch)


def bound_reverse(attempt: Attempt, earlier: Sequence[Attempt]) -> bool:
    """Whether attempt is the wrapped reverse lookup of an address its own process bound earlier."""
    if attempt.op != "lookup" or attempt.event not in BOUND_REVERSE_EVENTS or attempt.numeric:
        return False
    if attempt.event == "gethostbyaddr":
        address = attempt.name
    else:
        address = attempt.asked[0] if attempt.asked is not None else None
    if address is None:
        return False
    return any(e.op == "bind" and e.process == attempt.process and e.asked is not None and e.asked[0] == address
               for e in earlier)


def _fault(attempt: Attempt, why: str) -> str:
    return (f"process {attempt.process}: {attempt.op} {attempt.event} name={attempt.name!r} "
            f"asked={attempt.asked!r} dest={attempt.dest!r}: {why}")


def attempt_faults(attempts: Sequence[Attempt], standin: tuple[str, int]) -> tuple[str, ...]:
    """One text per fault among the attempts of one start, in the order its Control holds them."""
    target = (standin[0], standin[1])
    faults: list[str] = []
    for i, attempt in enumerate(attempts):
        if attempt.op in JUDGED_OPS:
            before = attempt.asked if attempt.asked is not None else attempt.dest
            if before is not None and (before[0], before[1]) == target:
                continue
            if attempt.op == "lookup" and attempt.name == GITHUB_HOST:
                continue
            if attempt.numeric or bound_reverse(attempt, attempts[:i]):
                continue
            faults.append(_fault(attempt, "a destination other than the stand-in"))
        elif attempt.op in NEVER_FAULT_OPS:
            continue
        elif attempt.op == "spawn":
            if attempt.child is None:
                faults.append(_fault(attempt, "a spawned child the interposer could not cover"))
        elif attempt.op == "process":
            faults.append(_fault(attempt, "a process started"))
        else:
            faults.append(_fault(attempt, f"unknown op {attempt.op!r}"))
    return tuple(faults)
