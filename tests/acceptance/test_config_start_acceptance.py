"""Configuration never stops a start where the running unit keeps running (B-53, config_never_exits).

Differential start checks through the start_check harness (S-871, tests/acceptance/start_world.py): the
running unit and the rebuilt unit are each started in turn, never both alive and never imported here, on
restored copies through the shared interposed launch, under the same environment variant, at one port
chosen free for the session. T-957 runs the quick variants (each value alone missing, empty or malformed,
and all six off together); T-958 runs every pair of values both malformed or both missing. In each, the
rebuilt unit listens or exits non-zero exactly where the running unit does, and where both listen they
answer alike.

The harness and the launch are imported inside the tests and the fixture, so while one is not yet written
it fails the tests that need it, and fails them, never skips them.
"""

import itertools

import pytest

HEALTHY = "hhhhhh"
PAIR_CODES = ("x", "m")  # the paired states: both malformed, then both missing


@pytest.fixture(scope="session")
def world(acceptance_inputs, tmp_path_factory):
    """The one StartWorld of the session: its port is chosen once and shared by both units and both tests."""
    from tests.acceptance.start_world import start_world

    check_root = tmp_path_factory.mktemp("config_start_check")
    return start_world(acceptance_inputs, str(check_root))


def paired_variants() -> tuple[str, ...]:
    """'hhhhhh', then the 15 pairs both 'x', then the 15 pairs both 'm', the other four 'h': 31 ids."""
    out = [HEALTHY]
    for code in PAIR_CODES:
        for i, j in itertools.combinations(range(6), 2):
            chars = ["h"] * 6
            chars[i] = chars[j] = code
            out.append("".join(chars))
    return tuple(out)


def calls_match(verdict) -> bool:
    return all(c.status_match and c.body_match for c in verdict.calls)


def test_quick_variants_start_where_running_unit_starts(world):
    from startcheck.ownenv import own_env
    from startcheck.variants import QUICK
    from tests.acceptance.start_world import report_text, run_variants
    from unitcheck.session import open_session

    session = open_session(own_env())
    try:
        report = run_variants(world, session.launcher())
    finally:
        session.close()
    text = report_text(report)

    # 1. Every quick variant judged, none missing.
    assert report.missing == (), text
    assert len(report.verdicts) == len(QUICK), text
    # 2. Both units listened under the healthy environment.
    assert report.healthy_listened is True, text
    # 3. The rebuilt unit exits non-zero where the running unit exits, and listens and agrees where it listens.
    for v in report.verdicts:
        if v.running_outcome == "exited":
            assert v.rebuilt_outcome == "exited", f"{v.variant}: running exited, rebuilt {v.rebuilt_outcome}\n{text}"
            assert v.rebuilt_exit_class == "nonzero", f"{v.variant}: rebuilt exit {v.rebuilt_exit_class}\n{text}"
        elif v.running_outcome == "listening":
            assert v.rebuilt_outcome == "listening", f"{v.variant}: running listened, rebuilt {v.rebuilt_outcome}\n{text}"
            assert v.health_answered, f"{v.variant}: health not answered on both\n{text}"
            assert calls_match(v), f"{v.variant}: calls differ {v.calls}\n{text}"
    # 4. The run passes; prediction faults are reported in the message, never asserted.
    assert report.passed is True, text


def test_paired_faults_start_where_running_unit_starts(world):
    from startcheck.ownenv import own_env
    from tests.acceptance.start_world import report_text, run_variants
    from unitcheck.session import open_session

    variants = paired_variants()
    assert len(variants) == 31 and len(set(variants)) == 31 and variants[0] == HEALTHY

    session = open_session(own_env())
    try:
        report = run_variants(world, session.launcher(), variants)
    finally:
        session.close()
    text = report_text(report)

    # 1. Every paired variant judged, none missing.
    assert report.missing == (), text
    assert len(report.verdicts) == len(variants), text
    # 2. Both units listened under the healthy environment.
    assert report.healthy_listened is True, text
    # 3. The same start outcome and exit class as the running unit, and the same answers where both listen.
    for v in report.verdicts:
        assert v.outcome_match, f"{v.variant}: running {v.running_outcome}, rebuilt {v.rebuilt_outcome}\n{text}"
        assert v.exit_class_match, (f"{v.variant}: running exit {v.running_exit_class}, "
                                    f"rebuilt {v.rebuilt_exit_class}\n{text}")
        if v.running_outcome == "listening" and v.rebuilt_outcome == "listening":
            assert calls_match(v), f"{v.variant}: calls differ {v.calls}\n{text}"
    # 4. The run passes.
    assert report.passed is True, text
