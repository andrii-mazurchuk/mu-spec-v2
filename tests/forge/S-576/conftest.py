"""S-576 (S-951): the declared acceptance fixture, made visible to this test directory, and the replay
check's calls, computed once per session.

acceptance_inputs (S-782) gives the running unit's install, the rebuilt install and the staged acceptance
copy; it fails, never skips, a test that requests it when its inputs are missing. replay_calls is
unitcheck.replay's own reading of the staged copy: the pristine copy's mutation records turned into calls,
in its order, and the start store they are sent over (never written by a test: copy it first).
"""

from pathlib import Path

import pytest

from tests.acceptance.conftest import acceptance_inputs  # noqa: F401


@pytest.fixture(scope="session")
def replay_calls(acceptance_inputs, tmp_path_factory):  # noqa: F811
    from unitcheck import replay as R

    pristine = acceptance_inputs.staged_store
    start = Path(tmp_path_factory.mktemp("s951-replay")) / "start"
    lines = R.read_lines(pristine)
    completions = {line.position: R.completion(pristine, lines, i)
                   for i, line in enumerate(lines) if line.admitted and line.cut}
    c = R.classify(lines, completions, R._stored_projects(pristine))
    R.build_start_store(pristine, c.replayed, str(start))
    return [s.call for s in R._sequence(lines, c, completions)[0]], start
