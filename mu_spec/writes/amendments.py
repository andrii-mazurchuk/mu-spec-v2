"""submit_amendment: a manifest turn that records a batch of derived entries (S-748).

Checked in the running unit's order (service.submit_amendment, _idempotent, _submit_amendment): the
citation, the entries, the layer and origin rules, then the graph engine's broken-edge and
slice-structure findings over the candidate graph. Admitted, it rewrites the entry files the batch
lands in and then the manifest, names the cited message's or issue's produced state and, with
closes_issue, the issue's closed state, and answers with the graph facts the engine gives. A dry run
answers through recast_dry with would_ship: [] when the project has no shipped unit, otherwise taken
from the contracts engine over the candidate record. AMENDMENT_BROKEN_EDGE and AMENDMENT_BREAKS_SLICES leave
the running unit's refusal event before the change line.
"""

from __future__ import annotations

import datetime
from collections.abc import Mapping, Sequence

from mu_spec.codec import (
    LogRecord,
    ProjectRecord,
    decode_stored_file,
    encode_stored_file,
    new_log_record,
    thaw_value,
)
from mu_spec.refusals import REASON_KEYS, CheckContext, Refused, refuse
from mu_spec.registry import Runtime
from mu_spec.rules.contracts import shipped_units, would_ship
from mu_spec.rules.graph import (
    gate_report,
    gates_delta,
    new_edge_findings,
    repoint_modules,
    same_wave_edges,
    slice_findings,
    supersession_facts,
    view_of,
    with_entries,
)
from mu_spec.writer import (
    INBOX_FILE,
    ISSUES_FILE,
    Built,
    IdAllocator,
    Outcome,
    Rewrite,
    RootLines,
    WriteCall,
)
from mu_spec.writes import (
    _LAYER_NAMES,
    AMENDMENT_REFUSAL_REASONS,
    _canon,
    _change_line,
    _depth,
    _id_key,
    _id_text,
    _issues,
    _manifest_doc,
    _merge_ids,
    _messages,
    _parse_id,
    _produced,
    _ProjectHandler,
    _render_entries,
    _slice_of,
    _stored_entries,
)
from mu_spec.writes.issues import closed_event
from mu_spec.writes.reasonform import reason_body
from mu_spec.writes.requests import MESSAGE_TYPES

ENTRY_FIELDS = frozenset({
    "layer", "title", "body", "purpose", "derives_from", "depends_on", "supersedes", "preserves_interface",
    "emits_into",
})
PLACEHOLDER = "#"
_LIVE_ISSUE = ("open", "escalated")
_RESOLVED = "resolved"
_ISSUE_PREFIX = "iss-"
_KEY_INPUT = "idempotency_key"
# the admission findings that block, as the gate report names them
_BLOCKING_ADMISSION = ("orphan", "bad_dependency", "stranded", "bad_import")
_REFUSAL_KIND, _DERIVATION_KIND, _CORRECTION_KIND = "refusal", "derivation", "correction"


# -- the citation -------------------------------------------------------------------------------------


def _cited(runtime: Runtime, args: Mapping[str, object]) -> tuple[dict | None, dict | None]:
    """(the cited issue's state, the cited message's state); at most one of them."""
    cited = str(args.get("in_response_to") or "")
    if cited.startswith(_ISSUE_PREFIX):
        return _issues(runtime.store.read_issues()).get(cited), None
    return None, _messages(runtime.store.read_inbox()).get(str(args.get("in_response_to")))


def _cite_id(runtime: Runtime, args: Mapping[str, object]) -> str:
    issue, message = _cited(runtime, args)
    return (issue or message or {}).get("id", str(args.get("in_response_to") or ""))  # type: ignore[return-value]


# -- the entries --------------------------------------------------------------------------------------


def _items(args: Mapping[str, object]) -> list:
    return list(thaw_value(args.get("entries")))  # type: ignore[call-overload]


