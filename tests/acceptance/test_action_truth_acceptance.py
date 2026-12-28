"""A dashboard action shows done only on the unit's confirmation, and one read after it shows the state it produced (B-109).

action_truth through the scheduler_sim harness (S-887): each test scripts one trace of the page's
scheduler and apply rules under a simulated clock, and compares it, where the promise says "when it
would have been without the action", with the same trace minus the action. T-997 confirms an action
between two asks, with the follow-up read answering and failing; T-998 holds an ask sent before the
confirmation until after the follow-up read has answered. No unit, store, browser or network is started.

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


def arrival(r, seq: int) -> int:
    """The instant r.outcomes gives for the answer to send seq; exactly one outcome names it."""
    # An outcome holds the send's seq and its arrival instant; seqs here are small and instants are
    # thousands of ms, so the two never collide.
    found = [o for o in r.outcomes if seq in (o[0], o[1])]
    assert len(found) == 1, (seq, r.outcomes)
    at, other, _ = found[0]
    return other if at == seq else at


@pytest.mark.parametrize("cls", ["parts", "failure"])
def test_confirmation_sends_one_followup_and_moves_no_ask(bun, cls):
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
              events=(Event("action", 12000),),
              answers={("after_action", 1): Answer(delay=200, cls=cls)})
    r = run_trace(t)
    r0 = run_trace(without(t, 0))

    # 1. One follow-up read, sent at the confirmation.
    assert times(r, "after_action") == [12000], r.sends
    # 2. The background asks are where they are without the action, whether the follow-up answered or failed.
    assert times(r, "ask") == times(r0, "ask") == [0, 10000, 20000, 30000]
    # 3. The four asks and the one follow-up, no other send.
    assert count_in(r, 0, 35000) == 5, r.sends
    assert times(r0, "after_action") == [], r0.sends


def test_earlier_ask_never_replaces_followup_state(bun):
    from tests.acceptance.schedworld import (
        Answer,
        Event,
        Trace,
        run_trace,
        times,
        without,
    )

    t = Trace(interval=10000, open_visible=True, length_ms=25000,
              events=(Event("action", 11000),),
              answers={("ask", 2): Answer(delay=3000, cls="parts"),
                       ("after_action", 1): Answer(delay=100, cls="parts")})
    r = run_trace(t)
    r0 = run_trace(without(t, 0))

    # 1. One follow-up read, sent after ask 2 (sent at 10000, answering at 13000).
    followups = [s for s in r.sends if s.kind == "after_action"]
    assert len(followups) == 1, r.sends
    fa = followups[0]
    asks2 = [s for s in r.sends if s.kind == "ask" and s.at == 10000]
    assert len(asks2) == 1, r.sends
    a2 = asks2[0]
    assert a2.seq < fa.seq, (a2, fa)
    # 2. The follow-up's answer is shown at the instant it arrives.
    tf = arrival(r, fa.seq)
    assert any(at == tf and page["shownSeq"] == fa.seq for at, page in r.pages), (tf, r.pages)
    # 3. Nothing older replaces it afterwards, ask 2's late answer at 13000 included.
    later = [(at, page) for at, page in r.pages if at >= tf and page["shownSeq"] < fa.seq]
    assert later == [], later
    # 4. The asks are where they are without the action.
    assert times(r, "ask") == times(r0, "ask")
