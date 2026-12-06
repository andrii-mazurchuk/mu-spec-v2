"""raise_issue and close_issue: root-lines turns on the store-wide issue log (S-642).

Neither changes a project file. raise_issue reads the manifest for its target's slice and names the
new issue's whole state, its identifier allocated inside build from the held issue log, which the
writer reads under the store's issue allocation hold; close_issue names the issue's next state. Each
records the running unit's issue event, then server.handle's change line; the checks are the running
unit's (service._raise_issue, issues.IssueLog.raise_issue and close), in its order.
"""

from __future__ import annotations

import datetime
from collections.abc import Mapping

from mu_spec.codec import (
    LogRecord,
    ProjectRecord,
    new_log_record,
    next_issue_id,
    thaw_value,
)
from mu_spec.refusals import CheckContext, refuse
from mu_spec.registry import Runtime
from mu_spec.writer import ISSUES_FILE, Built, IdAllocator, RootLines, WriteCall
from mu_spec.writes import (
    _canon,
    _issues,
    _merge_ids,
    _parse_id,
    _ProjectHandler,
    _slice_of,
    _who,
)

_KINDS = ("additive", "semantic")
_OPEN, _RESOLVED, _ESCALATED, _REJECTED = "open", "resolved", "escalated", "rejected"
# issues.TRANSITIONS: who may move to what
TRANSITIONS: Mapping[str, tuple[str, ...]] = {
    _OPEN: (_RESOLVED, _REJECTED, _ESCALATED),
    _ESCALATED: (_RESOLVED, _REJECTED),
}
_ISSUE_RAISED, _ISSUE_CLOSED = "issue_raised", "issue_closed"
_KEY_INPUT = "idempotency_key"


def _check_key(ctx: CheckContext) -> None:
    # service._idempotent: a key given must be a non-empty string
    key = ctx.args.get(_KEY_INPUT)
    if key is not None and (not isinstance(key, str) or not key.strip()):
        refuse("KEY_NOT_STRING")


def _round(value: object) -> int:
    """issues.IssueLog.raise_issue's max(1, int(round)); ROUND_NOT_INT where int() gives a ValueError."""
    try:
        return max(1, int(value))  # type: ignore[call-overload]
    except ValueError:
        refuse("ROUND_NOT_INT", round=value)


class RaiseIssueHandler(_ProjectHandler):
    allocates_issue = True

    def __init__(self, runtime: Runtime) -> None:
        super().__init__(runtime)
        self._issue: dict | None = None
        self.check_order = (
            self._step("key", _check_key),
            self._step("project", self._known),
            self._step("target_id", self._check_target_id),
            self._step("target", self._check_target),
            self._step("kind", self._check_kind),
            self._step("claim", self._check_claim),
            self._step("round", lambda ctx: _round(ctx.args.get("round", 1))),
        )

    @staticmethod
    def _check_target_id(ctx: CheckContext) -> None:
        raw = ctx.args.get("target")
        if isinstance(raw, str) and raw.strip():
            try:
                _parse_id(raw)
            except ValueError as exc:
                refuse("ISSUE_TARGET_ID_BAD", detail=str(exc))

    @staticmethod
    def _check_target(ctx: CheckContext) -> None:
        target = ctx.args.get("target")
        if not isinstance(target, str) or not target.strip():
            refuse("ISSUE_TARGET_REQUIRED")

    @staticmethod
    def _check_kind(ctx: CheckContext) -> None:
        if ctx.args.get("kind") not in _KINDS:
            refuse("ISSUE_KIND_BAD")

    @staticmethod
    def _check_claim(ctx: CheckContext) -> None:
        claim = ctx.args.get("claim")
        if not isinstance(claim, str) or not claim.strip():
            refuse("ISSUE_CLAIM_REQUIRED")

    def build(self, state: ProjectRecord, call: WriteCall, doc: dict, ids: IdAllocator,
              at: datetime.datetime) -> Built:
        args = call.args
        target = str(args.get("target")).strip()
        issue = {
            # read here, under the store's issue allocation hold the writer holds for this turn
            "id": next_issue_id(self._runtime.store.read_issues()),
            "project": state.name,
            "target": target,
            "target_slice": _slice_of(state.doc, _canon(target)),  # type: ignore[arg-type]
            "raised_by": thaw_value(args.get("raised_by")),
            "kind": args.get("kind"),
            "claim": str(args.get("claim")).strip(),
            "assumption": thaw_value(args.get("assumption", "")),
            "round": _round(args.get("round", 1)),
            "status": _OPEN,
            "at": at.timestamp(),
            "resolution": None,
        }
        self._issue = issue
        body = {**issue, "next": "proceed on your assumption; this is repaired in the next reconciliation, not now"}
        return Built(body, 201, manifest_at=None, root_lines=(RootLines(ISSUES_FILE, (issue,)),))

    def log_records(self, call: WriteCall, built: Built, at: datetime.datetime) -> tuple[LogRecord, ...]:
        issue = self._issue
        assert issue is not None
        event = new_log_record(_ISSUE_RAISED, issue["project"], [issue["id"], issue["target"]], {
            "kind": issue["kind"],
            "raised_by": issue["raised_by"],
            "target_slice": issue["target_slice"],
            "claim": issue["claim"],
            "assumption": issue["assumption"],
            "round": issue["round"],
        }, at)
        return (event, *super().log_records(call, built, at))


