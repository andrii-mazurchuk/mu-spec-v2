"""The point an admitted person-only action takes from its writer turn, and the wait before its answer (S-455).

The action route calls take_point right after the action's handler returned an Outcome, so its
writer turn has ended: the point is the project's stamp generation read then and, for an action
whose admission stores nothing, the run marker's (nonce, counter) read then. settle waits on
Published until a projection reaching that point is published, or until node_timeout from the
request's receipt, when the route closes the connection without an answer. A refusal, a
non-waiting action and an unstamped project take no point and answer at once. Tool writes never
call either function.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from mu_spec.dash.projection import Published
from mu_spec.dash.stamps import Stamps
from mu_spec.ship.runs import RunMarker
from mu_spec.writer import Outcome

NODE_TIMEOUT_S = 5.0          # node_timeout (B-41)
# 7 of the 8 declared ACTIONS (mu_spec.declarations); rollback_tickets answers at once
WAITING_ACTIONS = ("ratify", "reject", "cut_units", "set_repo", "set_labels", "emit_tickets",
                   "set_delegation")
# admission stores nothing (A-210): the point is the run marker
MARKER_ACTIONS = ("emit_tickets",)


@dataclass(frozen=True)
class Point:
    project: str
    generation: int
    counter: tuple[str, int] | None   # (nonce, counter) for MARKER_ACTIONS, None otherwise


def take_point(action: str, project: str, outcome: Outcome, stamps: Stamps,
               marker: RunMarker) -> Point | None:
    if action not in WAITING_ACTIONS or not 200 <= outcome.status <= 299:
        return None
    generation = stamps.generation(project)
    if generation is None:
        return None
    counter: tuple[str, int] | None = None
    if action in MARKER_ACTIONS:
        nonce, count, _ = marker.value(project)
        counter = (nonce, count)
    return Point(project, generation, counter)


def settle(point: Point | None, published: Published, received_at: float,
           monotonic: Callable[[], float]) -> bool:
    if point is None:
        return True
    return published.wait_until(point.project, point.generation, point.counter,
                                received_at + NODE_TIMEOUT_S, monotonic)
