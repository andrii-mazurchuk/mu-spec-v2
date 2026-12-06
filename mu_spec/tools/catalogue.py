"""The one binding of the 41 declared tools to their handlers, discovery and the lookup by path (S-626).

TOOLS is built at import from DECLS and four handler tables, each owned by its handler entry:
READ_HANDLERS (25 read functions under mu_spec.reads), WRITE_TOOLS (11 write handlers under
mu_spec.writes, bound through the one adapter in mu_spec.writes.bind), DOC_TOOLS (2 functions of
mu_spec.docs) and SHIP_TOOLS (3 tools from mu_spec.ship.part's TOOL_HANDLERS). The four key sets are
disjoint and their union is exactly the DECLS names, checked at import. Handler modules are imported by
the dotted names the tables give; no package is scanned.

dispatch runs no check of its own, never reads a tool's input_schema and passes the Runtime on unread.
The person-only actions and the dashboard-only reads are routes of the four DASH_ROUTE_MODULES, which
this module never imports, so none of them is ever a tool, listed or found here.
"""

from __future__ import annotations

import importlib
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from types import MappingProxyType

from mu_spec.docs import DOC_TOOLS
from mu_spec.reads import READ_HANDLERS
from mu_spec.refusals import Refused, refusal_body, refuse
from mu_spec.registry import Runtime
from mu_spec.tools.schemas import DECLS, ToolSchema
from mu_spec.writer import Outcome
from mu_spec.writes import WRITE_TOOLS
from mu_spec.writes.bind import ToolFn, create_tool, fork_tool, inbox_tool, project_tool


@dataclass(frozen=True)
class ToolDecl:
    schema: ToolSchema  # from DECLS: name, description, input_schema, method, path
    handler: Callable[[Runtime, Mapping[str, object]], Outcome]


UNIT_NAME = "mu-spec"  # the running unit's server.UNIT_NAME, the discovery answer's 'unit'
DOCS_MODULE = "mu_spec.docs"
SHIP_MODULE = "mu_spec.ship.part"
SHIP_TOOLS: tuple[str, ...] = ("auto_ship", "check_ship_access", "get_emission")
OWN_KIND = "own"  # a WRITE_TOOLS bind kind naming the tool function itself
BIND: Mapping[str, Callable[..., ToolFn]] = MappingProxyType({
    "project": project_tool, "create": create_tool, "fork": fork_tool, "inbox": inbox_tool,
})

READ_MEMBERS: Mapping[str, tuple[str, ...]] = MappingProxyType({
    "store": ("project_names", "read", "read_inbox", "read_issues", "read_log"),
    "ship": ("run_view", "marked_view", "identity"),
})  # with runtime.config and runtime.clock, everything a read handler may reach
READ_FORBIDDEN_ATTRS: tuple[str, ...] = (
    "registry", "writer", "submit", "snapshot", "write_record", "replace_file", "create_project", "append_inbox",
    "append_issues", "allocating_issues", "append_lines", "append_key_line", "append_log",
    "assets", "prompts", "learn_identity", "press_ship", "press_rollback", "auto_ship", "check_access",
)  # never read (ast.Load) in a module under mu_spec.reads
DASH_ROUTE_MODULES: tuple[str, ...] = (
    "mu_spec.declarations",      # ACTIONS, the 8 person-only actions, and find_action
    "mu_spec.dash.actionroute",  # route_action, the one path a person-only action request takes
    "mu_spec.dash.read",         # SCREEN_METHOD, SCREEN_PATH ('/dash/screen'), answer_screen
    "mu_spec.dash.progress",     # PROGRESS_METHOD, PROGRESS_PATH ('/dash/progress'), answer_progress
)  # the dashboard route modules: every route that is not a tool; this module imports none of them


def _check_tables(names: Iterable[str], tables: Iterable[Iterable[str]]) -> None:
    """The four key sets are disjoint and their union is names; AssertionError naming the first breach."""
    declared = list(names)
    bound: set[str] = set()
    for table in tables:
        for tool in table:
            assert tool not in bound, f"tool {tool!r} is bound by two handler tables"
            assert tool in declared, f"tool {tool!r} is bound but not declared in DECLS"
            bound.add(tool)
    for tool in declared:
        assert tool in bound, f"tool {tool!r} is declared in DECLS but bound by no handler table"


def _function(module: str, symbol: str) -> Callable:
    return getattr(importlib.import_module(module), symbol)


def _ship_handlers() -> Mapping[str, Callable[[Runtime, Mapping[str, object]], Outcome]]:
    handlers = importlib.import_module(SHIP_MODULE).TOOL_HANDLERS
    assert set(handlers) == set(SHIP_TOOLS), f"{SHIP_MODULE}.TOOL_HANDLERS keys {sorted(handlers)} are not SHIP_TOOLS"
    return handlers


