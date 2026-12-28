"""Every screen value follows from the stored project, and the Ship screen never waits on GitHub (B-107).

screen_values_from_store through two harnesses: dashboard_reads (S-897) asks every screen of every
project of the acceptance copy, with nothing written and no Ship pressed, and asks again two
ask_intervals later (T-992); dashboard_browser (S-889) opens the Ship screen on a freshly started unit
against a GitHub stand-in that answers the login lookup or refuses it (T-993). Outside
tests/acceptance/inprocess: it starts units and imports no mu_spec module itself.

The harness modules and the constants are imported inside the tests and fixtures, so a module not yet
written fails only the tests that need it, and fails them, never skips them.
"""

import importlib
import time

import pytest

READWORLD = "tests.acceptance.readworld"
BROWSERWORLD = "tests.acceptance.browserworld"
LOGIN = "acc-login"
TOKEN_PREFIX = "token:"
UNKNOWN = "token: unknown"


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


def first_listed(u) -> str:
    """The first project name list_projects answers, in its own order."""
    from tests.acceptance.readworld import tool

    a = tool(u, "list_projects")
    assert a.status == 200, f"list_projects answered {a.status}: {a.body[:300]!r}"
    doc = a.doc
    if isinstance(doc, dict):
        lists = [v for v in doc.values() if isinstance(v, list)]
        doc = lists[0] if len(lists) == 1 else []
    names = [p if isinstance(p, str) else p.get("name") for p in doc if isinstance(p, (str, dict))]
    names = [n for n in names if isinstance(n, str)]
    assert names, f"list_projects lists no project: {a.body[:300]!r}"
    return names[0]


def test_screens_unchanged_with_time_alone(world):
    from dashcheck.cost import ASK_INTERVAL_S, START_WINDOW_S
    from tests.acceptance.readworld import IDLE_ANSWER_MAX, VIEWS, ranked, screen, unit

    held: dict[tuple[str, str], dict] = {}
    lists: dict[tuple[str, str], object] = {}
    b1: dict[tuple[str, str], object] = {}
    b2: dict[tuple[str, str], object] = {}
    with unit(world, "rebuilt") as u:
        time.sleep(max(0.0, u.started_at + START_WINDOW_S - time.monotonic()))
        projects = ranked(u)
        assert projects, "the acceptance copy lists no project"
        keys = [(p, v) for p in projects for v in VIEWS]
        for p, v in keys:
            a = screen(u, p, v, "whole")
            assert a.status == 200 and isinstance(a.doc, dict), (p, v, a.status, a.body[:300])
            held[p, v] = {"token": a.doc["token"], "parts": "whole"}
            lists[p, v] = a.doc["list_token"]
            b1[p, v] = screen(u, p, v, "whole", held=held[p, v], list_token=lists[p, v])
        time.sleep(2 * ASK_INTERVAL_S)
        for p, v in keys:
            b2[p, v] = screen(u, p, v, "whole", held=held[p, v], list_token=lists[p, v])

    # 1. Both asks: 200, unchanged at the held token, no run, within idle_answer_size.
    faults = []
    for (p, v), token in ((k, h["token"]) for k, h in held.items()):
        for which, b in (("b1", b1[p, v]), ("b2", b2[p, v])):
            d = b.doc if isinstance(b.doc, dict) else {}
            if (b.status != 200 or d.get("status") != "unchanged" or d.get("token") != token
                    or "run" not in d or d["run"] is not None or b.size > IDLE_ANSWER_MAX):
                faults.append(f"{p} {v} {which}: status {b.status}, {b.size} bytes, {b.body[:200]!r}")
    assert faults == [], faults[:20]
    # 2. Two intervals later the ask answers byte for byte as it did.
    moved = [f"{p} {v}: {b1[p, v].body[:200]!r} then {b2[p, v].body[:200]!r}"
             for p, v in held if b2[p, v].body != b1[p, v].body]
    assert moved == [], moved[:20]


def test_login_learned_outside_the_ship_read(world, chromium):
    from dashcheck.browser import SETTLE_S, VIEW_TITLES, WAKE_LATENESS_S
    from dashcheck.cost import ASK_INTERVAL_S, REQUEST_TIME_BUDGET_S
    from shipcheck.standin import Script
    from tests.acceptance.browserworld import open_page
    from tests.acceptance.readworld import screen, unit

    runs: dict[str, dict] = {}
    for case, user in (("answered", {"login": LOGIN}), ("refused", None)):
        script = Script(issues=(), links=(), next_number=1, next_id=1, user=user, push=True,
                        refuse={}, unanswered=frozenset(), hold=None)
        with unit(world, "rebuilt", script=script) as u:
            P = first_listed(u)
            t = screen(u, P, "ship", "whole")
            with open_page(chromium, u, remembered=P) as pv:
                clicked = pv.click_text(VIEW_TITLES["ship"])
                end = clicked + 3 * ASK_INTERVAL_S
                s = None
                while s is None and time.monotonic() < end:
                    s = next((r for r in pv.requests("screen") if r.at >= clicked), None)
                    if s is None:
                        time.sleep(0.05)
                assert s is not None, f"{case}: no screen read was recorded after the Ship click"
                shown = None
                if case == "answered":
                    bound = s.at + 2 * ASK_INTERVAL_S + WAKE_LATENESS_S + SETTLE_S
                    shown = pv.wait_text(f"token: {LOGIN}", max(0.0, bound - time.monotonic()) + 1.0)
                kept: list[tuple[float, list[str]]] = []
                while time.monotonic() < end:
                    tick = time.monotonic()
                    kept.append((tick, list(pv.texts())))
                    time.sleep(max(0.0, tick + 1.0 - time.monotonic()))
                kept.append((time.monotonic(), list(pv.texts())))
        runs[case] = {"t": t, "s": s, "shown": shown, "kept": kept}

    # 1. The Ship screen read sent at once after the start answers within request_time_budget.
    for case, r in runs.items():
        t = r["t"]
        assert t.status == 200, (case, t.status, t.body[:300])
        assert t.round_trip_s <= REQUEST_TIME_BUDGET_S, (case, t.round_trip_s)
    # 2. Answered: the login shows within two asks of the Ship screen's first read, and stays.
    r = runs["answered"]
    bound = r["s"].at + 2 * ASK_INTERVAL_S + WAKE_LATENESS_S + SETTLE_S
    assert r["shown"] is not None, ("'token: acc-login' never showed", r["kept"][-1][1])
    assert r["shown"] <= bound, (r["shown"] - r["s"].at, bound - r["s"].at)
    unknown_after = [at for at, texts in r["kept"] if at >= r["shown"] and any(UNKNOWN in x for x in texts)]
    assert unknown_after == [], unknown_after
    # 3. Refused: 'token: unknown' at the end, and never any other token text.
    r = runs["refused"]
    assert UNKNOWN in r["kept"][-1][1], r["kept"][-1][1]
    other = sorted({x for _, texts in r["kept"] for x in texts if x.startswith(TOKEN_PREFIX) and x != UNKNOWN})
    assert other == [], other
