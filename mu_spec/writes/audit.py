"""record_audit: its own path, never a writer turn (S-642).

The call is checked against the project's committed state in the running unit's order
(service.record_audit); a refusal is answered as an Outcome. The audit record is appended to the
lifecycle log by the store, and an append that fails answers AUDIT_NOT_RECORDED; otherwise the answer
is the record as written, then the change line, whose failure is dropped.
"""

from __future__ import annotations

from collections.abc import Mapping

from mu_spec.codec import FILE_LINES, ProjectRecord, new_log_record, thaw_value
from mu_spec.refusals import (
    Check,
    CheckContext,
    CheckOrder,
    Refused,
    refusal_body,
    refuse,
    run_checks,
)
from mu_spec.registry import Runtime
from mu_spec.writer import Outcome
from mu_spec.writes import _canon, _change_line, _issues, _parse_id, _who

AUDIT_LAYERS: tuple[str, ...] = ("I", "B", "A", "S", "T", "slice", "final", "delta")
AUDIT_OUTCOMES: tuple[str, ...] = ("pass", "flagged")
_AUDIT_KIND = "audit"
_SLICE_PREFIX = "slice:"
_TOOL = "record_audit"


def _strings(args: Mapping[str, object], field: str) -> list[str]:
    raw = args.get(field, [])
    if not isinstance(raw, (list, tuple)) or not all(isinstance(x, str) and x.strip() for x in raw):
        refuse({"scope": "SCOPE_NOT_LIST", "questions": "AUDIT_QUESTIONS_BAD", "issues": "AUDIT_ISSUES_BAD"}[field])
    return [x.strip() for x in raw]


def _entry_ids(state: ProjectRecord) -> set[str]:
    """Every identifier any entry file holds, retired ones included (the graph's get)."""
    return {c for f in state.files.values() if f.form == FILE_LINES for line in f.lines
            if isinstance(line.doc, Mapping) and (c := _canon(str(line.doc.get("id")))) is not None}


def _check_scope_required(ctx: CheckContext) -> None:
    if not _strings(ctx.args, "scope"):
        refuse("SCOPE_REQUIRED")


def _check_project(ctx: CheckContext) -> None:
    if ctx.state is None:
        refuse("UNKNOWN_PROJECT", project=ctx.project)


def _check_scope(ctx: CheckContext) -> None:
    state: ProjectRecord = ctx.state  # type: ignore[assignment]
    slices = state.doc.get("slices") or {}
    known = _entry_ids(state)
    for ref in _strings(ctx.args, "scope"):
        if ref.startswith(_SLICE_PREFIX):
            if ref[len(_SLICE_PREFIX):] not in slices:
                refuse("SCOPE_NO_SLICE", name=ref[len(_SLICE_PREFIX):])
            continue
        try:
            ident = _parse_id(ref)
        except ValueError as exc:
            refuse("SCOPE_ID_BAD", detail=str(exc))
        name = f"{ident[0]}-{ident[1]:02d}"
        if name not in known:
            refuse("SCOPE_ID_ABSENT", id=name)


def _check_layer(ctx: CheckContext) -> None:
    if ctx.args.get("layer") not in AUDIT_LAYERS:
        refuse("AUDIT_LAYER_BAD")


def _check_outcome(ctx: CheckContext) -> None:
    if ctx.args.get("outcome") not in AUDIT_OUTCOMES:
        refuse("AUDIT_OUTCOME_BAD")


def _note(args: Mapping[str, object]) -> str:
    note = args.get("note")
    if note is not None and not isinstance(note, str):
        refuse("AUDIT_NOTE_NOT_STRING")
    return (note or "").strip()


def _check_flags(ctx: CheckContext) -> None:
    cited, note, outcome = _strings(ctx.args, "issues"), _note(ctx.args), ctx.args.get("outcome")
    if outcome == "flagged" and not cited:
        if ctx.args.get("layer") != "slice":
            refuse("AUDIT_ISSUES_REQUIRED")
        if not note:
            refuse("AUDIT_NOTE_REQUIRED")
    if outcome == "pass" and cited:
        refuse("AUDIT_ISSUES_ON_PASS")


def _issue_check(runtime: Runtime) -> Check:
    def check(ctx: CheckContext) -> None:
        held = _issues(runtime.store.read_issues())
        for iid in _strings(ctx.args, "issues"):
            issue = held.get(iid)
            if issue is None or issue["project"] != ctx.project:
                refuse("AUDIT_ISSUE_ABSENT", iid=iid, project=ctx.project)

    return check


def _check_free(ctx: CheckContext) -> None:
    for field, key in (("auditor", "AUDIT_AUDITOR_BAD"), ("run_id", "AUDIT_RUN_ID_BAD")):
        value = ctx.args.get(field)
        if value is not None and not isinstance(value, str):
            refuse(key)


def _order(runtime: Runtime) -> CheckOrder:
    """The record_audit group, in the running unit's order."""
    return (
        ("scope_list", lambda ctx: _strings(ctx.args, "scope")),  # type: ignore[arg-type,return-value]
        ("scope_required", _check_scope_required),
        ("project", _check_project),
        ("scope", _check_scope),
        ("layer", _check_layer),
        ("questions", lambda ctx: _strings(ctx.args, "questions")),  # type: ignore[arg-type,return-value]
        ("outcome", _check_outcome),
        ("issues_list", lambda ctx: _strings(ctx.args, "issues")),  # type: ignore[arg-type,return-value]
        ("note", lambda ctx: _note(ctx.args)),  # type: ignore[arg-type,return-value]
        ("flags", _check_flags),
        ("issues", _issue_check(runtime)),
        ("free", _check_free),
    )


def record_audit(runtime: Runtime, args: Mapping[str, object]) -> Outcome:
    project = args.get("project")
    try:
        state = runtime.store.read(project) if isinstance(project, str) else None
        run_checks(_order(runtime), CheckContext(project, state, args))  # type: ignore[arg-type]
    except Refused as r:
        return Outcome(r.status, refusal_body(r))
    scope, cited, note = _strings(args, "scope"), _strings(args, "issues"), _note(args)
    facts: dict[str, object] = {
        "layer": args.get("layer"),
        "questions": _strings(args, "questions"),
        "outcome": args.get("outcome"),
        "issues": cited,
        "auditor": thaw_value(args.get("auditor")),
        "run_id": thaw_value(args.get("run_id")),
    }
    if note:
        facts["note"] = note
    facts["by"] = _who(args)
    at = runtime.clock.now()
    record = new_log_record(_AUDIT_KIND, project, scope + cited, facts, at)  # type: ignore[arg-type]
    try:
        written = runtime.store.append_log(record)
    except OSError:
        try:
            refuse("AUDIT_NOT_RECORDED")
        except Refused as r:
            return Outcome(r.status, refusal_body(r))
    outcome = Outcome(201, thaw_value(written.doc))  # type: ignore[arg-type]
    try:
        runtime.store.append_log(_change_line(_TOOL, args, outcome.status, outcome.body, None, at))
    except Exception:  # noqa: BLE001, S110 -- a change line that cannot be written is dropped
        pass
    return outcome
