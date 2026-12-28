"""S-885: the declared acceptance fixtures, made visible to this test directory.

actionworld.py is tested against the inputs the harness declares, the ship_check world's session
fixture ship_world (S-896) and its own session fixture action_world. When a module cannot be
imported yet, its fixture fails every test that requests it, naming the import error, so the other
tests still run.
"""

import pytest

from tests.acceptance.conftest import acceptance_inputs  # noqa: F401

try:
    from tests.acceptance.shipworld import ship_world  # noqa: F401
except Exception as _ship_absent:  # a unit this one depends on is not written yet
    _SHIP_ABSENT = repr(_ship_absent)

    @pytest.fixture(scope="session")
    def ship_world():
        pytest.fail(f"tests.acceptance.shipworld cannot be imported: {_SHIP_ABSENT}", pytrace=False)

try:
    from tests.acceptance.actionworld import action_world  # noqa: F401
except Exception as _absent:  # the unit under test is not written yet
    _ABSENT = repr(_absent)

    @pytest.fixture(scope="session")
    def action_world():
        pytest.fail(f"tests.acceptance.actionworld cannot be imported: {_ABSENT}", pytrace=False)
