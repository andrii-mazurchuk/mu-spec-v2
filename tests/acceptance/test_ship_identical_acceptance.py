"""Ship and its rollback send GitHub the same requests in the same order on both units (B-63, ship_identical).

Through the ship_check harness (S-896, tests.acceptance.shipworld): both units in turn, running first, each
unmodified and started from its own install, against the one scripted TLS stand-in for GitHub of the
session, which takes GitHub's place from outside both units. T-961 runs the Ship and rollback scenarios,
T-962 the scenarios whose check against GitHub fails, T-963 each unit's configuration answer with the
stand-in in place and without it. Outside tests/acceptance/inprocess: nothing here imports mu_spec.

The harness module is imported inside the tests and fixtures, so while it is not yet written it fails the
tests that need it, and fails them, never skips them.
"""

import importlib

import pytest

SHIPWORLD = "tests.acceptance.shipworld"
SHIP_AND_ROLLBACK = ("empty_repo", "adopt_open", "edit_followup_withdraw", "create_refused_middle",
                     "rollback_foreign_close", "rollback_pickup")
FAILED_CHECK = ("ship_no_push", "access_dead_token", "access_no_push")


@pytest.fixture(scope="session")
def acceptance_inputs(request):
    """S-508's acceptance_inputs itself, set up only once the ship_check harness imports.

    The conftest fixture is autouse, so without this it runs before the test body: while the harness is
    absent a test would fail on a missing acceptance input instead of on the absent module. While it is
    absent nothing is set up, and the harness fixture's own import fails, in the test that asks for it.
    """
    try:
        importlib.import_module(SHIPWORLD)
    except ImportError:
        return None
    return request.getfixturevalue("acceptance_inputs")


def harness_fixture(request, module: str, name: str):
    """A harness module's pytest fixture by name, the module imported and registered here."""
    plugin = importlib.import_module(module)
    manager = request.config.pluginmanager
    if not manager.is_registered(plugin):
        manager.register(plugin, module)
    return request.getfixturevalue(name)


@pytest.fixture
def world(request):
    return harness_fixture(request, SHIPWORLD, "ship_world")


def test_ship_and_rollback_send_the_same_requests(world):
    """T-961: Ship, rollback and the access check reach the stand-in alike and answer alike on both units."""
    from tests.acceptance.shipworld import SCENARIOS, ship_verdict, verdict_text

    assert set(SHIP_AND_ROLLBACK) <= set(SCENARIOS), sorted(set(SHIP_AND_ROLLBACK) - set(SCENARIOS))
    for n in SHIP_AND_ROLLBACK:
        v = ship_verdict(world, n)
        text = verdict_text(v)

        # 1. The same requests in the same order, the same answers and reads, nothing foreign resolved.
        assert v.requests_match is True, text
        assert v.answers_match is True, text
        assert v.reads_match is True, text
        assert v.foreign == (), text
        assert v.passed is True, text


def test_failed_check_sends_nothing_after(world):
    """T-962: a Ship whose check against GitHub fails sends what the running unit sends, and nothing after."""
    from tests.acceptance.shipworld import SCENARIOS, ship_verdict, verdict_text

    assert set(FAILED_CHECK) <= set(SCENARIOS), sorted(set(FAILED_CHECK) - set(SCENARIOS))
    for n in FAILED_CHECK:
        v = ship_verdict(world, n)
        text = verdict_text(v)

        # 1. The running unit's requests up to the failing check, element by element, and none after.
        assert v.requests_match is True, text
        # 2. The same status and body bytes, the refusal text included.
        assert v.answers_match is True, text
        # 3. The scenario passes.
        assert v.passed is True, text


def test_configuration_unchanged_by_the_stand_in(world):
    """T-963: each unit's configuration answer is the same with the stand-in in place as without it."""
    from tests.acceptance.shipworld import config_pair, ship_verdict, verdict_text

    # 1. Byte for byte, for each unit.
    for cmd in (world.running, world.rebuilt):
        with_standin, without = config_pair(world, cmd)
        assert with_standin == without, (cmd, with_standin[:500], without[:500])

    # 2. No start resolved a foreign name, and the rebuilt unit's requests reached the stand-in.
    v = ship_verdict(world, "empty_repo")
    text = verdict_text(v)
    assert v.foreign == (), text
    assert v.requests_match is True, text
