"""End to end: the start driver over the running and rebuilt units on the quick variants passes with no outbound fault (T-882).

The driver starts the running install and the rebuilt install through one check session's shared launch, from
the staged acceptance store and the running unit's own prompts, and every start must reach nothing but the
stand-in. The basename is unique under tests/ (tests/unitcheck/test_drivers.py is the drivers' unit test). The
modules under test are imported inside the test, so while they are absent only this test fails.
"""

from pathlib import Path


def test_start_driver_end_to_end(acceptance_inputs, tmp_path):
    from startcheck.ownenv import own_env as launch_env
    from startcheck.runner import UnitCommand
    from startcheck.variants import QUICK
    from unitcheck.drivers import run_start_check

    inputs = acceptance_inputs
    running = UnitCommand("running", inputs.running_install)
    rebuilt = UnitCommand("rebuilt", inputs.rebuilt_install)
    pristine_store = inputs.staged_store
    pristine_prompts = inputs.pristine_prompts
    check_root = tmp_path / "check"
    check_root.mkdir()
    own_env = launch_env()
    assert Path(pristine_prompts).is_dir(), pristine_prompts
    assert any(p.is_file() for p in Path(pristine_prompts).rglob("*")), pristine_prompts

    v = run_start_check(QUICK, running, rebuilt, str(check_root), pristine_store, pristine_prompts, own_env)

    print(f"stand-in requests: {v.standin_requests}")
    failing = "\n".join(repr(r) for r in v.report.verdicts if not r.passed)
    detail = f"outbound: {v.outbound}\nfailing verdicts:\n{failing}"
    assert v.check == "start", v.check
    assert v.report.passed is True, detail
    assert v.outbound == (), detail
    assert v.passed is True, detail
