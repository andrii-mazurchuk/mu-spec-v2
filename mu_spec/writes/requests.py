"""post_request and resolve_request: the registry's inbox handlers (S-642).

Each checks a call against the held inbox in the running unit's order (inbox.Inbox.post and resolve)
and names the message state the registry appends: a new pending message, or the resolved state of an
existing one. post_request records the running unit's request event; both leave server.handle's
change line.
"""

from __future__ import annotations

import datetime
from collections.abc import Mapping

from mu_spec.codec import Inbox, LogRecord, new_log_record, thaw_value
from mu_spec.refusals import CheckContext, CheckOrder, refuse
from mu_spec.registry import Runtime
from mu_spec.writer import Built, WriteCall
from mu_spec.writes import _change_line, _merge_ids, _messages, _who

# inbox.TYPES: name -> (the layers its first entry may sit at, whether it creates a project), in order
MESSAGE_TYPES: Mapping[str, tuple[tuple[str, ...], bool]] = {
    "initiate": (("I",), True),
    "feature": (("I",), False),
    "correction": (("I", "B"), False),
    "verification": (("T",), False),
    "comment": ((), False),
    "question": ((), False),
}
_PENDING, _ACCEPTED, _REJECTED = "pending", "accepted", "rejected"
_REQUEST_KIND = "request"


def _type_of(args: Mapping[str, object]) -> object:
    kind = args.get("type")
    return kind if isinstance(kind, str) and kind in MESSAGE_TYPES else None


class PostRequestHandler:
    def __init__(self, runtime: Runtime) -> None:
        self._runtime = runtime
        self.check_order: CheckOrder = (
            ("type", self._check_type),
            ("title", self._check_title),
            ("project", self._check_project),
            ("targets", self._check_targets),
        )

    @staticmethod
    def _check_type(ctx: CheckContext) -> None:
        if _type_of(ctx.args) is None:
            refuse("REQUEST_TYPE_BAD", types=tuple(MESSAGE_TYPES))

    @staticmethod
    def _check_title(ctx: CheckContext) -> None:
        title = ctx.args.get("title")
        if not isinstance(title, str) or not title.strip():
            refuse("REQUEST_TITLE_REQUIRED")

    @staticmethod
    def _check_project(ctx: CheckContext) -> None:
        kind = _type_of(ctx.args)
        project = ctx.args.get("project")
        if MESSAGE_TYPES[kind][1]:  # type: ignore[index]
            if project is not None and not isinstance(project, str):
                refuse("REQUEST_PROJECT_NOT_STRING")
        elif not isinstance(project, str) or not project.strip():
            refuse("REQUEST_PROJECT_REQUIRED", type=kind)

    @staticmethod
    def _check_targets(ctx: CheckContext) -> None:
        targets = ctx.args.get("targets") or []
        if not isinstance(targets, (list, tuple)) or not all(isinstance(t, str) for t in targets):
            refuse("REQUEST_TARGETS_BAD")

    def build(self, inbox: Inbox | None, call: WriteCall,
              at: datetime.datetime) -> tuple[tuple[Mapping[str, object], ...], Built]:
        args = call.args
        kind = str(args.get("type"))
        message = {
            "id": f"msg-{len(_messages(inbox)) + 1:04d}",
            "type": kind,
            "title": str(args.get("title")).strip(),
            "body": thaw_value(args.get("body", "")),
            "project": args.get("project"),
            "targets": list(thaw_value(args.get("targets") or [])),  # type: ignore[call-overload]
            "origin": thaw_value(args.get("origin", "unknown")),
            "status": _PENDING,
            "at": at.timestamp(),
            "resolution": None,
        }
        layers = MESSAGE_TYPES[kind][0]
        body = {
            "message_id": message["id"],
            "status": message["status"],
            "type": kind,
            "may_originate_at": list(layers),
            "next": (
                "an agent will read this from the inbox and decide what changes"
                if layers
                else "recorded; this type never changes the graph on its own"
            ),
        }
        self._message = message
        return (message,), Built(body, 201)

    def log_records(self, call: WriteCall, built: Built, at: datetime.datetime) -> tuple[LogRecord, ...]:
        message = self._message
        event = new_log_record(_REQUEST_KIND, message["project"], [message["id"]], {
            "type": message["type"],
            "origin": message["origin"],
            "title": message["title"],
            "may_originate_at": list(built.body["may_originate_at"]),  # type: ignore[call-overload]
        }, at)
        return (event, _change_line(call.tool, call.args, built.status, built.body, None, at))


class ResolveRequestHandler:
    def __init__(self, runtime: Runtime) -> None:
        self._runtime = runtime
        self.check_order: CheckOrder = (
            ("status", self._check_status),
            ("message", self._check_message),
            ("pending", self._check_pending),
        )

    @staticmethod
    def _status(args: Mapping[str, object]) -> object:
        return args.get("status", _ACCEPTED)

    def _check_status(self, ctx: CheckContext) -> None:
        if self._status(ctx.args) not in (_ACCEPTED, _REJECTED):
            refuse("RESOLUTION_STATUS_BAD")

    @staticmethod
    def _message(ctx: CheckContext) -> dict | None:
        return _messages(ctx.state).get(ctx.args.get("mid"))  # type: ignore[arg-type]

    def _check_message(self, ctx: CheckContext) -> None:
        if self._message(ctx) is None:
            refuse("UNKNOWN_MESSAGE", mid=ctx.args.get("mid"))

    def _check_pending(self, ctx: CheckContext) -> None:
        message = self._message(ctx)
        if message is not None and message["status"] != _PENDING:
            refuse("MESSAGE_CLOSED", mid=ctx.args.get("mid"), status=message["status"])

    def build(self, inbox: Inbox | None, call: WriteCall,
              at: datetime.datetime) -> tuple[tuple[Mapping[str, object], ...], Built]:
        args = call.args
        message = _messages(inbox)[args.get("mid")]  # type: ignore[index]
        earlier = (message["resolution"] or {}).get("produced", [])
        resolved = {
            **message,
            "status": self._status(args),
            "resolution": {
                "note": thaw_value(args.get("note", "")),
                "produced": _merge_ids(earlier, list(thaw_value(args.get("produced", [])))),  # type: ignore[call-overload]
                "at": at.timestamp(),
                "by": _who(args),
            },
        }
        return (resolved,), Built(dict(resolved), 200)

    def log_records(self, call: WriteCall, built: Built, at: datetime.datetime) -> tuple[LogRecord, ...]:
        return (_change_line(call.tool, call.args, built.status, built.body, None, at),)
