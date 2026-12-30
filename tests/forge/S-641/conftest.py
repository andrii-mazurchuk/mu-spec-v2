"""S-641 (S-950): the declared acceptance fixture, made visible to this test directory.

acceptance_inputs (S-782) gives the running unit's install, the rebuilt install and the staged acceptance
copy; it fails, never skips, a test that requests it when its inputs are missing.
"""

from tests.acceptance.conftest import acceptance_inputs  # noqa: F401
