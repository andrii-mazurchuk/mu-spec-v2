"""The write tools' handlers, declared by module and symbol (S-642).

WRITE_TOOLS names each write tool's handler, how the catalogue binds it and whether it takes dry_run;
every handler class is constructed as Cls(runtime) once per call, and record_audit runs on a path of
its own. ROOT_LINE_TOOLS says which tools' Built names store-root lines, ISSUE_ALLOCATORS which
handlers allocate a store-wide issue identifier, and AMENDMENT_REFUSAL_REASONS which refusals of
submit_amendment leave the running unit's refusal event. Below the tables are the pieces the handler
modules share, each copied from the running unit: its identifier parse, its entry-file rendering, its
manifest form, its message and issue states, and server.handle's change line.
"""

from __future__ import annotations

import datetime
import re
from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING

from mu_spec.codec import MUTATION_KIND, LogRecord, _dumps, new_log_record, thaw_value
from mu_spec.keys import REPLAY_STATUS
from mu_spec.refusals import Check, CheckContext, CheckOrder, Refused, refuse
from mu_spec.writer import INBOX_FILE, ISSUES_FILE, Built, Outcome, WriteCall
from mu_spec.writes.reasonform import answer_body

if TYPE_CHECKING:
    from mu_spec.registry import Runtime

BIND_KINDS: tuple[str, ...] = ('project', 'create', 'fork', 'inbox', 'own')   # how the catalogue binds a write tool; 5
WRITE_TOOLS: Mapping[str, tuple[str, str, str, bool]] = {   # tool -> (module, symbol, bind kind, takes dry_run); 11
    'post_request':     ('mu_spec.writes.requests',   'PostRequestHandler',     'inbox',   False),
    'resolve_request':  ('mu_spec.writes.requests',   'ResolveRequestHandler',  'inbox',   False),
    'create_project':   ('mu_spec.writes.projects',   'CreateProjectHandler',   'create',  False),
    'fork_project':     ('mu_spec.writes.projects',   'ForkProjectHandler',     'fork',    False),
    'submit_amendment': ('mu_spec.writes.amendments', 'SubmitAmendmentHandler', 'project', True),
    'split_slice':      ('mu_spec.writes.slices',     'SplitSliceHandler',      'project', False),
    'submit_proposal':  ('mu_spec.writes.slices',     'SubmitProposalHandler',  'project', False),
    'raise_issue':      ('mu_spec.writes.issues',     'RaiseIssueHandler',      'project', False),
    'close_issue':      ('mu_spec.writes.issues',     'CloseIssueHandler',      'project', False),
    'declare_module':   ('mu_spec.writes.modules',    'DeclareModuleHandler',   'project', False),
    'record_audit':     ('mu_spec.writes.audit',      'record_audit',           'own',     False),
}
ISSUE_ALLOCATORS: tuple[str, ...] = ('raise_issue',)   # the tools whose handler sets allocates_issue True; 1
ROOT_LINE_TOOLS: Mapping[str, tuple[str, ...]] = {
    'create_project': (INBOX_FILE,), 'fork_project': (INBOX_FILE,),
    'submit_amendment': (INBOX_FILE, ISSUES_FILE), 'raise_issue': (ISSUES_FILE,), 'close_issue': (ISSUES_FILE,),
}   # the tools whose Built names store-root lines, and the files each may name; 5; every other write tool's Built has root_lines ()
AMENDMENT_REFUSAL_REASONS: Mapping[str, str] = {
    'AMENDMENT_BROKEN_EDGE': 'broken edge',
    'AMENDMENT_BREAKS_SLICES': 'slice structure',
}   # the refusals after which submit_amendment records the running unit's refusal event, and that event's reason text; 2


# -- identifiers (the running unit's identifiers module) ----------------------------------------------

_LAYERS = ("I", "B", "A", "S", "T")
_LAYER_NAMES = {"I": "intent", "B": "behaviour", "A": "architecture", "S": "spec", "T": "test"}
_ID_PATTERN = re.compile(r"^([A-Z])[" + re.escape("-·") + r"]([0-9]+)$")


