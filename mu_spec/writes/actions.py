"""The six writer person-only actions' write handlers and their checks (S-757).

Cut units, ratify, reject, set repo, set labels and grant delegation each run as one turn on the
project's writer, checked in the running unit's order with refusals from the one catalogue. The
checks that come before the project lookup are held apart as PRE_ORDERS and run with no state. The
three settings actions are manifest turns rewriting only their MANIFEST_KEYS, then saving the whole
manifest as manifest_form gives it. Ratify is a manifest turn on slices followed by record rewrites (the held behaviour filed per
receiving slice, then the unassigned rest, then the proposal state); reject rewrites the proposal
state alone; both are judged through one SlicingFacts. Cut units is a lines turn: it returns the
Ship part's take_cut Built unchanged, so the writer appends the one cut-log line and never writes
the manifest. A handler keeps every Refused it raises on refused, just before raising it.
"""

from __future__ import annotations

import datetime

# typing's aliases, not collections.abc's: the module imports only typing beyond its four mu_spec parts
from typing import Callable, Mapping, NamedTuple, Protocol, Sequence  # noqa: UP035

from mu_spec.codec import (
    MUTATION_KIND,
    LogRecord,
    ProjectRecord,
    _dumps,
    new_log_record,
    thaw_value,
)
from mu_spec.refusals import Check, CheckContext, CheckOrder, Refused, refuse
from mu_spec.writer import Built, IdAllocator, WriteCall

LABEL_MAX = 50
WRITER_ACTIONS = ("cut_units", "ratify", "reject", "set_repo", "set_labels", "set_delegation")
MANIFEST_KEYS: Mapping[str, tuple[str, ...]] = {
    "cut_units": (),
    "ratify": ("slices",),
    "reject": (),
    "set_repo": ("repo",),
    "set_labels": ("labels", "pickup"),
    "set_delegation": ("delegation",),
}
LINES_ACTIONS = ("cut_units",)
BEHAVIOUR_REWRITE = "behaviour"
PROPOSAL_REWRITE = "proposal"
REWRITE_ACTIONS: Mapping[str, tuple[str, ...]] = {
    "ratify": (BEHAVIOUR_REWRITE, PROPOSAL_REWRITE),
    "reject": (PROPOSAL_REWRITE,),
}
PROPOSAL_NONE = "none"
PROPOSAL_PENDING = "pending"
# the running unit's service.ratify and reject_proposal
RATIFIED_FIELD = "ratified"
REJECTION_FIELD = "last_rejection"
# storage's manifest save: the whole manifest, these keys in this order
MANIFEST_ORDER = ("project", "slices", "allocation", "modules", "repo", "labels", "pickup", "delegation")
MANIFEST_DEFAULTS: Mapping[str, object] = {"repo": None, "labels": [], "pickup": [], "delegation": None}
# storage.Slice.type's default, given a proposed slice with no stored namesake
PROPOSED_TYPE = "slice"

# the running unit's storage layout: the behaviour layer's directory, its holding file, the proposal
_BEHAVIOUR_DIR = "behaviour"
_HOLDING_FILE = "_unassigned.jsonl"
_ENTRY_SUFFIX = ".jsonl"
_PROPOSAL_FILE = "proposal.json"

# identifiers.parse: a layer letter, either separator, a decimal number
_LAYERS = ("I", "B", "A", "S", "T")
_SEPARATORS = ("-", "·")
_DIGITS = "0123456789"
_PAD = 2

# storage.normalise_repo
_REPO_PREFIXES = (
    "https://github.com/",
    "http://github.com/",
    "git@github.com:",
    "ssh://git@github.com/",
    "www.github.com/",
    "github.com/",
)
_REPO_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._-")

# server.handle's change line: the route names and paths of these actions, and how much it keeps
_ROUTES: Mapping[str, tuple[str, str]] = {
    "cut_units": ("cut_units", "/projects/{project}/units/cut"),
    "ratify": ("ratify", "/projects/{project}/slicing/proposal/ratify"),
    "reject": ("reject_proposal", "/projects/{project}/slicing/proposal/reject"),
    "set_repo": ("set_repo", "/projects/{project}/repo"),
    "set_labels": ("set_labels", "/projects/{project}/labels"),
    "set_delegation": ("set_delegation", "/projects/{project}/delegation"),
}
_LOG_CLIP = 2048
_UNKNOWN_ACTOR = "unknown"
_WORK_UNITS_KIND = "work_units"
_DELEGATION_KIND = "delegation"


