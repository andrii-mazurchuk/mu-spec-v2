"""S-886: tests.acceptance.schedworld, the scheduler_sim harness (S-887).

Modules under test are imported inside each test, so a module not yet written fails only the
tests that use it. The bun check is the harness's own bun_ready, never a skip.
"""

import os
import subprocess
import sys
import textwrap

import pytest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))


@pytest.fixture(scope="session")
def bun():
    """bun PINNED_BUN on PATH, through the harness's own never-skip check."""
    from tests.acceptance import schedworld

    schedworld.bun_ready()


def _trace1(events=()):
    from tests.acceptance.schedworld import Trace

    return Trace(interval=10000, open_visible=True, length_ms=25000, events=tuple(events))


def _ev(e):
    return (e.kind, e.at, e.project, e.view)


def test_idle_visible_trace_asks_once_per_interval(bun):
    """S-887#1: open visible, interval 10000, length 25000, no events: asks at 0, 10000, 20000, first seq 1."""
    from tests.acceptance.schedworld import TraceRun, count_in, run_trace, times

    r = run_trace(_trace1())
    assert isinstance(r, TraceRun)
    asks = [s for s in r.sends if s.kind == "ask"]
    # A scheduler that asks early, late, twice or not at all moves these times.
    assert times(r, "ask") == [0, 10000, 20000], r.sends
    assert [s.at for s in asks] == [0, 10000, 20000]
    # Every ask wants the whole screen.
    assert all(s.part == "whole" for s in asks), asks
    # The first send of the page is seq 1 (init starts at seq 0).
    assert asks[0].seq == 1
    assert min(s.seq for s in r.sends) == 1
    # Each send gets its own seq.
    assert len({s.seq for s in r.sends}) == len(r.sends)
    # count_in is half-open: [0, 10000) holds only the ask at 0; [10000, 20001) holds two.
    assert count_in(r, 0, 10000, ["ask"]) == 1
    assert count_in(r, 10000, 20001, ["ask"]) == 2
    assert count_in(r, 1, 10000, ["ask"]) == 0
    assert count_in(r, 0, 25000, ["ask"]) == 3
    # Applied answers are recorded with the page after each, at their arrival (default delay 50).
    assert r.pages, "no page recorded after an applied answer"
    assert r.pages[0][0] == 50
    for _, page in r.pages:
        for key in ("screen", "shownSeq", "couldNotUpdate", "run", "progress_elapsed"):
            assert key in page, (key, page)


def test_without_drops_one_event_and_its_answers_only():
    """S-887#2: without(t, i) keeps every other event in order and every other event's answers unchanged."""
    from tests.acceptance.schedworld import Answer, Event, Trace, without

    a_r1 = Answer(delay=111, cls="failure")
    a_r2 = Answer(delay=222, cls="parts")
    a_ask = Answer(delay=333, cls="unchanged")
    events = (Event("refresh", 5000), Event("refresh", 12000), Event("hide", 15000), Event("show", 17000))
    t = Trace(interval=10000, open_visible=True, length_ms=30000, events=events,
              answers={("refresh", 1): a_r1, ("refresh", 2): a_r2, ("ask", 2): a_ask})

    w0 = without(t, 0)
    assert [_ev(e) for e in w0.events] == [_ev(e) for e in events[1:]]
    # Event 0's own request (refresh 1) loses its answer; the others are kept, key and value.
    assert a_r1 not in list(w0.answers.values())
    assert w0.answers[("refresh", 2)] == a_r2
    assert w0.answers[("ask", 2)] == a_ask
    assert (w0.interval, w0.open_visible, w0.length_ms, w0.run) == (10000, True, 30000, None)

    w1 = without(t, 1)
    assert [_ev(e) for e in w1.events] == [_ev(events[0]), _ev(events[2]), _ev(events[3])]
    assert w1.answers[("refresh", 1)] == a_r1
    assert a_r2 not in list(w1.answers.values())
    assert w1.answers[("ask", 2)] == a_ask

    # Removing an event with no request of its own keeps every answer.
    w2 = without(t, 2)
    assert [_ev(e) for e in w2.events] == [_ev(events[0]), _ev(events[1]), _ev(events[3])]
    assert dict(w2.answers) == {("refresh", 1): a_r1, ("refresh", 2): a_r2, ("ask", 2): a_ask}

    # The original trace is untouched.
    assert [_ev(e) for e in t.events] == [_ev(e) for e in events]
    assert dict(t.answers) == {("refresh", 1): a_r1, ("refresh", 2): a_r2, ("ask", 2): a_ask}


