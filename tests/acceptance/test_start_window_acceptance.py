"""Right after the unit starts: loading, never an error or another project's data, ready by 20 s (B-76).

start_window through three harnesses: dashboard_reads (S-897) sends the head read of every project and
view from the moment the rebuilt unit is started until a pass begun after start_window_length has
finished (T-977); scheduler_sim (S-887) runs the page's scheduler over asks answered 'preparing' and
sees no back-off and nothing shown as could-not-update (T-978); dashboard_browser (S-889) opens the page
on the largest project at the start and watches it keep its choice and show the screen from its first
ask after the window (T-979). Outside tests/acceptance/inprocess: it starts units and imports no mu_spec
module itself.

The harness modules and the constants are imported inside the tests and fixtures, so a module not yet
written fails only the tests that need it, and fails them, never skips them.
"""

import importlib
import itertools
import time

import pytest

READWORLD = "tests.acceptance.readworld"
BROWSERWORLD = "tests.acceptance.browserworld"


@pytest.fixture(scope="session")
def acceptance_inputs(request):
    """S-508's acceptance_inputs itself, set up only once the reads harness imports.

    The conftest fixture is autouse, so without this it runs before the test body: while the harness is
    absent a test would fail on a missing acceptance input instead of on the absent module. While it is
    absent nothing is set up, and the harness fixture's own import fails, in the test that asks for it.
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


def listing(doc) -> list:
    """The one list a read's answer holds: the answer itself, or the one list a document holds."""
    if isinstance(doc, dict):
        lists = [v for v in doc.values() if isinstance(v, list)]
        return lists[0] if len(lists) == 1 else []
    return doc if isinstance(doc, list) else []


def project_names(doc) -> list[str]:
    """The project names a list_projects answer lists."""
    return [p if isinstance(p, str) else p["name"] for p in listing(doc)]


def first_spine_title(doc) -> str | None:
    """The title of the first entry a get_spine answer lists."""
    return next((r["title"] for r in listing(doc) if isinstance(r, dict) and isinstance(r.get("title"), str)), None)


# ---------- dashboard_reads ----------


def test_start_window_reads(world):
    from dashcheck.cost import START_WINDOW_S
    from tests.acceptance.readworld import VIEWS, screen, tool, unit

    with unit(world, "running") as r0:
        listed = tool(r0, "list_projects")
        assert listed.status == 200, f"list_projects answered {listed.status}: {listed.body[:300]!r}"
        names = project_names(listed.doc)
    assert names, "the acceptance copy lists no project"

    kept: list[tuple[float, str, str, object]] = []
    with unit(world, "rebuilt") as u:
        while True:
            pass_began = time.monotonic() - u.started_at
            for p in names:
                for v in VIEWS:
                    s = time.monotonic()
                    a = screen(u, p, v, "head")
                    kept.append((s - u.started_at, p, v, a))
            if pass_began >= START_WINDOW_S:
                break

    faults: list[str] = []
    for e, p, v, a in kept:
        where = f"{p!r} {v!r} sent {e:.2f} s after the start"
        doc = a.doc
        # 1. Its screen or 'preparing', never a refusal or a failure.
        if not (a.status == 200 and isinstance(doc, dict) and doc.get("status") in ("parts", "preparing")):
            faults.append(f"{where}: answered {a.status} {a.body[:300]!r}")
            continue
        # 2. Never answered for another project.
        if "project" in doc:
            faults.append(f"{where}: answered for project {doc['project']!r}")
        # 3. 'preparing' carries no screen token and no run.
        if doc["status"] == "preparing" and not (doc.get("token", 0) is None and doc.get("run", 0) is None):
            faults.append(f"{where}: 'preparing' with token {doc.get('token')!r} and run {doc.get('run')!r}")
        # 4. From start_window_length on, always the screen.
        if e >= START_WINDOW_S and doc["status"] != "parts":
            faults.append(f"{where}: answered {doc['status']!r} after the start window")
    assert faults == [], faults[:20]

    # Every project was read at least once after the window.
    late = {p for e, p, _, _ in kept if e >= START_WINDOW_S}
    assert late == set(names), sorted(set(names) - late)