def _allocated(state: ProjectRecord, args: Mapping[str, object]) -> list[str]:
    """Each entry's identifier against a copy of the counters, each entry's shape checked first."""
    marks = dict(state.doc.get("allocation") or {})  # type: ignore[call-overload]
    out: list[str] = []
    for position, item in enumerate(_items(args)):
        if not isinstance(item, dict):
            refuse("ENTRY_NOT_OBJECT", i=position)
        unknown = sorted(set(item) - ENTRY_FIELDS)
        if unknown:
            refuse("ENTRY_UNKNOWN_FIELDS", i=position, fields=unknown,
                   slice_note="; a slice is named once, on the amendment, as 'slice'" if "slice" in unknown else "")
        layer = item.get("layer")
        if not isinstance(layer, str) or layer not in _LAYER_NAMES:
            refuse("ENTRY_LAYER_BAD")
        if not item.get("title"):
            refuse("ENTRY_TITLE_REQUIRED")
        if item.get("emits_into"):
            refuse("EMITS_INTO_REMOVED")
        marks[layer] = marks.get(layer, 0) + 1
        out.append(_id_text((layer, marks[layer])))
    return out


def _substitute(values: object, field: str, position: int, allocated: Sequence[str]) -> list[str]:
    """service._substitute: '#N' resolved to the Nth identifier of this batch, horizontal edges only."""
    out: list[str] = []
    for value in values or []:  # type: ignore[attr-defined]
        text = str(value)
        if not text.startswith(PLACEHOLDER):
            out.append(text)
            continue
        if field == "derives_from":
            refuse("DERIVES_PLACEHOLDER", text=text)
        try:
            index = int(text[1:])
        except ValueError:
            refuse("PLACEHOLDER_NOT_POSITION", text=text)
        if not 0 <= index < len(allocated):
            refuse("PLACEHOLDER_OUT_OF_RANGE", text=text, n=index, count=len(allocated), last=len(allocated) - 1)
        if index == position:
            refuse("PLACEHOLDER_SELF", text=text)
        out.append(allocated[index])
    return out


def _parsed(raw: Sequence[str], key: str) -> list[str]:
    try:
        return [_id_text(_parse_id(str(x))) for x in raw]
    except ValueError as exc:
        refuse(key, detail=str(exc))


def _staged(state: ProjectRecord, args: Mapping[str, object]) -> list[dict]:
    """The batch's entries as the running unit stages them, every edge resolved and parsed."""
    allocated = _allocated(state, args)
    staged = []
    for position, item in enumerate(_items(args)):
        derives = _parsed(_substitute(item.get("derives_from"), "derives_from", position, allocated), "DERIVES_ID_BAD")
        depends = _parsed(_substitute(item.get("depends_on"), "depends_on", position, allocated), "DEPENDS_ID_BAD")
        supersedes = _parsed([item["supersedes"]], "SUPERSEDES_ID_BAD")[0] if item.get("supersedes") else None
        staged.append({
            "id": allocated[position],
            "derives_from": derives,
            "depends_on": depends,
            "title": item["title"],
            "purpose": item.get("purpose", ""),
            "body": item.get("body", ""),
            "supersedes": supersedes,
            "preserves_interface": item.get("preserves_interface") is True,
        })
        if item.get("preserves_interface") is True and not item.get("supersedes"):
            refuse("PRESERVES_WITHOUT_SUPERSEDES", i=position)
    return staged


def _slice_name(args: Mapping[str, object]) -> object:
    return args.get("slice")


def _candidate(state: ProjectRecord, args: Mapping[str, object]) -> tuple[object, object, list[dict]]:
    """(before, after, the staged entries in their stored form): the graph views the engine reads."""
    staged = _staged(state, args)
    before = view_of(state)
    stored = _render_entries(staged)
    return before, with_entries(before, stored, _slice_name(args) or None), stored  # type: ignore[arg-type]


def _new_slice_findings(before: object, after: object) -> list[dict]:
    was = {(f["kind"], f["slice"]) for f in slice_findings(before)}  # type: ignore[arg-type]
    return [f for f in slice_findings(after) if (f["kind"], f["slice"]) not in was]  # type: ignore[arg-type]


