"""S-920: the declared acceptance fixtures, made visible to this test directory.

eventsworld.py is Harness events (S-921), the world of Harness recording: its tests take the logging_world
session fixture (S-919) and the acceptance inputs (S-782). When tests.acceptance.loggingworld cannot be imported,
logging_world fails every test that requests it, naming the import error, so the other tests still run.
"""

import pytest

from tests.acceptance.conftest import acceptance_inputs  # noqa: F401

try:
    from tests.acceptance.loggingworld import logging_world  # noqa: F401
except Exception as _absent:  # a harness this unit stands on is missing
    _ABSENT = repr(_absent)

    @pytest.fixture(scope="session")
    def logging_world():
        pytest.fail(f"tests.acceptance.loggingworld cannot be imported: {_ABSENT}", pytrace=False)