class Rewrite(NamedTuple):
    """(kind, slice name or None, the whole new content): one record rewrite, after the manifest."""

    kind: str
    slice: str | None
    content: object

    @property
    def relpath(self) -> str:
        """The stored file the writer replaces, as the running unit's storage lays it out."""
        if self.kind == PROPOSAL_REWRITE:
            return _PROPOSAL_FILE
        name = _HOLDING_FILE if not self.slice else self.slice + _ENTRY_SUFFIX
        return f"{_BEHAVIOUR_DIR}/{name}"


class SlicingFacts(Protocol):
    def proposal_state(self, state: ProjectRecord) -> Mapping: ...

    def entry_ids(self, state: ProjectRecord) -> frozenset[str]: ...

    def slice_findings(self, state: ProjectRecord,
                       slices: Mapping[str, Sequence[str]]) -> tuple[tuple[str, str, str], ...]: ...

    def held_behaviour(self, state: ProjectRecord) -> tuple[Mapping, ...]: ...

    def slice_behaviour(self, state: ProjectRecord, name: str) -> tuple[Mapping, ...]: ...


# -- shared rules ---------------------------------------------------------------------------------


def _parse_id(raw: object) -> str:
    """The canonical spelling of an identifier, or ValueError with identifiers.parse's message."""
    text = str(raw)
    body = text.strip()
    if (len(body) < 3 or not "A" <= body[0] <= "Z" or body[1] not in _SEPARATORS
            or any(c not in _DIGITS for c in body[2:])):
        raise ValueError(f"malformed identifier: {text!r}")
    layer, number = body[0], int(body[2:])
    if layer not in _LAYERS:
        raise ValueError(f"unknown layer {layer!r}, expected one of {_LAYERS}")
    if number < 1:
        raise ValueError(f"identifier numbers start at 1, got {number}")
    return f"{layer}{_SEPARATORS[0]}{number:0{_PAD}d}"


def canonical_id(raw: object) -> str | None:
    """A proposed member in the running unit's spelling (identifiers.parse, then str); None when not one."""
    if not isinstance(raw, str):
        return None
    try:
        return _parse_id(raw)
    except ValueError:
        return None


def _canonical(raw: object) -> str:
    """raw's canonical spelling, or raw as text when it is not an identifier."""
    try:
        return _parse_id(raw)
    except ValueError:
        return str(raw)


def _sorted_ids(ids: object, unique: bool) -> object:
    """ids as canonical ids in str order (repeats removed when unique); ids itself when not a list."""
    if not isinstance(ids, (list, tuple)):
        return thaw_value(ids)
    spelled = [canonical_id(i) or thaw_value(i) for i in ids]
    if unique:
        spelled = list(dict.fromkeys(spelled))
    return sorted(spelled, key=str)


def manifest_form(doc: Mapping) -> dict:
    """The manifest as the running unit's storage saves it: MANIFEST_ORDER keys only, in that order."""
    form: dict[str, object] = {}
    form["project"] = thaw_value(doc.get("project"))
    slices = doc.get("slices")
    if isinstance(slices, Mapping):
        out: dict[str, object] = {}
        for name in sorted(slices, key=str):
            value = slices[name]
            if isinstance(value, Mapping):
                one: dict[str, object] = {"members": _sorted_ids(value.get("members"), unique=True)}
                if "type" in value:
                    one["type"] = thaw_value(value["type"])
                out[name] = one
            else:
                out[name] = thaw_value(value)
        form["slices"] = out
    else:
        form["slices"] = {} if slices is None else thaw_value(slices)
    allocation = doc.get("allocation")
    form["allocation"] = {} if allocation is None else thaw_value(allocation)
    modules = doc.get("modules")
    if isinstance(modules, Mapping):
        form["modules"] = {path: _sorted_ids(modules[path], unique=False) for path in sorted(modules, key=str)}
    else:
        form["modules"] = {} if modules is None else thaw_value(modules)
    repo = doc.get("repo", MANIFEST_DEFAULTS["repo"])
    form["repo"] = None if repo == "" else thaw_value(repo)
    form["labels"] = thaw_value(doc.get("labels", MANIFEST_DEFAULTS["labels"]))
    form["pickup"] = thaw_value(doc.get("pickup", MANIFEST_DEFAULTS["pickup"]))
    delegation = doc.get("delegation")
    form["delegation"] = thaw_value(delegation) if isinstance(delegation, Mapping) else None
    return form


