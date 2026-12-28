"""The harness differential (S-868): both units started in turn through the shared launch, compared call by call.

Test support, outside tests/acceptance/inprocess; never imports mu_spec. Each unit is started alone
through the runner's free-port start, on its own restored check root under the test's, and stopped
before the next one starts, so the two are never alive at once. A sequence drives one Unit through
its discovered tools or raw requests and returns its answers; same compares the two lists under the
clock rule, which masks only the stamps a unit took after its own start.

The swap (S-872): unit_session_over starts a unit on a copy of a store another session wrote, and
crossed has each unit read the store each unit wrote, so a store written through one unit can be
checked to answer the same opened by the other.
"""

import contextlib
import json
import os
import re
import shutil
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass

import pytest

from startcheck.ownenv import own_env
from startcheck.runner import (
    RunnerError,
    Started,
    UnitCommand,
    alive,
    free_port,
    restore,
    start_on,
    stop,
)
from startcheck.variants import STORE
from tests.acceptance.conftest import STAGED_PROJECTS, AcceptanceInputs, call, fill

__all__ = [
    "CLOCK_KEYS",
    "LABELS",
    "START_VARIANT",
    "Answer",
    "Read",
    "RunnerError",
    "Started",
    "Unit",
    "alive",
    "crossed",
    "differential",
    "masked",
    "same",
    "unit_session",
    "unit_session_over",
]

START_VARIANT = "hhhhhh"  # every value healthy
LABELS = ("running", "rebuilt")  # the order every differential sequence runs in
CLOCK_KEYS = ("at", "computed_at")

NOT_LISTENING_TEXT = "the {label} unit did not start listening: its start was {outcome!r}"

_PARAM = re.compile(r"\{([^{}]+)\}")


@dataclass(frozen=True)
class Answer:
    status: int  # 0: no answer (call's rule)
    body: bytes


@dataclass(frozen=True)
class _Clock:
    """The marker a masked stamp becomes: equal to every other stamp of its type."""

    kind: str


class Unit:
    """One started unit, reached only over HTTP at the port its start reports."""

    def __init__(self, label: str, port: int, store_root: str, since: float) -> None:
        self.label = label
        self.port = port  # Started.port, never a literal
        self.store_root = store_root  # <check_root>/<label>/store/projects: this unit's own working copy
        self.since = since  # time.time() taken just before the start
        self._tools: dict[str, tuple[str, str]] | None = None

    def _discovered(self) -> dict[str, tuple[str, str]]:
        """name -> (method, path), from this unit's GET /tools, read once per session."""
        if self._tools is None:
            status, body = call(self.port, "GET", "/tools", None)
            assert status == 200, f"{self.label}: GET /tools answered {status}"
            listed = json.loads(body.decode("utf-8"))["tools"]
            self._tools = {t["name"]: (t["method"], t["path"]) for t in listed}
        return self._tools

    def tool(self, name: str, /, **inputs: object) -> Answer:
        """Call the tool discovery lists as name: '{x}' filled from inputs, the rest the JSON body."""
        tools = self._discovered()
        assert name in tools, f"{self.label}: discovery lists no tool {name!r}"
        method, route = tools[name]
        params = _PARAM.findall(route)
        path = fill(route, {p: str(inputs[p]) for p in params})
        rest = {k: v for k, v in inputs.items() if k not in params}
        return self.request(method, path, rest or None)

    def request(self, method: str, path: str, body: Mapping[str, object] | None = None) -> Answer:
        """One raw call, for unit-contract routes and person-only actions sent as the page sends them."""
        status, raw = call(self.port, method, path, body)
        return Answer(status, raw)


def _install(inputs: AcceptanceInputs, label: str) -> str:
    if label == "running":
        return inputs.running_install
    if label == "rebuilt":
        return inputs.rebuilt_install
    raise ValueError(f"label is {label!r}, not one of {LABELS}")


@contextlib.contextmanager
def _started(inputs: AcceptanceInputs, label: str, unit_root: str, hash_seed: int | None) -> Iterator[Unit]:
    """Start the label's install on unit_root, already restored, at a free port; stop it on every path."""
    cmd = UnitCommand(label, _install(inputs, label), hash_seed)
    port = free_port()
    since = time.time()
    started = start_on(cmd, START_VARIANT, unit_root, own_env(), port)
    try:
        if started.outcome != "listening":
            pytest.fail(NOT_LISTENING_TEXT.format(label=label, outcome=started.outcome), pytrace=False)
        assert started.port is not None
        yield Unit(label, started.port, os.path.join(unit_root, STORE, STAGED_PROJECTS), since)
    finally:
        stop(started)


