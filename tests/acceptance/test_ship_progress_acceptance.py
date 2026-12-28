"""The Ship progress read, judged through its two harnesses (T-994, T-995, T-996; B-108).

ship_progress_read's cadence, its stop at 'ended' with one end-of-run refresh, its failed, hidden and
switched-away cases, and that none of them moves a background ask, are judged on the page's own
scheduler and apply rules through scheduler_sim (S-887): one scripted trace per run_trace, simulated
time, no unit, each compared with the same trace without the run. The progress read and the end-of-run
refresh on the rebuilt unit, within request_time_budget while the GitHub stand-in holds a Ship request,
are judged through dashboard_reads (S-897). Outside tests/acceptance/inprocess: nothing here imports
mu_spec.

The harness modules and the constants are imported inside the tests and fixtures, so a module not yet
written fails only the tests that need it, and fails them, never skips them.
"""

import importlib
import itertools
import threading
import time

import pytest

SCHEDWORLD = "tests.acceptance.schedworld"
READWORLD = "tests.acceptance.readworld"


@pytest.fixture(scope="session")
def acceptance_inputs(request):
    """S-508's acceptance_inputs itself, set up only once the reads harness imports.

    scheduler_sim needs no install and no store; while the reads harness is absent nothing is staged,
    and the world fixture's own import fails, in the test that asks for it.
    """
    try:
        importlib.import_module(READWORLD)
    except ImportError:
        return None
    return request.getfixturevalue("acceptance_inputs")


@pytest.fixture(scope="session")
def bun():
    """bun PINNED_BUN on PATH, through the harness's own never-skip check."""
    importlib.import_module(SCHEDWORLD).bun_ready()


@pytest.fixture
def world(request):
    """S-897's session fixture read_world, by name, from its own module registered as a plugin."""
    plugin = importlib.import_module(READWORLD)
    manager = request.config.pluginmanager
    if not manager.is_registered(plugin):
        manager.register(plugin, READWORLD)
    return request.getfixturevalue("read_world")


def progress_sends(r) -> list:
    return [s for s in r.sends if s.kind == "progress"]


def outcome_of(r, seq: int) -> list[str]:
    """The classes r.outcomes gives for the answer to send seq."""
    # An outcome holds the send's seq and its arrival instant; seqs here are small and instants are
    # thousands of ms, so the two never collide.
    return [o[2] for o in r.outcomes if seq in (o[0], o[1])]


def test_found_run_polled_and_stopped(bun):
    from tests.acceptance.schedworld import SimRun, Trace, run_trace, times, without_run

    t = Trace(interval=10000, open_visible=True, length_ms=40000, events=(),
              run=SimRun(admit_at=5000, end_at=18000, publish_delay=500, origin="found"))
    r = run_trace(t)
    r0 = run_trace(without_run(t))
    P = progress_sends(r)
    k = next((i for i, s in enumerate(P) if "ended" in outcome_of(r, s.seq)), None)

    # 1. The asks start from the first answer showing the run (the ask at 10000, answered at 10050).
    assert P, r.sends
    assert all(s.at >= 10050 for s in P), P
    assert 10050 <= P[0].at <= 11050, P[0]
    # 2. Each sent one ship_progress_interval after the previous one answered: never two outstanding.
    gaps = [b.at - a.at for a, b in itertools.pairwise(P)]
    assert gaps and all(g == 50 + 1000 for g in gaps), gaps
    # 3. They stop at 'ended', and exactly one end-of-run refresh follows its answer.
    assert k is not None, (P, r.outcomes)
    assert P[k + 1:] == [] and all(s.at <= P[k].at for s in P), (P[k], P)
    refreshes = [s for s in r.sends if s.kind == "end_refresh"]
    assert len(refreshes) == 1, r.sends
    assert refreshes[0].at >= P[k].at + 50, (refreshes[0], P[k])
    # 4. The background asks are where they are with no run.
    assert times(r, "ask") == times(r0, "ask") == [0, 10000, 20000, 30000]


def test_progress_failures_hide_and_switch(bun):
    from tests.acceptance.schedworld import (
        Answer,
        Event,
        SimRun,
        Trace,
        count_in,
        run_trace,
        times,
        without_run,
    )

    t = Trace(interval=10000, open_visible=True, length_ms=30000,
              events=(Event("hide", 16000), Event("show", 18000), Event("switch", 19500, project="q")),
              answers={("progress", 2): Answer(50, "failure"), ("progress", 3): Answer(50, "failure")},
              run=SimRun(admit_at=5000, end_at=40000, publish_delay=500, origin="found"))
    r = run_trace(t)
    r0 = run_trace(without_run(t))
    P = progress_sends(r)

    # 1. No back-off after a failed progress ask: the next follows one interval after its answer.
    assert len(P) >= 4, P
    assert P[2].at == P[1].at + 1050, P
    assert P[3].at == P[2].at + 1050, P
    # 2. Nothing while hidden; shown again with the run still known, one at once.
    assert count_in(r, 16000, 18000, ["progress"]) == 0, P
    assert [s.at for s in P].count(18000) == 1, P
    # 3. A switch to q stops the asks for the run it left.
    assert [s for s in P if s.at >= 19500] == [], P
    # 4. The background asks are where they are with no run.
    assert times(r, "ask") == times(r0, "ask") == [0, 10000, 20000]


