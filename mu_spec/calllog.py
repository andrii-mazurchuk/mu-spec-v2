"""A tool call's inputs as CallArgs, which POSTs the server records itself, and its mutation record (S-849).

tool_args is the one place a call's inputs are formed: the body with the path parameters merged in,
the body as sent kept apart for the key digest. The server records a POST the router answers as
unrouted, a POST read tool's call and every dry run of a write tool; every other POST is recorded on
its own path by the writer, the registry or the Ship part, so no POST is logged twice and none goes
unlogged. record_call leaves the running unit's server.handle change line for it.
"""

from __future__ import annotations

import datetime
from collections.abc import Mapping

from mu_spec.actions import action_actor
from mu_spec.codec import MUTATION_KIND, _dumps, new_log_record, thaw_value
from mu_spec.keys import CallArgs
from mu_spec.registry import Runtime
from mu_spec.writes import WRITE_TOOLS
from mu_spec.writes.bind import write_call

__all__ = [
    "ROUTER_LOGGED_TOOLS", "UNROUTED_STATUSES", "dry_run_call", "record_call", "server_records", "tool_args",
]

ROUTER_LOGGED_TOOLS = ("score_slicing", "audit_diff")   # the POST-declared read tools; 2
UNROUTED_STATUSES = (404, 405)   # a POST the router answers with one of these is unrouted

# the running unit's server.handle change line
_UNROUTED = "unrouted"
_LOG_CLIP = 2048


def tool_args(body: Mapping[str, object], params: Mapping[str, str]) -> CallArgs:
    """The call's merged inputs (the body, each path parameter set over it), the body as sent apart."""
    return CallArgs({**body, **params}, sent=body)


def dry_run_call(tool: str, args: Mapping[str, object]) -> bool:
    """Whether the writer would take the call as a dry run; never for a tool that takes no dry_run."""
    spec = WRITE_TOOLS.get(tool)
    return spec is not None and spec[3] and write_call(tool, args, True).dry_run


def server_records(tool: str, args: Mapping[str, object]) -> bool:
    """Whether the router, not the writer, records the call: a POST read tool or a dry run."""
    return tool in ROUTER_LOGGED_TOOLS or dry_run_call(tool, args)


def _clip(value: object) -> object:
    """server._clip: the value, or its JSON text cut at _LOG_CLIP with '...' after."""
    text = _dumps(value, ensure_ascii=False, default=str).decode("utf-8")
    return value if len(text) <= _LOG_CLIP else text[:_LOG_CLIP] + "..."


def record_call(runtime: Runtime, tool: str | None, method: str, path: str, body: Mapping[str, object],
                x_actor: str | None, status: int, result: Mapping[str, object], at: datetime.datetime) -> None:
    """Append the call's one mutation record; a failed append is swallowed."""
    sent = thaw_value(body)
    answer = thaw_value(result)
    project: str | None = None
    for source in (sent, answer):
        if isinstance(source, dict) and isinstance(source.get("project"), str):
            project = source["project"]
            break
    facts = {
        "route": _UNROUTED if tool is None else tool,
        "path": path,
        "actor": action_actor(body, x_actor),
        "status": status,
        "body": _clip(sent),
        "result": _clip(answer),
    }
    try:
        runtime.store.append_log(new_log_record(MUTATION_KIND, project or None, [], facts, at))
    except OSError:
        pass