@contextlib.contextmanager
def unit_session(
    inputs: AcceptanceInputs, label: str, check_root: str, hash_seed: int | None = None
) -> Iterator[Unit]:
    """One unit on its own pristine copy of the store and prompts, under <check_root>/<label>."""
    unit_root = os.path.join(check_root, label)
    os.makedirs(unit_root, exist_ok=True)
    restore(unit_root, inputs.staged_store, inputs.pristine_prompts)
    with _started(inputs, label, unit_root, hash_seed) as unit:
        yield unit


def _under(path: str, root: str) -> bool:
    path, root = (os.path.normcase(os.path.realpath(p)) for p in (path, root))
    try:
        return os.path.commonpath([path, root]) == root
    except ValueError:  # different drives
        return False


@contextlib.contextmanager
def unit_session_over(
    inputs: AcceptanceInputs, label: str, check_root: str, store_from: str, hash_seed: int | None = None
) -> Iterator[Unit]:
    """unit_session, its restored projects folder replaced whole by a copy of store_from before the start."""
    unit_root = os.path.join(check_root, label)
    if not os.path.isdir(store_from):
        raise ValueError(f"store_from {store_from!r} does not name a directory")
    if _under(store_from, unit_root):
        raise ValueError(f"store_from {store_from!r} lies under the session's own {unit_root!r}")
    os.makedirs(unit_root, exist_ok=True)
    restore(unit_root, inputs.staged_store, inputs.pristine_prompts)
    projects = os.path.join(unit_root, STORE, STAGED_PROJECTS)
    shutil.rmtree(projects)
    shutil.copytree(store_from, projects)
    with _started(inputs, label, unit_root, hash_seed) as unit:
        yield unit


@dataclass(frozen=True)
class Read:
    since: float  # the reading unit's Unit.since
    answers: list[Answer]


def crossed(
    inputs: AcceptanceInputs,
    check_root: str,
    write: Callable[[Unit], object],
    read: Callable[[Unit], list[Answer]],
) -> dict[tuple[str, str], Read]:
    """Each unit writes a store; each unit then reads every written store, one unit alive at a time."""
    reads: dict[tuple[str, str], Read] = {}
    for w in LABELS:
        with unit_session(inputs, w, os.path.join(check_root, f"w-{w}")) as unit:
            write(unit)
            written = unit.store_root
        for r in LABELS:
            with unit_session_over(inputs, r, os.path.join(check_root, f"{w}-to-{r}"), written) as unit:
                reads[(w, r)] = Read(unit.since, list(read(unit)))
    return reads


def differential(
    inputs: AcceptanceInputs, check_root: str, sequence: Callable[[Unit], list[Answer]]
) -> tuple[list[Answer], list[Answer]]:
    """sequence run on the running unit, then on the rebuilt one; both answer lists."""
    answers = []
    for label in LABELS:
        with unit_session(inputs, label, check_root) as unit:
            answers.append(list(sequence(unit)))
    return answers[0], answers[1]


def _mask(value: object, since: float, key: str | None) -> object:
    if isinstance(value, dict):
        return {k: _mask(v, since, k) for k, v in value.items()}
    if isinstance(value, list):
        return [_mask(v, since, key) for v in value]
    if (key in CLOCK_KEYS and isinstance(value, (int, float)) and not isinstance(value, bool)
            and value >= since):
        return _Clock(type(value).__name__)
    return value


def masked(answer: Answer, since: float) -> object:
    """The parsed JSON body, each number under a CLOCK_KEYS key that is >= since a marker of its type;
    the body bytes as they are when it is not JSON."""
    try:
        parsed = json.loads(answer.body.decode("utf-8"))
    except ValueError:
        return answer.body
    return _mask(parsed, since, None)


def same(a: Sequence[Answer], b: Sequence[Answer], since_a: float, since_b: float) -> list[str]:
    """One line per call position whose status or masked body differs; [] when all agree."""
    lines = []
    for i in range(max(len(a), len(b))):
        if i >= len(a) or i >= len(b):
            lines.append(f"call {i}: answered by {'running' if i < len(a) else 'rebuilt'} only")
            continue
        x, y = a[i], b[i]
        if x.status != y.status:
            lines.append(f"call {i}: status {x.status} (running) vs {y.status} (rebuilt)")
        elif masked(x, since_a) != masked(y, since_b):
            lines.append(f"call {i}: bodies differ, {x.body[:200]!r} (running) vs {y.body[:200]!r} (rebuilt)")
    return lines