def _parse_id(text: object) -> tuple[str, int]:
    """(layer, number) of identifiers.parse(text); ValueError carrying its InvalidIdentifier message."""
    match = _ID_PATTERN.match(text.strip() if isinstance(text, str) else "")
    if match is None:
        raise ValueError(f"malformed identifier: {text!r}")
    layer, number = match.group(1), int(match.group(2))
    if layer not in _LAYERS:
        raise ValueError(f"unknown layer {layer!r}, expected one of {_LAYERS}")
    if number < 1:
        raise ValueError(f"identifier numbers start at 1, got {number}")
    return layer, number


def _id_text(ident: tuple[str, int]) -> str:
    return f"{ident[0]}-{ident[1]:02d}"


def _canon(text: object) -> str | None:
    """str(parse(text)), or None where parse refuses it."""
    try:
        return _id_text(_parse_id(text))
    except ValueError:
        return None


def _depth(layer: str) -> int:
    return _LAYERS.index(layer)


def _id_key(text: str) -> tuple[int, int]:
    """identifiers.sort_key of a canonical identifier: layer depth, then number."""
    layer, number = _parse_id(text)
    return (_depth(layer), number)


def _merge_ids(earlier: Sequence[object], new: Sequence[object]) -> list:
    """identifiers.merge_ids: earlier then new, each once, identifiers in their canonical spelling."""
    out: list = []
    for item in [*earlier, *new]:
        canon = _canon(item)
        item = canon if canon is not None else item
        if item not in out:
            out.append(item)
    return out


# -- entry files (the running unit's storage.parse_entries and render_entries) -------------------------

_ENTRY_ID_FIELDS = ("derives_from", "depends_on", "emits_into")


def _entry_ids(raw: object) -> list[str]:
    return [c for c in (_canon(str(x)) for x in raw or []) if c is not None] if isinstance(raw, (list, tuple)) else []


def _render_entries(entries: Sequence[Mapping[str, object]]) -> list[dict]:
    """Each stored entry as render_entries writes it back: defaulted fields left out, in spine order."""
    out = []
    for raw in entries:
        ident = _canon(str(raw.get("id")))
        if ident is None:
            continue
        record: dict = {"id": ident}
        for name in _ENTRY_ID_FIELDS:
            ids = _entry_ids(raw.get(name))
            if ids:
                record[name] = ids
        for name in ("title", "purpose", "body"):
            value = raw.get(name, "")
            if value:
                record[name] = value
        supersedes = raw.get("supersedes")
        if supersedes is not None and _canon(str(supersedes)) is not None:
            record["supersedes"] = _canon(str(supersedes))
        if raw.get("preserves_interface"):
            record["preserves_interface"] = True
        out.append(record)
    return sorted(out, key=lambda r: _id_key(r["id"]))


def _stored_entries(stored: object) -> list[Mapping[str, object]]:
    """Every entry line of a held entry file, parse_entries' text fields read as text."""
    if stored is None:
        return []
    out = []
    for line in stored.lines:  # type: ignore[attr-defined]
        doc = line.doc
        if isinstance(doc, Mapping) and "id" in doc:
            entry = dict(thaw_value(doc))  # type: ignore[call-overload]
            for name in ("title", "purpose", "body"):
                entry[name] = str(entry.get(name, ""))
            out.append(entry)
    return out


# -- the manifest (the running unit's Manifest.to_json) -----------------------------------------------


