"""S-918: the declared acceptance fixtures, made visible to this test directory.

loggingworld.py is tested against the inputs the harness declares (S-782) and its own session fixture
logging_world (S-919). When tests.acceptance.loggingworld cannot be imported yet, logging_world fails every
test that requests it, naming the import error, so the other tests still run.
"""

import pytest

from tests.acceptance.conftest import acceptance_inputs  # noqa: F401

try:
    from tests.acceptance.loggingworld import logging_world  # noqa: F401
except Exception as _absent:  # the unit under test is not written yet
    _ABSENT = repr(_absent)

    @pytest.fixture(scope="session")
    def logging_world():
        pytest.fail(f"tests.acceptance.loggingworld cannot be imported: {_ABSENT}", pytrace=False)
