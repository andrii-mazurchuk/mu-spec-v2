"""The person-only action declaration and the registry checks (S-396).

ACTIONS is the one declaration of the 8 person-only actions, in the running unit's order, listed by
actions_body and found only by find_action, which only the dashboard's action routes call. The tools
are not declared here: TOOLS and ToolSpec are mu_spec.tools.schemas' DECLS and ToolSchema, and
discovery_body and find_tool are mu_spec.tools.catalogue's, re-exported, so there is one tool list.
bind_handlers and check_registries are the start's checks before listening, each failure a
RegistryError naming it. Tool dispatch never reads ACTIONS.
"""

from __future__ import annotations

import copy
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from mu_spec.tools import catalogue
from mu_spec.tools.catalogue import discovery_body
from mu_spec.tools.schemas import DECLS, ToolSchema

__all__ = [
    "ACTIONS", "TOOLS", "ActionSpec", "RegistryError", "ToolSpec", "actions_body", "bind_handlers",
    "check_registries", "discovery_body", "find_action", "find_tool",
]

ToolSpec = ToolSchema  # the one tool declaration's type (name, description, method, path, input_schema)
TOOLS: tuple[ToolSpec, ...] = DECLS  # the 41 tools in the running unit's order

UNIT_NAME = "mu-spec"  # the running unit's GET /actions answer's 'unit'
TOOL_COUNT = 41
ACTION_COUNT = 8


@dataclass(frozen=True)
class ActionSpec:
    name: str
    description: str
    method: str
    path: str  # no leading slash, '{x}' for a parameter
    input_schema: dict


class RegistryError(Exception):
    """A registry check failed; the message names what failed."""


_STR = {"type": "string"}
_STRS = {"type": "array", "items": {"type": "string"}}

# descriptions verbatim from the running unit's GET /actions answer
ACTIONS: tuple[ActionSpec, ...] = (
    ActionSpec(
        "cut_units",
        "Cut the project into work units and record it as the cut work comes from. A person's decision and "
        "never automatic: every gate can be green while the author is still revising, and a projection that "
        "recomputed itself would move units under someone mid-sentence. Re-cutting is free. Refused only if the "
        "graph is unsound, or if no modules are declared -- a cut with no write sets is a list of entries nobody "
        "can be handed.",
        "POST", "projects/{project}/units/cut",
        {"type": "object", "properties": {"note": _STR}},
    ),
    ActionSpec(
        "ratify",
        "Ratify the pending slicing proposal, turning it into this project's slices. Refused if no proposal is "
        "pending, or if the cut would break the slice structure.",
        "POST", "projects/{project}/slicing/proposal/ratify",
        {"type": "object", "properties": {}},
    ),
    ActionSpec(
        "reject",
        "Reject the pending slicing proposal. The note is kept and shown to the next slicing session as "
        "`last_rejection`, so it does not propose the same cut again.",
        "POST", "projects/{project}/slicing/proposal/reject",
        {"type": "object", "properties": {"note": _STR}},
    ),
    ActionSpec(
        "set_repo",
        "Point this project at the repository its work units become issues in, or clear it with null. A "
        "deployment decision and a person's to make, which is why it is a control here and never a tool: an "
        "agent that could repoint a project would choose where several hundred issues land. Accepts "
        "'owner/name' or a github.com URL to take one from, and reports what was stored rather than what was "
        "sent.",
        "POST", "projects/{project}/repo",
        {"type": "object", "properties": {"repo": {"type": ["string", "null"]}}, "required": ["repo"]},
    ),
    ActionSpec(
        "set_labels",
        "Replace the labels added to every issue this project emits, or clear them with an empty list. "
        "Project-wide rather than per-unit on purpose: which team owns a piece of work is an operating "
        "decision, and this graph is append-only, so a team recorded against a unit would outlive the "
        "arrangement that put it there. Because these are ordinary labels, the same one can be applied by hand "
        "to an issue this unit never generated -- which is what lets a consumer have one admission rule instead "
        "of two paths. Optional `pickup`: the labels the consumer adds when it picks an issue up; omitted "
        "leaves them as they are, [] clears them.",
        "POST", "projects/{project}/labels",
        {"type": "object", "properties": {"labels": _STRS, "pickup": _STRS}, "required": ["labels"]},
    ),
    ActionSpec(
        "emit_tickets",
        "Make the repository say what the current cut says (docs/TICKETS.md): create issues for new units "
        "within the horizon, edit in place an issue whose content changed and nobody has picked up, withdraw "
        "one whose unit left the cut, and report every picked-up issue instead of touching it. One live issue "
        "per unit across every cut, so a re-run or a new cut that says the same thing creates nothing. `waves` "
        "is the horizon: how many waves still holding an unshipped unit get issues in this press, or "
        "\"shipped\" for what work already out waits on, what its tests import, and new leaves whose blockers "
        "are out; omitted means all. `unit` presses one work unit only: created or edited, its orders wired, "
        "nothing else written -- the probe before a full batch. `build` is the commit the press was checked "
        "against; another build answering refuses (409). Refused too, before any write, when the token has no "
        "push access and so every label would be dropped. Answers immediately with a run id; progress is read "
        "back from GET on the same path. When the run finishes it writes one lifecycle event with that "
        "`run_id`: `tickets_emitted` when done, `ship_failed` (`error` or `reason`) when it raised or refused "
        "-- `GET /projects/{project}/events?kind=...`; both survive a restart, the in-flight status does not. "
        "Never refused for missing tests: the result carries `unassigned_tests` (T ids in no test module) and "
        "`undeclared_test_paths` (`[{t, path}]`, files a T names that no module declares), empty when clean -- "
        "a person may ship ahead of the tests.",
        "POST", "projects/{project}/emit",
        {"type": "object", "properties": {
            "waves": {"oneOf": [{"type": "integer", "minimum": 1}, {"type": "string", "enum": ["shipped"]}]},
            "unit": _STR,
            "build": _STR,
        }},
    ),
    ActionSpec(
        "rollback_tickets",
        "Withdraw every live issue this unit created on the repository, from any cut: close each as "
        "`not_planned` rather than completed, and record it so those units can be emitted again. An issue "
        "somebody picked up or closed is skipped and reported, never overwritten. Closed, never deleted -- "
        "deletion is an admin-only GraphQL mutation and is not reversible. `cut_seq` is only recorded. An issue "
        "GitHub refuses to close is reported and stays live, so a stray issue is never duplicated.",
        "POST", "projects/{project}/emit/rollback",
        {"type": "object", "properties": {"cut_seq": {"type": "integer"}}},
    ),
    ActionSpec(
        "set_delegation",
        "Grant or revoke agents' standing leave to cut and Ship this project themselves (M33, D2) -- only for "
        "a change that is S/T only, on units already shipped, with every gate green. Anything touching I, B or "
        "A stays the person's press. A person's decision, so never a tool: an agent that could grant this would "
        "be delegating to itself. Recorded with the actor in the change log and as a `delegation` event.",
        "POST", "projects/{project}/delegation",
        {"type": "object", "properties": {"enabled": {"type": "boolean"}, "note": _STR}, "required": ["enabled"]},
    ),
)


