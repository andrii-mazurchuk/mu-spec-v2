"""The dashboard stays on its own origin, shows stored text literally and keeps today's colours (B-103).

dashboard_page_rules through dashboard_browser (S-889), over units started by dashboard_reads (S-897):
stored markup shows literally while every request stays on the page's origin and the frame never
navigates (T-986), every place shows the colour today's page shows there, with the node's tokens and
without, light and dark (T-987), and the page opens on the view, selections and project today's page
opens on for the same address and remembered project (T-988). Outside tests/acceptance/inprocess: it
starts units and imports no mu_spec module itself.

The harness modules and the constants are imported inside the tests and fixtures, so a module not yet
written fails only the tests that need it, and fails them, never skips them.
"""

import importlib
import time
import urllib.parse

import pytest

READWORLD = "tests.acceptance.readworld"
BROWSERWORLD = "tests.acceptance.browserworld"
SEEDED = "b103"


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


def split_address(address: str) -> tuple[str, str]:
    """(the address up to the end of its path, the part after the path)."""
    s = urllib.parse.urlsplit(address)
    head = f"{s.scheme}://{s.netloc}{s.path}"
    assert address.startswith(head), address
    return head, address[len(head):]


def spine_ids(doc) -> list[str]:
    """The entry ids a get_spine answer lists, in its order."""
    if isinstance(doc, dict):
        lists = [v for v in doc.values() if isinstance(v, list)]
        rows = lists[0] if len(lists) == 1 else []
    else:
        rows = doc if isinstance(doc, list) else []
    return [r["id"] for r in rows if isinstance(r, dict) and isinstance(r.get("id"), str)]


def ok(answer, what: str) -> None:
    """Precondition: the call answered 2xx."""
    assert 200 <= answer.status < 300, f"{what} answered {answer.status}: {answer.body[:300]!r}"


def test_markup_literal_same_origin_no_navigation(world, chromium):
    from dashcheck.browser import SEED_TEXT, SETTLE_S, VIEW_TITLES
    from tests.acceptance.browserworld import open_page
    from tests.acceptance.readworld import VIEWS, action, create_empty, tool, unit

    texts: dict[str, list[str]] = {}
    addresses: list[str] = []
    with unit(world, "rebuilt", store="empty") as u:
        create_empty(u, SEEDED)
        r = tool(u, "post_request", project=SEEDED, type="initiate", body=SEED_TEXT)
        ok(r, "post_request")
        m = r.doc["message_id"]
        s = tool(u, "submit_amendment", project=SEEDED, in_response_to=m, actor=SEEDED,
                 entries=[{"layer": "I", "title": SEED_TEXT, "body": SEED_TEXT}])
        ok(s, "submit_amendment")
        created = s.doc["created"]
        assert len(created) == 1, created
        entry = created[0]
        ok(tool(u, "raise_issue", project=SEEDED, target=entry, kind="additive", claim=SEED_TEXT,
                assumption=SEED_TEXT, raised_by=SEEDED, actor=SEEDED), "raise_issue")
        ok(action(u, "set_labels", SEEDED, {"labels": [SEED_TEXT]}), "set_labels")

        with open_page(chromium, u, remembered=SEEDED) as pv:
            for v in VIEWS:
                pv.click_text(VIEW_TITLES[v])
                time.sleep(SETTLE_S)
                texts[v] = list(pv.texts())
                addresses.append(pv.address())
            pv.refresh()
            time.sleep(SETTLE_S)
            pwned = pv.pwned()
            documents = list(pv.documents())
            recorded = list(pv.requests())
            origin = pv.proxy_origin

    # 1. No script carried by stored text ran.
    assert pwned is False
    # 2. The stored markup shows as its own characters on the spine (the entry) and the queues (the issue).
    for v in ("spine", "queues"):
        assert SEED_TEXT in texts[v], (v, texts[v][:50])
    # 3. The frame loaded one document only.
    assert len(documents) == 1, documents
    # 4. Every request the page made reached the proxy from the page's own origin; the frame's one
    # document is on that origin too, so nothing it loaded bypassed the proxy.
    assert recorded, "the proxy recorded no request"
    foreign = [(r.method, r.path, r.origin) for r in recorded if r.origin != origin]
    assert foreign == [], foreign
    off_origin = [d for d in documents if not d.startswith(origin + "/")]
    assert off_origin == [], off_origin
    # 5. Only the part after the path changes between views.
    first, _ = split_address(addresses[0])
    moved = [a for a in addresses if split_address(a)[0] != first]
    assert moved == [], (first, moved)


