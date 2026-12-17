"""The action page check's long Ship run, dashcheck.slowship (S-223).

Acceptance and test only; never imported by mu_spec. slow_script makes the stand-in hold its first
indexed request (S-544 Script.hold = RUN_HOLD_INDEX), and a Releaser frees that hold RUN_HOLD_S after
it arrives, the same hold and release the cost check slows its Ship runs with; no per-answer delay is
asked of the stand-in.
"""

from __future__ import annotations

import threading
from dataclasses import replace

from dashcheck.cost import RUN_HOLD_INDEX, RUN_HOLD_S
from shipcheck.standin import Script, StandIn

__all__ = ["RELEASE_POLL_S", "Releaser", "slow_script"]

RELEASE_POLL_S = 0.1        # how often the releaser asks standin.held()


def slow_script(base: Script) -> Script:
    """base with hold = RUN_HOLD_INDEX and nothing else changed."""
    return replace(base, hold=RUN_HOLD_INDEX)


class Releaser:
    """Releases the stand-in's hold RUN_HOLD_S after it arrived; stop() releases a hold still waiting."""

    def __init__(self, standin: StandIn) -> None:
        self._standin = standin
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def _run(self) -> None:
        while not self._standin.held():
            if self._stop.wait(RELEASE_POLL_S):
                return
        if not self._stop.wait(RUN_HOLD_S):
            self._standin.release()

    def stop(self) -> None:
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join()
        if self._standin.held():
            self._standin.release()
