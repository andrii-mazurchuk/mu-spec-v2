"""S-916: dashboard/check/actiontrace.ts, the action_sim driver, run through Harness action_sim.

The driver is exercised the way the acceptance tests drive it: tests.acceptance.actionsimworld
(S-917) hands it one ActionTrace and reads one ActionRun. Rows read here, as those tests read them:
statuses (at, id, status, reason), controls (at, project, action, available), actions (at, id, body),
reads (at, seq, kind). A refused trace makes run_actions raise with the driver's one stderr line.
Modules are imported inside each test, so a missing one fails, never skips.
"""

import pytest

REFUSED = ("two_presses_one_key", "screen_not_offered", "delay_not_below_deadline")


@pytest.fixture(scope="session")
def acceptance_inputs():
    """Nothing: action_sim needs no install and no store."""
    return


@pytest.fixture(scope="session")
def bun():
    """bun PINNED_BUN on PATH, through the harness's own never-skip check."""
    from tests.acceptance import actionsimworld

    actionsimworld.bun_ready()


def _statuses(r, i):
    return [(at, s) for (at, rid, s, _) in r.statuses if rid == i]


def _refusal(trace, name):
    """run_actions on a refused trace fails, its message naming exactly the one REFUSED member."""
    from tests.acceptance.actionsimworld import run_actions

    with pytest.raises(Exception) as info:
        run_actions(trace)
    assert not isinstance(info.value, (ImportError, AttributeError, TypeError)), info.value
    msg = str(info.value)
    assert name in msg, msg
    others = [n for n in REFUSED if n != name and n in msg]
    assert others == [], msg
    assert "\n" not in msg.strip(), msg


@pytest.mark.parametrize("cls", ["dropped", "foreign"])
def test_unknown_takes_effect_at_send_plus_delay(bun, cls):
    """S-916#1: set_repo pressed at 100, Outcome(cls, 5900) turns nc_unavailable at 6000 exactly."""
    from tests.acceptance.actionsimworld import ActionTrace, Outcome, Press, run_actions

    t = ActionTrace(interval=10000, open_visible=True, length_ms=9000,
                    presses=(Press(100, "set_repo"),),
                    outcomes={0: Outcome(cls, delay=5900)})
    r = run_actions(t)

    # A driver applying the outcome at the send would show nc_unavailable at 100.
    assert _statuses(r, 0) == [(100, "waiting"), (6000, "nc_unavailable")], r.statuses
    assert [at for (at, _, _) in r.actions] == [100], r.actions
    # Unavailable from the press to the end of the trace: no answer released it.
    ctl = [(at, ok) for (at, p, a, ok) in r.controls if (p, a) == ("p", "set_repo")]
    assert ctl and all(ok is False for (_, ok) in ctl), ctl


def test_delay_at_deadline_is_refused(bun):
    """S-916#2: Outcome('gave_up', 7000) exits 1 naming delay_not_below_deadline."""
    from tests.acceptance.actionsimworld import ActionTrace, Outcome, Press

    t = ActionTrace(interval=10000, open_visible=True, length_ms=9000,
                    presses=(Press(100, "set_repo"),),
                    outcomes={0: Outcome("gave_up", delay=7000)})
    _refusal(t, "delay_not_below_deadline")


def test_delay_below_deadline_is_run(bun):
    """S-916#2: Outcome('gave_up', 6999) is run: unknown at its send plus 6999, before the abort at 7100."""
    from tests.acceptance.actionsimworld import ActionTrace, Outcome, Press, run_actions

    t = ActionTrace(interval=10000, open_visible=True, length_ms=9000,
                    presses=(Press(100, "set_repo"),),
                    outcomes={0: Outcome("gave_up", delay=6999)})
    r = run_actions(t)
    assert _statuses(r, 0) == [(100, "waiting"), (7099, "nc_unavailable")], r.statuses


def test_ask_answered_after_4000_settles_unknown(bun):
    """S-916#3: after an unknown set_repo, ('ask', 2) of delay 4000 showing press 0 settles it done at send + 4000."""
    from tests.acceptance.actionsimworld import ActionTrace, Outcome, Press, StateAnswer, run_actions

    t = ActionTrace(interval=10000, open_visible=True, length_ms=16000,
                    presses=(Press(100, "set_repo"),),
                    outcomes={0: Outcome("dropped", delay=2000)},
                    answers={("ask", 2): StateAnswer(delay=4000, fields=True, shows=(0,))})
    r = run_actions(t)

    asks = [at for (at, _, k) in r.reads if k == "ask"]
    assert len(asks) >= 2, r.reads
    ask2 = asks[1]
    assert ask2 > 2100, r.reads
    assert ask2 + 4000 <= 16000, r.reads
    # A page aborting the ask before 4000 never settles it; one applying it at the send settles it early.
    assert _statuses(r, 0) == [(100, "waiting"), (2100, "nc_unavailable"), (ask2 + 4000, "done")], r.statuses
    assert [st for st in r.statuses if st[2] == "failed"] == [], r.statuses


def test_cut_units_from_other_offered_screen_is_sent(bun):
    """S-916#4: a cut_units press with screen 'order' while 'ship' is shown is sent."""
    from tests.acceptance.actionsimworld import ActionTrace, Outcome, Press, run_actions

    t = ActionTrace(interval=10000, open_visible=True, length_ms=3000,
                    presses=(Press(100, "cut_units", screen="order"),),
                    outcomes={0: Outcome("confirmed", delay=500)})
    r = run_actions(t)
    assert [(at, i) for (at, i, _) in r.actions] == [(100, 0)], r.actions
    assert _statuses(r, 0) == [(100, "waiting"), (600, "done")], r.statuses


def test_cut_units_from_unoffered_screen_is_refused(bun):
    """S-916#4: a cut_units press with screen 'queues' exits 1 naming screen_not_offered."""
    from tests.acceptance.actionsimworld import ActionTrace, Outcome, Press

    t = ActionTrace(interval=10000, open_visible=True, length_ms=3000,
                    presses=(Press(100, "cut_units", screen="queues"),),
                    outcomes={0: Outcome("confirmed", delay=500)})
    _refusal(t, "screen_not_offered")


def test_controls_reported_after_switches(bun):
    """S-916#5: set_repo pressed at 100, switches to 'q' at 1000 and back at 1300: a ('p','set_repo') entry at each."""
    from tests.acceptance.actionsimworld import ActionTrace, Outcome, Press, SimEvent, run_actions

    t = ActionTrace(interval=10000, open_visible=True, length_ms=3000,
                    presses=(Press(100, "set_repo"),),
                    outcomes={0: Outcome("dropped", delay=5900)},
                    events=(SimEvent("switch", 1000, project="q", view="ship"),
                            SimEvent("switch", 1300, project="p", view="ship")))
    r = run_actions(t)

    entries = [(at, ok) for (at, p, a, ok) in r.controls if (p, a) == ("p", "set_repo")]
    ats = {at for (at, _) in entries}
    # A driver reporting controls only on outcomes lacks the 1000 and 1300 entries.
    for at in (100, 1000, 1300):
        assert at in ats, entries
    # The press still waits through both switches: unavailable at each.
    assert all(ok is False for (at, ok) in entries if at in (100, 1000, 1300)), entries
    # A key with no record has no entry: only ('p', 'set_repo') was ever pressed.
    assert {(p, a) for (_, p, a, _) in r.controls} == {("p", "set_repo")}, r.controls
    # Nothing is reported before the press: no key held a record.
    assert [c for c in r.controls if c[0] < 100] == [], r.controls
