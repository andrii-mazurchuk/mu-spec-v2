"""S-902: tests.acceptance.actionsimworld, Harness action_sim (S-917).

Each run_actions hands the driver (dashboard/check/actiontrace.ts, S-916) one ActionTrace and reads one
ActionRun. Rows read here: statuses (at, press index, status, reason), controls (at, project, action,
available), actions (at, press index, path), reads (at, seq, kind), deliveries (at, type, project).
Modules are imported inside each test, so a missing one fails the tests that use it, never skips them.
"""

import os
import subprocess
import sys
import textwrap

import pytest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
ACTION_DEADLINE_MS = 7000   # S-765: NODE_TIMEOUT_MS 5000 + ACTION_MARGIN_MS 2000


@pytest.fixture(scope="session")
def bun():
    """bun PINNED_BUN on PATH, through the harness's own never-skip check."""
    from tests.acceptance import actionsimworld

    actionsimworld.bun_ready()


def _statuses(r, i):
    return [(at, s) for (at, rid, s, _) in r.statuses if rid == i]


def _controls(r, project, action):
    return [(at, ok) for (at, p, a, ok) in r.controls if (p, a) == (project, action)]


def test_confirmed_press_sends_once_and_reads_once_after(bun):
    """S-917#1: one set_repo press at 100, confirmed: one action, waiting then done, one confirmation, one after_action read."""
    from tests.acceptance.actionsimworld import ActionRun, ActionTrace, Press, run_actions

    t = ActionTrace(interval=10000, open_visible=True, length_ms=3000, presses=(Press(100, "set_repo"),))
    r = run_actions(t)
    assert isinstance(r, ActionRun)

    # One action request, sent at the press, for press 0, on a relative path (no leading '/').
    assert [(at, i) for (at, i, _) in r.actions] == [(100, 0)], r.actions
    path = r.actions[0][2]
    assert isinstance(path, str) and path and not path.startswith("/"), path
    assert r.ignored == (), r.ignored
    # No outcome given: Outcome('confirmed') with its default delay 50, so done at 150, never failed.
    assert _statuses(r, 0) == [(100, "waiting"), (150, "done")], r.statuses
    assert all(reason is None for (_, i, _, reason) in r.statuses if i == 0), r.statuses
    # action_confirmed handed to the scheduler exactly once, for project p, at the confirmation.
    confirmed = [(at, p) for (at, kind, p) in r.deliveries if kind == "action_confirmed"]
    assert confirmed == [(150, "p")], r.deliveries
    # One read because of the confirmation, sent at it; a wiring delivering no confirmation sends none.
    after = [(at, k) for (at, _, k) in r.reads if k == "after_action"]
    assert after == [(150, "after_action")], r.reads
    # The open ask is still read (open visible), so reads are the scheduler's, not only the action's.
    assert [at for (at, _, k) in r.reads if k == "ask"] == [0], r.reads
    # The control is unavailable while waiting and available once done.
    ctl = _controls(r, "p", "set_repo")
    assert ctl and ctl[0] == (100, False), ctl
    assert ctl[-1] == (150, True), ctl


def test_second_press_from_other_screen_is_ignored(bun):
    """S-917#2: cut_units at 100 from 'order' gave_up after 5900, again at 1100 from 'ship': one action, ignored (1,)."""
    from tests.acceptance.actionsimworld import ActionTrace, Outcome, Press, run_actions

    t = ActionTrace(interval=10000, open_visible=True, length_ms=8000,
                    presses=(Press(100, "cut_units", screen="order"), Press(1100, "cut_units", screen="ship")),
                    outcomes={0: Outcome("gave_up", delay=5900)})
    r = run_actions(t)

    # A tracker keyed by screen would send the second press too.
    assert [(at, i) for (at, i, _) in r.actions] == [(100, 0)], r.actions
    assert r.ignored == (1,), r.ignored
    # The ignored press makes no record; the first goes unknown at its send plus 5900.
    assert _statuses(r, 1) == [], r.statuses
    assert _statuses(r, 0) == [(100, "waiting"), (6000, "nc_unavailable")], r.statuses
    # No confirmation, so no read because of the action.
    assert [rd for rd in r.reads if rd[2] == "after_action"] == [], r.reads
    assert [d for d in r.deliveries if d[1] == "action_confirmed"] == [], r.deliveries
    # The one key stays unavailable throughout.
    ctl = _controls(r, "p", "cut_units")
    assert ctl and all(ok is False for (_, ok) in ctl), ctl


