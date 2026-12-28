"""An action whose outcome is unknown shows 'not confirmed' until a judged answer carries its effect (B-80).

action_unknown through two harnesses. action_sim (S-917) runs the page's action wiring, tracker and
scheduler over one scripted trace: T-1008 has answers to a read sent before the press, a spine-only
answer, an effect-less judged answer and an effect-carrying one arrive after a dropped press; T-1009 has
two unknown set_repo presses with different values, each settled only by an answer showing its own.
dashboard_actions (S-905) presses set_repo on the served page behind the forwarding stand-in, the node
giving up after the unit commits or the connection dropping (T-1010).

The harness modules are imported inside the tests and fixtures, so while one is not yet written it fails
the tests that need it, and fails them, never skips them.
"""

import importlib
import itertools
import json
import time

import pytest

ACTIONSIMWORLD = "tests.acceptance.actionsimworld"
ACTIONPAGEWORLD = "tests.acceptance.actionpageworld"
READWORLD = "tests.acceptance.readworld"
BROWSERWORLD = "tests.acceptance.browserworld"
SAMPLE_S = 0.1
ASK_INTERVAL_S = 10.0
NEVER_TEXTS = ("not applied", "Nothing was written.")


@pytest.fixture(scope="session")
def acceptance_inputs(request):
    """S-508's acceptance_inputs itself, set up only once the served-page harness imports.

    action_sim needs no install and no store; the conftest fixture is autouse, so without this a test
    would fail on a missing acceptance input instead of on the absent harness module.
    """
    try:
        importlib.import_module(ACTIONPAGEWORLD)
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


@pytest.fixture(scope="session")
def bun():
    """bun PINNED_BUN on PATH, through the harness's own never-skip check."""
    importlib.import_module(ACTIONSIMWORLD).bun_ready()


@pytest.fixture
def world(request):
    return harness_fixture(request, READWORLD, "read_world")


@pytest.fixture
def chromium(request):
    return harness_fixture(request, BROWSERWORLD, "browser")


def string_values(doc) -> list[str]:
    """Every string value a JSON document holds, nested ones included."""
    if isinstance(doc, str):
        return [doc]
    if isinstance(doc, dict):
        return [s for v in doc.values() for s in string_values(v)]
    if isinstance(doc, list):
        return [s for v in doc for s in string_values(v)]
    return []


# ---------- action_sim ----------


def test_only_judged_answers_settle_or_release(bun):
    from tests.acceptance.actionsimworld import (
        ActionTrace,
        Outcome,
        Press,
        StateAnswer,
        run_actions,
    )

    t = ActionTrace(interval=10000, open_visible=True, length_ms=42000,
                    presses=(Press(10500, "set_repo"),),
                    outcomes={0: Outcome("dropped", delay=2000)},
                    answers={("ask", 2): StateAnswer(delay=4000, shows=(0,)),
                             ("ask", 3): StateAnswer(fields=False, shows=(0,)),
                             ("ask", 4): StateAnswer(shows=()),
                             ("ask", 5): StateAnswer(shows=(0,))})
    r = run_actions(t)

    # 1. Ask 2 (sent before the press) and ask 3 (the spine alone) settle nothing; ask 4 releases, ask 5 settles.
    assert [(at, s) for (at, i, s, _) in r.statuses if i == 0] == [
        (10500, "waiting"), (12500, "nc_unavailable"), (30050, "nc_available"), (40050, "done")], r.statuses
    assert [st for st in r.statuses if st[2] == "failed"] == [], r.statuses
    # 2. The control stays unavailable from the press until ask 4 answers, then is available.
    controls = [(at, ok) for (at, project, action, ok) in r.controls if (project, action) == ("p", "set_repo")]
    held = [(at, ok) for (at, ok) in controls if 10500 <= at < 30050]
    assert held, controls
    assert all(ok is False for (_, ok) in held), held
    released = [ok for (at, ok) in controls if at == 30050]
    assert released and released[-1] is True, controls
    # 3. One action request, and no read because of the action.
    assert len(r.actions) == 1, r.actions
    assert [rd for rd in r.reads if rd[2] == "after_action"] == [], r.reads


