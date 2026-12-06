"""End to end: the invariants check over the acceptance copy forms every attempt somewhere and passes (T-676).

The check runs the running and the rebuilt install over the staged acceptance store, the same staged copy and
prompts the replay check takes, its facts read from the five declared sources and the bracket reads left to
project_reads (read_calls None); it must form every attempt on some project and pass. The basename is unique under tests/ (tests/unitcheck/test_invariants_check.py is the
invariants module's unit test). The modules under test are imported inside the test, so while they are absent
only this test fails.
"""

from pathlib import Path


def files(root):
    """Every file under root by its relative path, with its bytes."""
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def test_invariants_end_to_end(acceptance_inputs, tmp_path):
    from unitcheck.invariants import NO_ATTEMPT_RULES, run, stored_projects

    from startcheck.ownenv import own_env as launch_env
    from startcheck.runner import UnitCommand

    inputs = acceptance_inputs
    before = files(Path(inputs.pristine_projects))
    running = UnitCommand("running", inputs.running_install)
    rebuilt = UnitCommand("rebuilt", inputs.rebuilt_install)
    check_root = tmp_path / "check"
    check_root.mkdir()
    own_env = launch_env()

    report = run(running, rebuilt, str(check_root), inputs.staged_store, inputs.pristine_prompts, own_env)

    for a in report.attempts:
        if a.call is None:
            print(f"{a.project}: {a.attempt} ({a.rule}) not formed: {a.why_not}")
    for v in report.verdicts:
        if v.after_landed:
            print(f"{v.project}: {v.attempt} ({v.rule}) judged after an earlier attempt landed")
    assert report.unformed == (), report.unformed
    assert report.outbound == (), report.outbound
    faulted = [(v.project, v.attempt, v.faults) for v in report.verdicts if v.faults != ()]
    assert faulted == [], faulted
    assert report.no_attempt == NO_ATTEMPT_RULES, report.no_attempt
    assert report.passed, report

    projects = stored_projects(inputs.staged_store)
    assert projects, "the staged store holds no project"
    assert {a.project for a in report.attempts} == set(projects), (sorted({a.project for a in report.attempts}),
                                                                   projects)

    # The pristine copy the staged store was taken from is unchanged.
    assert files(Path(inputs.pristine_projects)) == before
