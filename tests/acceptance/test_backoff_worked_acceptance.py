"""The back-off's worked send times, judged through scheduler_sim (T-1004, T-1005; B-114).

Each case is one scripted trace run on the page's own scheduler and apply rules (S-887): simulated
time, no unit, no browser. Asks and every other kind are numbered from 1 within their kind, as in
T-971. Modules under test are imported inside the test, so a module not yet written fails only its
tests.
"""


def _sched():
    """S-887's module, with its never-skip bun check run first."""
    from tests.acceptance import schedworld

    schedworld.bun_ready()
    return schedworld


def test_worked_backoff_schedules():
    sw = _sched()
    Answer, Trace, run_trace, times = sw.Answer, sw.Trace, sw.run_trace, sw.times
    fail = Answer(50, "failure")

    t1 = Trace(interval=10000, open_visible=True, length_ms=195000, events=(),
               answers={("ask", n): fail for n in range(1, 5)})
    t2 = Trace(interval=30000, open_visible=True, length_ms=155000, events=(),
               answers={("ask", n): fail for n in range(1, 3)})
    t3 = Trace(interval=90000, open_visible=True, length_ms=275000, events=(),
               answers={("ask", n): fail for n in range(1, 3)})
    t4 = Trace(interval=10000, open_visible=True, length_ms=35000, events=())

    r1, r2, r3, r4 = run_trace(t1), run_trace(t2), run_trace(t3), run_trace(t4)

    # 1. Waits 20000, 40000, 60000, 60000 (backoff_ceiling), then 10000 after the success.
    assert times(r1, "ask") == [0, 20000, 60000, 120000, 180000, 190000]
    # 2. Waits 60000, 60000 (the ceiling, not 120000), then 30000.
    assert times(r2, "ask") == [0, 60000, 120000, 150000]
    # 3. A failure never shortens a wait below an interval above the ceiling.
    assert times(r3, "ask") == [0, 90000, 180000, 270000]
    # 4. No failures: one ask per interval.
    assert times(r4, "ask") == [0, 10000, 20000, 30000]


def test_other_requests_leave_worked_times():
    sw = _sched()
    Answer, Event, SimRun, Trace = sw.Answer, sw.Event, sw.SimRun, sw.Trace
    run_trace, times = sw.run_trace, sw.times
    fail = Answer(50, "failure")

    answers = {("ask", n): fail for n in range(1, 5)}
    answers.update({("progress", 2): fail, ("progress", 3): fail, ("refresh", 2): fail, ("head", 1): fail})
    t = Trace(interval=10000, open_visible=True, length_ms=195000,
              events=(Event("refresh", 2000), Event("refresh", 25000), Event("switch", 30000, project="q"),
                      Event("refresh", 70000), Event("switch", 130000, project="p")),
              answers=answers,
              run=SimRun(admit_at=1000, end_at=15000, publish_delay=500, origin="found"))

    r = run_trace(t)
    P = [s for s in r.sends if s.kind == "progress"]
    end_refreshes = [s for s in r.sends if s.kind == "end_refresh"]

    # 1. Preconditions: the refreshes and switches were sent, and the run's progress asks and its
    #    end-of-run refresh all fell while ask 1's failure was in force.
    assert times(r, "refresh") == [2000, 25000, 70000]
    assert times(r, "head") == [30000, 130000]
    assert len(P) >= 3, r.sends
    assert all(s.at < 20000 for s in P), P
    assert len(end_refreshes) == 1 and end_refreshes[0].at < 20000, end_refreshes
    # 2. B-114's first schedule, exactly as with nothing else in the trace.
    assert times(r, "ask") == [0, 20000, 60000, 120000, 180000, 190000]