def _save(doc: dict) -> None:
    """Replace doc's content with its manifest_form."""
    form = manifest_form(doc)
    doc.clear()
    doc.update(form)


def _normalise_repo(value: str) -> str | None:
    """owner/name from any spelling storage.normalise_repo accepts; None when it is not a repository."""
    text = value.strip()
    for prefix in _REPO_PREFIXES:
        if text.startswith(prefix):
            text = text[len(prefix):]
            break
    text = text.rstrip("/").removesuffix(".git")
    parts = text.split("/")
    if len(parts) != 2 or not all(part and set(part) <= _REPO_CHARS for part in parts):
        return None
    return text


def _clean_labels(labels: object) -> list[str]:
    """storage._clean_labels: trimmed, then de-duplicated keeping the first occurrence, or refused."""
    if labels is None:
        return []
    if isinstance(labels, str) or not isinstance(labels, (list, tuple)):
        refuse("LABELS_NOT_LIST")
    seen: list[str] = []
    for raw in labels:
        if not isinstance(raw, str):
            refuse("LABELS_NOT_LIST")
        text = raw.strip()
        if not text:
            refuse("LABEL_EMPTY")
        if len(text) > LABEL_MAX:
            refuse("LABEL_TOO_LONG", label=text)
        if text not in seen:
            seen.append(text)
    return seen


def _clip(value: object) -> object:
    """server._clip: the value, or its JSON text cut at LOG_CLIP with '...' after."""
    text = _dumps(value, ensure_ascii=False, default=str).decode("utf-8")
    return value if len(text) <= _LOG_CLIP else text[:_LOG_CLIP] + "..."


def _actor(call: WriteCall) -> str:
    return call.actor if call.actor else _UNKNOWN_ACTOR


def _change_line(action: str, project: str, call: WriteCall, built: Built, was: object,
                 at: datetime.datetime) -> LogRecord:
    """server.handle's one mutation record for an admitted press."""
    route, path = _ROUTES[action]
    facts: dict[str, object] = {
        "route": route,
        "path": path.format(project=project),
        "actor": _actor(call),
        "status": built.status,
        "body": _clip(thaw_value(call.args)),
        "result": _clip(thaw_value(built.body)),
    }
    if was is not None:
        facts["was"] = was
    return new_log_record(MUTATION_KIND, project, [], facts, at)


def _pre_repo(ctx: CheckContext) -> None:
    if "repo" not in ctx.args:
        refuse("REPO_REQUIRED")


def _pre_repo_string(ctx: CheckContext) -> None:
    value = ctx.args["repo"]
    if value is not None and not isinstance(value, str):
        refuse("REPO_NOT_STRING")


def _pre_labels(ctx: CheckContext) -> None:
    if "labels" not in ctx.args:
        refuse("LABELS_REQUIRED")


def _pre_enabled(ctx: CheckContext) -> None:
    if not isinstance(ctx.args.get("enabled"), bool):
        refuse("DELEGATION_NOT_BOOL")


PRE_ORDERS: Mapping[str, CheckOrder] = {
    "cut_units": (),
    "ratify": (),
    "reject": (),
    "set_repo": (("repo_required", _pre_repo), ("repo_string", _pre_repo_string)),
    "set_labels": (("labels_required", _pre_labels),),
    "set_delegation": (("enabled_bool", _pre_enabled),),
}


class _Handler:
    """What every handler here shares: refused, and its checks kept on it when they refuse."""

    check_order: CheckOrder = ()
    refused: Refused | None = None

    def _kept(self, check: Callable[[CheckContext], object]) -> Check:
        def run(ctx: CheckContext) -> None:
            try:
                check(ctx)
            except Refused as r:
                self.refused = r
                raise

        return run

    def _refuse(self, name: str, /, *, extra: Mapping[str, object] | None = None, **values: object) -> None:
        try:
            refuse(name, extra=extra, **values)
        except Refused as r:
            self.refused = r
            raise


# -- cut units ------------------------------------------------------------------------------------