def _entry_file(layer: str, slice_name: object) -> str:
    """storage._file_for, as a stored file's relpath."""
    if layer == "I":
        return "intent.jsonl"
    if layer == "T":
        return "tests.jsonl"
    if not slice_name:
        return "behaviour/_unassigned.jsonl"
    return f"{_LAYER_NAMES[layer]}/{slice_name}.jsonl"


class SubmitAmendmentHandler(_ProjectHandler):
    def __init__(self, runtime: Runtime) -> None:
        super().__init__(runtime)
        self._built: dict = {}
        self.check_order = (
            self._step("key", self._check_key),
            self._step("project_first", self._check_project_first),
            self._step("citation", self._check_citation),
            self._step("closes", self._check_closes),
            self._step("entries", self._check_entries),
            self._step("project", self._known),
            self._step("slice", self._check_slice),
            self._step("entry_shape", lambda ctx: _allocated(ctx.state, ctx.args)),  # type: ignore[arg-type,return-value]
            self._step("entry_edges", lambda ctx: _staged(ctx.state, ctx.args)),  # type: ignore[arg-type,return-value]
            self._step("one_layer", self._check_one_layer),
            self._step("replacement", self._check_replacement),
            self._step("test_slice", self._check_test_slice),
            self._step("origin", self._check_origin),
            self._step("broken_edge", self._check_broken_edge),
            self._step("slice_structure", self._check_slice_structure),
            self._step("slice_required", self._check_slice_required),
        )

    # -- the checks, in the running unit's order ---------------------------------------------------

    @staticmethod
    def _dry(args: Mapping[str, object]) -> bool:
        return args.get("dry_run") is True

    def _check_key(self, ctx: CheckContext) -> None:
        # a preview drops the key; _idempotent wants a non-empty string
        key = ctx.args.get(_KEY_INPUT)
        if not self._dry(ctx.args) and key is not None and (not isinstance(key, str) or not key.strip()):
            refuse("KEY_NOT_STRING")

    def _check_project_first(self, ctx: CheckContext) -> None:
        # a preview's scratch copy, and a keyed call's recall, read the project before anything else
        if self._dry(ctx.args) or ctx.args.get(_KEY_INPUT) is not None:
            self._known(ctx)

    def _check_citation(self, ctx: CheckContext) -> None:
        raw = ctx.args.get("in_response_to")
        cited = str(raw or "")
        issue, message = _cited(self._runtime, ctx.args)
        if cited.startswith(_ISSUE_PREFIX):
            if issue is None:
                refuse("UNKNOWN_ISSUE", iid=cited)
            if issue["project"] != ctx.project:
                refuse("ISSUE_OTHER_PROJECT", iid=cited, issue_project=issue["project"], project=ctx.project)
            if issue["status"] not in _LIVE_ISSUE:
                refuse("ISSUE_NOT_LIVE", iid=cited, status=issue["status"])
            if _canon(issue["target"]) is None:
                refuse("ISSUE_TARGET_NOT_ID", iid=cited, target=issue["target"])
            return
        if not raw:
            refuse("CITATION_REQUIRED")
        if message is None:
            refuse("UNKNOWN_MESSAGE", mid=raw)

    def _check_closes(self, ctx: CheckContext) -> None:
        issue, message = _cited(self._runtime, ctx.args)
        if ctx.args.get("closes_issue") is True and issue is None:
            refuse("CLOSES_NON_ISSUE", mid=message["id"])  # type: ignore[index]

    @staticmethod
    def _check_entries(ctx: CheckContext) -> None:
        items = ctx.args.get("entries")
        if not isinstance(items, (list, tuple)) or not items:
            refuse("ENTRIES_REQUIRED")

    @staticmethod
    def _check_slice(ctx: CheckContext) -> None:
        name = _slice_name(ctx.args)
        slices = ctx.state.doc.get("slices") or {}  # type: ignore[attr-defined]
        if name and name not in slices:
            known = sorted(slices)
            refuse("AMENDMENT_UNKNOWN_SLICE", slice=name,
                   known=", ".join(known) if known else "none -- slicing is not ratified yet")

    @staticmethod
    def _check_one_layer(ctx: CheckContext) -> None:
        layers = {e["id"][0] for e in _staged(ctx.state, ctx.args)}  # type: ignore[arg-type]
        if len(layers) > 1:
            refuse("MIXED_LAYERS", layers=sorted(layers))

    @staticmethod
    def _check_replacement(ctx: CheckContext) -> None:
        if _slice_name(ctx.args):
            return
        for entry in _staged(ctx.state, ctx.args):  # type: ignore[arg-type]
            owner = _slice_of(ctx.state.doc, entry["supersedes"]) if entry["supersedes"] else None  # type: ignore[attr-defined]
            if owner and entry["id"][0] != "T":
                refuse("REPLACEMENT_UNASSIGNED", superseded=entry["supersedes"], owner=owner)

    @staticmethod
    def _check_test_slice(ctx: CheckContext) -> None:
        if _slice_name(ctx.args) and any(e["id"][0] == "T" for e in _staged(ctx.state, ctx.args)):  # type: ignore[arg-type]
            refuse("TEST_TAKES_NO_SLICE")

    def _check_origin(self, ctx: CheckContext) -> None:
        staged = _staged(ctx.state, ctx.args)  # type: ignore[arg-type]
        issue, message = _cited(self._runtime, ctx.args)
        source = issue or message or {}
        already = (source.get("resolution") or {}).get("produced", [])
        is_origination = not any(_canon(str(a)) is not None for a in already)
        if issue is not None:
            target = _parse_id(issue["target"])
            layer = staged[0]["id"][0]
            if _depth(layer) < _depth(target[0]):
                refuse("FIX_ABOVE_TARGET", iid=issue["id"], target=_id_text(target),
                       target_layer=_LAYER_NAMES[target[0]], layer=_LAYER_NAMES[layer])
            if is_origination and layer != target[0]:
                refuse("FIX_ORIGIN_LAYER", iid=issue["id"], target=_id_text(target),
                       target_layer=_LAYER_NAMES[target[0]], layer=_LAYER_NAMES[layer])
        elif is_origination:
            permitted = MESSAGE_TYPES[message["type"]][0]  # type: ignore[index]
            if not permitted:
                refuse("MESSAGE_CREATES_NOTHING", type=message["type"])  # type: ignore[index]
            topmost = min(staged, key=lambda e: _depth(e["id"][0]))["id"]
            if topmost[0] not in permitted:
                refuse("MESSAGE_ORIGIN_DEPTH", type=message["type"], permitted=permitted,  # type: ignore[index]
                       layer=_LAYER_NAMES[topmost[0]], topmost=topmost)

    @staticmethod
    def _check_broken_edge(ctx: CheckContext) -> None:
        before, after, _ = _candidate(ctx.state, ctx.args)  # type: ignore[arg-type]
        findings = new_edge_findings(before, after)  # type: ignore[arg-type]
        if findings:
            refuse("AMENDMENT_BROKEN_EDGE",
                   extra={"admitted": False, "reason": None, "findings": findings, "slice_findings": []})

    @staticmethod
    def _check_slice_structure(ctx: CheckContext) -> None:
        before, after, _ = _candidate(ctx.state, ctx.args)  # type: ignore[arg-type]
        findings = _new_slice_findings(before, after)
        if findings:
            refuse("AMENDMENT_BREAKS_SLICES",
                   extra={"admitted": False, "reason": None, "findings": [], "slice_findings": findings})

    @staticmethod
    def _check_slice_required(ctx: CheckContext) -> None:
        if _slice_name(ctx.args):
            return
        for entry in _staged(ctx.state, ctx.args):  # type: ignore[arg-type]
            if entry["id"][0] in ("A", "S"):
                refuse("SLICE_REQUIRED", layer=entry["id"][0])

    # -- the turn ----------------------------------------------------------------------------------

    def _was(self, state: object | None, args: Mapping[str, object]) -> object:
        """service.prior_state for an amendment: what the modules on a retired id claimed before."""
        if not isinstance(state, ProjectRecord):
            return None
        retired = {str(e.get("supersedes")) for e in thaw_value(args.get("entries")) or ()  # type: ignore[attr-defined]
                   if isinstance(e, dict) and e.get("supersedes")}
        modules = _manifest_doc(state.doc)["modules"]
        claimed = {path: sorted(ids, key=_id_key) for path, ids in modules.items() if retired & set(ids)}
        return {"modules": claimed} if claimed else None

    def build(self, state: ProjectRecord, call: WriteCall, doc: dict, ids: IdAllocator,
              at: datetime.datetime) -> Built:
        args = call.args
        slice_name = _slice_name(args)
        before, after, stored = _candidate(state, args)
        staged = _staged(state, args)
        for entry in staged:
            ids.next(entry["id"][0])
        issue, message = _cited(self._runtime, args)
        cite_id = (issue or message)["id"]  # type: ignore[index]
        closes = args.get("closes_issue") is True

        # the entry files the batch lands in, each rewritten whole, then the manifest
        by_file: dict[str, list] = {}
        for entry in stored:
            by_file.setdefault(_entry_file(entry["id"][0], slice_name), []).append(entry)
        rewrites = tuple(
            Rewrite(relpath, _render_entries(_stored_entries(state.files.get(relpath)) + new))
            for relpath, new in by_file.items()
        )
        slices = {name: dict(body) for name, body in (doc.get("slices") or {}).items()}
        if slice_name:
            held = slices.setdefault(slice_name, {"members": [], "type": "slice"})  # type: ignore[call-overload]
            held["members"] = [*held.get("members", []), *(e["id"] for e in staged if e["id"][0] != "T")]
        replaced = {e["supersedes"]: e["id"] for e in staged if e["supersedes"] is not None}
        modules, repointed = repoint_modules(before.modules, replaced)  # type: ignore[attr-defined]
        manifest = _manifest_doc(doc, slices=slices,
                                 modules={str(m["path"]): list(m["implements"]) for m in modules})  # type: ignore[call-overload]
        doc.clear()
        doc.update(manifest)

        created = sorted((e["id"] for e in staged), key=_id_key)
        # the produced state of what it cites, then with closes_issue the issue's closed state
        produced = _produced(issue or message, created)  # type: ignore[arg-type]
        closed = None
        if issue is not None:
            lines = [produced]
            if closes:
                closed = {**produced, "status": _RESOLVED, "resolution": {
                    "note": f"closed by the amendment that created {', '.join(created)}",
                    "produced": _merge_ids(produced["resolution"]["produced"], []),
                    "at": at.timestamp(),
                    "by": str(args.get("actor") or "amendment"),
                }}
                lines.append(closed)
            root_lines = (RootLines(ISSUES_FILE, tuple(lines)),)
        else:
            root_lines = (RootLines(INBOX_FILE, (produced,)),)

        report_before, report_after = gate_report(before), gate_report(after)  # type: ignore[arg-type]
        retired = {e["supersedes"] for e in staged if e["supersedes"] is not None}
        was = {(f["kind"], f["id"]) for f in report_before["findings"]}  # type: ignore[union-attr]
        stale = [
            f for f in report_after["findings"]  # type: ignore[union-attr]
            if f["kind"] in _BLOCKING_ADMISSION and (f["kind"], f["id"]) not in was
            and all(any(f"{r} is superseded by" in reason for r in retired) for reason in f["detail"].split("; "))
        ]
        facts = supersession_facts(before, after, created)  # type: ignore[arg-type]
        body: dict = {
            "admitted": True,
            "created": created,
            "in_response_to": cite_id,
            "stale_references": [{"id": f["id"], "detail": f["detail"]} for f in stale],
            "blast_radius": facts["blast_radius"],
            "repointed_modules": repointed,
            "restate_or_keep": facts["restate_or_keep"],
            "dependents_stranded": facts["dependents_stranded"],
            "closed_issue": cite_id if closes else None,
            "tests_of_dependents": facts["tests_of_dependents"],
            "same_wave_edges": same_wave_edges(before, stored, slice_name or None),  # type: ignore[arg-type]
        }
        if args.get("full") is True:
            body["gates"] = thaw_value(report_after)
        else:
            body["gates_delta"] = thaw_value(gates_delta(report_before, report_after))
        if call.dry_run:
            # The running unit reads contract inputs only when some unit has shipped; with none, every
            # admitted preview answers [] whatever the graph after.
            body["would_ship"] = []
            if shipped_units(state):
                files = dict(state.files)
                for rewrite in rewrites:
                    held_file = state.files.get(rewrite.relpath)
                    files[rewrite.relpath] = decode_stored_file(
                        rewrite.relpath, held_file.location if held_file is not None else rewrite.relpath,
                        encode_stored_file(rewrite.relpath, rewrite.content))
                candidate = ProjectRecord.from_doc(state.name, doc, state.logs, state.keys, files)
                body["would_ship"] = would_ship(state, candidate)
        self._built = {
            "cite_id": cite_id,
            "request_type": "issue" if issue is not None else message["type"],  # type: ignore[index]
            "slice": slice_name,
            "layers": sorted({_LAYER_NAMES[e["id"][0]] for e in staged}),
            "retired": [e["supersedes"] for e in staged if e["supersedes"] is not None],
            "entered_at": _LAYER_NAMES[min(staged, key=lambda e: _depth(e["id"][0]))["id"][0]],
            "stranded": [f["id"] for f in stale],
            "closed": closed,
            "closed_by": str(args.get("actor") or "amendment"),
        }
        return Built(body, 200, rewrites=rewrites, manifest_at=len(rewrites), root_lines=root_lines)

    def log_records(self, call: WriteCall, built: Built, at: datetime.datetime) -> tuple[LogRecord, ...]:
        b = self._built
        project = self._seen.name if isinstance(self._seen, ProjectRecord) else call.args.get("project")
        created = list(built.body["created"])  # type: ignore[call-overload]
        records: list[LogRecord] = []
        if b["closed"] is not None:
            records.append(closed_event(b["closed"], b["closed_by"], at))
        records.append(new_log_record(_DERIVATION_KIND, project, created, {  # type: ignore[arg-type]
            "in_response_to": b["cite_id"],
            "request_type": b["request_type"],
            "slice": thaw_value(b["slice"]),
            "layers": b["layers"],
        }, at))
        if b["retired"]:
            records.append(new_log_record(_CORRECTION_KIND, project, list(b["retired"]), {  # type: ignore[arg-type]
                "in_response_to": b["cite_id"],
                "request_type": b["request_type"],
                "entered_at": b["entered_at"],
                "replaced_by": created,
                "stranded": b["stranded"],
            }, at))
        return (*records, *super().log_records(call, built, at))

    def refusal_log_records(self, call: WriteCall, refused: Refused, at: datetime.datetime) -> tuple[LogRecord, ...]:
        if call.dry_run:
            return ()
        key = refused.refusal.name
        if key not in AMENDMENT_REFUSAL_REASONS:
            return super().refusal_log_records(call, refused, at)
        if key == "AMENDMENT_BROKEN_EDGE":
            findings = [{"kind": f["kind"], "id": f["id"]} for f in refused.extra["findings"]]  # type: ignore[attr-defined]
        else:
            findings = [{"kind": f["kind"], "slice": f["slice"]} for f in refused.extra["slice_findings"]]  # type: ignore[attr-defined]
        project = call.args.get("project")
        event = new_log_record(_REFUSAL_KIND, project, [_cite_id(self._runtime, call.args)],  # type: ignore[arg-type]
                               {"reason": AMENDMENT_REFUSAL_REASONS[key], "findings": findings}, at)
        return (event, _change_line(call.tool, call.args, refused.status, reason_body(refused),
                                    self._was(self._seen, call.args), at))

    def recast_dry(self, result: Built | Refused) -> Outcome:
        """service.preview_amendment's answer: dry_run first, a caller error as admitted false."""
        if isinstance(result, Built):
            return Outcome(200, {"dry_run": True, **result.body})
        if result.refusal.name in REASON_KEYS:
            return Outcome(200, {"dry_run": True, **reason_body(result)})
        if result.refusal.name == "UNKNOWN_PROJECT":
            return super().recast_dry(result)
        return Outcome(200, {"dry_run": True, "admitted": False, "reason": result.message})
