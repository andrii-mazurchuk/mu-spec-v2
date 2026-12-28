"""S-866: the declared acceptance fixtures, made visible to this test directory.

world.py is tested against the inputs the harness declares (S-782): acceptance_inputs reads the two
input variables and stages the store, rebuilt_package checks mu_spec is the rebuilt package.
"""

from tests.acceptance.conftest import acceptance_inputs  # noqa: F401
from tests.acceptance.inprocess.conftest import rebuilt_package  # noqa: F401
