"""The events harness, tests.acceptance.eventsworld: a short history of admitted, refused, dry-run, keyed-repeat
and Ship calls on both units, per-call records masked (S-921).

The world of the recording harness (tests.acceptance.loggingworld): one check session, both units, an empty
start store copied afresh per run, the stand-in reset to the history's script and its digest confirmed before
each launch. logging_world is re-exported so a test module registering this one as a plugin finds it.

Nothing here predicts what a unit answers to the refused, Ship or rollback calls: a test compares what the two
units give. Launch, preflight and unit errors (PreflightError, LaunchError, ControlError, RunnerError, NotAUnit)
propagate and halt the test that meets them.
"""

import json
import os

from tests.acceptance.loggingworld import (  # noqa: F401  (logging_world: the session fixture, re-exported)
    FIRST_MESSAGE,
    WORLD_ACTOR,
    WORLD_PROJECT,
    LoggingWorld,
    events_of,
    history,
    logging_world,
    run,
    seed_calls,
    world_call,
)
from unitcheck.events import EventsVerdict, check_history
from unitcheck.masks import mask
from unitcheck.runs import (
    CallResult,
    ReplayHistory,
    RunSetting,
    UnitRun,
    outbound_faults,
)

KEY = "events-world-1"   # the idempotency_key sent twice with one body
HISTORY_NAME = "events-world"
RUN_PREFIX = "run-"


def _amendment(title: str, **extra: object):
    return world_call("submit_amendment", project=WORLD_PROJECT, in_response_to=FIRST_MESSAGE, actor=WORLD_ACTOR,
                      entries=[{"layer": "I", "title": title}], **extra)


_KEYED = _amendment("ev-keyed", idempotency_key=KEY)

EVENTS_HISTORY: ReplayHistory = history(HISTORY_NAME, (
    *seed_calls(),
    _amendment("ev-dry", dry_run=True),
    _KEYED,
    _KEYED,
    # an 'id' input, which no tool takes
    world_call("submit_amendment", project=WORLD_PROJECT, in_response_to=FIRST_MESSAGE, actor=WORLD_ACTOR,
               entries=[{"layer": "I", "title": "ev-refused", "id": "I-1"}]),
    world_call("check_ship_access", project=WORLD_PROJECT),
    world_call("emit_tickets", project=WORLD_PROJECT),
    world_call("rollback_tickets", project=WORLD_PROJECT),
))
CALL_ROLES = ("post", "create", "amend", "dry_run", "keyed", "keyed_repeat", "refused",
              "ship_access", "ship", "rollback")   # EVENTS_HISTORY's calls by role, index for index
HEALTHY = RunSetting("healthy")


def index_of(role: str) -> int:
    return CALL_ROLES.index(role)


def pair(world: LoggingWorld, h: ReplayHistory = EVENTS_HISTORY,
         setting: RunSetting = HEALTHY) -> tuple[UnitRun, UnitRun]:
    """(running, rebuilt): a run of each unit over h under setting, each from a fresh copy of the start store."""
    running = run(world, h, "running", setting)
    rebuilt = run(world, h, "rebuilt", setting)
    return running, rebuilt


def _masked_events(read: tuple[int | None, bytes]) -> tuple[bytes, ...]:
    return tuple(mask(json.dumps(e, ensure_ascii=False, separators=(",", ":")).encode()) for e in events_of(read))


def new_events(result: CallResult) -> tuple[bytes, ...]:
    return _masked_events(result.events)


def new_wide(result: CallResult) -> tuple[bytes, ...]:
    return _masked_events(result.wide)


def new_log(result: CallResult) -> tuple[bytes, ...]:
    return tuple(mask(line) for line in result.log_lines)


def outbound(r: UnitRun) -> tuple[str, ...]:
    return outbound_faults(r)


def standin_requests(r: UnitRun) -> tuple[tuple[str, str], ...]:
    """(method, path) of each request the stand-in recorded, in arrival order."""
    return tuple((x.method, x.path) for x in r.requests)


def _next_root(world: LoggingWorld) -> str:
    """scratch/run-<n>, n one past the runs already made, as the recording harness numbers them."""
    n = sum(1 for e in os.listdir(world.scratch) if e.startswith(RUN_PREFIX)) + 1
    root = os.path.join(world.scratch, f"{RUN_PREFIX}{n}")
    os.makedirs(root)
    return root


def events_verdict(world: LoggingWorld, h: ReplayHistory = EVENTS_HISTORY) -> EventsVerdict:
    """The events check over h from the world's start store, with the session's stand-in and neighbour."""
    return check_history(h, world.running, world.rebuilt, _next_root(world), world.start_store,
                         world.inputs.pristine_prompts, world.own_env, world.session.standin,
                         world.session.neighbour)