def test_displaced_press_settles_from_its_own_value(bun):
    from tests.acceptance.actionsimworld import (
        ActionTrace,
        Outcome,
        Press,
        StateAnswer,
        run_actions,
    )

    t = ActionTrace(interval=10000, open_visible=True, length_ms=32000,
                    presses=(Press(100, "set_repo", target=0), Press(11000, "set_repo", target=1)),
                    outcomes={0: Outcome("gave_up", delay=5900), 1: Outcome("gave_up", delay=5900)},
                    answers={("ask", 2): StateAnswer(shows=()),
                             ("ask", 3): StateAnswer(shows=(0,)),
                             ("ask", 4): StateAnswer(shows=(1,))})
    r = run_actions(t)

    # 1. Press 0, displaced by press 1, still settles from ask 3, which shows its own value.
    assert [(at, s) for (at, i, s, _) in r.statuses if i == 0] == [
        (100, "waiting"), (6000, "nc_unavailable"), (10050, "nc_available"), (20050, "done")], r.statuses
    # 2. Press 1 is released by ask 3 (press 0's value) and settles only from ask 4 (its own).
    assert [(at, s) for (at, i, s, _) in r.statuses if i == 1] == [
        (11000, "waiting"), (16900, "nc_unavailable"), (20050, "nc_available"), (30050, "done")], r.statuses
    # 3. One action request per press, and no read because of either.
    assert [i for (_, i, _) in r.actions] == [0, 1], r.actions
    assert [rd for rd in r.reads if rd[2] == "after_action"] == [], r.reads


# ---------- dashboard_actions ----------


@pytest.mark.parametrize("mode", ["commit_give_up", "drop"])
def test_served_page_unknown_outcome(world, chromium, mode):
    from actioncheck import cases
    from dashcheck.forward import NODE_GIVE_UP
    from mu_spec.dash.settle import NODE_TIMEOUT_S
    from tests.acceptance.actionpageworld import SETTLE_TIMEOUT_S, action_page

    c = next(c for c in cases() if c.action == "set_repo" and c.case == "ok")
    samples = []
    with action_page(world, chromium, c.store_prep, "ship") as ap:
        ap.standin.set_mode("set_repo", mode)
        t0 = ap.press("set_repo")
        deadline = t0 + NODE_TIMEOUT_S + 2 * ASK_INTERVAL_S + SETTLE_TIMEOUT_S
        while True:
            at = time.monotonic()
            sample = (at, ap.action_status("set_repo"), ap.outcome_texts("set_repo"),
                      ap.control_available("set_repo"))
            samples.append(sample)
            if (sample[1][0] == "done") if mode == "commit_give_up" else sample[3]:
                break
            if at > deadline:
                pytest.fail(f"{mode}: the press never ended as expected: {samples[-5:]}")
            time.sleep(SAMPLE_S)
        received = ap.received("set_repo")
        actions = ap.requests("action")
        screens = ap.requests("screen")

    assert len(actions) == 1, actions
    fa = actions[0]
    tu = fa.answered_at if mode == "commit_give_up" else fa.at
    assert tu is not None, fa
    te = samples[-1][0]
    statuses = [(at, st[0]) for (at, st, _, _) in samples]

    # 1. The page sent the action once.
    assert received == 1, received
    # 2. 'not confirmed' shown, never failed, never done before the node's answer, never the node's words.
    assert any(s == "not confirmed" for (_, s) in statuses), statuses
    assert [(at, s) for (at, s) in statuses if s == "failed"] == [], samples
    assert [(at, s) for (at, s) in statuses if s == "done" and at < tu] == [], (tu, samples)
    forbidden = NEVER_TEXTS + tuple(string_values(json.loads(NODE_GIVE_UP[1])))
    shown = {text for (_, st, texts, _) in samples for text in (st[1], *texts)}
    said = [(text, f) for text in shown for f in forbidden if f in text]
    assert said == [], said
    later = [s for s in screens if s.view == "ship" and s.at > tu
             and s.answered_at is not None and s.answered_at <= te]
    if mode == "commit_give_up":
        # 3. The unit committed; a judged ship read sent after the give-up settled it, in the normal rhythm.
        assert fa.unit_answer is not None, fa
        assert later, (tu, te, screens)
        after = sorted(s.at for s in screens if s.at > tu)
        gaps = [b - a for a, b in itertools.pairwise(after) if b - a < ASK_INTERVAL_S - 0.5]
        assert gaps == [], (after, gaps)
    else:
        # 4. Never relayed; the control is back while the press still shows 'not confirmed'.
        assert fa.relayed_at is None, fa
        assert samples[-1][1][0] == "not confirmed" and samples[-1][3] is True, samples[-1]
        assert later, (tu, te, screens)
