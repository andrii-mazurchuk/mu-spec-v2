"""A manual refresh sends one request per press at once and never hurries the background rhythm (B-04).

dashboard_manual_refresh through the scheduler_sim harness (S-887): each test scripts one trace of the
page's scheduler and apply rules under a simulated clock, and compares it, where the promise says "no
earlier than had the person not pressed", with the same trace minus the presses. T-968 presses while an
ask is outstanding, T-969 presses during a doubled wait with failing and succeeding answers, T-970 has a
refresh answer arrive after the person switched project. No unit, store, browser or network is started.

The harness module is imported inside the tests and the fixture, so while it is not yet written it fails
the tests that need it, and fails them, never skips them.
"""

import importlib

import pytest

SCHEDWORLD = "tests.acceptance.schedworld"


@pytest.fixture(scope="session")
def acceptance_inputs():
    """Nothing: scheduler_sim needs no install and no store, so the conftest's autouse staging is not run."""
    return


@pytest.fixture(scope="session")
def bun():
    """bun PINNED_BUN on PATH, through the harness's own never-skip check."""
    importlib.import_module(SCHEDWORLD).bun_ready()


def test_refresh_during_outstanding_ask_is_sent_at_once(bun):
    from tests.acceptance.schedworld import (
        Answer,
        Event,
        Trace,
        count_in,
        run_trace,
        times,
        without,
    )

    t = Trace(interval=10000, open_visible=True, length_ms=35000,
              events=(Event("refresh", 10500),),
              answers={("ask", 2): Answer(delay=3000, cls="parts")})
    r = run_trace(t)
    r0 = run_trace(without(t, 0))

    # 1. Exactly one refresh send, at the press, while ask 2 is outstanding (10000 to 13000).
    assert times(r, "refresh") == [10500]
    # 2. The asks are where they are with no press.
    assert times(r, "ask") == times(r0, "ask") == [0, 10000, 20000, 30000]
    # 3. The four asks and the one refresh, no other send.
    assert count_in(r, 0, 35000) == 5, r.sends


def test_refresh_outcome_never_moves_the_background_wait(bun):
    from tests.acceptance.schedworld import (
        Answer,
        Event,
        Trace,
        run_trace,
        times,
        without,
    )

    t = Trace(interval=10000, open_visible=True, length_ms=65000,
              events=(Event("refresh", 5000), Event("refresh", 12000)),
              answers={("ask", 1): Answer(50, "failure"),
                       ("refresh", 1): Answer(50, "failure"),
                       ("refresh", 2): Answer(50, "parts")})
    r = run_trace(t)
    r0 = run_trace(without(without(t, 1), 0))

    # 1. Both presses sent at once.
    assert times(r, "refresh") == [5000, 12000]
    # 2. Ask 1 failed, so ask 2 waits 20000; neither the failed nor the successful refresh moves it.
    assert times(r, "ask") == times(r0, "ask") == [0, 20000, 30000, 40000, 50000, 60000]


def test_late_refresh_answer_for_left_screen_is_dropped(bun):
    from tests.acceptance.schedworld import Answer, Event, Trace, run_trace

    t = Trace(interval=10000, open_visible=True, length_ms=25000,
              events=(Event("refresh", 15000), Event("switch", 15500, project="q")),
              answers={("refresh", 1): Answer(2000, "parts")})
    r = run_trace(t)

    refreshes = [s for s in r.sends if s.kind == "refresh"]
    assert len(refreshes) == 1, r.sends
    rs = refreshes[0].seq
    heads = [s for s in r.sends if s.kind == "head" and s.at == 15500]
    assert len(heads) == 1, r.sends
    h = heads[0]
    epochs = {s.seq: s.epoch for s in r.sends}

    # 1. The refresh for p, answered at 17000 after the switch to q, is never the shown answer.
    shown_refresh = [(at, page) for at, page in r.pages if page["shownSeq"] == rs]
    assert shown_refresh == [], shown_refresh
    # 2. At 17000 the screen still shows an answer of the switch's epoch.
    upto = [(at, page) for at, page in r.pages if at <= 17000]
    assert upto, r.pages
    at, page = upto[-1]
    assert page["screen"]["status"] == "shown", (at, page)
    assert epochs.get(page["shownSeq"]) == h.epoch, (at, page, h)
