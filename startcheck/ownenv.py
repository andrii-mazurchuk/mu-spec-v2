"""The launch package's own-environment helper (S-519).

Every acceptance test that starts a unit through the shared launch passes own_env() as the launch's
own_env, so no acceptance module reads os.environ beyond the conftest's two input reads. Outside
tests/acceptance, so the acceptance sweep never sweeps it; standard library only.
"""

import os

OWN_ENV_MODULE = "startcheck.ownenv"


def own_env() -> dict[str, str]:
    """A new copy of the test process's own environment at the call; changes to it never reach os.environ."""
    return dict(os.environ)
