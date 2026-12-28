"""The ship_check harness, tests.acceptance.shipworld: both units in turn against one GitHub stand-in (S-896).

Started product processes, both units in turn (running first), each unmodified, from its own install,
plus one fake neighbour in the test process: the scripted TLS stand-in for GitHub (shipcheck.standin).
ship_world builds the two commands, an empty check_root and the session's one StandIn, and closes the
stand-in on every path. ship_verdict runs one named scenario through shipcheck.judge.run_scenario with
no launcher, so both units start through the stand-in's own launch, then checks no unit outlived it.
config_pair reads a unit's configuration answer with the stand-in in place and without it.

The units' port is the start check's HEALTHY_PORT, never written here; the environment is own_env()
and the launch's own form, with no further variable read. Nothing here raises for a mismatch: NotAUnit,
LaunchError and RunnerError each fail the test that meets them, never skip it.
"""

import urllib.error
import urllib.request
from collections.abc import Iterator
from dataclasses import dataclass

import pytest

from shipcheck.judge import SCENARIOS, ScenarioVerdict, run_scenario, scenario
from shipcheck.launch import launch
from shipcheck.standin import StandIn
from startcheck.inputs import unit_commands
from startcheck.ownenv import own_env
from startcheck.runner import REACH_HOST, UnitCommand, restore, start, stop
from startcheck.variants import HEALTHY_PORT
from tests.acceptance.conftest import REFERENCE_INSTALL_VAR, AcceptanceInputs

CONFIG_VARIANT = "hhhhhh"   # the variant config_pair's direct start uses: every value healthy, the same token as the stand-in launch
CONFIG_ROUTE = ("GET", "/config")   # the configuration route of the unit contract's ROUTES
OUTLIVED_TEXT = "a unit outlived scenario {name}"
UNKNOWN_TEXT = "{name!r} is not a Ship check scenario: not in SCENARIOS"
MATCH_FIELDS = ("requests_match", "answers_match", "reads_match", "run_ids_well_formed")   # ScenarioVerdict's, in declared order
PROBE_TIMEOUT_S = 2.0
CALL_TIMEOUT_S = 60.0


@dataclass(frozen=True)
class ShipWorld:
    running: UnitCommand
    rebuilt: UnitCommand   # unit_commands(inputs, REFERENCE_INSTALL_VAR)
    check_root: str        # a session scratch folder, empty at set-up
    pristine_store: str    # inputs.staged_store; never written
    pristine_prompts: str  # inputs.pristine_prompts; never written
    own_env: dict[str, str]   # own_env()
    standin: StandIn       # the one stand-in of the session


@pytest.fixture(scope="session")
def ship_world(acceptance_inputs: AcceptanceInputs, tmp_path_factory) -> Iterator[ShipWorld]:
    running, rebuilt = unit_commands(acceptance_inputs, REFERENCE_INSTALL_VAR)
    check_root = str(tmp_path_factory.mktemp("ship_check"))
    standin = StandIn()
    try:
        yield ShipWorld(running, rebuilt, check_root, acceptance_inputs.staged_store,
                        acceptance_inputs.pristine_prompts, own_env(), standin)
    finally:
        standin.close()


def _answers_health() -> bool:
    """True when anything answers GET /health on (REACH_HOST, HEALTHY_PORT)."""
    try:
        with urllib.request.urlopen(f"http://{REACH_HOST}:{HEALTHY_PORT}/health", timeout=PROBE_TIMEOUT_S):
            return True
    except urllib.error.HTTPError:
        return True
    except (urllib.error.URLError, OSError, ValueError):
        return False


def ship_verdict(world: ShipWorld, name: str) -> ScenarioVerdict:
    """The verdict of one named scenario over the two units, unchanged; fails if a unit outlived it."""
    if name not in SCENARIOS:
        pytest.fail(UNKNOWN_TEXT.format(name=name), pytrace=False)
    try:
        return run_scenario(scenario(name), world.running, world.rebuilt, world.check_root, world.pristine_store,
                            world.pristine_prompts, world.own_env, world.standin)
    finally:
        if _answers_health():
            pytest.fail(OUTLIVED_TEXT.format(name=name), pytrace=False)


def verdict_text(v: ScenarioVerdict) -> str:
    """The name, the match fields that are False in declared order, then the foreign names; for messages only."""
    parts = [v.name, *(f for f in MATCH_FIELDS if getattr(v, f) is False)]
    if v.foreign:
        parts.append("foreign: " + ", ".join(v.foreign))
    return " ".join(p for p in parts if p)


def _get_config() -> bytes:
    from mu_spec.contract import ROUTES

    assert CONFIG_ROUTE in ROUTES, f"{CONFIG_ROUTE} is not one of the unit contract's ROUTES"
    method, path = CONFIG_ROUTE
    request = urllib.request.Request(f"http://{REACH_HOST}:{HEALTHY_PORT}{path}", method=method)
    try:
        with urllib.request.urlopen(request, timeout=CALL_TIMEOUT_S) as resp:
            return resp.read()
    except urllib.error.HTTPError as e:
        return e.read()


def config_pair(world: ShipWorld, cmd: UnitCommand) -> tuple[bytes, bytes]:
    """cmd's configuration answer started through the stand-in's launch, then started directly."""
    restore(world.check_root, world.pristine_store, world.pristine_prompts)
    started = launch(cmd, world.check_root, world.own_env, world.standin)
    try:
        with_standin = _get_config()
    finally:
        stop(started)
    restore(world.check_root, world.pristine_store, world.pristine_prompts)
    started = start(cmd, CONFIG_VARIANT, world.check_root, world.own_env)
    try:
        without = _get_config()
    finally:
        stop(started)
    return with_standin, without