class CloseIssueHandler(_ProjectHandler):
    def __init__(self, runtime: Runtime) -> None:
        super().__init__(runtime)
        self._closed: dict | None = None
        self.check_order = (
            self._step("note", self._check_note),
            self._step("issue", self._check_issue),
            self._step("move", self._check_move),
            # the running unit's close reads no project; a call on none is refused once it would land
            self._step("project", self._known),
        )

    @staticmethod
    def _status(args: Mapping[str, object]) -> object:
        return args.get("status", _RESOLVED)

    def _check_note(self, ctx: CheckContext) -> None:
        if self._status(ctx.args) == _REJECTED and not str(ctx.args.get("note") or "").strip():
            refuse("REJECT_NEEDS_NOTE")

    def _issue(self, ctx: CheckContext) -> dict | None:
        return _issues(self._runtime.store.read_issues()).get(ctx.args.get("iid"))  # type: ignore[arg-type]

    def _check_issue(self, ctx: CheckContext) -> None:
        if self._issue(ctx) is None:
            refuse("UNKNOWN_ISSUE", iid=ctx.args.get("iid"))

    def _check_move(self, ctx: CheckContext) -> None:
        issue = self._issue(ctx)
        if issue is None:
            return
        allowed = TRANSITIONS.get(issue["status"], ())
        requested = self._status(ctx.args)
        if requested not in allowed:
            refuse("ISSUE_MOVE_BAD", iid=ctx.args.get("iid"), status=issue["status"],
                   allowed=" | ".join(allowed) if allowed else "nothing -- that is terminal", requested=requested)

    def build(self, state: ProjectRecord, call: WriteCall, doc: dict, ids: IdAllocator,
              at: datetime.datetime) -> Built:
        args = call.args
        issue = _issues(self._runtime.store.read_issues())[args.get("iid")]  # type: ignore[index]
        earlier = (issue["resolution"] or {}).get("produced", [])
        closed = {
            **issue,
            "status": self._status(args),
            "resolution": {
                "note": thaw_value(args.get("note", "")),
                "produced": _merge_ids(earlier, list(thaw_value(args.get("produced", [])))),  # type: ignore[call-overload]
                "at": at.timestamp(),
                "by": _who(args),
            },
        }
        self._closed = closed
        return Built(dict(closed), 200, manifest_at=None, root_lines=(RootLines(ISSUES_FILE, (closed,)),))

    def log_records(self, call: WriteCall, built: Built, at: datetime.datetime) -> tuple[LogRecord, ...]:
        closed = self._closed
        assert closed is not None
        return (closed_event(closed, _who(call.args), at), *super().log_records(call, built, at))


def closed_event(closed: Mapping[str, object], by: str, at: datetime.datetime) -> LogRecord:
    """service.close_issue's issue_closed event for an issue's closed state."""
    resolution = closed.get("resolution") or {}
    return new_log_record(_ISSUE_CLOSED, closed["project"], [closed["id"], closed["target"]], {  # type: ignore[arg-type]
        "status": closed["status"],
        "note": resolution.get("note", ""),  # type: ignore[union-attr]
        "produced": resolution.get("produced", []),  # type: ignore[union-attr]
        "by": by,
    }, at)
