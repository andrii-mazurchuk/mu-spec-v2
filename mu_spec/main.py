"""The unit's start module: UnitComposition, the one Composition the start sequence runs over (S-674).

The unit is started as `python -m mu_spec.main`; the package has no __main__ module. This is the one
construction site of every part: the one Stamps, the one build_runtime, the slicing proposal part's one
SlicingFacts, the action handlers bound with it, the /stats and /stats/structure count reads, the
dashboard parts and the one Served. Importing this module runs nothing. It reads no environment, file
or clock itself and never reads runtime.ship.
"""

from __future__ import annotations

import socket
import sys
from collections.abc import Mapping

from mu_spec.actions import ActionHandler, action_handlers, bind_actions
from mu_spec.contract import CountsRead
from mu_spec.counts import bind_counts, bind_structure
from mu_spec.dash.assemble import DashParts, build_dash_parts
from mu_spec.dash.stamps import Stamps
from mu_spec.declarations import bind_handlers
from mu_spec.registry import Runtime, build_runtime
from mu_spec.server import Served, serve
from mu_spec.ship.part import build_ship
from mu_spec.slicing import bind_slicing
from mu_spec.start import Configured
from mu_spec.start import main as start_main
from mu_spec.tools.catalogue import TOOLS
from mu_spec.writes.actions import SlicingFacts


class UnitComposition:
    """Implements the start sequence's Composition; each part is built once, by configure and assemble."""

    def __init__(self) -> None:
        self.stamps: Stamps | None = None
        self.runtime: Runtime | None = None
        self.slicing: SlicingFacts | None = None
        self.bound: Mapping[str, ActionHandler] | None = None
        self.counts: CountsRead | None = None
        self.structure: CountsRead | None = None
        self.dash: DashParts | None = None

    def configure(self) -> Configured:
        """The one Stamps and the one runtime; StartRefused propagates with nothing kept."""
        stamps = Stamps()
        runtime = build_runtime(ship_builder=build_ship, observer=stamps)
        self.stamps, self.runtime = stamps, runtime
        return runtime.config  # type: ignore[return-value]  # Config is frozen and types port int | None

    def assemble(self) -> None:
        """Tools checked, the one SlicingFacts, actions, both count reads, then the dashboard parts."""
        runtime, stamps = self.runtime, self.stamps
        assert runtime is not None and stamps is not None  # configure ran first
        bind_handlers({d.schema.name: d.handler for d in TOOLS})
        self.slicing = bind_slicing(runtime)
        self.bound = bind_actions(action_handlers(runtime, self.slicing))
        self.counts = bind_counts(runtime)
        self.structure = bind_structure(runtime)
        self.dash = build_dash_parts(runtime, stamps)

    def serve(self, listener: socket.socket) -> None:
        """The request server over the listener, with the one Served; does not return while serving."""
        assert self.runtime is not None and self.bound is not None and self.counts is not None
        assert self.dash is not None and self.structure is not None  # assemble ran first
        serve(listener, Served(self.runtime, self.bound, self.counts, self.dash, self.structure))


def main() -> int:
    return start_main(UnitComposition())


if __name__ == "__main__":
    sys.exit(main())
