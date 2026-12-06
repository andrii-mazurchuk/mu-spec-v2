"""split_slice and submit_proposal: manifest turns over the slices and the stored files they rewrite (S-642).

split_slice moves members of a slice into a new one, refused SPLIT_BREAKS_SLICES when the graph
engine finds the split adds a slice-structure finding, then stores the manifest and rewrites the
entry files of each layer something moved in, as the running unit's storage.split_slice does.
submit_proposal records a proposed partition in the proposal state and changes nothing else. Both are
checked in the running unit's order (service.split_slice, service.propose).
"""

from __future__ import annotations

import datetime
from collections.abc import Mapping

from mu_spec.codec import (
    PROPOSAL_NAME,
    LogRecord,
    ProjectRecord,
    new_log_record,
    thaw_value,
)
from mu_spec.refusals import CheckContext, refuse
from mu_spec.registry import Runtime
from mu_spec.rules.graph import gate_report, slice_findings, split_view, view_of
from mu_spec.writer import Built, IdAllocator, Rewrite, WriteCall
from mu_spec.writes import (
    _canon,
    _id_text,
    _manifest_doc,
    _parse_id,
    _ProjectHandler,
    _render_entries,
    _stored_entries,
)

_SLICED_DIRS = (("B", "behaviour"), ("A", "architecture"), ("S", "spec"))
_HOLDING_FILE = "behaviour/_unassigned.jsonl"
# slice_gates.module_gates' kinds, the findings a split reports as made_unsound
_MODULE_KINDS = ("split_ownership", "bad_module_import", "undeclared_path")
_SLICING_KIND = "slicing"


def _into(args: Mapping[str, object]) -> str:
    return str(args.get("into")).strip()


def _moving(args: Mapping[str, object]) -> list[str]:
    out: list[str] = []
    for raw in args.get("members") or []:  # type: ignore[attr-defined]
        try:
            name = _id_text(_parse_id(str(raw)))
        except ValueError as exc:
            refuse("MEMBERS_ID_BAD", detail=str(exc))
        if name not in out:
            out.append(name)
    return out


def _members(state: ProjectRecord, name: str) -> set[str]:
    body = (state.doc.get("slices") or {}).get(name)  # type: ignore[union-attr]
    members = body.get("members", []) if isinstance(body, Mapping) else []
    return {_canon(str(m)) or str(m) for m in members}


def _all_entries(state: ProjectRecord) -> dict[str, Mapping[str, object]]:
    """id -> entry, over the entry files in storage.load_all's order, a later file's copy kept."""
    files = state.files
    order = [p for p in ("intent.jsonl", "tests.jsonl") if p in files]
    for _layer, directory in _SLICED_DIRS:
        order += sorted(p for p in files if p.startswith(directory + "/") and p.count("/") == 1)
    out: dict[str, Mapping[str, object]] = {}
    for relpath in order:
        for entry in _stored_entries(files[relpath]):
            name = _canon(str(entry.get("id")))
            if name is not None:
                out[name] = entry
    return out


def _new_findings(before: list[dict], after: list[dict]) -> list[dict]:
    was = {(f["kind"], f["slice"]) for f in before}
    return [f for f in after if (f["kind"], f["slice"]) not in was]


