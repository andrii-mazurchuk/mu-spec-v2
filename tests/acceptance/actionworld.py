"""The action_check harness, tests.acceptance.actionworld: every action case on both units (S-885).

Started product processes, both units in turn (running first) per case, each unmodified from its own
install, started by actioncheck.run through the stand-in's launch, plus the scripted TLS stand-in for
GitHub that run holds and resets per case. action_world builds the ActionWorld over the session's
ship_world with a check_root of its own, apart from the ship_check world's, and holds no process.
action_verdicts runs the check once per world and keeps its tuple, then checks no unit outlived it.
Successful Ship and every rollback press stay with the ship_check world (actioncheck.SHIP_CHECK_CASES).

The units' port is the start check's HEALTHY_PORT, never written here; the environment is ship.own_env
and the launch's own form, with no further variable read. Nothing here raises for a mismatch: NotAUnit,
LaunchError and RunnerError each fail the test that meets them, never skip it.
"""

import urllib.error
from dataclasses import dataclass
from urllib.request import urlopen

import pytest

from actioncheck import ActionCase, ActionVerdict, cases, run
from startcheck.runner import REACH_HOST
from startcheck.variants import HEALTHY_PORT
from tests.acceptance.shipworld import ShipWorld, ship_world  # noqa: F401 -- the fixture action_world asks for, registered with it

OUTLIVED_TEXT = "a unit outlived the action check"
UNKNOWN_TEXT = "{pair} is not an action check case: not in cases()"
MATCH_FIELDS = ("status_match", "body_match", "record_match", "log_empty")   # ActionVerdict's, in declared order
PROBE_TIMEOUT_S = 2.0

__all__ = ["ActionCase", "ActionVerdict", "ActionWorld", "action_text", "action_verdict", "action_verdicts",
           "action_world"]


@dataclass(frozen=True)
class ActionWorld:
    ship: ShipWorld   # the session's ship_world: running, rebuilt, pristine_store, pristine_prompts, own_env
    check_root: str   # a session scratch folder of its own, empty at set-up; never ShipWorld.check_root


# id(world) -> (world, its verdicts); the world is kept so its id is never reused while cached
_VERDICTS: dict[int, tuple[ActionWorld, tuple[ActionVerdict, ...]]] = {}


@pytest.fixture(scope="session")
def action_world(ship_world: ShipWorld, tmp_path_factory) -> ActionWorld:  # noqa: F811 -- the fixture by name
    return ActionWorld(ship_world, str(tmp_path_factory.mktemp("action_check")))


def _answers_health() -> bool:
    """True when anything answers GET /health on (REACH_HOST, HEALTHY_PORT)."""
    try:
        with urlopen(f"http://{REACH_HOST}:{HEALTHY_PORT}/health", timeout=PROBE_TIMEOUT_S):
            return True
    except urllib.error.HTTPError:
        return True
    except (urllib.error.URLError, OSError, ValueError):
        return False


def action_verdicts(world: ActionWorld) -> tuple[ActionVerdict, ...]:
    """One verdict per cases() member, in cases() order, computed once per world; fails if a unit outlived it."""
    kept = _VERDICTS.get(id(world))
    if kept is not None and kept[0] is world:
        return kept[1]
    ship = world.ship
    try:
        verdicts = run(ship.running, ship.rebuilt, world.check_root, ship.pristine_store, ship.pristine_prompts,
                       ship.own_env)
        _VERDICTS[id(world)] = (world, verdicts)
        return verdicts
    finally:
        if _answers_health():
            pytest.fail(OUTLIVED_TEXT, pytrace=False)


def action_verdict(world: ActionWorld, action: str, case: str) -> ActionVerdict:
    """The action_verdicts member with that action and case; a pair outside cases() fails the test."""
    if (action, case) not in [(c.action, c.case) for c in cases()]:
        pytest.fail(UNKNOWN_TEXT.format(pair=f"{action}/{case}"), pytrace=False)
    for v in action_verdicts(world):
        if (v.action, v.case) == (action, case):
            return v
    pytest.fail(f"{action}/{case}: the action check gave no verdict for it", pytrace=False)


def _answer(label: str, answer: tuple[int, bytes]) -> str:
    status, body = answer
    return f"{label}: {status} {body.decode('utf-8', errors='replace')}"


def action_text(v: ActionVerdict) -> str:
    """The pair, the match fields that are False in declared order, then both answers; for messages only."""
    parts = [f"{v.action}/{v.case}", *(f for f in MATCH_FIELDS if getattr(v, f) is False),
             _answer("running", v.running_answer), _answer("rebuilt", v.rebuilt_answer)]
    return " ".join(parts)