def _write_handler(tool: str) -> ToolFn:
    module, symbol, kind, takes_dry_run = WRITE_TOOLS[tool]
    target = _function(module, symbol)
    if kind == OWN_KIND:
        return target
    if kind == "project":
        return BIND[kind](tool, target, takes_dry_run)
    return BIND[kind](tool, target)


def _handlers() -> dict[str, Callable[[Runtime, Mapping[str, object]], Outcome]]:
    _check_tables((s.name for s in DECLS), (READ_HANDLERS, WRITE_TOOLS, DOC_TOOLS, SHIP_TOOLS))
    out: dict[str, Callable[[Runtime, Mapping[str, object]], Outcome]] = {}
    for tool, (module, symbol) in READ_HANDLERS.items():
        out[tool] = _function(module, symbol)
    for tool in WRITE_TOOLS:
        out[tool] = _write_handler(tool)
    for tool, symbol in DOC_TOOLS.items():
        out[tool] = _function(DOCS_MODULE, symbol)
    ship = _ship_handlers()
    for tool in SHIP_TOOLS:
        out[tool] = ship[tool]
    return out


_HANDLERS = _handlers()
TOOLS: tuple[ToolDecl, ...] = tuple(ToolDecl(s, _HANDLERS[s.name]) for s in DECLS)
_BY_NAME: Mapping[str, ToolDecl] = MappingProxyType({d.schema.name: d for d in TOOLS})
READ_TOOLS: tuple[str, ...] = tuple(
    s.name for s in DECLS if s.name in READ_HANDLERS or s.name == "get_emission"
)  # every tool the read-only stand-in must answer


# -- the lookup by path (the running unit's server._ROUTES patterns) ----------------------------------

# each path parameter's pattern in the running unit's route table; an identifier is
# identifiers.SEPARATOR_CLASS between a layer letter and its number, with units.SUFFIX_PATTERN optional
_NAME = r"[A-Za-z0-9_-]+"
_ID = r"[A-Z][" + re.escape("-·") + r"][0-9]+(?:" + re.escape("-T") + "|" + re.escape(":T") + r")?"
_PARAM_PATTERNS: Mapping[str, str] = MappingProxyType({
    "project": _NAME, "mid": _NAME, "slice": _NAME, "iid": _NAME, "entry": _ID, "id": _ID, "name": r"[^/]+",
})
_PARAM = re.compile(r"\{(\w+)\}")


def _route(path: str) -> re.Pattern[str]:
    out, at = [], 0
    for m in _PARAM.finditer(path):
        out.append(re.escape(path[at:m.start()]))
        out.append(f"(?P<{m.group(1)}>{_PARAM_PATTERNS[m.group(1)]})")
        at = m.end()
    out.append(re.escape(path[at:]))
    return re.compile("^" + "".join(out) + "$")


def _literal_first(d: ToolDecl) -> tuple[bool, ...]:
    """A literal segment sorts before a parameter at the same position, whatever the listing order."""
    return tuple(_PARAM.fullmatch(seg) is not None for seg in d.schema.path.split("/"))


_ROUTES: tuple[tuple[ToolDecl, re.Pattern[str]], ...] = tuple(
    (d, _route(d.schema.path)) for d in sorted(TOOLS, key=_literal_first)
)


def list_tools() -> list[dict]:
    """TOOLS in order, each as the running unit's discovery entry."""
    return [
        {"name": d.schema.name, "description": d.schema.description, "method": d.schema.method,
         "path": d.schema.path, "input_schema": d.schema.input_schema}
        for d in TOOLS
    ]


def discovery_body() -> dict:
    """The GET /tools answer."""
    return {"unit": UNIT_NAME, "tools": list_tools()}


def find_tool(method: str, path: str) -> tuple[ToolDecl, dict[str, str]] | None:
    """The tool whose method and path pattern match, with the path's parameters."""
    for d, pattern in _ROUTES:
        if d.schema.method != method:
            continue
        match = pattern.match(path)
        if match is not None:
            return d, match.groupdict()
    return None


def dispatch(runtime: Runtime, name: str, args: Mapping[str, object]) -> Outcome:
    """The named tool's answer; an unknown name is refused UNKNOWN_TOOL."""
    decl = _BY_NAME.get(name)
    if decl is None:
        try:
            refuse("UNKNOWN_TOOL")
        except Refused as r:
            return Outcome(r.status, refusal_body(r))
    return decl.handler(runtime, args)