class CutUnitsHandler(_Handler):
    def __init__(self, facts: object) -> None:
        self._facts = facts
        self.check_order = ()
        self.refused = None

    def build(self, state: ProjectRecord, call: WriteCall, doc: dict, ids: IdAllocator,
              at: datetime.datetime) -> Built:
        # every refusal of a cut (CUT_UNSOUND, CUT_NO_MODULES among them) is the work-unit engine's,
        # raised inside take_cut; nothing about the cut is judged here
        try:
            return self._facts.take_cut(state, at, call.args.get("note"))  # type: ignore[attr-defined,no-any-return]
        except Refused as r:
            self.refused = r
            raise

    def log_records(self, call: WriteCall, built: Built, at: datetime.datetime) -> tuple[LogRecord, ...]:
        # service.cut_units records the work_units event; server.handle's change line comes after it
        body = built.body
        project = str(body.get("project", ""))
        event = new_log_record(_WORK_UNITS_KIND, project, [], {
            "seq": body.get("seq"),
            "units": len(body.get("units") or ()),  # type: ignore[arg-type]
            "unimplemented": len(body.get("unimplemented") or ()),  # type: ignore[arg-type]
            "note": call.args.get("note", ""),
        }, at)
        return (event, _change_line("cut_units", project, call, built, None, at))


# -- ratify and reject ----------------------------------------------------------------------------


def _pending(slicing: SlicingFacts, state: ProjectRecord) -> dict:
    """The stored proposal state, thawed; NO_PROPOSAL_WAITING unless one is pending."""
    ps = thaw_value(slicing.proposal_state(state))
    if not isinstance(ps, dict) or ps.get("status") != PROPOSAL_PENDING:
        refuse("NO_PROPOSAL_WAITING")
    return ps  # type: ignore[return-value]


class _Proposed(NamedTuple):
    proposal: object
    slices: dict[str, dict]  # name -> {members, type}, in proposal order


class RatifyHandler(_Handler):
    def __init__(self, slicing: SlicingFacts) -> None:
        self._slicing = slicing
        self.refused = None
        self._judged: tuple[ProjectRecord, dict, _Proposed, dict] | None = None
        self._was: dict | None = None
        self.check_order = (
            ("proposal_pending", self._kept(lambda ctx: _pending(slicing, ctx.state))),  # type: ignore[arg-type]
            ("members", self._kept(lambda ctx: self._members(ctx.state, _pending(slicing, ctx.state)))),  # type: ignore[arg-type]
            ("structure", self._kept(lambda ctx: self._judge(ctx.state))),  # type: ignore[arg-type]
        )

    def _members(self, state: ProjectRecord, ps: dict) -> _Proposed:
        """service._parse_proposal_members over the stored proposal, in its order."""
        proposal = ps.get("proposal")
        known = {_canonical(i) for i in self._slicing.entry_ids(state)}
        seen: dict[str, str] = {}
        out: dict[str, dict] = {}
        for name, value in (proposal.items() if isinstance(proposal, Mapping) else ()):
            members = value.get("members") if isinstance(value, Mapping) else value
            if not isinstance(members, list):
                refuse("MEMBERS_NOT_LIST", name=name)
            ids: list[str] = []
            have: set[str] = set()
            for raw in members:
                canon = canonical_id(raw)
                if canon is None:
                    try:
                        _parse_id(raw)
                        detail = f"malformed identifier: {raw!r}"
                    except ValueError as exc:
                        detail = str(exc)
                    refuse("UNREADABLE_ID", detail=detail)
                if canon not in known:
                    refuse("NOT_AN_ENTRY", id=canon, project=state.name)
                owner = seen.get(canon)
                if owner is not None and owner != name:
                    refuse("TWO_OWNERS", id=canon, first=owner, second=name)
                seen[canon] = name
                if canon not in have:
                    have.add(canon)
                    ids.append(canon)
            # a proposed slice keeps its stored namesake's type, else takes PROPOSED_TYPE
            stored = state.doc.get("slices")
            namesake = stored.get(name) if isinstance(stored, Mapping) else None
            kind = namesake.get("type", PROPOSED_TYPE) if isinstance(namesake, Mapping) else PROPOSED_TYPE
            out[name] = {"members": ids, "type": thaw_value(kind)}
        return _Proposed(proposal, out)

    def _judge(self, state: ProjectRecord) -> tuple[dict, _Proposed, dict]:
        """(proposal state, proposed slices, slices after), every check passed on state."""
        if self._judged is not None and self._judged[0] is state:
            return self._judged[1:]
        ps = _pending(self._slicing, state)
        proposed = self._members(state, ps)
        after: dict[str, dict] = {}
        current = state.doc.get("slices")
        for name, value in (current.items() if isinstance(current, Mapping) else ()):  # type: ignore[union-attr]
            after[name] = thaw_value(value)  # type: ignore[assignment]
        after.update(proposed.slices)
        judged = {name: list(_slice_members(value)) for name, value in after.items()}
        findings = self._slicing.slice_findings(state, judged)
        if findings:
            refuse("BREAKS_STRUCTURE",
                   findings="; ".join(f"{kind} in {where}: {detail}" for kind, where, detail in findings))
        self._judged = (state, ps, proposed, after)
        return ps, proposed, after

    def build(self, state: ProjectRecord, call: WriteCall, doc: dict, ids: IdAllocator,
              at: datetime.datetime) -> Built:
        try:
            ps, proposed, after = self._judge(state)
        except Refused as r:
            self.refused = r
            raise
        self._was = {
            "slices": _sorted_slices(state.doc.get("slices")),
            "proposal": ps,
        }
        # (1) the slice record, saved by manifest_form
        doc["slices"] = after
        _save(doc)
        # (2) filing: held behaviour moved to the slice that now owns it, then the rest kept held
        owner_of = {_canonical(m): name for name, value in after.items() for m in _slice_members(value)}
        held = [thaw_value(entry) for entry in self._slicing.held_behaviour(state)]
        moving: dict[str, list[dict]] = {}
        staying: list[dict] = []
        for entry in held:
            owner = owner_of.get(_canonical(entry.get("id")))  # type: ignore[attr-defined]
            if owner is None:
                staying.append(entry)  # type: ignore[arg-type]
            else:
                moving.setdefault(owner, []).append(entry)  # type: ignore[arg-type]
        rewrites: list[Rewrite] = []
        filed: list[str] = []
        if moving:
            for name, entries in moving.items():
                existing = [thaw_value(entry) for entry in self._slicing.slice_behaviour(state, name)]
                have = {_canonical(entry.get("id")) for entry in existing}  # type: ignore[attr-defined]
                added = [entry for entry in entries if _canonical(entry.get("id")) not in have]
                content = sorted(existing + added, key=lambda entry: _canonical(entry.get("id")))  # type: ignore[attr-defined]
                rewrites.append(Rewrite(BEHAVIOUR_REWRITE, name, content))
                filed.extend(_canonical(entry.get("id")) for entry in entries)
            rewrites.append(Rewrite(BEHAVIOUR_REWRITE, None, staying))
        # (3) the proposal state
        rewrites.append(Rewrite(PROPOSAL_REWRITE, None,
                                {"status": PROPOSAL_NONE, RATIFIED_FIELD: proposed.proposal}))
        body = {
            "project": state.name,
            "ratified": True,
            "filed": sorted(filed),
            # iss-2830: the proposed slices only, in proposal order
            "slices": _sorted_slices(proposed.slices),
        }
        return Built(body, 200, rewrites=tuple(rewrites), manifest_at=0)  # type: ignore[arg-type]

    def log_records(self, call: WriteCall, built: Built, at: datetime.datetime) -> tuple[LogRecord, ...]:
        project = str(built.body.get("project", ""))
        return (_change_line("ratify", project, call, built, self._was, at),)