# ---------- scheduler_sim ----------


def test_preparing_does_not_back_off():
    from tests.acceptance.schedworld import Answer, Trace, bun_ready, run_trace, times

    bun_ready()
    preparing = Answer(50, "preparing")
    t = Trace(interval=10000, open_visible=True, length_ms=45000, events=(),
              answers={("ask", 1): preparing, ("ask", 2): preparing, ("ask", 3): preparing})

    r = run_trace(t)

    # 1. The interval holds through three 'preparing' answers: no doubled wait.
    assert times(r, "ask") == [0, 10000, 20000, 30000, 40000], r.sends
    # 2. Nothing ever shows that the page could not update.
    assert r.pages, r
    assert all(page["couldNotUpdate"] is False for _, page in r.pages), r.pages
    # 3. 'preparing' shows as preparing, never failed; the fourth ask's answer shows the screen.
    for at, status in ((50, "preparing"), (10050, "preparing"), (20050, "preparing"), (30050, "shown")):
        at_it = [page for when, page in r.pages if when == at]
        assert at_it, (at, r.pages)
        assert all(page["screen"]["status"] == status for page in at_it), (at, status, at_it)


# ---------- dashboard_browser ----------


def test_page_opened_at_start_shows_screen_after_window(world, chromium):
    from dashcheck.browser import SETTLE_S, WAKE_LATENESS_S
    from dashcheck.cost import ASK_INTERVAL_S, START_WINDOW_S
    from tests.acceptance.browserworld import open_page
    from tests.acceptance.readworld import ranked, tool, unit

    with unit(world, "running") as r0:
        P = ranked(r0)[0]
        spine = tool(r0, "get_spine", project=P)
        assert spine.status == 200, f"get_spine of {P} answered {spine.status}: {spine.body[:300]!r}"
        T = first_spine_title(spine.doc)
    assert T is not None, f"{P}'s get_spine lists no entry with a title"

    kept: list[tuple[float, object]] = []
    shown_at: float | None = None   # the first moment the page displayed T
    with unit(world, "rebuilt") as u, open_page(chromium, u, remembered=P) as pv:
        until = u.started_at + START_WINDOW_S + 2 * ASK_INTERVAL_S
        while time.monotonic() < until:
            tick = time.monotonic()
            kept.append((tick, dict(pv.selected())))
            if shown_at is None:
                # The once-a-second wait itself, watching for T while it lasts.
                shown_at = pv.wait_text(T, max(0.05, min(1.0, until - tick)))
            time.sleep(max(0.0, tick + 1.0 - time.monotonic()))
        recorded = list(pv.requests("screen"))
        window_end = u.started_at + START_WINDOW_S

    q = next((r for r in recorded if r.at >= window_end), None)

    # 1. The choice stays P throughout.
    wrong = [(round(at - u.started_at, 2), sel) for at, sel in kept if sel.get("project") != P]
    assert wrong == [], wrong[:10]
    # 2. Every screen request answered 200: 'preparing' is never an error status.
    bad = [(round(r.at - u.started_at, 2), r.body, r.status) for r in recorded if r.status != 200]
    assert bad == [], bad[:10]
    # 3. The wait never doubled: consecutive screen requests at most an interval apart.
    gaps = [(round(a.at - u.started_at, 2), round(b.at - a.at, 2)) for a, b in itertools.pairwise(recorded)
            if b.at - a.at > ASK_INTERVAL_S + WAKE_LATENESS_S]
    assert gaps == [], gaps
    # 4. T shows no later than the answer to the first ask sent after the window.
    assert q is not None, [round(r.at - u.started_at, 2) for r in recorded]
    assert shown_at is not None, f"{T!r} never showed within {START_WINDOW_S + 2 * ASK_INTERVAL_S} s of the start"
    assert shown_at <= q.at + SETTLE_S, (round(shown_at - u.started_at, 2), round(q.at - u.started_at, 2))
