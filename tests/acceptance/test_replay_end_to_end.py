"""End to end: the replay check over the acceptance copy, its start store and its histories (T-504).

The replay check runs over the staged acceptance store with the running and the rebuilt install, the reads at
every read point left to project_reads; it must pass and hand off a start store that is the copy less exactly
the replayed projects, the log kept, and histories every one of which confirms. Every other project is reported
as history incomplete. The basename is unique under tests/ (tests/unitcheck/test_replay_check.py is the replay
module's unit test). The modules under test are imported inside the test, so while they are absent only this
test fails.
"""

import os
from pathlib import Path


def files(root):
    """Every file under root by its relative path, with its bytes."""
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def test_replay_end_to_end(acceptance_inputs, tmp_path):
    from mu_spec.codec import log_path, record_path
    from startcheck.ownenv import own_env as launch_env
    from unitcheck.invariants import stored_projects
    from unitcheck.replay import INCOMPLETE, NO_PROJECT, classify, read_lines, run
    from unitcheck.runs import confirm

    from mu_spec.outside import PROJECTS_SUBDIR
    from startcheck.runner import UnitCommand

    inputs = acceptance_inputs
    before = files(Path(inputs.pristine_projects))
    running = UnitCommand("running", inputs.running_install)
    rebuilt = UnitCommand("rebuilt", inputs.rebuilt_install)
    check_root = tmp_path / "check"
    check_root.mkdir()
    work = tmp_path / "work"
    work.mkdir()
    own_env = launch_env()

    report, out = run(running, rebuilt, str(check_root), inputs.staged_store, inputs.pristine_prompts, own_env,
                      work=str(work))

    assert report.passed, report
    assert tuple(report.failures) == (), report.failures
    assert tuple(report.outbound) == (), report.outbound
    assert out is not None

    c = classify(read_lines(inputs.staged_store), stored_projects(inputs.staged_store))
    assert set(report.replayed) == set(c.replayed), (sorted(report.replayed), c.replayed)
    assert set(report.stored_state) == set(c.stored_state), (sorted(report.stored_state), c.stored_state)
    for p, n in report.stored_state.items():
        print(f"{p}: {INCOMPLETE} ({n} lines not sent)")

    assert [h.name for h in out.histories] == list(c.replayed) + [NO_PROJECT], [h.name for h in out.histories]
    for h in out.histories:
        assert confirm(h) == (), (h.name, confirm(h))

    # The start store: the staged copy less exactly the replayed projects, the log and the rest byte for byte.
    start = Path(out.start_store) / PROJECTS_SUBDIR
    staged = Path(inputs.staged_store) / PROJECTS_SUBDIR
    for p in c.replayed:
        assert not record_path(start, p).parent.exists(), p
    for p in c.stored_state:
        folder = record_path(staged, p).parent
        if folder.exists():
            assert files(record_path(start, p).parent) == files(folder), p
    assert log_path(start).read_bytes() == log_path(staged).read_bytes()

    # The pristine copy the staged store was taken from is unchanged.
    assert files(Path(inputs.pristine_projects)) == before

    for p, tally in report.replayed.items():
        if tally.ambiguous:
            print(f"{p}: ambiguous rebuilt positions {tuple(tally.ambiguous)}")
    print(f"uncovered: {report.uncovered}")
    print(f"start store: {os.path.normpath(out.start_store)}")
