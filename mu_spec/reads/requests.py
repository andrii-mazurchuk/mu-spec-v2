"""The request reads: list_requests and get_request, answered from the held request inbox.

A message's current state is the last inbox line for its identifier, listed in the order identifiers
first appear, as the running unit's append-only inbox reads it. Neither tool reads a project record.
"""

from __future__ import annotations

from collections.abc import Mapping

from mu_spec.reads.graph import answer, message_json, messages
from mu_spec.refusals import CheckContext, CheckOrder, refuse
from mu_spec.writer import Outcome


def list_requests(runtime, args: Mapping[str, object]) -> Outcome:
    def form(ctx: CheckContext) -> dict:
        rows = messages(runtime.store.read_inbox(), status=ctx.args.get("status"), project=ctx.args.get("project"),
                        kind=ctx.args.get("type"), target=ctx.args.get("target"))
        return {"messages": [message_json(m) for m in rows]}

    return answer(runtime, args, (), form, held=False)


def _found(runtime, mid: object) -> Mapping | None:
    return next((m for m in messages(runtime.store.read_inbox()) if m["id"] == mid), None)


def get_request(runtime, args: Mapping[str, object]) -> Outcome:
    def check_known(ctx: CheckContext) -> None:
        if _found(runtime, ctx.args.get("mid")) is None:
            refuse("UNKNOWN_MESSAGE", mid=ctx.args.get("mid"))

    order: CheckOrder = (("message", check_known),)
    return answer(runtime, args, order, lambda ctx: message_json(_found(runtime, ctx.args.get("mid"))), held=False)  # type: ignore[arg-type]
