"""S-922: the declared acceptance fixtures, made visible to this test directory.

loggingcalls.py extends Harness recording (S-919): its tests take the logging_world session fixture and
the acceptance inputs. When tests.acceptance.loggingworld cannot be imported, logging_world fails every
test that requests it, naming the import error, so the pure tests still run.
"""

import pytest

from tests.acceptance.conftest import acceptance_inputs  # noqa: F401

try:
    from tests.acceptance.loggingworld import logging_world  # noqa: F401
except Exception as _absent:  # the harness is not importable here
    _ABSENT = repr(_absent)

    @pytest.fixture(scope="session")
    def logging_world():
        pytest.fail(f"tests.acceptance.loggingworld cannot be imported: {_ABSENT}", pytrace=False)
