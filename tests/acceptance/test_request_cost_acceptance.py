"""Every dashboard read stays within request_time_budget, and the page loads as one file (B-106).

dashboard_request_cost through two harnesses: dashboard_reads (S-897) times every kind of screen read
and the progress read on every project of the acceptance copy, on a quiet unit (T-989) and while
raise_issue writes land on the largest projects (T-990); dashboard_browser (S-889) records every
request the served page makes while it is opened, switched, refreshed and left idle (T-991). The
loopback round trip bounds the unit's own time on a request from above, so nothing is measured inside
the unit. Outside tests/acceptance/inprocess: it starts units and imports no mu_spec module itself.

The harness modules and the constants are imported inside the tests and fixtures, so a module not yet
written fails only the tests that need it, and fails them, never skips them.
"""

import importlib
import threading
import time
from functools import partial

import pytest

READWORLD = "tests.acceptance.readworld"
BROWSERWORLD = "tests.acceptance.browserworld"
ACTOR = "request-cost-check"
LANDED_ON_LARGEST = 10   # T-990's pass is repeated until this many writes have landed on W[0]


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


def worst(send, repeats: int):
    """Send one read repeats times: (the last answer, the largest round trip, every answer)."""
    answers = [send() for _ in range(repeats)]
    return answers[-1], max(a.round_trip_s for a in answers), answers


def spine_ids(doc) -> list[str]:
    """The entry ids a get_spine answer lists, in its order."""
    if isinstance(doc, dict):
        lists = [v for v in doc.values() if isinstance(v, list)]
        rows = lists[0] if len(lists) == 1 else []
    else:
        rows = doc if isinstance(doc, list) else []
    return [r["id"] for r in rows if isinstance(r, dict) and isinstance(r.get("id"), str)]


def test_every_read_within_budget_quiet(world):
    from dashcheck.cost import REPEATS, REQUEST_TIME_BUDGET_S, START_WINDOW_S
    from tests.acceptance.readworld import (
        IDLE_ANSWER_MAX,
        VIEWS,
        filter_values,
        progress,
        ranked,
        screen,
        unit,
    )

    statuses: list[str] = []
    over: list[str] = []
    idle_big: list[str] = []
    with unit(world, "rebuilt") as u:
        after_start_window(u, START_WINDOW_S)
        projects = ranked(u)
        assert projects, "the acceptance copy lists no project"
        for p in projects:
            for v in VIEWS:
                firsts = [x for x in filter_values(u, p, v) if x is not None][:1]
                for f in [None, *firsts]:
                    where = f"project {p!r}, view {v!r}, filter {f!r}"
                    timed: list[tuple[str, float, list]] = []

                    h, took, answers = worst(partial(screen, u, p, v, "head", f), REPEATS)
                    timed.append(("head", took, answers))
                    token = h.doc.get("token") if isinstance(h.doc, dict) else None
                    list_token = h.doc.get("list_token") if isinstance(h.doc, dict) else None
                    hh = {"token": token, "parts": "head"}
                    hw = {"token": token, "parts": "whole"}
                    reads = (
                        ("rest held head", partial(screen, u, p, v, "rest", f, held=hh)),
                        ("whole", partial(screen, u, p, v, "whole", f)),
                        ("whole held head", partial(screen, u, p, v, "whole", f, held=hh)),
                        ("ask", partial(screen, u, p, v, "whole", f, held=hw, list_token=list_token)),
                        ("progress", partial(progress, u, p, None)),
                    )
                    for read, send in reads:
                        _, took, answers = worst(send, REPEATS)
                        timed.append((read, took, answers))

                    for read, took, answers in timed:
                        bad = [a.status for a in answers if a.status != 200]
                        if bad:
                            statuses.append(f"{where}, read {read}: status {bad}")
                        if took > REQUEST_TIME_BUDGET_S:
                            over.append(f"{where}, read {read}: {took * 1000:.1f} ms")
                        if read == "ask":
                            for a in answers:
                                d = a.doc
                                if (isinstance(d, dict) and d.get("status") == "unchanged" and "run" in d
                                        and d["run"] is None and a.size > IDLE_ANSWER_MAX):
                                    idle_big.append(f"{where}: idle ask answer of {a.size} bytes")

    # 1. Every answer status 200.
    assert statuses == [], statuses[:20]
    # 2. Every largest round trip within request_time_budget.
    assert over == [], over[:20]
    # 3. Every idle ask answer within IDLE_ANSWER_MAX.
    assert idle_big == [], idle_big[:20]


