"""End to end: the invariants check over the acceptance copy reaches every attempt's own rule and passes (T-801).

The check runs the running and the rebuilt install over the staged acceptance store, the same staged copy and
prompts the replay check takes, the bracket reads left to project_reads (read_calls None); every attempt must
reach its own rule on some project, the rebuilt unit must refuse each exactly as the running unit does, and the
staged copy must be left as it was. The basename is unique under tests/ (tests/unitcheck/test_invariants_check.py
is the invariants module's unit test). The modules under test are imported inside the test, so while they are
absent only this test fails.
"""

from pathlib import Path


def files(root):
    """Every file under root by its relative path, with its bytes."""
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def test_invariants_end_to_end(acceptance_inputs, tmp_path):
    from startcheck.ownenv import own_env as launch_env
    from startcheck.runner import UnitCommand
    from unitcheck.invariants import ATTEMPTS, NO_ATTEMPT_RULES, run, stored_projects

    inputs = acceptance_inputs
    running = UnitCommand("running", inputs.running_install)
    rebuilt = UnitCommand("rebuilt", inputs.rebuilt_install)
    pristine_store = inputs.staged_store
    check_root = tmp_path / "check"
    check_root.mkdir()
    own_env = launch_env()
    before = files(Path(pristine_store))

    report = run(running, rebuilt, str(check_root), pristine_store, inputs.pristine_prompts, own_env)

    print(f"refused by another rule: {report.other_rule}")
    print(f"verdicts after an earlier attempt landed: {sum(1 for v in report.verdicts if v.after_landed)}")
    assert report.unreached == (), report.unreached
    assert report.outbound == (), report.outbound
    # (a), (b) every refusal of the rebuilt unit is the running unit's, byte for byte, state and records kept.
    faulted = [(v.project, v.attempt, v.faults) for v in report.verdicts if v.faults != ()]
    assert faulted == [], faulted
    for _, name, _, _, _ in ATTEMPTS:
        assert any(v.attempt == name and v.own_rule for v in report.verdicts), name
    assert report.no_attempt == NO_ATTEMPT_RULES, report.no_attempt
    assert len(report.attempts) == 7 * len(stored_projects(pristine_store)), len(report.attempts)
    assert report.passed, report

    # (c) the units ran on copies: the pristine store is unchanged.
    assert files(Path(pristine_store)) == before
