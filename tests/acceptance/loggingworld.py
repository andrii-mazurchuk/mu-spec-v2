"""The recording harness, tests.acceptance.loggingworld: both units over fresh copies of an empty store (S-919).

Started product processes, the running and the rebuilt unit, one at a time, each through the check
session's interposed launch (unitcheck.runs.unit_run); the GitHub stand-in and the neighbour simulator fake
every neighbour. logging_world opens the one check session of the pytest session, its preflight passed,
builds the two commands and an empty start store, and closes the session on every path. Each run takes
the next scratch/run-<n> as its check_root, restored from start_store by unit_run; runs never overlap.

No mu_spec module is imported here (S-782): the declarations, the log decoder and the projects folder's
name come through the unitcheck modules that carry them. Launch, preflight and unit errors (PreflightError,
LaunchError, ControlError, RunnerError, NotAUnit) propagate and halt the test that meets them.
"""

import json
import os
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from urllib.parse import quote

import pytest

from shipcheck.standin import Script
from startcheck.inputs import unit_commands
from startcheck.ownenv import own_env
from startcheck.runner import UnitCommand
from tests.acceptance.conftest import REFERENCE_INSTALL_VAR, AcceptanceInputs
from unitcheck.launch import PROJECTS_SUBDIR, RecordReport
from unitcheck.masks import content_key
from unitcheck.recording import RecordingVerdict, check_history
from unitcheck.runs import (
    ACTIONS,
    TOOLS,
    Call,
    CallResult,
    ReplayHistory,
    RunSetting,
    UnitRun,
    decode_log_line,
    unit_run,
)
from unitcheck.session import CheckSession, open_session

WORLD_PROJECT = "logging-world"
WORLD_ACTOR = "logging-world"
FIRST_MESSAGE = "msg-0001"   # the id the first post_request gets on an empty store
WORLD_SCRIPT = Script(issues=(), links=(), next_number=1, next_id=1, user={"login": "logging", "type": "User"},
                      push=None, refuse={}, unanswered=frozenset(), hold=None)
HEALTHY = RunSetting("healthy")
UNITS = ("running", "rebuilt")
RUN_PREFIX = "run-"
START_FOLDER = "start"


@dataclass(frozen=True)
class LoggingWorld:
    inputs: AcceptanceInputs
    running: UnitCommand
    rebuilt: UnitCommand   # unit_commands(inputs, REFERENCE_INSTALL_VAR)
    own_env: dict[str, str]
    session: CheckSession
    scratch: str           # run n takes scratch/run-<n>
    start_store: str       # small_store(scratch/'start')


@pytest.fixture(scope="session")
def logging_world(acceptance_inputs: AcceptanceInputs, tmp_path_factory) -> Iterator[LoggingWorld]:
    running, rebuilt = unit_commands(acceptance_inputs, REFERENCE_INSTALL_VAR)
    env = own_env()
    scratch = str(tmp_path_factory.mktemp("logging_world"))
    start_store = small_store(os.path.join(scratch, START_FOLDER))
    session = open_session(env)
    try:
        yield LoggingWorld(acceptance_inputs, running, rebuilt, env, session, scratch, start_store)
    finally:
        session.close()


def small_store(folder: str) -> str:
    """folder holding only an empty PROJECTS_SUBDIR; returns folder."""
    os.makedirs(os.path.join(folder, PROJECTS_SUBDIR))
    return folder


def world_call(name: str, /, **inputs: object) -> Call:
    """The tool or action call name with inputs: '{x}' filled and dropped, the rest the JSON body."""
    found = [("tool", t.method, t.path) for t in TOOLS if t.name == name]
    found += [("action", a.method, a.path) for a in ACTIONS if a.name == name]
    if not found:
        raise ValueError(f"{name!r} is neither a tool nor an action")
    kind, method, pattern = found[0]
    rest = dict(inputs)
    path = pattern
    for segment in pattern.split("/"):
        if segment.startswith("{") and segment.endswith("}"):
            key = segment[1:-1]
            if key not in rest:
                raise ValueError(f"{name}: the path input {key!r} is missing")
            path = path.replace(segment, quote(str(rest.pop(key)), safe=""))
    if method == "GET":
        if rest:
            raise ValueError(f"{name}: inputs {sorted(rest)} left on a GET")
        body = None
    else:
        body = json.dumps(rest).encode("utf-8")
    project = inputs.get("project")
    return Call(kind=kind, name=name, method=method, path="/" + path.lstrip("/"), body=body,
                project=None if project is None else str(project))


def seed_calls(project: str = WORLD_PROJECT) -> tuple[Call, ...]:
    """post_request, create_project and submit_amendment: one project with one I entry on an empty store."""
    return (
        world_call("post_request", type="initiate", title=project),
        world_call("create_project", project=project, in_response_to=FIRST_MESSAGE, actor=WORLD_ACTOR),
        world_call("submit_amendment", project=project, in_response_to=FIRST_MESSAGE, actor=WORLD_ACTOR,
                   entries=[{"layer": "I", "title": "lw-i"}]),
    )


def history(name: str, calls: Sequence[Call]) -> ReplayHistory:
    return ReplayHistory(name, WORLD_SCRIPT, tuple(calls))


def _next_root(world: LoggingWorld) -> str:
    """scratch/run-<n>, n one past the runs already made."""
    n = sum(1 for e in os.listdir(world.scratch) if e.startswith(RUN_PREFIX)) + 1
    root = os.path.join(world.scratch, f"{RUN_PREFIX}{n}")
    os.makedirs(root)
    return root


def run(world: LoggingWorld, h: ReplayHistory, unit: str, setting: RunSetting = HEALTHY) -> UnitRun:
    """unit_run of the running or rebuilt unit over h under setting, in the next scratch/run-<n>."""
    if unit not in UNITS:
        raise ValueError(f"unit {unit!r} is not one of {UNITS}")
    cmd = world.running if unit == "running" else world.rebuilt
    return unit_run(h, cmd, unit, setting, _next_root(world), world.start_store, world.inputs.pristine_prompts,
                    world.own_env, world.session.standin, world.session.neighbour)


def dropped(r: UnitRun) -> tuple[RecordReport, ...]:
    """The run's records that failed, in order; a 'lost' record is not dropped."""
    return tuple(x for x in r.records if x.outcome == "failed")


def dropped_keys(r: UnitRun) -> tuple[bytes, ...]:
    return tuple(content_key(decode_log_line(x.data).doc) for x in dropped(r))


def events_of(read: tuple[int | None, bytes]) -> tuple[dict, ...]:
    """The 'events' list of a 200 events read, else ()."""
    status, data = read
    if status != 200:
        return ()
    try:
        doc = json.loads(data)
    except ValueError:
        return ()
    events = doc.get("events") if isinstance(doc, dict) else None
    return tuple(events) if isinstance(events, list) else ()


def log_docs(result: CallResult) -> tuple[dict, ...]:
    return tuple(decode_log_line(line).doc for line in result.log_lines)  # type: ignore[misc]


def recording_verdicts(world: LoggingWorld, h: ReplayHistory) -> tuple[RecordingVerdict, ...]:
    """The recording check over h from start_store, with the session's stand-in and neighbour."""
    return check_history(h, world.running, world.rebuilt, _next_root(world), world.start_store,
                         world.inputs.pristine_prompts, world.own_env, world.session.standin,
                         world.session.neighbour)