def test_without_run_drops_run_and_every_ship_event():
    """S-887#2: without_run(t) holds no ship event and run None, every other event kept in order."""
    from tests.acceptance.schedworld import Event, SimRun, Trace, without_run

    events = (Event("ship", 1000), Event("refresh", 4000), Event("ship", 6000), Event("switch", 8000, view="issues"))
    t = Trace(interval=10000, open_visible=True, length_ms=30000, events=events,
              run=SimRun(admit_at=0, end_at=5000, publish_delay=100, origin="press"))
    w = without_run(t)
    assert w.run is None
    assert not any(e.kind == "ship" for e in w.events)
    assert [_ev(e) for e in w.events] == [_ev(events[1]), _ev(events[3])]
    assert (w.interval, w.open_visible, w.length_ms) == (10000, True, 30000)
    # The original keeps its run and its ship events.
    assert t.run is not None
    assert [e.kind for e in t.events] == ["ship", "refresh", "ship", "switch"]


def test_bun_hidden_from_path_fails_naming_bun_never_skips(tmp_path):
    """S-887#3: with bun hidden from PATH, the session fixture's bun_ready fails naming 'bun', never skips."""
    script = textwrap.dedent(
        """
        import sys
        from tests.acceptance import schedworld
        try:
            schedworld.bun_ready()
        except BaseException as e:
            sys.stdout.write(type(e).__module__ + "." + type(e).__name__ + "\\n" + str(e))
        else:
            sys.stdout.write("RETURNED\\n")
        """
    )
    empty = tmp_path / "nobin"
    empty.mkdir()
    env = {"PATH": str(empty), "PYTHONPATH": REPO_ROOT}
    for name in ("SYSTEMROOT", "TEMP", "TMP"):
        if name in os.environ:
            env[name] = os.environ[name]
    p = subprocess.run([sys.executable, "-c", script], cwd=REPO_ROOT, env=env,
                       capture_output=True, text=True, timeout=60)
    first, _, message = p.stdout.partition("\n")
    assert first != "RETURNED", "bun_ready returned with bun absent from PATH"
    assert first != "", (p.stdout, p.stderr)
    # pytest.fail raises Failed; pytest.skip raises Skipped.
    assert "Skipped" not in first, first
    assert first.endswith(".Failed"), (first, message, p.stderr)
    assert "bun" in message, message


def test_low_interval_raises_trace_error_with_stderr_line(bun):
    """S-887#4: interval 5000 makes init raise, the driver exits 1, run_trace raises TraceError with its stderr line."""
    from tests.acceptance.schedworld import Trace, TraceError, run_trace

    assert issubclass(TraceError, Exception)
    t = Trace(interval=5000, open_visible=True, length_ms=25000, events=())
    with pytest.raises(TraceError) as info:
        run_trace(t)
    message = str(info.value)
    assert message.strip(), "TraceError carries no stderr line"
    assert "\n" not in message.strip(), message


def test_refresh_sends_once_and_leaves_the_asks(bun):
    """S-887#5: a refresh at 15000 in trace 1 gives one refresh send at 15000 and asks at 0, 10000, 20000."""
    from tests.acceptance.schedworld import Event, count_in, run_trace, times

    r = run_trace(_trace1([Event("refresh", 15000)]))
    assert times(r, "refresh") == [15000], r.sends
    assert times(r, "ask") == [0, 10000, 20000], r.sends
    assert count_in(r, 0, 25000, ["refresh"]) == 1
    assert count_in(r, 15000, 15001, ["refresh"]) == 1
    refresh = [s for s in r.sends if s.kind == "refresh"][0]
    # The refresh takes the next seq after the ask at 10000 and before the ask at 20000.
    seq_of = {s.at: s.seq for s in r.sends if s.kind == "ask"}
    assert seq_of[10000] < refresh.seq < seq_of[20000]