def test_reads_within_budget_under_writes(world):
    from dashcheck.cost import (
        LOADED_PROJECTS,
        REQUEST_TIME_BUDGET_S,
        START_WINDOW_S,
        WRITE_PERIOD_S,
    )
    from tests.acceptance.readworld import VIEWS, progress, ranked, screen, tool, unit

    writes: list[tuple[str, object]] = []   # (project, Timed) of every raise_issue answer, in order
    lock = threading.Lock()
    stopping = threading.Event()
    reads: list[tuple[str, object]] = []

    with unit(world, "rebuilt") as u:
        after_start_window(u, START_WINDOW_S)
        W = list(ranked(u)[:LOADED_PROJECTS])
        assert W, "the acceptance copy lists no project"
        targets = {}
        for p in W:
            spine = tool(u, "get_spine", project=p)
            assert spine.status == 200, f"get_spine of {p} answered {spine.status}: {spine.body[:300]!r}"
            ids = spine_ids(spine.doc)
            assert ids, f"{p} lists no spine entry to raise an issue on"
            targets[p] = ids[0]

        def write() -> None:
            n = 0
            due = time.monotonic()
            while not stopping.is_set():
                p = W[n % len(W)]
                answer = tool(u, "raise_issue", project=p, target=targets[p], kind="additive",
                              claim=f"request cost write {n}", actor=ACTOR)
                with lock:
                    writes.append((p, answer))
                n += 1
                due += WRITE_PERIOD_S
                stopping.wait(max(0.0, due - time.monotonic()))

        def landed_on_largest() -> int:
            with lock:
                return sum(1 for p, a in writes if p == W[0] and a.status == 201)

        def refused() -> bool:
            with lock:
                return any(a.status != 201 for _, a in writes)

        # A bound so a unit whose writes never land fails instead of hanging the session.
        deadline = time.monotonic() + 3 * LANDED_ON_LARGEST * len(W) * WRITE_PERIOD_S
        writer = threading.Thread(target=write, daemon=True)
        writer.start()
        try:
            while landed_on_largest() < LANDED_ON_LARGEST and not refused() and time.monotonic() < deadline:
                for p in W:
                    for v in VIEWS:
                        h = screen(u, p, v, "head")
                        reads.append((f"project {p!r}, view {v!r}, read head", h))
                        token = h.doc.get("token") if isinstance(h.doc, dict) else None
                        reads.append((f"project {p!r}, view {v!r}, read rest held head",
                                      screen(u, p, v, "rest", held={"token": token, "parts": "head"})))
                        reads.append((f"project {p!r}, view {v!r}, read whole", screen(u, p, v, "whole")))
                    reads.append((f"project {p!r}, read progress", progress(u, p, None)))
        finally:
            stopping.set()
            writer.join()

    # 1. Every write landed (precondition), and enough of them on the largest project.
    bad_writes = [(p, a.status, a.body[:300]) for p, a in writes if a.status != 201]
    assert bad_writes == [], bad_writes[:10]
    assert landed_on_largest() >= LANDED_ON_LARGEST, (W[0], landed_on_largest())
    # 2. Every read answered 200 within request_time_budget while the writes landed.
    assert reads, "no read was sent"
    faults = [f"{what}: status {a.status}, {a.round_trip_s * 1000:.1f} ms" for what, a in reads
              if a.status != 200 or a.round_trip_s > REQUEST_TIME_BUDGET_S]
    assert faults == [], faults[:20]


def test_page_is_one_file_and_requests_are_named_reads(world, chromium):
    from dashcheck.browser import SETTLE_S, VIEW_TITLES
    from dashcheck.cost import ASK_INTERVAL_S, START_WINDOW_S
    from tests.acceptance.browserworld import open_page
    from tests.acceptance.readworld import VIEWS, ranked, unit

    with unit(world, "rebuilt") as u:
        after_start_window(u, START_WINDOW_S)
        names = ranked(u)
        assert len(names) >= 2, f"the acceptance copy lists fewer than two projects: {names}"
        P, O = names[0], names[1]
        with open_page(chromium, u, remembered=P) as pv:
            for v in VIEWS:
                pv.click_text(VIEW_TITLES[v])
                time.sleep(SETTLE_S)
            pv.click_text(O)
            time.sleep(SETTLE_S)
            pv.refresh()
            time.sleep(SETTLE_S)
            time.sleep(2 * ASK_INTERVAL_S)
            recorded = list(pv.requests())
            pages = list(pv.requests("page"))
            others = list(pv.requests("other"))
            origin = pv.proxy_origin

    # 1. One page document, the first request recorded.
    assert len(pages) == 1, [(r.method, r.path) for r in pages]
    assert recorded and recorded[0].kind == "page", [(r.kind, r.method, r.path) for r in recorded[:5]]
    # 2. Nothing else is fetched: no script, style, font, image or any other request.
    assert others == [], [(r.method, r.path, r.origin) for r in others]
    # 3. Only the page, screen reads and progress reads, all from the proxy's origin.
    unnamed = [(r.kind, r.method, r.path) for r in recorded if r.kind not in ("page", "screen", "progress")]
    assert unnamed == [], unnamed
    foreign = [(r.method, r.path, r.origin) for r in recorded if r.origin != origin]
    assert foreign == [], foreign
