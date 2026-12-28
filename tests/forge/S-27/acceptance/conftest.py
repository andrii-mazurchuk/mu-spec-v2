"""S-27 (S-930): the declared acceptance fixtures, made visible to this test directory.

acceptance_inputs (S-508) gives the running unit's install and the staged acceptance copy;
written_store (S-655) gives a session copy of the store the running unit wrote. Both fail, never
skip, a test that requests them when their inputs are missing.
"""

from tests.acceptance.conftest import acceptance_inputs  # noqa: F401
from tests.acceptance.inprocess.conftest import written_store  # noqa: F401