def actions_body() -> dict:
    """The GET /actions answer."""
    return {"unit": UNIT_NAME, "actions": [
        {"name": a.name, "description": a.description, "method": a.method, "path": a.path,
         "input_schema": copy.deepcopy(a.input_schema)}
        for a in ACTIONS
    ]}


def bind_handlers(handlers: Mapping[str, Callable]) -> Mapping[str, Callable]:
    """handlers unchanged when its keys are exactly the TOOLS names, else RegistryError naming the difference."""
    names = {t.name for t in TOOLS}
    missing = sorted(names - set(handlers))
    extra = sorted(set(handlers) - names)
    if missing or extra:
        raise RegistryError(f"tool handlers do not match the tool names: missing {missing}, extra {extra}")
    return handlers


def find_tool(method: str, path: str) -> tuple[ToolSpec, dict[str, str]] | None:
    """The catalogue's match for method and path, as (its declaration, the path's parameters)."""
    hit = catalogue.find_tool(method, path)
    if hit is None:
        return None
    decl, params = hit
    return decl.schema, params


def _segments(path: str) -> list[str]:
    return ("/" + path.lstrip("/")).split("/")


def find_action(method: str, path: str) -> tuple[ActionSpec, dict[str, str]] | None:
    """The action whose method and path pattern match, with the path's parameters; the dashboard's routes only."""
    given = _segments(path)
    for a in ACTIONS:
        if a.method != method:
            continue
        pattern = _segments(a.path)
        if len(pattern) != len(given):
            continue
        params: dict[str, str] = {}
        for want, got in zip(pattern, given, strict=True):
            if want.startswith("{") and want.endswith("}"):
                if not got:
                    break
                params[want[1:-1]] = got
            elif want != got:
                break
        else:
            return a, params
    return None


def check_registries() -> None:
    """The start's registry checks before listening; RegistryError naming the first that fails."""
    decl_names = [s.name for s in DECLS]
    if len(DECLS) != TOOL_COUNT:
        raise RegistryError(f"{len(DECLS)} tools are declared, not {TOOL_COUNT}")
    if len(set(decl_names)) != len(decl_names):
        raise RegistryError(f"tool names declared twice: {sorted({n for n in decl_names if decl_names.count(n) > 1})}")
    bound = [d.schema.name for d in catalogue.TOOLS]
    if bound != decl_names:
        raise RegistryError(f"the bound tools {bound} are not the declared tools {decl_names} in order")
    action_names = [a.name for a in ACTIONS]
    if len(ACTIONS) != ACTION_COUNT:
        raise RegistryError(f"{len(ACTIONS)} actions are declared, not {ACTION_COUNT}")
    if len(set(action_names)) != len(action_names):
        raise RegistryError(
            f"action names declared twice: {sorted({n for n in action_names if action_names.count(n) > 1})}")
    both = sorted(set(decl_names) & set(action_names))
    if both:
        raise RegistryError(f"names both a tool and an action: {both}")
