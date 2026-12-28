"""S-883: the declared acceptance fixtures, made visible to this test directory.

shipworld.py is tested against the inputs the harness declares (S-782) and its own session fixture
ship_world (S-925). When tests.acceptance.shipworld cannot be imported yet, ship_world fails every
test that requests it, naming the import error, so the other tests still run.
"""

import pytest

from tests.acceptance.conftest import acceptance_inputs  # noqa: F401

try:
    from tests.acceptance.shipworld import ship_world  # noqa: F401
except Exception as _absent:  # the unit under test is not written yet
    _ABSENT = repr(_absent)

    @pytest.fixture(scope="session")
    def ship_world():
        pytest.fail(f"tests.acceptance.shipworld cannot be imported: {_ABSENT}", pytrace=False)