def _slice_members(value: object) -> Sequence[str]:
    """One stored or proposed slice's member ids."""
    members = value.get("members") if isinstance(value, Mapping) else value
    return list(members) if isinstance(members, (list, tuple)) else []


def _sorted_slices(slices: object) -> dict[str, list[str]]:
    """name -> its member ids sorted, Python str order."""
    if not isinstance(slices, Mapping):
        return {}
    return {name: sorted(str(m) for m in _slice_members(value)) for name, value in slices.items()}


class RejectHandler(_Handler):
    def __init__(self, slicing: SlicingFacts) -> None:
        self._slicing = slicing
        self.refused = None
        self._was: dict | None = None
        self.check_order = (
            ("proposal_pending", self._kept(lambda ctx: _pending(slicing, ctx.state))),  # type: ignore[arg-type]
        )

    def build(self, state: ProjectRecord, call: WriteCall, doc: dict, ids: IdAllocator,
              at: datetime.datetime) -> Built:
        try:
            ps = _pending(self._slicing, state)
        except Refused as r:
            self.refused = r
            raise
        self._was = {"proposal": ps}
        content = {
            "status": PROPOSAL_NONE,
            REJECTION_FIELD: {"note": call.args.get("note", ""), "proposal": ps["proposal"]},
        }
        body = {"project": state.name, "rejected": True, "next": "slicing runs again"}
        return Built(body, 200, rewrites=(Rewrite(PROPOSAL_REWRITE, None, content),),  # type: ignore[arg-type]
                     manifest_at=None)

    def log_records(self, call: WriteCall, built: Built, at: datetime.datetime) -> tuple[LogRecord, ...]:
        project = str(built.body.get("project", ""))
        return (_change_line("reject", project, call, built, self._was, at),)


