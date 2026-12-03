"""The one adapter from a write handler to a tool function (runtime, args) -> Outcome (S-575).

write_call forms the WriteCall from a call's inputs. project_tool hands a project write to that
project's writer, so the call takes its place in the project's arrival order; on a project with no
writer it runs the handler's checks with no state on the caller's thread, writing nothing, so a
check placed before UNKNOWN_PROJECT still wins. create_tool, fork_tool and inbox_tool hand the call
to the registry's create, fork and request. No tool function here reads runtime.ship, a store write
member or the declared input shape. Every exception other than a Refused propagates unchanged.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping

from mu_spec.keys import KEYED_TOOLS
from mu_spec.refusals import CheckContext, Refused, refusal_body, run_checks
from mu_spec.registry import CreateHandler, ForkHandler, InboxHandler, Runtime
from mu_spec.writer import Outcome, WriteCall, WriteHandler

ToolFn = Callable[[Runtime, Mapping[str, object]], Outcome]
PROJECT_INPUT = "project"  # filled from the path's {project} or the body as the request server forms args
ACTOR_INPUT = "actor"
KEY_INPUT = "idempotency_key"
DRY_RUN_INPUT = "dry_run"


class NoProjectStep(Exception):
    """A programming error: a project write's check order admitted a call naming no existing project."""

    def __init__(self, tool: str) -> None:
        super().__init__(tool)
        self.tool = tool


def write_call(tool: str, args: Mapping[str, object], takes_dry_run: bool) -> WriteCall:
    actor = args.get(ACTOR_INPUT)
    key = args.get(KEY_INPUT) if tool in KEYED_TOOLS else None
    # service.preview_amendment: body.get("dry_run") is True
    dry_run = takes_dry_run and args.get(DRY_RUN_INPUT) is True
    return WriteCall(
        tool=tool,
        args=args,
        actor=actor if isinstance(actor, str) else None,
        key=key if isinstance(key, str) and key else None,
        dry_run=dry_run,
    )


def project_tool(tool: str, factory: Callable[[Runtime], WriteHandler], takes_dry_run: bool = False) -> ToolFn:
    def run(runtime: Runtime, args: Mapping[str, object]) -> Outcome:
        call = write_call(tool, args, takes_dry_run)
        handler = factory(runtime)
        project = args.get(PROJECT_INPUT)
        name = project if isinstance(project, str) else None
        writer = runtime.registry.writer(name) if name is not None else None
        if writer is not None:
            return writer.submit(call, handler)
        try:
            run_checks(handler.check_order, CheckContext(name, None, args))
        except Refused as r:
            if call.dry_run:
                return handler.recast_dry(r)
            return Outcome(r.status, refusal_body(r))
        raise NoProjectStep(tool)

    return run


def create_tool(tool: str, factory: Callable[[Runtime], CreateHandler]) -> ToolFn:
    def run(runtime: Runtime, args: Mapping[str, object]) -> Outcome:
        return runtime.registry.create(write_call(tool, args, False), factory(runtime))

    return run


def fork_tool(tool: str, factory: Callable[[Runtime], ForkHandler]) -> ToolFn:
    def run(runtime: Runtime, args: Mapping[str, object]) -> Outcome:
        return runtime.registry.fork(write_call(tool, args, False), factory(runtime))

    return run


def inbox_tool(tool: str, factory: Callable[[Runtime], InboxHandler]) -> ToolFn:
    def run(runtime: Runtime, args: Mapping[str, object]) -> Outcome:
        return runtime.registry.request(write_call(tool, args, False), factory(runtime))

    return run
