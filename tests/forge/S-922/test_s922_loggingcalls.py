"""S-922: tests.acceptance.loggingcalls, Harness recording extended with the contract history and the
store-only person actions on prepared stores.

Tests 1 to 3 are pure; tests 4 to 6 drive the running unit through logging_world (S-919). Every import of
the unit under test sits inside the test, so a missing module fails only the tests that use it.
"""

import os
from urllib.parse import quote

import pytest


def _files_under(folder):
    """{posix relpath: st_mtime_ns} of every regular file under folder."""
    out = {}
    for dirpath, _dirs, files in os.walk(folder):
        for name in files:
            full = os.path.join(dirpath, name)
            out[os.path.relpath(full, folder).replace(os.sep, "/")] = os.stat(full).st_mtime_ns
    return out


def _projects_dir(store):
    from unitcheck.launch import PROJECTS_SUBDIR

    return os.path.join(store, PROJECTS_SUBDIR)


def _state_names_project(result, project):
    """True when some relpath of the call's state has project as one of its folder segments."""
    return any(project in rel.split("/")[:-1] for rel, _digest in result.state)


def _one_action_case():
    """The first action case pressing CASE_PROJECT (not unknown_project), 'ok' preferred."""
    from actioncheck import CASE_PROJECT, case_project
    from tests.acceptance.loggingcalls import action_cases

    pressing = [c for c in action_cases() if case_project(c) == CASE_PROJECT]
    assert pressing, "no action case presses CASE_PROJECT"
    oks = [c for c in pressing if c.case == "ok"]
    return (oks or pressing)[0]


# ---- S-922#1 --------------------------------------------------------------------------------------


def test_contract_history_is_contract_history():
    """S-922#1: contract_history() is CONTRACT_HISTORY, passes confirm, len(CALLS) calls, each 'contract'."""
    from startcheck.judge import CALLS
    from tests.acceptance.loggingcalls import contract_history
    from unitcheck.independence import CONTRACT_HISTORY
    from unitcheck.runs import confirm

    h = contract_history()
    assert h is CONTRACT_HISTORY, "contract_history must return the independence check's object, not a copy"
    assert confirm(h) == ()
    assert len(h.calls) == len(CALLS)
    assert all(c.kind == "contract" for c in h.calls), [c.kind for c in h.calls]
    assert [(c.method, c.path) for c in h.calls] == [(m, p) for m, p, _ in CALLS]


# ---- S-922#2 --------------------------------------------------------------------------------------


def test_store_actions_and_action_cases():
    """S-922#2: action_cases() covers exactly STORE_ACTIONS, each reached, no Ship or rollback case."""
    from actioncheck import EMPTY_LOG_ACTIONS, cases
    from tests.acceptance.loggingcalls import STORE_ACTIONS, action_cases

    assert tuple(STORE_ACTIONS) == EMPTY_LOG_ACTIONS
    assert len(STORE_ACTIONS) == 6
    got = action_cases()
    assert isinstance(got, tuple)
    assert {c.action for c in got} == set(STORE_ACTIONS)
    for action in STORE_ACTIONS:
        assert any(c.action == action for c in got), f"{action} reached by no case"
    assert not [c for c in got if c.action in ("emit_tickets", "rollback_tickets")], "a Ship case was kept"
    # cases() members whose action is in STORE_ACTIONS, in cases() order: nothing dropped, nothing reordered
    assert got == tuple(c for c in cases() if c.action in STORE_ACTIONS)


# ---- S-922#3 --------------------------------------------------------------------------------------


def test_action_history_per_case():
    """S-922#3: action_history(case) holds one 'action' Call named case.action, project quoted in its path,
    no '{', and passes confirm."""
    from actioncheck import case_project
    from tests.acceptance.loggingcalls import action_cases, action_history
    from tests.acceptance.loggingworld import WORLD_SCRIPT, world_call
    from unitcheck.runs import confirm

    members = action_cases()
    assert members, "action_cases() is empty"
    for case in members:
        h = action_history(case)
        where = f"{case.action}/{case.case}"
        assert h.name == f"action-{case.action}-{case.case}", where
        assert h.script == WORLD_SCRIPT, where
        assert len(h.calls) == 1, where
        call = h.calls[0]
        assert call.kind == "action", where
        assert call.name == case.action, where
        assert quote(case_project(case), safe="") in call.path, (where, call.path)
        assert "{" not in call.path, (where, call.path)
        assert call == world_call(case.action, project=case_project(case), **case.body), where
        assert confirm(h) == (), (where, confirm(h))