def _manifest_doc(doc: Mapping[str, object], slices: Mapping[str, object] | None = None,
                  modules: Mapping[str, object] | None = None) -> dict:
    """doc in Manifest.to_json's form: slices and modules by name, their ids sorted canonical strings."""
    raw_slices = doc.get("slices") if slices is None else slices
    raw_modules = doc.get("modules") if modules is None else modules
    out_slices = {}
    for name, body in sorted((raw_slices or {}).items()):  # type: ignore[union-attr]
        members = body.get("members", []) if isinstance(body, Mapping) else body
        kind = body.get("type", "slice") if isinstance(body, Mapping) else "slice"
        out_slices[name] = {"members": sorted({_canon(str(m)) or str(m) for m in members or ()}), "type": kind}
    labels = doc.get("labels") or ()
    pickup = doc.get("pickup") or ()
    delegation = doc.get("delegation")
    return {
        "project": doc.get("project"),
        "slices": out_slices,
        "allocation": dict(doc.get("allocation") or {}),  # type: ignore[call-overload]
        "modules": {path: sorted({_canon(str(i)) or str(i) for i in ids or ()})
                    for path, ids in sorted((raw_modules or {}).items())},  # type: ignore[union-attr]
        "repo": doc.get("repo") or None,
        "labels": list(labels),  # type: ignore[call-overload]
        "pickup": list(pickup),  # type: ignore[call-overload]
        "delegation": thaw_value(delegation) if isinstance(delegation, Mapping) else None,
    }


def _slice_of(doc: Mapping[str, object], ident: str) -> str | None:
    """Manifest.slice_of: the first slice, in stored order, holding ident."""
    slices = doc.get("slices") or {}
    for name, body in slices.items():  # type: ignore[union-attr]
        members = body.get("members", []) if isinstance(body, Mapping) else ()
        if ident in {_canon(str(m)) for m in members or ()}:
            return name
    return None


# -- messages and issues (the running unit's inbox.Message and issues.Issue) ----------------------------

_MESSAGE_FIELDS = (("id", None), ("type", None), ("title", ""), ("body", ""), ("project", None),
                   ("targets", ()), ("origin", "unknown"), ("status", "pending"), ("at", 0.0),
                   ("resolution", None))
_ISSUE_FIELDS = (("id", None), ("project", None), ("target", None), ("target_slice", None),
                 ("raised_by", None), ("kind", "additive"), ("claim", ""), ("assumption", ""), ("round", 1),
                 ("status", "open"), ("at", 0.0), ("resolution", None))


def _state(raw: Mapping[str, object], fields: tuple) -> dict:
    out = {}
    for name, default in fields:
        value = thaw_value(raw.get(name, default))
        if name == "targets":
            value = list(value or ())  # type: ignore[call-overload]
        out[name] = value
    return out


def _latest(log: object, fields: tuple) -> dict[str, dict]:
    """id -> the current state (the last line for it) of an inbox or issue log, in first-seen order."""
    out: dict[str, dict] = {}
    for line in getattr(log, "lines", ()) or ():
        if isinstance(line.doc, Mapping) and "id" in line.doc:
            state = _state(line.doc, fields)
            out[state["id"]] = state
    return out


def _messages(inbox: object) -> dict[str, dict]:
    return _latest(inbox, _MESSAGE_FIELDS)


def _issues(log: object) -> dict[str, dict]:
    return _latest(log, _ISSUE_FIELDS)


def _produced(state: Mapping[str, object], produced: Sequence[object]) -> dict:
    """record_produced: the state again, its resolution's produced list grown, nothing else changed."""
    resolution = dict(state.get("resolution") or {"note": ""})  # type: ignore[call-overload]
    resolution["produced"] = _merge_ids((state.get("resolution") or {}).get("produced", []), list(produced))  # type: ignore[union-attr]
    return {**state, "resolution": resolution}


# -- the change line (the running unit's server.handle) -----------------------------------------------

_ROUTES: Mapping[str, tuple[str, str]] = {
    "post_request": ("post_inbox", "/inbox"),
    "resolve_request": ("resolve", "/inbox/{mid}/resolve"),
    "create_project": ("create_project", "/projects"),
    "fork_project": ("fork_project", "/projects/{project}/fork"),
    "submit_amendment": ("amendment", "/projects/{project}/amendments"),
    "split_slice": ("split_slice", "/projects/{project}/slices/{slice}/split"),
    "submit_proposal": ("propose", "/projects/{project}/slicing/proposal"),
    "raise_issue": ("raise_issue", "/projects/{project}/issues"),
    "close_issue": ("close_issue", "/projects/{project}/issues/{iid}/close"),
    "declare_module": ("declare_module", "/projects/{project}/modules"),
    "record_audit": ("record_audit", "/projects/{project}/audits"),
}
_PARAM = re.compile(r"\{(\w+)\}")
_LOG_CLIP = 2048
_UNKNOWN_ACTOR = "unknown"