def test_unknown_press_released_then_settled_by_judged_asks(bun):
    """S-917#3: set_repo at 100 gave_up after 5900; ('ask',2) shows () releases it, ('ask',3) shows (0,) settles it."""
    from tests.acceptance.actionsimworld import ActionTrace, Outcome, Press, StateAnswer, run_actions

    t = ActionTrace(interval=10000, open_visible=True, length_ms=22000,
                    presses=(Press(100, "set_repo"),),
                    outcomes={0: Outcome("gave_up", delay=5900)},
                    answers={("ask", 2): StateAnswer(shows=()), ("ask", 3): StateAnswer(shows=(0,))})
    r = run_actions(t)

    asks = [at for (at, _, k) in r.reads if k == "ask"]
    assert asks[:3] == [0, 10000, 20000], r.reads
    # Unknown at 6000; ask 2 (sent 10000, answered 10050) releases; ask 3 (answered 20050) settles.
    assert _statuses(r, 0) == [(100, "waiting"), (6000, "nc_unavailable"),
                               (10050, "nc_available"), (20050, "done")], r.statuses
    assert [st for st in r.statuses if st[2] == "failed"] == [], r.statuses
    assert [(at, i) for (at, i, _) in r.actions] == [(100, 0)], r.actions
    # Unavailable from the press until ask 2 arrives; one releasing at the give-up (6000) fails here.
    ctl = _controls(r, "p", "set_repo")
    held = [(at, ok) for (at, ok) in ctl if 100 <= at < 10050]
    assert held and held[0][0] == 100, ctl
    assert all(ok is False for (_, ok) in held), held
    assert any(at == 6000 for (at, _) in held), ctl
    released = [ok for (at, ok) in ctl if at == 10050]
    assert released and released[-1] is True, ctl
    assert all(ok is True for (at, ok) in ctl if at >= 10050), ctl


def test_deadline_outcome_turns_unknown_at_send_plus_deadline(bun):
    """S-917#4: a set_repo press at 100 with outcome deadline turns nc_unavailable at 100 + ACTION_DEADLINE_MS exactly."""
    from tests.acceptance.actionsimworld import ActionTrace, Outcome, Press, run_actions

    t = ActionTrace(interval=10000, open_visible=True, length_ms=9000,
                    presses=(Press(100, "set_repo"),),
                    outcomes={0: Outcome("deadline")})
    r = run_actions(t)
    # A wiring with no deadline timer leaves it waiting; one using the outcome delay turns it at 150.
    assert _statuses(r, 0) == [(100, "waiting"), (100 + ACTION_DEADLINE_MS, "nc_unavailable")], r.statuses
    ctl = _controls(r, "p", "set_repo")
    assert ctl and all(ok is False for (_, ok) in ctl), ctl


def test_delay_not_below_deadline_raises_trace_error(bun):
    """S-917#4: an outcome delay of ACTION_DEADLINE_MS is refused by the driver; run_actions raises TraceError, one line."""
    from tests.acceptance.actionsimworld import ActionTrace, Outcome, Press, TraceError, run_actions

    t = ActionTrace(interval=10000, open_visible=True, length_ms=9000,
                    presses=(Press(100, "set_repo"),),
                    outcomes={0: Outcome("gave_up", delay=ACTION_DEADLINE_MS)})
    with pytest.raises(TraceError) as info:
        run_actions(t)
    message = str(info.value).strip()
    assert "delay_not_below_deadline" in message, message
    assert "\n" not in message, message


def test_bun_hidden_from_path_fails_naming_bun_never_skips(tmp_path):
    """S-917#5: with bun hidden from PATH, the session fixture's bun_ready fails naming 'bun', never skips."""
    script = textwrap.dedent(
        """
        import sys
        from tests.acceptance import actionsimworld
        try:
            actionsimworld.bun_ready()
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