class SplitSliceHandler(_ProjectHandler):
    def __init__(self, runtime: Runtime) -> None:
        super().__init__(runtime)
        self._moved: list[str] = []
        self.check_order = (
            self._step("into", self._check_into),
            self._step("members", self._check_members),
            self._step("member_ids", lambda ctx: _moving(ctx.args)),  # type: ignore[arg-type,return-value]
            self._step("project", self._known),
            self._step("source", self._check_source),
            self._step("new_slice", self._check_new),
            self._step("held", self._check_held),
            self._step("structure", self._check_structure),
        )

    @staticmethod
    def _check_into(ctx: CheckContext) -> None:
        into = ctx.args.get("into")
        if not isinstance(into, str) or not into.strip():
            refuse("SPLIT_INTO_REQUIRED")

    @staticmethod
    def _check_members(ctx: CheckContext) -> None:
        members = ctx.args.get("members")
        if not isinstance(members, (list, tuple)) or not members:
            refuse("SPLIT_MEMBERS_REQUIRED")

    @staticmethod
    def _check_source(ctx: CheckContext) -> None:
        slices = ctx.state.doc.get("slices") or {}  # type: ignore[attr-defined]
        if ctx.args.get("slice") not in slices:
            refuse("SPLIT_UNKNOWN_SLICE", slice=ctx.args.get("slice"), known=", ".join(sorted(slices)) or "none")

    @staticmethod
    def _check_new(ctx: CheckContext) -> None:
        into = _into(ctx.args)
        if into in (ctx.state.doc.get("slices") or {}):  # type: ignore[attr-defined]
            refuse("SLICE_EXISTS", into=into)

    @staticmethod
    def _check_held(ctx: CheckContext) -> None:
        stray = set(_moving(ctx.args)) - _members(ctx.state, str(ctx.args.get("slice")))  # type: ignore[arg-type]
        if stray:
            refuse("SPLIT_NOT_MEMBERS", ids=", ".join(sorted(stray)), verb="is" if len(stray) == 1 else "are",
                   slice=ctx.args.get("slice"))

    @staticmethod
    def _check_structure(ctx: CheckContext) -> None:
        state: ProjectRecord = ctx.state  # type: ignore[assignment]
        before = view_of(state)
        source, into = str(ctx.args.get("slice")), _into(ctx.args)
        conflicts = _new_findings(slice_findings(before), slice_findings(split_view(before, source, into, _moving(ctx.args))))
        if conflicts:
            refuse("SPLIT_BREAKS_SLICES", extra={
                "project": state.name, "source": source, "into": into, "split": False, "reason": None,
                "slice_findings": conflicts,
            })

    def build(self, state: ProjectRecord, call: WriteCall, doc: dict, ids: IdAllocator,
              at: datetime.datetime) -> Built:
        source, into = str(call.args.get("slice")), _into(call.args)
        moving = _moving(call.args)
        self._moved = sorted(moving)
        slices = {name: {**body, "members": list(body.get("members", []))}
                  for name, body in (doc.get("slices") or {}).items()}
        placed = _members(state, source)
        remaining = sorted(placed - set(moving))
        slices[source]["members"] = remaining
        slices[into] = {"members": list(moving), "type": "slice"}
        stored = _manifest_doc(doc, slices=slices)
        doc.clear()
        doc.update(stored)

        # storage.split_slice: only the layers something moves in, each entry in its slice's file
        entries = _all_entries(state)
        rewrites: list[Rewrite] = []
        layers = {name[0] for name in moving}
        for layer, directory in _SLICED_DIRS:
            if layer not in layers:
                continue
            if layer == "B" and _HOLDING_FILE in state.files:
                held = [e for e in _stored_entries(state.files[_HOLDING_FILE])
                        if _canon(str(e.get("id"))) not in placed]
                rewrites.append(Rewrite(_HOLDING_FILE, _render_entries(held)))
            for name in (source, into):
                members = [entries[i] for i in stored["slices"][name]["members"] if i in entries and i[0] == layer]
                relpath = f"{directory}/{name}.jsonl"
                if members or relpath in state.files:
                    rewrites.append(Rewrite(relpath, _render_entries(members)))

        before, after = gate_report(view_of(state)), gate_report(view_of(ProjectRecord.from_doc(
            state.name, doc, state.logs, state.keys, state.files)))
        was = {(f["kind"], f["id"]) for f in before["findings"] if f["kind"] in _MODULE_KINDS}  # type: ignore[union-attr]
        body = {
            "project": state.name,
            "source": source,
            "into": into,
            "split": True,
            "moved": self._moved,
            "remaining": remaining,
            "made_unsound": [thaw_value(f) for f in after["findings"]  # type: ignore[union-attr]
                             if f["kind"] in _MODULE_KINDS and (f["kind"], f["id"]) not in was],
        }
        return Built(body, 200, rewrites=tuple(rewrites), manifest_at=0)

    def log_records(self, call: WriteCall, built: Built, at: datetime.datetime) -> tuple[LogRecord, ...]:
        event = new_log_record(_SLICING_KIND, built.body["project"], list(self._moved), {  # type: ignore[arg-type]
            "source": built.body["source"],
            "into": built.body["into"],
            "note": thaw_value(call.args.get("note", "")),
        }, at)
        return (event, *super().log_records(call, built, at))


# -- submit_proposal ----------------------------------------------------------------------------------


def _proposal_state(state: object) -> dict:
    """service._read_proposal: the stored proposal state, {} when absent or unreadable."""
    stored = state.files.get(PROPOSAL_NAME) if isinstance(state, ProjectRecord) else None
    doc = stored.doc if stored is not None else None
    return thaw_value(doc) if isinstance(doc, Mapping) else {}  # type: ignore[return-value]


def _check_proposal_members(ctx: CheckContext) -> None:
    """service._parse_proposal_members, in proposal order."""
    state: ProjectRecord = ctx.state  # type: ignore[assignment]
    known = set(_all_entries(state))
    seen: dict[str, str] = {}
    for name, members in ctx.args.get("proposal").items():  # type: ignore[union-attr]
        if not isinstance(members, (list, tuple)):
            refuse("MEMBERS_NOT_LIST", name=name)
        for raw in members:
            try:
                ident = _id_text(_parse_id(str(raw)))
            except ValueError as exc:
                refuse("UNREADABLE_ID", detail=str(exc))
            if ident not in known:
                refuse("NOT_AN_ENTRY", id=ident, project=state.name)
            owner = seen.get(ident)
            if owner is not None:
                refuse("TWO_OWNERS", id=ident, first=owner, second=name)
            seen[ident] = name


class SubmitProposalHandler(_ProjectHandler):
    def __init__(self, runtime: Runtime) -> None:
        super().__init__(runtime)
        self.check_order = (
            self._step("proposal", self._check_proposal),
            self._step("project", self._known),
            self._step("members", _check_proposal_members),
        )

    @staticmethod
    def _check_proposal(ctx: CheckContext) -> None:
        proposal = ctx.args.get("proposal")
        if not isinstance(proposal, Mapping) or not proposal:
            refuse("PROPOSAL_NOT_MAP")

    def _was(self, state: object | None, args: Mapping[str, object]) -> object:
        return {"proposal": _proposal_state(state)} if isinstance(state, ProjectRecord) else None

    def build(self, state: ProjectRecord, call: WriteCall, doc: dict, ids: IdAllocator,
              at: datetime.datetime) -> Built:
        content = _proposal_state(state)
        content.update({
            "status": "pending",
            "proposal": {k: list(thaw_value(v)) for k, v in call.args.get("proposal").items()},  # type: ignore[union-attr,call-overload]
            "note": thaw_value(call.args.get("note", "")),
        })
        body = {"project": state.name, "status": "pending", "next": "a human ratifies"}
        return Built(body, 200, rewrites=(Rewrite(PROPOSAL_NAME, content),), manifest_at=None)
