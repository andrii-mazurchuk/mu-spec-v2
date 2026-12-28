"""An issue raised through the tools shows on the queues view with its claim within two background asks (B-111).

raised_issue_shows through the dashboard_browser harness (S-889) on the rebuilt unit over the acceptance
copy (T-1001): an untouched page on the queues view, a claim raised through the tools, and the claim shown
literally from one of the next two background asks with no other request. Outside
tests/acceptance/inprocess: it starts units and imports no mu_spec module itself.

The harness modules and the constants are imported inside the test and the fixtures, so a module not yet
written fails only the test that needs it, and fails it, never skips it.
"""

import importlib
import time
import uuid

import pytest

READWORLD = "tests.acceptance.readworld"
BROWSERWORLD = "tests.acceptance.browserworld"


@pytest.fixture(scope="session")
def acceptance_inputs(request):
    """S-508's acceptance_inputs itself, set up only once the reads harness imports.

    The conftest fixture is autouse, so without this it runs before the test body: while the harness is
    absent the test would fail on a missing acceptance input instead of on the absent module.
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


@pytest.fixture
def chromium(request):
    return harness_fixture(request, BROWSERWORLD, "browser")


def first_entry_id(doc) -> str:
    """The first entry id of a get_spine answer: the listing itself, or the one list a document holds."""
    if isinstance(doc, dict):
        lists = [v for v in doc.values() if isinstance(v, list)]
        rows = lists[0] if len(lists) == 1 else []
    else:
        rows = doc if isinstance(doc, list) else []
    ids = [r["id"] for r in rows if isinstance(r, dict) and isinstance(r.get("id"), str)]
    assert ids, f"get_spine lists no entry: {doc!r}"
    return ids[0]


def test_raised_claim_shows_within_two_asks(world, chromium):
    from dashcheck.browser import SETTLE_S, VIEW_TITLES, WAKE_LATENESS_S
    from dashcheck.cost import ASK_INTERVAL_S, START_WINDOW_S
    from tests.acceptance.browserworld import open_page
    from tests.acceptance.readworld import ranked, tool, unit

    with unit(world, "rebuilt") as u:
        time.sleep(max(0.0, u.started_at + START_WINDOW_S - time.monotonic()))
        P = ranked(u)[0]
        E = first_entry_id(tool(u, "get_spine", project=P).doc)
        c = "<i>b111 " + uuid.uuid4().hex + "</i>"
        with open_page(chromium, u, remembered=P) as pv:
            pv.click_text(VIEW_TITLES["queues"])
            time.sleep(SETTLE_S)
            assert c not in pv.texts(), "precondition: the claim shows before it was raised"

            t0 = time.monotonic()
            w = tool(u, "raise_issue", project=P, target=E, kind="additive", claim=c,
                     raised_by="b111", actor="b111")
            t1 = time.monotonic()
            m = pv.wait_text(c, 2 * ASK_INTERVAL_S + WAKE_LATENESS_S + SETTLE_S)
            Q = [r for r in pv.requests() if m is not None and t0 <= r.at <= m]
            selected = dict(pv.selected())

    # 1. Precondition: the raise landed.
    assert w.status == 201, (w.status, w.body)
    # 2. The claim shows on the queues view character for character, its markup as text.
    assert m is not None, f"the claim {c!r} never showed within two asks"
    # 3. Only background asks after the raise, and it showed by the second one sent after it.
    other = [(r.kind, r.method, r.path) for r in Q if r.kind != "screen"]
    assert other == [], other
    after = [r.at - t1 for r in Q if r.at >= t1]
    assert len(after) <= 2, after
    # 4. The page stayed on the queues view.
    assert selected.get("view") == "queues", selected
