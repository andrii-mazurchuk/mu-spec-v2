"""The scheduler_sim harness, tests.acceptance.schedworld: the page's scheduler and apply rules over one scripted trace (S-887).

In process for the test: each run_trace starts DRIVER (dashboard/check/schedtrace.ts) once as a
subprocess, hands it one trace as JSON on stdin and reads one run as JSON on stdout. No unit, no store,
no browser, no network, no port; times are simulated, so no test waits out a real interval.

Requests are keyed by (kind, ordinal): asks, progress asks and end-of-run refreshes are numbered from 1
in send order; a refresh, an after-action read, a head and its rest take the ordinal of the event that
caused them among the trace's events of its kind, and a Ship press's answer ('ship_answer') likewise,
so without() keeps every other event's ordinals and answers. bun absent from PATH, or reporting a
version other than PINNED_BUN, fails the test through pytest.fail, never a skip.
"""

import json
import shutil
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path

import pytest

from pagebuild.check import SOURCE_DIR
from pagebuild.manifest import pinned_version

REPO_ROOT = Path(__file__).resolve().parents[2]
PINNED_BUN = pinned_version(REPO_ROOT / SOURCE_DIR)   # S-719: the committed bun-version, "1.3.14"

DRIVER = ("bun", "run", "dashboard/check/schedtrace.ts")   # cwd the repository root; one trace as JSON on stdin, one run as JSON on stdout
DRIVER_TIMEOUT_S = 60.0
DEFAULT_ANSWER = {"delay": 50, "cls": "parts", "complete": True}
EVENT_KINDS = ("hide", "show", "refresh", "action", "switch", "ship")

# the request kind whose answers an event's own requests are keyed by
_OWN_KINDS = {"refresh": ("refresh",), "action": ("after_action",), "switch": ("head", "rest"), "ship": ("ship_answer",)}


@dataclass(frozen=True)
class Answer:
    delay: int
    cls: str              # parts|unchanged|preparing|failure (progress: failure, else derived from run)
    complete: bool = True


@dataclass(frozen=True)
class Event:
    kind: str
    at: int               # page monotonic ms
    project: str = "p"
    view: str = "spine"


@dataclass(frozen=True)
class SimRun:
    admit_at: int
    end_at: int
    publish_delay: int
    origin: str = "found"   # found|press (press: offsets from the ship event)


@dataclass(frozen=True)
class Trace:
    interval: int
    open_visible: bool
    length_ms: int
    events: tuple[Event, ...]
    answers: Mapping[tuple[str, int], Answer] = field(default_factory=dict)
    run: SimRun | None = None
    # each event's ordinal among the events of its kind, kept by without(); None: counted from events
    _labels: tuple[int, ...] | None = field(default=None, repr=False, compare=False)


@dataclass(frozen=True)
class Sent:
    at: int
    seq: int
    epoch: int
    kind: str
    part: str
    run: str | None


@dataclass(frozen=True)
class TraceRun:
    sends: tuple[Sent, ...]
    aborts: tuple[tuple[int, int], ...]            # (at, seq)
    outcomes: tuple[tuple[int, int, str], ...]     # (at, seq, cls)
    pages: tuple[tuple[int, Mapping], ...]   # (at, {screen, shownSeq, couldNotUpdate, run, progress_elapsed}) after each applied answer


class TraceError(Exception):
    """The driver exited non-zero; the message is its one stderr line."""


def bun_ready() -> None:
    """Fails, never skips, unless bun PINNED_BUN is on PATH."""
    if shutil.which("bun") is None:
        pytest.fail(f"bun is not on PATH: scheduler_sim needs bun {PINNED_BUN}", pytrace=False)
    try:
        p = subprocess.run(["bun", "--version"], check=False, capture_output=True, text=True, timeout=DRIVER_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError) as e:
        pytest.fail(f"bun --version did not run: {e}", pytrace=False)
    version = p.stdout.strip()
    if p.returncode != 0 or version != PINNED_BUN:
        pytest.fail(f"bun on PATH reports {version or p.stderr.strip()!r}, not PINNED_BUN {PINNED_BUN}", pytrace=False)


def _labels(t: Trace) -> tuple[int, ...]:
    if t._labels is not None:
        return t._labels
    seen: dict[str, int] = {}
    out = []
    for e in t.events:
        seen[e.kind] = seen.get(e.kind, 0) + 1
        out.append(seen[e.kind])
    return tuple(out)


def _document(t: Trace) -> dict:
    labels = _labels(t)
    return {
        "interval": t.interval,
        "open_visible": t.open_visible,
        "length_ms": t.length_ms,
        "events": [{"kind": e.kind, "at": e.at, "project": e.project, "view": e.view, "label": n}
                   for e, n in zip(t.events, labels)],
        "answers": [[kind, n, {"delay": a.delay, "cls": a.cls, "complete": a.complete}]
                    for (kind, n), a in t.answers.items()],
        "run": None if t.run is None else {"admit_at": t.run.admit_at, "end_at": t.run.end_at,
                                           "publish_delay": t.run.publish_delay, "origin": t.run.origin},
    }


def run_trace(t: Trace) -> TraceRun:
    p = subprocess.run(DRIVER, check=False, input=json.dumps(_document(t)), capture_output=True, text=True,
                       encoding="utf-8", cwd=REPO_ROOT, timeout=DRIVER_TIMEOUT_S)
    if p.returncode != 0:
        lines = [line.strip() for line in p.stderr.splitlines() if line.strip()]
        raise TraceError(lines[-1] if lines else f"{' '.join(DRIVER)} exited {p.returncode}")
    doc = json.loads(p.stdout)
    return TraceRun(
        sends=tuple(Sent(s["at"], s["seq"], s["epoch"], s["kind"], s["part"], s["run"]) for s in doc["sends"]),
        aborts=tuple((at, seq) for at, seq in doc["aborts"]),
        outcomes=tuple((at, seq, cls) for at, seq, cls in doc["outcomes"]),
        pages=tuple((at, page) for at, page in doc["pages"]),
    )


def without(t: Trace, i: int) -> Trace:
    """Event i removed with the answers of its own requests; every other event, ordinal and answer kept."""
    labels = _labels(t)
    gone = {(kind, labels[i]) for kind in _OWN_KINDS.get(t.events[i].kind, ())}
    return replace(
        t,
        events=t.events[:i] + t.events[i + 1:],
        answers={key: a for key, a in t.answers.items() if key not in gone},
        _labels=labels[:i] + labels[i + 1:],
    )


def without_run(t: Trace) -> Trace:
    """Run None and every ship event removed."""
    labels = _labels(t)
    kept = [k for k, e in enumerate(t.events) if e.kind != "ship"]
    return replace(t, run=None, events=tuple(t.events[k] for k in kept), _labels=tuple(labels[k] for k in kept))


def times(r: TraceRun, kind: str) -> list[int]:
    return [s.at for s in r.sends if s.kind == kind]


def count_in(r: TraceRun, start: int, end: int, kinds: Sequence[str] | None = None) -> int:
    """Sends with start <= at < end, of the given kinds or of every kind."""
    return sum(1 for s in r.sends if start <= s.at < end and (kinds is None or s.kind in kinds))
