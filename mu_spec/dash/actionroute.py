"""The one path a person-only action request takes (S-694).

The serving router calls route_action for every request before any other route find_action could
match, with the request's X-Actor value. It matches the action, runs its handler (the writer turn, or Ship's admission turn), then,
with the writer free again, takes the action's point and waits on Published until a projection
reaching it is published. The router sends the handler's own Outcome, closes the connection
without an answer for CLOSE, and goes on to its next route for NO_MATCH. An exception out of the
handler escapes unchanged, with no point taken and no wait, and the router closes the connection.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING

from mu_spec.actions import ActionHandler, handle_action, match_action
from mu_spec.dash.projection import Published
from mu_spec.dash.settle import settle, take_point
from mu_spec.dash.stamps import Stamps
from mu_spec.ship.runs import RunMarker
from mu_spec.writer import Outcome

if TYPE_CHECKING:
    from mu_spec.registry import Runtime

__all__ = ["CLOSE", "NO_MATCH", "Close", "NoMatch", "route_action"]


@dataclass(frozen=True)
class Close:
    """Close the connection without sending an answer."""


CLOSE = Close()


@dataclass(frozen=True)
class NoMatch:
    """No action matches; the router goes on to its next route."""


NO_MATCH = NoMatch()


def route_action(runtime: Runtime, bound: Mapping[str, ActionHandler], stamps: Stamps,
                 published: Published, marker: RunMarker, method: str, path: str, body: Mapping,
                 received_at: float, monotonic: Callable[[], float],
                 x_actor: str | None = None) -> Outcome | NoMatch | Close:
    """The handler's Outcome once its effect is published, CLOSE at the deadline, NO_MATCH when no action matches.

    received_at is monotonic() read by the caller when it had read the request. x_actor is the
    request's X-Actor value as read, or None; it goes to handle_action unchanged and is read nowhere
    here. Nothing is caught: what handle_action raises leaves here unchanged, before any point or wait.
    """
    matched = match_action(method, path)
    if matched is None:
        return NO_MATCH
    outcome = handle_action(runtime, bound, method, path, body, x_actor)
    if outcome is None:
        return NO_MATCH
    point = take_point(matched[0], matched[1], outcome, stamps, marker)
    if settle(point, published, received_at, monotonic):
        return outcome
    return CLOSE
