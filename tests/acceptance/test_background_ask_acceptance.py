"""The dashboard's background ask, judged through its two harnesses (T-971, T-972, T-973; B-89).

The back-off and the hidden page are judged on the page's own scheduler and apply rules through
scheduler_sim (S-887): one scripted trace per run_trace, simulated time, no unit. The idle answer's
size and a write showing within two asks under a steady write load are judged on the rebuilt unit
through dashboard_reads (S-897). Outside tests/acceptance/inprocess: nothing here imports mu_spec.
Modules under test are imported inside the test, so a module not yet written fails only its tests.
"""

import json
import sys
import threading
import time
import uuid

import pytest


def _sched():
    """S-887's module, with its never-skip bun check run first."""
    from tests.acceptance import schedworld

    schedworld.bun_ready()
    return schedworld


@pytest.fixture
def world(request):
    """S-897's session fixture read_world, by name, from its own module registered as a plugin."""
    from tests.acceptance import readworld

    manager = request.config.pluginmanager
    if not manager.is_registered(readworld):
        manager.register(readworld)
    return request.getfixturevalue("read_world")


def test_backoff_at_three_intervals():
    sw = _sched()
    Answer, Trace, run_trace, times = sw.Answer, sw.Trace, sw.run_trace, sw.times
    fail = Answer(50, "failure")

    t1 = Trace(interval=10000, open_visible=True, length_ms=195000, events=(),
               answers={("ask", n): fail for n in range(1, 5)})
    t2 = Trace(interval=30000, open_visible=True, length_ms=215000, events=(),
               answers={("ask", n): fail for n in range(1, 4)})
    t3 = Trace(interval=70000, open_visible=True, length_ms=220000, events=(),
               answers={("ask", n): fail for n in range(1, 3)})

    r1, r2, r3 = run_trace(t1), run_trace(t2), run_trace(t3)

    # 1. Waits 20000, 40000, then 60000 twice (backoff_ceiling), then the interval after the success.
    assert times(r1, "ask") == [0, 20000, 60000, 120000, 180000, 190000]
    # 2. A longer interval under the ceiling: 30000 doubles to 60000 and stays there.
    assert times(r2, "ask") == [0, 60000, 120000, 180000, 210000]
    # 3. An interval above the ceiling: a failure never shortens the wait below it.
    assert times(r3, "ask") == [0, 70000, 140000, 210000]

    # 4. The failed first ask shows that the page could not update; the first success clears it.
    at_50 = [page for at, page in r1.pages if at == 50]
    at_180050 = [page for at, page in r1.pages if at == 180050]
    assert at_50 and all(page["couldNotUpdate"] is True for page in at_50), r1.pages
    assert at_180050 and all(page["couldNotUpdate"] is False for page in at_180050), r1.pages


def test_hide_show_and_idle_minute():
    sw = _sched()
    Answer, Event, Trace = sw.Answer, sw.Event, sw.Trace
    run_trace, times, count_in = sw.run_trace, sw.times, sw.count_in
    unchanged = Answer(50, "unchanged")
    every_ask = {("ask", n): unchanged for n in range(1, 21)}

    # A hide 1000 after an ask that ends before the wait passed, then one that ends after it.
    t1 = Trace(interval=10000, open_visible=True, length_ms=50000,
               events=(Event("hide", 1000), Event("show", 4000), Event("hide", 11000), Event("show", 36000)),
               answers=every_ask)
    # No ask sent yet: shown, it asks at once.
    t2 = Trace(interval=10000, open_visible=False, length_ms=16000, events=(Event("show", 5000),))
    # Shown again before the doubled wait (20000) has passed.
    t3 = Trace(interval=10000, open_visible=True, length_ms=25000,
               events=(Event("hide", 2000), Event("show", 12000)),
               answers={("ask", 1): Answer(50, "failure")})
    # One idle minute, visible.
    t4 = Trace(interval=10000, open_visible=True, length_ms=60000, events=(), answers=every_ask)

    r1, r2, r3, r4 = run_trace(t1), run_trace(t2), run_trace(t3), run_trace(t4)

    # 1. Nothing while hidden; at 4000 the wait has not passed, so the ask waits for 10000; at 36000 it has.
    assert times(r1, "ask") == [0, 10000, 36000, 46000]
    assert count_in(r1, 1000, 4000) == 0
    assert count_in(r1, 11000, 36000) == 0
    assert count_in(r1, 0, 50000) == 4
    # 2. A page with no ask sent yet asks at once when shown, and the rhythm continues from there.
    assert times(r2, "ask") == [5000, 15000]
    # 3. The doubled wait holds across the hide: no ask at 12000, the next at 20000.
    assert times(r3, "ask") == [0, 20000]
    # 4. One request per ask_interval over the idle minute, each a background ask.
    assert count_in(r4, 0, 60000) == 6
    assert all(s.kind == "ask" for s in r4.sends), r4.sends


def _rows(doc) -> list:
    """The one listing in a read's answer."""
    lists = [v for v in doc.values() if isinstance(v, list)] if isinstance(doc, dict) else [doc]
    assert len(lists) == 1 and isinstance(lists[0], list), f"the answer holds no single listing: {doc!r}"
    return lists[0]


