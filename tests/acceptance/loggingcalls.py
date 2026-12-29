"""Harness recording, extended, tests.acceptance.loggingcalls: the contract history and the store-only person
actions on prepared stores (S-922).

The world S-919 declares (tests.acceptance.loggingworld), not a second harness: run kind, session, units and
resources are its. The contract calls are the independence check's CONTRACT_HISTORY; the action inputs and
store preparations are the action check's (actioncheck), never written again here. Before Arrange nothing
more exists: a prepared store is made only when a test asks for one, under world.scratch/prep-<store_prep>,
never in world.start_store, which stays an empty projects folder.

Launch, preflight and unit errors (PreflightError, LaunchError, ControlError, RunnerError) propagate and
halt the test that meets them; prepare's KeyError names a preparation outside its domain.
"""

import os

from actioncheck import EMPTY_LOG_ACTIONS, ActionCase, case_project, cases, prepare
from startcheck.runner import restore
from startcheck.variants import STORE
from tests.acceptance.loggingworld import (
    HEALTHY,
    UNITS,
    WORLD_SCRIPT,
    LoggingWorld,
    world_call,
)
from unitcheck.independence import CONTRACT_HISTORY
from unitcheck.runs import ReplayHistory, RunSetting, UnitRun, unit_run

STORE_ACTIONS = EMPTY_LOG_ACTIONS   # the person-only actions touching only stored state; 6
PREP_PREFIX = "prep-"
CALLS_RUN_PREFIX = "calls-run-"

_prepared: dict[tuple[str, str], str] = {}   # (world.scratch, store_prep) -> the prepared store, once per session


def contract_history() -> ReplayHistory:
    """The independence check's CONTRACT_HISTORY, the same object; run from world.start_store."""
    return CONTRACT_HISTORY


def action_cases() -> tuple[ActionCase, ...]:
    """cases() members whose action is in STORE_ACTIONS, in cases() order."""
    return tuple(c for c in cases() if c.action in STORE_ACTIONS)


def action_history(case: ActionCase) -> ReplayHistory:
    """The case's one action, its body as the action check gives it."""
    return ReplayHistory(f"action-{case.action}-{case.case}", WORLD_SCRIPT,
                         (world_call(case.action, project=case_project(case), **case.body),))


def prepared_store(world: LoggingWorld, store_prep: str) -> str:
    """The folder holding projects/ with store_prep applied, under world.scratch/prep-<store_prep>; made once
    per store_prep per session, a later call returning the same path."""
    key = (world.scratch, store_prep)
    if key not in _prepared:
        check_root = os.path.join(world.scratch, f"{PREP_PREFIX}{store_prep}")
        restore(check_root, world.start_store, world.inputs.pristine_prompts)
        prepare(store_prep, check_root)
        _prepared[key] = os.path.join(check_root, STORE)
    return _prepared[key]


def _next_root(world: LoggingWorld) -> str:
    """scratch/calls-run-<n>, n one past the runs already made here."""
    n = sum(1 for e in os.listdir(world.scratch) if e.startswith(CALLS_RUN_PREFIX)) + 1
    root = os.path.join(world.scratch, f"{CALLS_RUN_PREFIX}{n}")
    os.makedirs(root)
    return root


def run_from(world: LoggingWorld, h: ReplayHistory, unit: str, start_store: str,
             setting: RunSetting = HEALTHY) -> UnitRun:
    """unit_run of the running or rebuilt unit over a fresh copy of start_store under setting, in the next
    scratch/calls-run-<n>, with the session's stand-in and neighbour."""
    if unit not in UNITS:
        raise ValueError(f"unit {unit!r} is not one of {UNITS}")
    cmd = world.running if unit == "running" else world.rebuilt
    return unit_run(h, cmd, unit, setting, _next_root(world), start_store, world.inputs.pristine_prompts,
                    world.own_env, world.session.standin, world.session.neighbour)
