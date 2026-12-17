"""build_dash_parts, the one construction site of the dashboard's server parts (S-614).

Called by the unit's start after build_runtime and before the first request is served. It attaches
the stamps to the store's read, sets the Ship part's generation source, builds and starts the one
Dispatcher from the store's whole log, and answers the parts the request router is handed. It is the
one dashboard module that reads runtime.ship (a GITHUB_HOLDERS member) and the one that names
learn_identity; it never imports mu_spec.github.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from mu_spec.dash.dispatch import Dispatcher
from mu_spec.dash.progress import ProgressView
from mu_spec.dash.projection import Published
from mu_spec.dash.stamps import Stamps
from mu_spec.registry import Runtime
from mu_spec.ship.runs import RunMarker

__all__ = ["DashParts", "build_dash_parts"]


@dataclass(frozen=True)
class DashParts:
    stamps: Stamps               # the one Stamps, the observer build_runtime was given
    published: Published         # dispatcher.published
    dispatcher: Dispatcher
    marker: RunMarker            # runtime.ship.marker, S-446's one marker
    progress_view: ProgressView  # runtime.ship.progress_view
    nonce: str                   # marker.nonce


def build_dash_parts(runtime: Runtime, stamps: Stamps) -> DashParts:
    """Every dashboard part, in S-614's order; an OSError from the one log read propagates."""
    stamps.attach(runtime.store.read)
    ship: Any = runtime.ship
    marker = ship.marker
    ship.set_generation_source(stamps.generation)
    dispatcher = Dispatcher(stamps, ship.marked_view, marker, list(runtime.registry.names()), runtime.config,
                            runtime.clock, runtime.store.read_inbox, identity=ship.identity,
                            progress_view=ship.progress_view, learn=lambda: ship.learn_identity(runtime),
                            read_issues=runtime.store.read_issues)
    dispatcher.start(runtime.store.read_log())
    return DashParts(stamps, dispatcher.published, dispatcher, marker, ship.progress_view, marker.nonce)
