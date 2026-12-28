"""Every dashboard view opens on an empty store and shows its data on a seeded one (B-06).

dashboard_views through two harnesses: dashboard_browser (S-889) opens the served page on an empty store
and switches to every view (T-983), and on the acceptance copy opens each view for the project with the
most entries and for a project created empty, on today's dashboard and the rebuilt one (T-985);
dashboard_reads (S-897) sends the screen read of every view on an empty store and on a project with
nothing in it (T-984). Outside tests/acceptance/inprocess: it starts units and imports no mu_spec module
itself.

The harness modules and the constants are imported inside the tests and fixtures, so a module not yet
written fails only the tests that need it, and fails them, never skips them.
"""

import importlib
import time

import pytest

READWORLD = "tests.acceptance.readworld"
BROWSERWORLD = "tests.acceptance.browserworld"
EMPTY_PROJECT = "b06-empty"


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


def after_start_window(u, start_window_s: float) -> None:
    """Sleep until start_window_s after the unit's start."""
    time.sleep(max(0.0, u.started_at + start_window_s - time.monotonic()))


def first_spine_title(doc) -> str | None:
    """The title of the first entry a get_spine answer lists: the listing itself, or the one list a document holds."""
    if isinstance(doc, dict):
        lists = [v for v in doc.values() if isinstance(v, list)]
        rows = lists[0] if len(lists) == 1 else []
    else:
        rows = doc if isinstance(doc, list) else []
    return next((r["title"] for r in rows if isinstance(r, dict) and isinstance(r.get("title"), str)), None)


def resend(u, body):
    """The recorded screen request sent again to the same unit: its answer, as the page received it."""
    from tests.acceptance.readworld import screen

    assert isinstance(body, dict), f"a screen request with no JSON object body: {body!r}"
    return screen(u, body.get("project"), body.get("view"), body.get("part"), body.get("filter"),
                  held=body.get("held"), list_token=body.get("list_token"), fallback=bool(body.get("fallback")))


# ---------- dashboard_browser ----------


def test_every_view_opens_on_empty_store(world, chromium):
    from dashcheck.browser import SETTLE_S, VIEW_TITLES
    from tests.acceptance.browserworld import open_page
    from tests.acceptance.readworld import VIEWS, unit

    kept: list[tuple[str, object, list[str]]] = []
    with unit(world, "rebuilt", store="empty") as u:
        with open_page(chromium, u) as pv:
            for v in VIEWS:
                pv.click_text(VIEW_TITLES[v])
                time.sleep(SETTLE_S)
                kept.append((v, dict(pv.selected()), list(pv.texts())))
            recorded = list(pv.requests("screen"))
            pwned = pv.pwned()
            documents = list(pv.documents())
        # The page's answers, read again from the same unit while it still runs.
        answers = [(r, resend(u, r.body)) for r in recorded]

    # 1. Every screen request answered 200, with 'no_project'.
    assert recorded, "the page sent no screen read on the empty store"
    bad = [(r.path, r.body, r.status) for r in recorded if r.status != 200]
    assert bad == [], bad
    not_none = [(r.body, a.status, a.doc) for r, a in answers
                if not (a.status == 200 and isinstance(a.doc, dict) and a.doc.get("status") == "no_project")]
    assert not_none == [], not_none
    # 2. Every view selected once switched to, and something drawn.
    for v, selected, texts in kept:
        assert selected.get("view") == v, (v, selected)
        assert texts, f"view {v}: nothing displayed on the empty store"
    # 3. No script from the store ran, and the frame loaded one document.
    assert pwned is False
    assert len(documents) == 1, documents


def test_views_show_seeded_data_like_today(world, chromium):
    from dashcheck.browser import FRESHNESS_TEXT, SETTLE_S, VIEW_TITLES
    from dashcheck.cost import START_WINDOW_S
    from tests.acceptance.browserworld import open_page
    from tests.acceptance.readworld import VIEWS, create_empty, ranked, tool, unit

    S: dict[str, dict[str, dict[str, set[str]]]] = {}
    D: dict[str, dict[str, bool]] = {}
    for_p: list[tuple[str, object, int | None]] = []   # every screen request for P on the rebuilt unit
    title: str | None = None
    P = ""
    for label in ("running", "rebuilt"):
        with unit(world, label) as u:
            create_empty(u, EMPTY_PROJECT)
            after_start_window(u, START_WINDOW_S)
            P = ranked(u)[0]
            assert P != EMPTY_PROJECT, ranked(u)
            if label == "rebuilt":
                spine = tool(u, "get_spine", project=P)
                assert spine.status == 200, f"get_spine of {P} answered {spine.status}: {spine.body[:300]!r}"
                title = first_spine_title(spine.doc)
            S[label] = {}
            for X in (P, EMPTY_PROJECT):
                S[label][X] = {}
                with open_page(chromium, u, remembered=X) as pv:
                    for v in VIEWS:
                        pv.click_text(VIEW_TITLES[v])
                        time.sleep(SETTLE_S)
                        S[label][X][v] = {t for t in pv.texts() if not FRESHNESS_TEXT.match(t)}
                    if label == "rebuilt":
                        for_p += [(r.path, r.body, r.status) for r in pv.requests("screen")
                                  if isinstance(r.body, dict) and r.body.get("project") == P]
        D[label] = {v: S[label][P][v] != S[label][EMPTY_PROJECT][v] for v in VIEWS}

    # 1. Wherever today's view shows P differently from the empty project, the rebuilt view does too.
    missing = [v for v in VIEWS if D["running"][v] and not D["rebuilt"][v]]
    assert missing == [], {v: sorted(S["rebuilt"][P][v])[:20] for v in missing}
    # 2. Every screen request for P on the rebuilt unit answered 200.
    assert for_p, f"the rebuilt page sent no screen read for {P}"
    bad = [x for x in for_p if x[2] != 200]
    assert bad == [], bad
    # 3. The spine view shows P's first spine entry's title.
    assert title is not None, f"{P}'s get_spine lists no entry with a title"
    assert title in S["rebuilt"][P]["spine"], (title, sorted(S["rebuilt"][P]["spine"])[:40])


# ---------- dashboard_reads ----------


def test_empty_project_and_empty_store_answer_every_view(world):
    from tests.acceptance.readworld import VIEWS, create_empty, screen, unit

    with unit(world, "rebuilt", store="empty") as e:
        z = [(v, screen(e, None, v, "whole", fallback=True)) for v in VIEWS]
    with unit(world, "rebuilt", store="empty") as u:
        create_empty(u, EMPTY_PROJECT)
        w = [(v, screen(u, EMPTY_PROJECT, v, "whole")) for v in VIEWS]

    # 1. The empty store: every view answers no_project, an empty list and no run part.
    for v, a in z:
        assert a.status == 200, (v, a.status, a.body[:300])
        assert isinstance(a.doc, dict), (v, a.body[:300])
        assert a.doc.get("status") == "no_project", (v, a.doc)
        assert a.doc.get("names") == [], (v, a.doc)
        assert "run" not in a.doc, (v, a.doc)
    # 2. The project with nothing in it: every view answers its whole screen.
    for v, a in w:
        assert a.status == 200, (v, a.status, a.body[:300])
        assert isinstance(a.doc, dict), (v, a.body[:300])
        assert a.doc.get("status") == "parts", (v, a.doc)
        assert a.doc.get("complete") is True, (v, a.doc)
        assert a.doc.get("names") == [EMPTY_PROJECT], (v, a.doc)
