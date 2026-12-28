"""The shared_launch session fixture: one check session's launcher and stand-in (S-915).

pytest offers the fixture to every test under tests/ by name alone, so the dashboard worlds request
it without importing unitcheck. The module's top level imports pytest and typing only: collecting a
test never imports unitcheck or startcheck, and those modules are imported only inside the fixture's
body, on the first request in a pytest session. PreflightError from open_session propagates out of
the set-up, so every requesting test errors, never skips; the session is closed in a finally, once,
at session end.
"""

from typing import Any, Iterator  # noqa: UP035 -- the module's only imports are pytest and typing

import pytest

FIXTURE_NAME = "shared_launch"  # equal to the dashboard_reads world's LAUNCH_FIXTURE; the name pytest resolves
FIXTURE_SCOPE = "session"
LAZY_MODULES = ("unitcheck.session", "startcheck.ownenv")  # imported only inside the fixture body


@pytest.fixture(scope=FIXTURE_SCOPE, name=FIXTURE_NAME)
def shared_launch() -> Iterator[tuple[Any, Any]]:  # (Launcher, StandIn); typed Any so the top level imports neither
    from startcheck.ownenv import own_env
    from unitcheck.session import open_session

    session = open_session(own_env())  # runs the preflight before returning; raises PreflightError
    try:
        yield (session.launcher(mode="off"),session.standin)
    finally:
        session.close()