# -- the settings ---------------------------------------------------------------------------------


class SetRepoHandler(_Handler):
    def __init__(self) -> None:
        self.refused = None
        self._was: dict | None = None
        self.check_order = (("repository", self._kept(self._check_repo)),)

    @staticmethod
    def _check_repo(ctx: CheckContext) -> None:
        value = ctx.args.get("repo")
        if value is not None and _normalise_repo(value) is None:  # type: ignore[arg-type]
            refuse("NOT_A_REPOSITORY", repo=value)

    def build(self, state: ProjectRecord, call: WriteCall, doc: dict, ids: IdAllocator,
              at: datetime.datetime) -> Built:
        value = call.args.get("repo")
        repo = None
        if value is not None:
            repo = _normalise_repo(value)  # type: ignore[arg-type]
            if repo is None:
                self._refuse("NOT_A_REPOSITORY", repo=value)
        self._was = {"repo": state.doc.get("repo")}
        doc["repo"] = repo
        _save(doc)
        return Built({"project": state.name, "repo": repo}, 200)

    def log_records(self, call: WriteCall, built: Built, at: datetime.datetime) -> tuple[LogRecord, ...]:
        project = str(built.body.get("project", ""))
        return (_change_line("set_repo", project, call, built, self._was, at),)


class SetLabelsHandler(_Handler):
    def __init__(self) -> None:
        self.refused = None
        self._was: dict | None = None
        self.check_order = (
            ("labels", self._kept(lambda ctx: _clean_labels(ctx.args.get("labels")))),
            ("pickup", self._kept(lambda ctx: _clean_labels(ctx.args.get("pickup")))),
        )

    def build(self, state: ProjectRecord, call: WriteCall, doc: dict, ids: IdAllocator,
              at: datetime.datetime) -> Built:
        try:
            labels = _clean_labels(call.args.get("labels"))
            pickup = call.args.get("pickup")
            cleaned = _clean_labels(pickup) if pickup is not None else None
        except Refused as r:
            self.refused = r
            raise
        self._was = {"labels": list(thaw_value(state.doc.get("labels") or ())),  # type: ignore[call-overload]
                     "pickup": list(thaw_value(state.doc.get("pickup") or ()))}  # type: ignore[call-overload]
        doc["labels"] = labels
        if cleaned is not None:
            doc["pickup"] = cleaned
        _save(doc)
        body = {"project": state.name, "labels": list(labels), "pickup": list(doc.get("pickup") or [])}
        return Built(body, 200)

    def log_records(self, call: WriteCall, built: Built, at: datetime.datetime) -> tuple[LogRecord, ...]:
        project = str(built.body.get("project", ""))
        return (_change_line("set_labels", project, call, built, self._was, at),)


class SetDelegationHandler(_Handler):
    def __init__(self) -> None:
        self.refused = None
        self._was: dict | None = None
        self.check_order = ()

    def build(self, state: ProjectRecord, call: WriteCall, doc: dict, ids: IdAllocator,
              at: datetime.datetime) -> Built:
        enabled = call.args.get("enabled")
        if not isinstance(enabled, bool):
            self._refuse("DELEGATION_NOT_BOOL")
        note = call.args.get("note")
        before = state.doc.get("delegation")
        self._was = {"delegation": thaw_value(before) if isinstance(before, Mapping) else None}
        delegation = {
            "enabled": enabled,
            "note": note if isinstance(note, str) else "",
            "actor": _actor(call),
            "at": at.timestamp(),
        }
        doc["delegation"] = delegation
        _save(doc)
        return Built({"project": state.name, "delegation": dict(delegation)}, 200)

    def log_records(self, call: WriteCall, built: Built, at: datetime.datetime) -> tuple[LogRecord, ...]:
        project = str(built.body.get("project", ""))
        delegation = built.body["delegation"]
        event = new_log_record(_DELEGATION_KIND, project, [], {
            "enabled": delegation["enabled"],  # type: ignore[index]
            "note": delegation["note"],  # type: ignore[index]
            "actor": delegation["actor"],  # type: ignore[index]
        }, at)
        return (event, _change_line("set_delegation", project, call, built, self._was, at))


WRITE_HANDLERS: Mapping[str, type] = {
    "cut_units": CutUnitsHandler,
    "ratify": RatifyHandler,
    "reject": RejectHandler,
    "set_repo": SetRepoHandler,
    "set_labels": SetLabelsHandler,
    "set_delegation": SetDelegationHandler,
}
