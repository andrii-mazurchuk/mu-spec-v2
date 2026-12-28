"""One press sends at most one action: a control is unavailable while its action waits (B-38).

one_press_one_action through the action_sim harness (S-917): each test scripts one trace of presses,
outcomes and state answers against the page's own action wiring, tracker and scheduler under a
simulated clock. T-1006 presses repeatedly from both screens offering the action and across a project
switch while the action waits; T-1007 makes the outcome unknown and presses before and after the
control is released. No unit, store, browser or network is started.

The harness module is imported inside the tests and the fixture, so while it is not yet written it fails
the tests that need it, and fails them, never skips them.
"""

import importlib

import pytest

ACTIONSIMWORLD = "tests.acceptance.actionsimworld"

# (CONTROL_VIEWS[a][0], CONTROL_VIEWS[a][-1]) as dashboard/src/effects.ts holds them.
SCREENS = {
    "ratify": ("queues", "queues"),
    "cut_units": ("order", "ship"),
    "set_repo": ("ship", "ship"),
}


@pytest.fixture(scope="session")
def acceptance_inputs():
    """Nothing: action_sim needs no install and no store, so the conftest's autouse staging is not run."""
    return


@pytest.fixture(scope="session")
def bun():
    """bun PINNED_BUN on PATH, through the harness's own never-skip check."""
    importlib.import_module(ACTIONSIMWORLD).bun_ready()


def _controls(r, action):
    return [(at, avail) for at, project, a, avail in r.controls if project == "p" and a == action]


@pytest.mark.parametrize("a", ["ratify", "cut_units", "set_repo"])
def test_repeated_presses_send_one_action_while_waiting(bun, a):
    from tests.acceptance.actionsimworld import (
        ActionTrace,
        Outcome,
        Press,
        SimEvent,
        run_actions,
    )

    v0, v1 = SCREENS[a]
    t = ActionTrace(interval=10000, open_visible=True, length_ms=6000,
                    presses=(Press(100, a, screen=v0), Press(600, a, screen=v1),
                             Press(1600, a, screen=v1), Press(4000, a, screen=v0)),
                    outcomes={0: Outcome("confirmed", delay=2500)},
                    events=(SimEvent("switch", 900, project="q", view="spine"),
                            SimEvent("switch", 1300, project="p", view=v1)))
    r = run_actions(t)

    # 1. Press 0 and, once it is done, press 3 send; presses 1 and 2 inside its wait send nothing.
    assert [i for (_, i, _) in r.actions] == [0, 3], r.actions
    assert [at for (at, _, _) in r.actions] == [100, 4000], r.actions
    assert r.ignored == (1, 2), r.ignored
    # 2. Unavailable throughout the wait, back on the screen after the switch included.
    controls = _controls(r, a)
    waiting = [(at, avail) for at, avail in controls if 100 <= at < 2600]
    assert all(not avail for _, avail in waiting), waiting
    assert (1300, "p", a, False) in r.controls, r.controls
    # 3. Available again before press 3.
    before = [avail for at, avail in controls if at < 4000]
    assert before and before[-1] is True, controls
    # 4. Press 0 waits, then is done at its confirmation.
    assert [(at, s) for (at, i, s, _) in r.statuses if i == 0] == [(100, "waiting"), (2600, "done")], r.statuses


@pytest.mark.parametrize("cls", ["gave_up", "dropped", "foreign"])
def test_unknown_outcome_sends_nothing_until_released(bun, cls):
    from tests.acceptance.actionsimworld import ActionTrace, Outcome, Press, run_actions

    t = ActionTrace(interval=10000, open_visible=True, length_ms=15000,
                    presses=(Press(100, "set_repo"), Press(7000, "set_repo"),
                             Press(12000, "set_repo", target=1)),
                    outcomes={0: Outcome(cls, delay=5900)})
    r = run_actions(t)

    # 1. Press 0 is never resent; press 1 while unavailable sends nothing; press 2 after release sends one.
    assert [(at, i) for (at, i, _) in r.actions] == [(100, 0), (12000, 2)], r.actions
    assert r.actions[0][2] == r.actions[1][2], r.actions
    assert r.ignored == (1,), r.ignored
    # 2. Unknown at 6000, released by ('ask', 2)'s answer at 10050, never failed.
    assert [(at, s) for (at, i, s, _) in r.statuses if i == 0] == [
        (100, "waiting"), (6000, "nc_unavailable"), (10050, "nc_available")], r.statuses
    # 3. Unavailable until that answer, available again before press 2.
    controls = _controls(r, "set_repo")
    held = [(at, avail) for at, avail in controls if 100 <= at < 10050]
    assert all(not avail for _, avail in held), held
    before = [avail for at, avail in controls if at < 12000]
    assert before and before[-1] is True, controls
    # 4. The unknown brings no read; only press 2's confirmation brings one.
    assert [at for (at, _, k) in r.reads if k == "after_action"] == [12050], r.reads