# ---- S-922#4 --------------------------------------------------------------------------------------


def test_prepared_store_once(logging_world):
    """S-922#4: prepared_store holds projects/<CASE_PROJECT>, start_store stays empty, a second call returns
    the same path without preparing again."""
    from actioncheck import CASE_PROJECT
    from startcheck.variants import STORE
    from tests.acceptance.loggingcalls import prepared_store

    world = logging_world
    p = _one_action_case().store_prep
    path = prepared_store(world, p)
    assert os.path.normcase(os.path.abspath(path)) == os.path.normcase(
        os.path.abspath(os.path.join(world.scratch, f"prep-{p}", STORE)))
    project = os.path.join(_projects_dir(path), CASE_PROJECT)
    assert os.path.isdir(project), f"{project} was not prepared"
    before = _files_under(project)
    assert before, "the prepared project holds no files"
    assert os.listdir(_projects_dir(world.start_store)) == [], "start_store's projects folder was written"

    again = prepared_store(world, p)   # preparing twice would meet prepare's ValueError
    assert again == path
    assert _files_under(project) == before, "the second call prepared the store again"
    assert os.listdir(_projects_dir(world.start_store)) == []


# ---- S-922#5 --------------------------------------------------------------------------------------


@pytest.mark.parametrize("setting_args", [("present", {}), ("absent", {"condition": "absent"})],
                         ids=["present", "absent"])
def test_run_from_prepared_store(logging_world, setting_args):
    """S-922#5: an action history run on the running unit from its prepared store, under present and absent,
    gives digest_ok, one answered CallResult and a state holding CASE_PROJECT's files."""
    from actioncheck import CASE_PROJECT
    from tests.acceptance.loggingcalls import action_history, prepared_store, run_from
    from unitcheck.runs import RunSetting

    world = logging_world
    case = _one_action_case()
    h = action_history(case)
    label, extra = setting_args
    setting = RunSetting(label, **extra)
    r = run_from(world, h, "running", prepared_store(world, case.store_prep), setting)
    assert r.not_driven == (), r.not_driven
    assert r.digest_ok
    assert r.unit == "running"
    assert r.setting == setting
    assert len(r.calls) == 1
    assert r.calls[0].status is not None, f"{case.action}/{case.case} unanswered under {label}"
    assert _state_names_project(r.calls[0], CASE_PROJECT), (
        f"the run's state holds no file of {CASE_PROJECT}: {r.calls[0].state}")


def test_run_from_start_store_copies_start_store(logging_world):
    """S-922#5: the same history from world.start_store gives a state holding none of CASE_PROJECT's files."""
    from actioncheck import CASE_PROJECT
    from tests.acceptance.loggingcalls import action_history, run_from

    world = logging_world
    r = run_from(world, action_history(_one_action_case()), "running", world.start_store)
    assert r.not_driven == (), r.not_driven
    assert r.digest_ok
    assert len(r.calls) == 1
    assert r.calls[0].status is not None
    assert not _state_names_project(r.calls[0], CASE_PROJECT), (
        f"start_store run holds {CASE_PROJECT}'s files: {r.calls[0].state}")


# ---- S-922#6 --------------------------------------------------------------------------------------


def test_contract_history_answered(logging_world):
    """S-922#6: run_from(world, contract_history(), 'running', world.start_store) answers every call."""
    from startcheck.judge import CALLS
    from tests.acceptance.loggingcalls import contract_history, run_from

    world = logging_world
    r = run_from(world, contract_history(), "running", world.start_store)
    assert r.not_driven == (), r.not_driven
    assert r.digest_ok
    assert len(r.calls) == len(CALLS)
    unanswered = [CALLS[c.index][:2] for c in r.calls if c.status is None]
    assert unanswered == [], f"contract calls unanswered: {unanswered}"