def _who(args: Mapping[str, object]) -> str:
    """The body's actor, stripped, else 'unknown'."""
    claimed = args.get("actor")
    return claimed.strip() if isinstance(claimed, str) and claimed.strip() else _UNKNOWN_ACTOR


def _clip(value: object) -> object:
    text = _dumps(value, ensure_ascii=False, default=str).decode("utf-8")
    return value if len(text) <= _LOG_CLIP else text[:_LOG_CLIP] + "..."


def _change_line(tool: str, args: Mapping[str, object], status: int, result: Mapping[str, object],
                 was: object, at: datetime.datetime) -> LogRecord:
    """The one mutation record server.handle leaves for a request: its route, path, actor, status, body
    (the arguments less the path's own), result and, where it has one, what it replaced."""
    route, pattern = _ROUTES[tool]
    params = _PARAM.findall(pattern)
    path = _PARAM.sub(lambda m: str(args.get(m.group(1), "")), pattern)
    body = {k: thaw_value(v) for k, v in args.items() if k not in params}
    answer = thaw_value(result)
    project = args.get("project") if "project" in params else None
    if not project:
        project = None
        for source in (body, answer):
            if isinstance(source, dict) and isinstance(source.get("project"), str):
                project = source["project"]
                break
    facts: dict[str, object] = {
        "route": route,
        "path": path,
        "actor": _who(args),
        "status": status,
        "body": _clip(body),
        "result": _clip(answer),
    }
    if was is not None:
        facts["was"] = was
    return new_log_record(MUTATION_KIND, project or None, [], facts, at)


# -- what every project write handler shares ----------------------------------------------------------


class _ProjectHandler:
    """A writer handler: its checks keep the state they ran on, a refusal leaves the change line the
    running unit leaves for it, and a replay its change line at the replay status."""

    tool = ""
    check_order: CheckOrder = ()

    def __init__(self, runtime: Runtime) -> None:
        self._runtime = runtime
        self._seen: object | None = None

    def _step(self, name: str, check: Callable[[CheckContext], None]) -> tuple[str, Check]:
        def run(ctx: CheckContext) -> None:
            self._seen = ctx.state
            check(ctx)

        return (name, run)

    def _known(self, ctx: CheckContext) -> None:
        if ctx.state is None:
            refuse("UNKNOWN_PROJECT", project=ctx.args.get("project"))

    def _was(self, state: object | None, args: Mapping[str, object]) -> object:
        """service.prior_state for the tool's route; None for most."""
        return None

    def log_records(self, call: WriteCall, built: Built, at: datetime.datetime) -> tuple[LogRecord, ...]:
        return (_change_line(call.tool, call.args, built.status, built.body, self._was(self._seen, call.args), at),)

    def replay_log_records(self, call: WriteCall, body: Mapping[str, object],
                           at: datetime.datetime) -> tuple[LogRecord, ...]:
        state = self._runtime.store.read(str(call.args.get("project")))
        return (_change_line(call.tool, call.args, REPLAY_STATUS[call.tool], body, self._was(state, call.args), at),)

    def refusal_log_records(self, call: WriteCall, refused: Refused, at: datetime.datetime) -> tuple[LogRecord, ...]:
        return (_change_line(call.tool, call.args, refused.status, answer_body(refused),
                             self._was(self._seen, call.args), at),)

    def recast_dry(self, result: Built | Refused) -> Outcome:
        if isinstance(result, Refused):
            return Outcome(result.status, answer_body(result))
        return Outcome(result.status, result.body)
