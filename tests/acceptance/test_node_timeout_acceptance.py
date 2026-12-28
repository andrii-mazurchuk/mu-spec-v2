"""The counts endpoint and every dashboard-proxied read answer within node_timeout (B-41).

node_answers_in_time through the dashboard_reads harness (S-897): right after a start, the counts
endpoint, the page file and every screen and progress read, on every listed project and view, answer
before the node would give up on them (T-980). No read waits for the start-up preparation of a project.
Outside tests/acceptance/inprocess: it starts units and imports no mu_spec module itself.

The harness module and the constants are imported inside the test and fixtures, so while one is not yet
written it fails the test that needs it, and fails it, never skips it.
"""

import importlib

import pytest

READWORLD = "tests.acceptance.readworld"


@pytest.fixture(scope="session")
def acceptance_inputs(request):
    """S-508's acceptance_inputs itself, set up only once the reads harness imports.

    The conftest fixture is autouse, so without this it runs before the test body: while the harness is
    absent a test would fail on a missing acceptance input instead of on the absent module.
    """
    try:
        importlib.import_module(READWORLD)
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
    return harness_fixture(request, READWORLD, "read_world")


def test_counts_page_and_screen_reads_within_node_timeout(world):
    from dashcheck.cost import NODE_TIMEOUT_S
    from tests.acceptance.readworld import (
        VIEWS,
        counts,
        page_file,
        progress,
        screen,
        unit,
    )

    reads: list[tuple[str, object]] = []
    with unit(world, "rebuilt") as u:
        c0 = counts(u)
        g = page_file(u)
        first = screen(u, None, "spine", "head", fallback=True)
        assert isinstance(first.doc, dict) and isinstance(first.doc.get("names"), list), (
            f"the fallback screen read answered {first.status}: {first.body[:300]!r}")
        names = first.doc["names"]
        for p in names:
            for v in VIEWS:
                reads.append((f"project {p!r}, view {v!r}, screen whole", screen(u, p, v, "whole")))
                reads.append((f"project {p!r}, view {v!r}, progress", progress(u, p, None)))
        c1 = counts(u)

    # 1. The counts endpoint, at once after the start and at the end, within node_timeout.
    for what, c in (("counts at start", c0), ("counts at end", c1)):
        assert c.status == 200, f"{what} answered {c.status}: {c.body[:300]!r}"
        assert c.round_trip_s < NODE_TIMEOUT_S, f"{what} took {c.round_trip_s:.2f} s"
    # 2. The page file within node_timeout.
    assert g.status == 200, f"the page answered {g.status}: {g.body[:300]!r}"
    assert g.round_trip_s < NODE_TIMEOUT_S, f"the page took {g.round_trip_s:.2f} s"
    # 3. Every screen and progress read, those inside the start window included, within node_timeout.
    assert reads, "the acceptance copy lists no project"
    faults = [f"{what}: status {a.status}, {a.round_trip_s:.2f} s" for what, a in reads
              if a.status != 200 or a.round_trip_s >= NODE_TIMEOUT_S]
    assert faults == [], faults[:20]
