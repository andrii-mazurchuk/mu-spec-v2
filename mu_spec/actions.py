"""The eight person-only action handlers and the one action dispatch (S-691).

action_handlers builds the eight handlers once from the runtime and the slicing proposal part's one
SlicingFacts: the six writer actions run their PRE_ORDERS checks, look the project's writer up, then
submit one call to it with a fresh write handler of mu_spec.writes.actions; emit_tickets and
rollback_tickets are the Ship part's own presses. This is the one place outside the Ship modules
that reads runtime.ship, and it imports nothing from mu_spec.github. bind_actions binds them to the
action declaration by exact names. handle_action is called only by the dashboard's route_action: it
matches the route, calls the bound handler with the press's actor and returns its Outcome; an
exception out of a writer turn (a failed store write) escapes it unchanged, so the request is closed
with no answer.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING

from mu_spec.declarations import ACTIONS, RegistryError, find_action
from mu_spec.refusals import CheckContext, Refused, refuse, run_checks
from mu_spec.ship.part import answer_body
from mu_spec.writer import Outcome, WriteCall
from mu_spec.writes.actions import (
    LABEL_MAX,
    PRE_ORDERS,
    WRITE_HANDLERS,
    WRITER_ACTIONS,
    SlicingFacts,
)

if TYPE_CHECKING:
    from mu_spec.registry import Runtime

__all__ = [
    "ACTION_ACTOR", "ACTION_OWNERS", "ACTOR_HEADER", "ACTOR_INPUT", "BOUND_HOLDERS", "LABEL_MAX",
    "SHIP_READER", "SLICING_HANDLED", "ActionHandler", "action_actor", "action_handlers", "bind_actions",
    "handle_action", "match_action",
]

# (runtime, project from the path, request body, actor); may raise what the writer's submit raises
ActionHandler = Callable[["Runtime", str, Mapping[str, object], str], Outcome]

ACTION_OWNERS: Mapping[str, str] = {
    "cut_units": "work units", "ratify": "slicing proposal", "reject": "slicing proposal",
    "set_repo": "project settings", "set_labels": "project settings",
    "emit_tickets": "Ship part", "rollback_tickets": "Ship part", "set_delegation": "project settings",
}
ACTION_ACTOR = "unknown"  # the actor of a press whose body and header name none
ACTOR_INPUT = "actor"
ACTOR_HEADER = "X-Actor"
SHIP_READER = "mu_spec.actions"  # a GITHUB_HOLDERS member: it reads runtime.ship
BOUND_HOLDERS = ("mu_spec.actions", "the unit's start", "the serving process's request router",
                 "mu_spec.dash.actionroute")
SLICING_HANDLED = ("ratify", "reject")


def action_actor(body: Mapping, x_actor: str | None) -> str:
    """The body's actor stripped when it is non-blank text, else the header as sent, else ACTION_ACTOR."""
    claimed = body.get(ACTOR_INPUT)
    if isinstance(claimed, str) and claimed.strip():
        return claimed.strip()
    if isinstance(x_actor, str) and x_actor:
        return x_actor
    return ACTION_ACTOR


def _writer_action(name: str, make: Callable[[], object]) -> ActionHandler:
    """One writer action: its checks before the lookup, the project's writer, one fresh handler's turn."""

    def handle(runtime: Runtime, project: str, body: Mapping[str, object], actor: str = ACTION_ACTOR) -> Outcome:
        try:
            run_checks(PRE_ORDERS[name], CheckContext(project, None, body))
        except Refused as r:
            return Outcome(r.status, answer_body(r))
        w = runtime.registry.writer(project)
        if w is None:
            try:
                refuse("UNKNOWN_PROJECT", project=project)
            except Refused as r:
                return Outcome(r.status, answer_body(r))
        h = make()
        # no key: cut_units' lines turn is admitted by the writer; an exception out of submit escapes
        outcome = w.submit(WriteCall(name, body, actor, None, False), h)  # type: ignore[arg-type]
        refused: Refused | None = getattr(h, "refused", None)
        if refused is not None:
            return Outcome(refused.status, answer_body(refused))
        return outcome

    return handle


def _press(press: Callable[[Runtime, str, Mapping], Outcome]) -> ActionHandler:
    """A Ship press as an action handler: called with (runtime, project, body), the actor not passed."""

    def handle(runtime: Runtime, project: str, body: Mapping[str, object], actor: str = ACTION_ACTOR) -> Outcome:
        return press(runtime, project, body)

    return handle


def action_handlers(runtime: Runtime, slicing: SlicingFacts) -> dict[str, ActionHandler]:
    """All eight handlers, keyed by the ACTIONS names; runtime.ship is read once, here."""
    ship = runtime.ship
    facts = ship.facts  # type: ignore[attr-defined]

    def maker(name: str) -> Callable[[], object]:
        cls = WRITE_HANDLERS[name]
        if name == "cut_units":
            return lambda: cls(facts)
        if name in SLICING_HANDLED:
            return lambda: cls(slicing)
        return lambda: cls()

    built: dict[str, ActionHandler] = {name: _writer_action(name, maker(name)) for name in WRITER_ACTIONS}
    built["emit_tickets"] = _press(ship.press_ship)  # type: ignore[attr-defined]
    built["rollback_tickets"] = _press(ship.press_rollback)  # type: ignore[attr-defined]
    return {spec.name: built[spec.name] for spec in ACTIONS}


def bind_actions(handlers: Mapping[str, ActionHandler]) -> Mapping[str, ActionHandler]:
    """handlers unchanged when its keys are exactly the ACTIONS names, else RegistryError naming the difference."""
    names = {spec.name for spec in ACTIONS}
    missing = sorted(names - set(handlers))
    extra = sorted(set(handlers) - names)
    if missing or extra:
        raise RegistryError(f"action handlers do not match the action names: missing {missing}, extra {extra}")
    return handlers


def match_action(method: str, path: str) -> tuple[str, str] | None:
    """(action name, project from the path) of the action route method and path match; None when none does."""
    hit = find_action(method, path)
    if hit is None:
        return None
    spec, params = hit
    return spec.name, params["project"]


def handle_action(runtime: Runtime, bound: Mapping[str, ActionHandler], method: str, path: str,
                  body: Mapping, x_actor: str | None = None) -> Outcome | None:
    """The bound handler's Outcome for the matched action; None when no action matches.

    Nothing is caught: what a writer turn raises leaves here unchanged.
    """
    matched = match_action(method, path)
    if matched is None:
        return None
    name, project = matched
    return bound[name](runtime, project, body, action_actor(body, x_actor))
