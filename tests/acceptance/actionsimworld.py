"""The action_sim harness, tests.acceptance.actionsimworld: the page's action wiring, tracker and scheduler over one scripted trace (S-917).

In process for the test: each run_actions starts DRIVER (dashboard/check/actiontrace.ts, S-916) once as a
subprocess, hands it one trace of presses, outcomes and state answers as JSON on stdin and reads one run
as JSON on stdout. No unit, no store, no browser, no network, no port; times are simulated, so no test
waits out an interval or a deadline.

State answers are keyed by (S-239 Kind, ordinal from 1 within that kind); a press's outcome by its index
among the trace's presses. A trace the driver refuses, or any other non-zero exit, raises TraceError with
the driver's one stderr line. bun absent from PATH, or reporting a version other than PINNED_BUN, fails
the test through schedworld's bun_ready, never a skip.
"""

import json
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass, field

import pytest

from tests.acceptance.schedworld import (
    PINNED_BUN,
    REPO_ROOT,
    SimRun,
    TraceError,
    bun_ready,
)

__all__ = [
    "DRIVER",
    "DRIVER_FILE",
    "DRIVER_TIMEOUT_S",
    "OUTCOMES",
    "PINNED_BUN",
    "SIM_EVENTS",
    "ActionRun",
    "ActionTrace",
    "Outcome",
    "Press",
    "SimEvent",
    "SimRun",
    "StateAnswer",
    "TraceError",
    "bun_ready",
    "run_actions",
]

DRIVER_FILE = "dashboard/check/actiontrace.ts"   # S-916
DRIVER = ("bun", "run", DRIVER_FILE)   # cwd the repository root; one trace as JSON on stdin, one run as JSON on stdout
DRIVER_TIMEOUT_S = 60.0
OUTCOMES = ("confirmed", "refused", "gave_up", "dropped", "deadline", "foreign")
SIM_EVENTS = ("switch", "hide", "show", "refresh")


@dataclass(frozen=True)
class Press:
    at: int
    action: str           # an ACTION_NAMES member
    project: str = "p"
    screen: str = ""      # '' = CONTROL_VIEWS[action][0]
    target: int = 0       # 0 or 1


@dataclass(frozen=True)
class Outcome:
    cls: str              # in OUTCOMES
    delay: int = 50
    message: str = ""     # refused only, matching REFUSAL_FORMS[action][0]


@dataclass(frozen=True)
class StateAnswer:
    delay: int = 50
    cls: str = "parts"    # parts|unchanged|preparing|failure
    fields: bool = True
    shows: tuple[int, ...] = ()


@dataclass(frozen=True)
class SimEvent:
    kind: str             # in SIM_EVENTS
    at: int
    project: str = "p"
    view: str = "ship"


@dataclass(frozen=True)
class ActionTrace:
    interval: int
    open_visible: bool
    length_ms: int
    presses: tuple[Press, ...]
    outcomes: Mapping[int, Outcome] = field(default_factory=dict)                  # press index -> outcome; none: Outcome('confirmed')
    events: tuple[SimEvent, ...] = ()
    answers: Mapping[tuple[str, int], StateAnswer] = field(default_factory=dict)   # (Kind, ordinal from 1) -> answer; else StateAnswer()
    run: SimRun | None = None


@dataclass(frozen=True)
class ActionRun:
    reads: tuple[tuple[int, int, str], ...]                     # (at, seq, Kind) per screen and progress send
    actions: tuple[tuple[int, int, str], ...]                   # (at, press index, path) per action request sent
    ignored: tuple[int, ...]                                    # press indexes that sent nothing
    statuses: tuple[tuple[int, int, str, str | None], ...]      # (at, press index, S-471 Status, reason) at each change
    controls: tuple[tuple[int, str, str, bool], ...]            # (at, project, action, available) after every applied event
    deliveries: tuple[tuple[int, str, str], ...]                # (at, Delivery type, project)


def _document(t: ActionTrace) -> dict:
    return {
        "interval": t.interval,
        "open_visible": t.open_visible,
        "length_ms": t.length_ms,
        "presses": [{"at": p.at, "action": p.action, "project": p.project, "screen": p.screen, "target": p.target}
                    for p in t.presses],
        "outcomes": [[i, {"cls": o.cls, "delay": o.delay, "message": o.message}] for i, o in t.outcomes.items()],
        "events": [{"kind": e.kind, "at": e.at, "project": e.project, "view": e.view} for e in t.events],
        "answers": [[kind, n, {"delay": a.delay, "cls": a.cls, "fields": a.fields, "shows": list(a.shows)}]
                    for (kind, n), a in t.answers.items()],
        "run": None if t.run is None else {"admit_at": t.run.admit_at, "end_at": t.run.end_at,
                                           "publish_delay": t.run.publish_delay, "origin": t.run.origin},
    }


def run_actions(t: ActionTrace) -> ActionRun:
    try:
        p = subprocess.run(DRIVER, check=False, input=json.dumps(_document(t)), capture_output=True, text=True,
                           encoding="utf-8", cwd=REPO_ROOT, timeout=DRIVER_TIMEOUT_S)
    except FileNotFoundError:
        pytest.fail(f"bun is not on PATH: action_sim needs bun {PINNED_BUN}", pytrace=False)
    if p.returncode != 0:
        lines = [line.strip() for line in p.stderr.splitlines() if line.strip()]
        raise TraceError(lines[-1] if lines else f"{' '.join(DRIVER)} exited {p.returncode}")
    doc = json.loads(p.stdout)
    return ActionRun(
        reads=tuple((at, seq, kind) for at, seq, kind in doc["reads"]),
        actions=tuple((at, i, path) for at, i, path in doc["actions"]),
        ignored=tuple(doc["ignored"]),
        statuses=tuple((at, i, status, reason) for at, i, status, reason in doc["statuses"]),
        controls=tuple((at, project, action, bool(ok)) for at, project, action, ok in doc["controls"]),
        deliveries=tuple((at, kind, project) for at, kind, project in doc["deliveries"]),
    )
