"""Every unit-contract endpoint answers as the running unit does (B-42, unit_contract_identical).

A differential start check through S-871's start_check harness: neither unit is imported by this
process. The world is built once from S-655's acceptance_inputs over an empty check root from
tmp_path_factory; each test opens its own check session, judges one variant through the session's
launcher (the running unit, then the rebuilt unit, on restored copies) and closes the session on
every path. The judgement's call list, startcheck.judge.CALLS, holds health, counts, discovery,
prompt tiers, skills, configuration and actions, refused requests included; only the named time
fields, and the install commit where no git sha is injected, are masked. Modules under test are
imported inside the fixture and the tests, so a module not yet written fails only what needs it.
"""

import pytest

HEALTHY = "hhhhhh"  # every value healthy
SHA_MISSING = "hhhhmh"  # every value healthy but HOLONIC_GIT_SHA (code index 4), which is missing


@pytest.fixture(scope="module")
def world(acceptance_inputs, tmp_path_factory):
    from tests.acceptance.start_world import start_world

    check_root = tmp_path_factory.mktemp("unit_contract") / "check"
    check_root.mkdir()
    return start_world(acceptance_inputs, str(check_root))


def judged(world, variant: str):
    from startcheck.ownenv import own_env
    from tests.acceptance.start_world import judge
    from unitcheck.session import open_session

    session = open_session(own_env())
    try:
        return judge(world, variant, session.launcher())
    finally:
        session.close()


def failing_calls(v) -> list[str]:
    from startcheck.judge import CALLS

    return [f"{c.call}: {CALLS[c.call]!r} status_match={c.status_match} body_match={c.body_match}"
            for c in v.calls if not (c.status_match and c.body_match)]


def test_contract_calls_identical_under_healthy_environment(world):
    from startcheck.judge import CALLS

    v = judged(world, HEALTHY)

    # 1. both units listen and both answered GET /health 200
    assert v.running_outcome == v.rebuilt_outcome == "listening", (v.running_outcome, v.rebuilt_outcome)
    assert v.health_answered, v
    # 2. every call of the list was made on both units, the refused ones included
    assert len(v.calls) == len(CALLS), (len(v.calls), len(CALLS))
    # 3. the same status and the same bytes, but the time of the call, on every call
    failing = failing_calls(v)
    assert not failing, "\n".join(failing)
    # 4. both still alive after the last call, and the variant passes
    assert v.both_alive is True, v
    assert v.passed is True, v


def test_contract_identical_with_git_sha_missing(world):
    from startcheck.judge import CALLS

    v = judged(world, SHA_MISSING)

    # 1. both units listen
    assert v.running_outcome == v.rebuilt_outcome == "listening", (v.running_outcome, v.rebuilt_outcome)
    # 2. each unit reports its own install's commit
    assert v.install_values_checked is True, v
    assert v.install_values_ok is True, v
    # 3. every call made on both, every other byte agreeing
    assert len(v.calls) == len(CALLS), (len(v.calls), len(CALLS))
    failing = failing_calls(v)
    assert not failing, "\n".join(failing)
    # 4. the variant passes
    assert v.passed is True, v
