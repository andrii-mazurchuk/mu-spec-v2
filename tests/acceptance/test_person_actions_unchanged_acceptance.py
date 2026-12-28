"""Delegated Ship, a Ship in flight across a restart, and run ids, alike on both units (B-105, person_actions_unchanged).

Through the ship_check harness (S-896, tests.acceptance.shipworld): both units in turn, running first, each
unmodified and started from its own install, against the one scripted TLS stand-in for GitHub of the
session. T-964 runs the delegated Ship scenarios, with and without a grant; T-965 the restart of a unit
with a run in flight and the busy second press, run ids judged by shape. The store-only person actions are
judged differentially in test_person_actions_acceptance. Outside tests/acceptance/inprocess: nothing here
imports mu_spec.

The harness module is imported inside the tests and fixtures, so while it is not yet written it fails the
tests that need it, and fails them, never skips them.
"""

import importlib

import pytest

SHIPWORLD = "tests.acceptance.shipworld"
DELEGATED = ("delegated_each_condition_alone", "delegated_conditions_together", "delegated_while_person_run",
             "delegated_creates_none")
IN_FLIGHT = ("restart_in_flight", "busy_second_press")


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


def test_delegated_ship_only_under_a_grant(world):
    """T-964: delegated Ship refused without a grant, and under one answers, stores and sends as the running unit's."""
    from tests.acceptance.shipworld import SCENARIOS, ship_verdict, verdict_text

    assert set(DELEGATED) <= set(SCENARIOS), sorted(set(DELEGATED) - set(SCENARIOS))
    for n in DELEGATED:
        v = ship_verdict(world, n)
        text = verdict_text(v)

        # The same requests toward GitHub, the same answers and refusals, the same reads (the cut log included).
        assert v.requests_match is True, text
        assert v.answers_match is True, text
        assert v.reads_match is True, text
        assert v.passed is True, text


def test_restart_in_flight_and_run_ids(world):
    """T-965: a restart mid-run shows no run, and each press gets its own well-formed run id."""
    from tests.acceptance.shipworld import SCENARIOS, ship_verdict, verdict_text

    assert set(IN_FLIGHT) <= set(SCENARIOS), sorted(set(IN_FLIGHT) - set(SCENARIOS))
    for n in IN_FLIGHT:
        v = ship_verdict(world, n)
        text = verdict_text(v)

        # 1. 12 lowercase hex characters, one per run across its answers, reads and events, distinct runs apart.
        assert v.run_ids_well_formed is True, text
        # 2. The same answers, the busy refusal included, and the same reads after the restart.
        assert v.answers_match is True, text
        assert v.reads_match is True, text
        # 3. The scenario passes.
        assert v.passed is True, text