def test_colours_match_today_place_by_place(world, chromium):
    from dashcheck.browser import SETTLE_S, TOKENLESS_RUNS, VIEW_TITLES, place_faults
    from dashcheck.cost import START_WINDOW_S
    from tests.acceptance.browserworld import open_page
    from tests.acceptance.readworld import VIEWS, ranked, unit

    runs = {f"{placement}-{scheme}": (placement, scheme, False) for placement, scheme in TOKENLESS_RUNS}
    runs["tokens"] = ("framed", "light", True)

    places: dict[str, dict[str, dict[str, list]]] = {}
    for label in ("running", "rebuilt"):
        places[label] = {}
        with unit(world, label) as u:
            after_start_window(u, START_WINDOW_S)
            names = ranked(u)
            assert names, f"the acceptance copy lists no project on the {label} unit"
            P = names[0]
            for run, (placement, scheme, tokens) in runs.items():
                places[label][run] = {}
                with open_page(chromium, u, placement=placement, tokens=tokens, scheme=scheme,
                               remembered=P) as pv:
                    for v in VIEWS:
                        pv.click_text(VIEW_TITLES[v])
                        time.sleep(SETTLE_S)
                        places[label][run][v] = list(pv.places(v))

    # Every place, in every run and view, shows on the rebuilt page the colours today's page shows there.
    faults = [f for run in runs for v in VIEWS
              for f in place_faults(run, places["running"][run][v], places["rebuilt"][run][v])]
    assert faults == [], faults[:30]


def test_open_and_reload_choice_matches_today(world, chromium):
    from dashcheck.browser import SETTLE_S, VIEW_TITLES
    from dashcheck.cost import START_WINDOW_S
    from tests.acceptance.browserworld import open_page
    from tests.acceptance.readworld import ranked, tool, unit

    with unit(world, "running") as r0:
        after_start_window(r0, START_WINDOW_S)
        N = ranked(r0)
        assert len(N) >= 2, f"the acceptance copy lists fewer than two projects: {N}"
        spine = tool(r0, "get_spine", project=N[1])
        ok(spine, f"get_spine of {N[1]}")
        ids = spine_ids(spine.doc)
        assert ids, f"{N[1]} lists no spine entry to search for"
        with open_page(chromium, r0, remembered=N[1]) as pv:
            pv.click_text(VIEW_TITLES["order"])
            time.sleep(SETTLE_S)
            pv.type_search(ids[0])
            time.sleep(SETTLE_S)
            _, a = split_address(pv.address())
    assert "order" in a, f"today's address after choosing the order view does not name it: {a!r}"
    bad_view = a.replace("order", "nope", 1)

    cases = {
        "no memory, no address": (None, None),
        "remembered": (N[1], None),
        "gone-project": ("gone-project", None),
        "remembered, address": (N[1], a),
        "remembered, bad view": (N[1], bad_view),
    }
    o: dict[str, dict[str, tuple]] = {}
    w: dict[str, dict[str, tuple]] = {}
    for label in ("running", "rebuilt"):
        o[label], w[label] = {}, {}
        with unit(world, label) as u:
            after_start_window(u, START_WINDOW_S)
            for case, (remembered, address) in cases.items():
                with open_page(chromium, u, remembered=remembered, address=address) as pv:
                    time.sleep(SETTLE_S)
                    o[label][case] = (dict(pv.selected()), split_address(pv.address())[1])
                    pv.click_text(VIEW_TITLES["waves"])
                    time.sleep(SETTLE_S)
                    w[label][case] = (dict(pv.selected()), split_address(pv.address())[1])

    # 1. Every case opens, and moves to the waves view, as today's page does.
    for case in cases:
        assert o["rebuilt"][case] == o["running"][case], (case, "open", o["running"][case], o["rebuilt"][case])
        assert w["rebuilt"][case] == w["running"][case], (case, "waves", w["running"][case], w["rebuilt"][case])
    default_view = o["running"]["no memory, no address"][0]["view"]
    for label in ("running", "rebuilt"):
        # 2. A remembered project no longer listed opens the first listed project.
        assert o[label]["gone-project"][0]["project"] == N[0], (label, o[label]["gone-project"])
        # 3. An unknown view is read as absent: today's default view, the address's filter kept.
        bad = o[label]["remembered, bad view"][0]
        assert bad["view"] == default_view, (label, bad, default_view)
        assert bad["filter"] == o[label]["remembered, address"][0]["filter"], (label, bad, o[label]["remembered, address"])
