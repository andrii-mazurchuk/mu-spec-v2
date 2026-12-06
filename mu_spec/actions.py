"""The eight person-only action handlers and the one action dispatch (S-617).

action_handlers builds the eight handlers once from the runtime and the slicing proposal part's one
SlicingFacts: the six writer actions run their PRE_ORDERS checks, look the project's writer up, then
submit one call to it with a fresh write handler of mu_spec.writes.actions; emit_tickets and
rollback_tickets are the Ship part's own presses. This is the one place outside the Ship modules
that reads runtime.ship, and it imports nothing from mu_spec.github. bind_actions binds them to the
action declaration by exact names. handle_action is called only by the dashboard's route_action: it
matches the route, calls the bound handler and returns its Outcome; an exception out of a writer
turn (a failed store write) escapes it unchanged, so the request is closed with no answer.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING

from mu_spec.declarations import ACTIONS, RegistryError, find_action
from mu_spec.refusals import CheckContext, Refused, refuse, run_checks
from mu_spec.ship.part import answer_body
from mu_spec.writer import Outcome, WriteCall
from mu_spec.writes.actions import LABEL_MAX, PRE_ORDERS, WRITE_HANDLERS, WRITER_ACTIONS, SlicingFacts

if TYPE_CHECKING:
    from mu_spec.registry import Runtime

__all__ = [
    "ACTION_ACTOR", "ACTION_OWNERS", "BOUND_HOLDERS", "LABEL_MAX", "SHIP_READER", "SLICING_HANDLED",
    "ActionHandler", "action_handlers", "bind_actions", "handle_action", "match_action",
]

# (runtime, project from the path, request body); may raise what the writer's submit raises
ActionHandler = Callable[["Runtime", str, Mapping[str, object]], Outcome]

ACTION_OWNERS: Mapping[str, str] = {
    "cut_units": "work units", "ratify": "slicing proposal", "reject": "slicing proposal",
    "set_repo": "project settings", "set_labels": "project settings",
    "emit_tickets": "Ship part", "rollback_tickets": "Ship part", "set_delegation": "project settings",
}
# the running unit's dashboard sends actor 'dashboard' on every press
ACTION_ACTOR: str | None = "dashboard"
SHIP_READER = "mu_spec.actions"  # a GITHUB_HOLDERS member: it reads runtime.ship
BOUND_HOLDERS = ("mu_spec.actions", "the unit's start", "the serving process's request router",
                 "mu_spec.dash.actionroute")
SLICING_HANDLED = ("ratify", "reject")


def _writer_action(name: str, make: Callable[[], object]) -> ActionHandler:
    """One writer action: its checks before the lookup, the project's writer, one fresh handler's turn."""

    def handle(runtime: Runtime, project: str, body: Mapping[str, object]) -> Outcome:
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
        outcome = w.submit(WriteCall(name, body, ACTION_ACTOR, None, False), h)  # type: ignore[arg-type]
        refused: Refused | None = getattr(h, "refused", None)
        if refused is not None:
            return Outcome(refused.status, answer_body(refused))
        return outcome

    return handle


def action_handlers(runtime: Runtime, slicing: SlicingFacts) -> dict[str, ActionHandler]:
    """All eight handlers, keyed by the ACTIONS names; runtime.ship is read once, here."""
    ship = runtime.ship
    facts = ship.facts  # type: ignore[attr-defined]
    makers: dict[str, Callable[[], object]] = {}
    for name in WRITER_ACTIONS:
        cls = WRITE_HANDLERS[name]
        if name == "cut_units":
            makers[name] = lambda cls=cls: cls(facts)
        elif name in SLICING_HANDLED:
            makers[name] = lambda cls=cls: cls(slicing)
        else:
            makers[name] = lambda cls=cls: cls()
    built: dict[str, ActionHandler] = {name: _writer_action(name, make) for name, make in makers.items()}
    built["emit_tickets"] = ship.press_ship  # type: ignore[attr-defined]
    built["rollback_tickets"] = ship.press_rollback  # type: ignore[attr-defined]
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
                  body: Mapping) -> Outcome | None:
    """The bound handler's Outcome for the matched action; None when no action matches.

    Nothing is caught: what a writer turn raises leaves here unchanged.
    """
    matched = match_action(method, path)
    if matched is None:
        return None
    name, project = matched
    return bound[name](runtime, project, body)