def run_of(answer) -> str | None:
    """The run id a screen answer's run part names, None when it names none."""
    doc = answer.doc
    run = doc.get("run") if isinstance(doc, dict) else None
    return run.get("id") if isinstance(run, dict) and isinstance(run.get("id"), str) else None


def ok(answer) -> bool:
    return 200 <= answer.status < 300


def test_progress_read_during_held_ship(world):
    from dashcheck.cost import (
        EARLIER_RUN_ID,
        END_ALLOWANCE_S,
        REQUEST_TIME_BUDGET_S,
        RUN_HOLD_INDEX,
        SHIP_PROGRESS_INTERVAL_S,
        START_WINDOW_S,
    )
    from shipcheck.standin import Script
    from tests.acceptance.readworld import action, progress, ranked, screen, unit

    script = Script(issues=(), links=(), next_number=1, next_id=1, user={"login": "acc"}, push=True,
                    refuse={}, unanswered=frozenset(), hold=RUN_HOLD_INDEX)
    S = R = h = None
    pressed: dict[str, object] = {}
    presser: threading.Thread | None = None
    n_answers, o_answers, z_answers, polls = [], [], [], []
    e = None

    with unit(world, "rebuilt", script=script) as u:
        time.sleep(max(0.0, u.started_at + START_WINDOW_S - time.monotonic()))
        try:
            # The first project whose Ship press is admitted; the press waits on the held request.
            for p in ranked(u):
                world.standin.reset(script)
                box: dict[str, object] = {}

                def press(p=p, box=box) -> None:
                    box["a"] = action(u, "emit_tickets", p, {})

                thread = threading.Thread(target=press, daemon=True)
                thread.start()
                deadline = time.monotonic() + END_ALLOWANCE_S
                while time.monotonic() < deadline:
                    if "a" in box and not ok(box["a"]):
                        break
                    tick = time.monotonic()
                    # 1. The run is found by a whole read of the Ship screen.
                    s = screen(u, p, "ship", "whole")
                    if run_of(s) is not None:
                        R, h = run_of(s), s.doc.get("token")
                        break
                    if "a" in box:
                        break
                    time.sleep(max(0.0, tick + SHIP_PROGRESS_INTERVAL_S - time.monotonic()))
                if R is not None or ("a" in box and ok(box["a"])):
                    S, pressed, presser = p, box, thread
                    break
                thread.join(END_ALLOWANCE_S)

            assert S is not None, "no project of the acceptance copy admitted a Ship press"
            assert R is not None, f"no whole read of {S}'s Ship screen named the run"

            # 2. While the stand-in holds the run's request: the run's own, an earlier and no run id.
            deadline = time.monotonic() + END_ALLOWANCE_S
            while not world.standin.held() and time.monotonic() < deadline:
                time.sleep(0.05)
            assert world.standin.held(), "the stand-in never received the run's held request"
            for _ in range(5):
                tick = time.monotonic()
                n_answers.append(progress(u, S, R))
                o_answers.append(progress(u, S, EARLIER_RUN_ID))
                z_answers.append(progress(u, S, None))
                time.sleep(max(0.0, tick + SHIP_PROGRESS_INTERVAL_S - time.monotonic()))

            # 3. Released: polled to 'ended', then the end-of-run refresh holding the token seen.
            world.standin.release()
            deadline = time.monotonic() + END_ALLOWANCE_S
            while time.monotonic() < deadline:
                tick = time.monotonic()
                a = progress(u, S, R)
                polls.append(a)
                if isinstance(a.doc, dict) and a.doc.get("state") == "ended":
                    break
                time.sleep(max(0.0, tick + SHIP_PROGRESS_INTERVAL_S - time.monotonic()))
            assert polls and isinstance(polls[-1].doc, dict) and polls[-1].doc.get("state") == "ended", \
                f"run {R} on {S} never answered 'ended' within {END_ALLOWANCE_S} s: {polls[-1].body[:300]!r}"
            e = screen(u, S, "ship", "whole", held={"token": h, "parts": "whole"})
        finally:
            if world.standin.held():
                world.standin.release()
            if presser is not None:
                presser.join(END_ALLOWANCE_S)

    # 1. A project that can ship was admitted.
    assert "a" in pressed and ok(pressed["a"]), (S, pressed)
    # 2. Every progress read while GitHub held the request answered 200 within request_time_budget.
    late = [(what, a.status, a.round_trip_s, a.body[:200])
            for what, answers in (("n", n_answers), ("o", o_answers), ("z", z_answers)) for a in answers
            if a.status != 200 or a.round_trip_s > REQUEST_TIME_BUDGET_S]
    assert late == [], late
    states = [a.doc.get("state") if isinstance(a.doc, dict) else None for a in n_answers]
    assert all(state in ("running", "finishing") for state in states), states
    # 3. Every poll to 'ended' and the end-of-run refresh within request_time_budget.
    late = [(a.status, a.round_trip_s, a.body[:200]) for a in (*polls, e)
            if a.status != 200 or a.round_trip_s > REQUEST_TIME_BUDGET_S]
    assert late == [], late
    # 4. The refresh after 'ended' shows the outcome and no longer names the run.
    assert isinstance(e.doc, dict) and e.doc["status"] == "parts", e.body[:300]
    assert run_of(e) != R, (R, e.doc.get("run"))
