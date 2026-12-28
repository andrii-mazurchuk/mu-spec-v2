"""Each write records the same events and change-log line on both units, and nothing leaves either (B-86).

events_identical through the events harness (S-921, tests.acceptance.eventsworld): EVENTS_HISTORY, ten calls
over a fresh copy of an empty store (admitted, refused, dry-run, keyed-repeat, Ship and rollback), replayed on
the running and then the rebuilt unit. T-1014 compares what each call records; T-1015 counts everything that
leaves either unit with every neighbour absent. Outside tests/acceptance/inprocess: it starts units and imports
no mu_spec module itself.

The harness module and the check modules are imported inside the tests and fixtures, so a module not yet
written fails only the tests that need it, and fails them, never skips them.
"""

import importlib

import pytest

EVENTSWORLD = "tests.acceptance.eventsworld"
N_CALLS = 10


@pytest.fixture(scope="session")
def acceptance_inputs(request):
    """S-508's acceptance_inputs itself, set up only once the events harness imports.

    The conftest fixture is autouse, so without this it runs before the test body: while the harness is
    absent a test would fail on a missing acceptance input instead of on the absent module. While it is
    absent nothing is set up, and the harness fixture's own import fails, in the test that asks for it.
    """
    try:
        importlib.import_module(EVENTSWORLD)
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
    """The recording world the events harness runs in (logging_world, imported by S-921)."""
    return harness_fixture(request, EVENTSWORLD, "logging_world")


def read(r):
    from unitcheck.masks import mask

    return r[0], mask(r[1])


def driven(run):
    """The run's call results, every call of EVENTS_HISTORY answered in order and every run it admitted ended."""
    assert run.not_driven == (), (run.unit, run.not_driven)
    assert run.digest_ok, (run.unit, run.setting.label)
    assert [c.index for c in run.calls] == list(range(N_CALLS)), (run.unit, [c.index for c in run.calls])
    assert all(c.ended for c in run.calls), (run.unit, [c.index for c in run.calls if not c.ended])
    return run.calls


def test_each_call_records_the_same_events_and_log_lines(world):
    """T-1014: call for call, both units record the same events, unit-wide events and change-log lines."""
    from tests.acceptance.eventsworld import (
        index_of,
        new_events,
        new_log,
        new_wide,
        pair,
    )
    from unitcheck.masks import mask

    running, rebuilt = pair(world)

    # 1. both driven; a refused write leaves its change-log line on the running unit
    ra, rb = driven(running), driven(rebuilt)
    refused = index_of("refused")
    assert new_log(ra[refused]), ("running unit recorded no change-log line for the refused write", ra[refused])

    # 2. per call: the events read, the unit-wide read and the log lines appended
    for i in range(N_CALLS):
        assert new_events(ra[i]) == new_events(rb[i]), (i, ra[i].events, rb[i].events)
        assert new_wide(ra[i]) == new_wide(rb[i]), (i, ra[i].wide, rb[i].wide)
        assert new_log(ra[i]) == new_log(rb[i]), (i, ra[i].log_lines, rb[i].log_lines)

    # 3. the final reads
    assert running.final is not None and rebuilt.final is not None
    fa = {p: (s, mask(b)) for p, s, b in running.final.events}
    fb = {p: (s, mask(b)) for p, s, b in rebuilt.final.events}
    assert fa == fb, (sorted(fa), sorted(fb))
    assert read(running.final.wide) == read(rebuilt.final.wide)
    assert [mask(x) for x in running.final.log_lines] == [mask(x) for x in rebuilt.final.log_lines]


def test_nothing_leaves_either_unit_but_ship_use_of_the_standin(world):
    """T-1015: with every neighbour absent, nothing leaves either unit but Ship's use of the stand-in."""
    from tests.acceptance.eventsworld import outbound, pair
    from unitcheck.runs import RunSetting

    absent = RunSetting("absent", condition="absent")
    running, rebuilt = pair(world, setting=absent)

    # 1. both driven
    driven(running)
    driven(rebuilt)

    # 2. no attempt or stand-in request outside the allowed ones
    assert outbound(running) == (), outbound(running)
    assert outbound(rebuilt) == (), outbound(rebuilt)

    # 3. no neighbour reached
    assert running.reached == (), running.reached
    assert rebuilt.reached == (), rebuilt.reached

    # 4. login lookups are reported, never judged
    print(f"login lookups: running {running.login_lookups}, rebuilt {rebuilt.login_lookups}")