def _first_entry(doc) -> str:
    ids = [row["id"] for row in _rows(doc) if isinstance(row, dict) and isinstance(row.get("id"), str)]
    assert ids, f"get_spine lists no entry: {doc!r}"
    return ids[0]


def _latest(answer, token: str, list_token: str) -> tuple[str, str]:
    """The screen and list tokens the page holds after this answer: its own when it carries them."""
    doc = answer.doc if isinstance(answer.doc, dict) else {}
    held = doc.get("token")
    listed = doc.get("list_token")
    return (held if isinstance(held, str) else token, listed if isinstance(listed, str) else list_token)


def _shows(answer, claim: str) -> bool:
    """claim appears in the head or rest text the answer carries."""
    doc = answer.doc
    if not isinstance(doc, dict):
        return False
    return any(name in doc and claim in json.dumps(doc[name], ensure_ascii=False) for name in ("head", "rest"))


def test_idle_answer_small_and_write_shows_within_two_asks(world):
    from dashcheck.cost import ASK_INTERVAL_S, START_WINDOW_S, WRITE_PERIOD_S
    from tests.acceptance.readworld import IDLE_ANSWER_MAX, ranked, screen, tool, unit

    # S-508's helpers, from the conftest module pytest loaded: the writing thread keeps its own
    # connections, so the unit's kept-alive connection stays the test's own.
    conftest = sys.modules[type(world.inputs).__module__]
    call, fill = conftest.call, conftest.fill

    with unit(world, "rebuilt") as u:
        time.sleep(max(0.0, u.started_at + START_WINDOW_S - time.monotonic()))
        R = ranked(u)
        assert len(R) >= 3, f"the acceptance copy needs three projects for the write load: {R}"
        sample = list(dict.fromkeys((R[0], R[len(R) // 2], R[-1])))
        first = {}
        for name in dict.fromkeys((*sample, R[1], R[2])):
            spine = tool(u, "get_spine", project=name)
            assert spine.status == 200, (name, spine.status, spine.body)
            first[name] = _first_entry(spine.doc)

        status, raw = call(u.port, "GET", "/tools", None)
        assert status == 200, f"GET /tools answered {status}: {raw!r}"
        raise_issue = next(t for t in json.loads(raw)["tools"] if t["name"] == "raise_issue")

        def write(project: str) -> None:
            inputs = {"project": project, "target": first[project], "kind": "additive",
                      "claim": str(uuid.uuid4()), "raised_by": "fresh", "actor": "fresh"}
            path = fill(raise_issue["path"], {k: str(v) for k, v in inputs.items()})
            body = {k: v for k, v in inputs.items() if "{" + k + "}" not in raise_issue["path"]}
            call(u.port, raise_issue["method"], path, body)

        for P in sample:
            E = first[P]

            # 1. A whole read, then the idle ask holding it.
            a = screen(u, P, "queues", "whole")
            assert a.status == 200 and isinstance(a.doc, dict), (P, a.status, a.body)
            token, L = a.doc["token"], a.doc["list_token"]
            i = screen(u, P, "queues", "whole", held={"token": token, "parts": "whole"}, list_token=L)

            # 2. A write while writes keep landing on P and two other projects, then two asks.
            stop = threading.Event()

            def load(P=P, stop=stop) -> None:
                rotation = (P, R[1], R[2])
                n = 0
                while not stop.wait(WRITE_PERIOD_S):
                    write(rotation[n % len(rotation)])
                    n += 1

            thread = threading.Thread(target=load, daemon=True)
            thread.start()
            try:
                c = str(uuid.uuid4())
                w = tool(u, "raise_issue", project=P, target=E, kind="additive", claim=c,
                         raised_by="fresh", actor="fresh")
                token, L = _latest(i, token, L)
                a1_sent = time.monotonic()
                a1 = screen(u, P, "queues", "whole", held={"token": token, "parts": "whole"}, list_token=L)
                token, L = _latest(a1, token, L)
                time.sleep(max(0.0, a1_sent + ASK_INTERVAL_S - time.monotonic()))
                a2 = screen(u, P, "queues", "whole", held={"token": token, "parts": "whole"}, list_token=L)
            finally:
                stop.set()
                thread.join()

            # 1. The idle answer: unchanged, no project list, no run, within idle_answer_size.
            assert i.status == 200, (P, i.status, i.body)
            assert isinstance(i.doc, dict), (P, i.body)
            assert i.doc["status"] == "unchanged", (P, i.doc)
            assert "names" not in i.doc, (P, i.doc)
            assert i.doc["run"] is None, (P, i.doc)
            assert i.size <= IDLE_ANSWER_MAX, (P, i.size)
            # 2. Precondition: the write landed.
            assert w.status == 201, (P, w.status, w.body)
            # 3. It shows within the next two asks, with writes still landing.
            assert _shows(a1, c) or _shows(a2, c), (P, c, a1.body, a2.body)
