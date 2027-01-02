"""S-26 (S-1127): the declared acceptance fixture, made visible to this test directory.

acceptance_inputs (S-782) gives the running unit's install, the rebuilt install and the staged acceptance
copy; it fails, never skips, a test that requests it when its inputs are missing. The differential modules
here reach both units through the harness of tests/acceptance/test_refusal_catalogue (each unit started
alone through the shared launch, the healthy variant and the build G on both, a fresh GitHub stand-in per
unit run, each over its own copy restored from the staged store).
"""

from tests.acceptance.conftest import acceptance_inputs  # noqa: F401
