"""The graph reads: projects, spine, entries, layer review, slice context, reconciliation, gates, waves.

Each tool is a function of its own name (runtime, args) -> Outcome. It runs its tool's checks, the
running unit's order at 5556b7f, as a CheckOrder over CheckContext(project, the held record or None,
args), then forms the running unit's answer for the call from the held record, the held inbox and the
held issue log, field for field and in the running unit's order. Every graph, gate and wave fact is
read from mu_spec.rules.graph, through the work-unit engine's one load of a record where it holds one;
nothing here ports its own. This module also holds what every read module shares: the check runner,
the R-form answer, the stored-file checks (CORRUPT STORE) and the inbox's and issue log's current
states. Nothing here writes, and state is reached only through runtime.store's read members.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Mapping, Sequence

from mu_spec.codec import Inbox, IssueLog, ProjectRecord, thaw_value
from mu_spec.order import names_sorted
from mu_spec.refusals import (
    CATALOGUE,
    REASON_KEYS,
    CheckContext,
    CheckOrder,
    Refused,
    refusal_body,
    refuse,
    run_checks,
)
from mu_spec.rules import graph as engine
from mu_spec.rules import units as unit_engine
from mu_spec.writer import Outcome

INTENT, SPEC, TEST = "I", "S", "T"
ALL_LAYERS: tuple[str, ...] = ("I", "B", "A", "S", "T")
LAYER_NAMES: Mapping[str, str] = {"I": "intent", "B": "behaviour", "A": "architecture", "S": "spec", "T": "test"}
OK = 200
# review_layer's and get_slice_context's default page size (service.REVIEW_MAX_CHARS)
REVIEW_MAX_CHARS = 60_000
UNSOUND = None  # an R-form refusal's 'reason' slot, filled with its message by reason_outcome

# the running unit's entry files, in its load_all order: two flat files, then each sliced layer's
# directory, its '*.jsonl' files by name
_FLAT_FILES = ("intent.jsonl", "tests.jsonl")
_LAYER_DIRS = ("behaviour", "architecture", "spec")
_ID_FIELDS = ("derives_from", "depends_on", "emits_into")

# the issue log's and the inbox's defaults (issues.Issue.from_json, inbox.Message.from_json)
_ISSUE_OPEN = "open"
_ISSUE_SEMANTIC = "semantic"
_MAX_ROUNDS = 2


# -- answering ------------------------------------------------------------------------------------


def reason_outcome(r: Refused) -> Outcome:
    """An R-form refusal: r.extra's fields in their order, the message under 'reason' (in its slot
    where extra holds one, else last), at r.status."""
    body = {key: (r.message if key == "reason" else value) for key, value in r.extra.items()}
    if "reason" not in body:
        body["reason"] = r.message
    return Outcome(r.status, body)


def refused_outcome(r: Refused) -> Outcome:
    if r.refusal.name in REASON_KEYS:
        return reason_outcome(r)
    return Outcome(r.status, refusal_body(r))


def project_of(args: Mapping[str, object]) -> str | None:
    project = args.get("project")
    return project if isinstance(project, str) else None


def answer(runtime, args: Mapping[str, object], order: CheckOrder,
           form: Callable[[CheckContext], object], *, held: bool = True) -> Outcome:
    """order run over the call, then form's answer at 200; a Refused from either becomes its Outcome.
    held: the tool reads its project's record (a project the store could not read raises here)."""
    project = project_of(args)
    state = runtime.store.read(project) if held and project is not None else None
    ctx = CheckContext(project, state, args)
    try:
        run_checks(order, ctx)
        return Outcome(OK, thaw_value(form(ctx)))  # type: ignore[arg-type]
    except Refused as r:
        return refused_outcome(r)


# -- the shared checks ----------------------------------------------------------------------------


def id_problem(text: object) -> str | None:
    """The running unit's identifiers.parse message for text, None when it parses."""
    s = text.strip() if isinstance(text, str) else ""
    head, sep, digits = s[:1], s[1:2], s[2:]
    if not (len(s) >= 3 and "A" <= head <= "Z" and sep in ("-", "·") and digits.isascii() and digits.isdigit()):
        return CATALOGUE["ID_MALFORMED"].template.format(text=text)
    if head not in ALL_LAYERS:
        return CATALOGUE["ID_UNKNOWN_LAYER"].template.format(letter=head)
    if int(digits) < 1:
        return CATALOGUE["ID_NUMBER_ZERO"].template.format(n=int(digits))
    return None


def canonical(text: object) -> str:
    return str(engine._parse(str(text)))


def check_project(ctx: CheckContext) -> None:
    if ctx.state is None:
        refuse("UNKNOWN_PROJECT", project=ctx.project)


def entry_files(state: ProjectRecord) -> list[str]:
    order = [name for name in _FLAT_FILES if name in state.files]
    for layer_dir in _LAYER_DIRS:
        order += names_sorted(
            p for p in state.files if p.startswith(layer_dir + "/") and p.count("/") == 1 and p.endswith(".jsonl")
        )
    return order


def scan_store(record: ProjectRecord) -> Refused | None:
    """The store scan of record: its CORRUPT STORE refusal, None when its committed state holds."""
    try:
        _scan(record)
    except Refused as r:
        return r
    return None


def _scan(state: ProjectRecord) -> None:
    """The running unit's parse of every entry file in load order, then its graph's refusal of an
    identifier held twice; the first malformed line decides."""
    ids: list[str] = []
    for relpath in entry_files(state):
        for line in state.files[relpath].lines:
            n = line.n
            if line.detail is not None:
                refuse("STORE_LINE_NOT_JSON", n=n, detail=line.detail)
            raw = line.doc
            if not isinstance(raw, Mapping):
                refuse("STORE_LINE_NOT_OBJECT", n=n)
            if "id" not in raw:
                refuse("STORE_LINE_NO_ID", n=n)
            problem = id_problem(str(raw["id"]))
            if problem is not None:
                refuse("STORE_LINE_ID_BAD", n=n, detail=problem)
            for field in _ID_FIELDS:
                edge = raw.get(field)
                if edge is None:
                    continue
                if not isinstance(edge, (list, tuple)):
                    refuse("STORE_FIELD_NOT_LIST", n=n, field=field)
                for x in edge:
                    problem = id_problem(str(x))
                    if problem is not None:
                        refuse("STORE_FIELD_ID_BAD", n=n, field=field, detail=problem)
            supersedes = raw.get("supersedes")
            if supersedes is not None:
                problem = id_problem(str(supersedes))
                if problem is not None:
                    refuse("STORE_FIELD_ID_BAD", n=n, field="supersedes", detail=problem)
            ids.append(canonical(raw["id"]))
    seen: set[str] = set()
    for identifier in ids:
        if identifier in seen:
            refuse("STORE_ID_TWICE", id=identifier)
        seen.add(identifier)


# per project: (the last record scanned, its outcome: None for a pass, else the refusal's key,
# values and extra); a record's verdict depends only on its committed state
_scanned: dict[str, tuple[ProjectRecord, tuple[str, Mapping, Mapping] | None]] = {}
_scanned_lock = threading.Lock()


def _same_state(a: ProjectRecord, b: ProjectRecord) -> bool:
    if a is b:
        return True
    if a.files.keys() != b.files.keys() or a.logs.keys() != b.logs.keys():
        return False
    if any(a.files[k].data != b.files[k].data for k in a.files):
        return False
    if any(a.logs[k].data != b.logs[k].data for k in a.logs):
        return False
    return a.doc == b.doc


def check_store(record: ProjectRecord) -> None:
    """scan_store(record), cached per project: a record that is, or holds the same state as, the last
    one scanned for its project reuses that outcome (a fresh Refused for a refusal)."""
    with _scanned_lock:
        held = _scanned.get(record.name)
    if held is not None and _same_state(held[0], record):
        outcome = held[1]
    else:
        r = scan_store(record)
        outcome = None if r is None else (r.refusal.name, dict(r.values), dict(r.extra))
        with _scanned_lock:
            _scanned[record.name] = (record, outcome)
    if outcome is not None:
        name, values, extra = outcome
        raise Refused(CATALOGUE[name], values, extra)


def store_ok(ctx: CheckContext) -> None:
    """The CORRUPT STORE step of a tool's CheckOrder."""
    check_store(ctx.state)  # type: ignore[arg-type]


def max_chars_of(args: Mapping[str, object]) -> int:
    raw = args.get("max_chars")
    try:
        return REVIEW_MAX_CHARS if raw in (None, "") else int(raw)  # type: ignore[call-overload]
    except (TypeError, ValueError):
        refuse("MAX_CHARS_NOT_NUMBER")


def check_max_chars(ctx: CheckContext) -> None:
    max_chars_of(ctx.args)


# -- the held record, read through the engines ----------------------------------------------------


def world(state: ProjectRecord):
    """The work-unit engine's one load of state: its view, graph, manifest and gate report, the load of
    the record last scanned for its project when state holds that record's committed state."""
    with _scanned_lock:
        held = _scanned.get(state.name)
    if held is not None and _same_state(held[0], state):
        state = held[0]
    return unit_engine._world(state)


def gates_of(state: ProjectRecord) -> dict:
    return json.loads(json.dumps(world(state).gates()))


def implementers(manifest, identifier) -> list[str]:
    return names_sorted(p for p, ids in manifest.modules.items() if identifier in ids)


def entry_view(entry, full: bool) -> dict:
    return unit_engine._entry_view(entry, full)


def interface(body: str) -> list[str]:
    """body.interface: the Imports: and Errors: lines, and each top-level def, class or CONSTANT line
    in its python fences, verbatim."""
    out, fence = [], None
    for line in body.splitlines():
        stripped = line.strip()
        if stripped.startswith("```"):
            fence = None if fence is not None else stripped[3:].strip().lower()
            continue
        if fence is None and stripped.startswith((engine._IMPORTS, engine._ERRORS)):
            out.append(stripped)
        elif fence in engine._PYTHON_FENCES and engine._TOP_LEVEL.match(line):
            out.append(line.rstrip())
    return out


# -- the held inbox and issue log -----------------------------------------------------------------


def current(lines: Sequence, required: tuple[str, ...]) -> list[Mapping]:
    """Each identifier's last line, in the order identifiers first appear (the running unit's
    append-only reading); a line it could not read is left out."""
    latest: dict[object, Mapping] = {}
    for line in lines:
        doc = line.doc
        if isinstance(doc, Mapping) and all(k in doc for k in required):
            try:
                latest[doc["id"]] = doc
            except TypeError:
                continue
    return list(latest.values())


def messages(inbox: Inbox | None, status=None, project=None, kind=None, target=None) -> list[Mapping]:
    out = current(inbox.lines if inbox is not None else (), ("id", "type"))
    if status:
        out = [m for m in out if m.get("status", "pending") == status]
    if project:
        out = [m for m in out if m.get("project") == project]
    if kind:
        out = [m for m in out if m["type"] == kind]
    if target:
        out = [m for m in out if target in tuple(m.get("targets") or ())]
    return out


def message_json(m: Mapping) -> dict:
    return {
        "id": m["id"],
        "type": m["type"],
        "title": m.get("title", ""),
        "body": m.get("body", ""),
        "project": m.get("project"),
        "targets": list(m.get("targets") or ()),
        "origin": m.get("origin", "unknown"),
        "status": m.get("status", "pending"),
        "at": m.get("at", 0.0),
        "resolution": thaw_value(m.get("resolution")),
    }


def issues(log: IssueLog | None, project=None, status=None, target_slice=None) -> list[Mapping]:
    out = current(log.lines if log is not None else (), ("id", "project", "target"))
    if project:
        out = [i for i in out if i["project"] == project]
    if status:
        out = [i for i in out if i.get("status", _ISSUE_OPEN) == status]
    if target_slice:
        out = [i for i in out if i.get("target_slice") == target_slice]
    return out


def issue_json(i: Mapping) -> dict:
    return {
        "id": i["id"],
        "project": i["project"],
        "target": i["target"],
        "target_slice": i.get("target_slice"),
        "raised_by": i.get("raised_by"),
        "kind": i.get("kind", "additive"),
        "claim": i.get("claim", ""),
        "assumption": i.get("assumption", ""),
        "round": i.get("round", 1),
        "status": i.get("status", _ISSUE_OPEN),
        "at": i.get("at", 0.0),
        "resolution": thaw_value(i.get("resolution")),
    }


def issue_header(i: Mapping) -> dict:
    full = issue_json(i)
    return {k: full[k] for k in ("id", "target", "target_slice", "raised_by", "kind", "claim", "round")}


# -- the tools ------------------------------------------------------------------------------------


def list_projects(runtime, args: Mapping[str, object]) -> Outcome:
    return answer(runtime, args, (), lambda ctx: {"projects": runtime.store.project_names()}, held=False)


def _check_layer(ctx: CheckContext) -> None:
    layer = ctx.args.get("layer")
    if layer and layer not in ALL_LAYERS:
        refuse("LAYER_BAD")


def _spine(ctx: CheckContext) -> dict:
    w = world(ctx.state)  # type: ignore[arg-type]
    layer = ctx.args.get("layer")
    rows = [
        {
            "id": str(e.id),
            "title": engine._display_title(e),
            "derives_from": [str(d) for d in e.derives_from],
            "depends_on": [str(d) for d in e.depends_on],
            "slice": w.manifest.slice_of(e.id),
        }
        for e in w.graph._entries()
    ]
    if layer:
        rows = [r for r in rows if r["id"].startswith(layer)]  # type: ignore[arg-type]
    return {"project": ctx.project, "spine": rows}


def get_spine(runtime, args: Mapping[str, object]) -> Outcome:
    order: CheckOrder = (("project", check_project), ("store", store_ok), ("layer", _check_layer))
    return answer(runtime, args, order, _spine)


def _check_entry_id(ctx: CheckContext) -> None:
    problem = id_problem(str(ctx.args.get("id")))
    if problem is not None:
        refuse("ENTRY_ID_BAD", detail=problem)


def _check_entry_exists(ctx: CheckContext) -> None:
    identifier = engine._parse(str(ctx.args.get("id")))
    if world(ctx.state).graph._get(identifier) is None:  # type: ignore[arg-type]
        refuse("ENTRY_ABSENT", id=str(identifier))


def _entry(ctx: CheckContext) -> dict:
    graph = world(ctx.state).graph  # type: ignore[arg-type]
    identifier = engine._parse(str(ctx.args.get("id")))
    view = entry_view(graph._get(identifier), full=True)
    successor = graph._superseded_by(identifier)
    view["superseded_by"] = str(successor) if successor else None
    view["children"] = [str(i) for i in graph._children(identifier)]
    return view


def get_entry(runtime, args: Mapping[str, object]) -> Outcome:
    order: CheckOrder = (
        ("id", _check_entry_id), ("project", check_project), ("store", store_ok), ("entry", _check_entry_exists),
    )
    return answer(runtime, args, order, _entry)


def _check_review_layer_given(ctx: CheckContext) -> None:
    if not ctx.args.get("layer"):
        refuse("LAYER_REQUIRED")


def _check_review_layer(ctx: CheckContext) -> None:
    if ctx.args.get("layer") not in ALL_LAYERS:
        refuse("LAYER_BAD")


def _check_after(ctx: CheckContext) -> None:
    after = ctx.args.get("after")
    if after:
        problem = id_problem(after)
        if problem is not None:
            refuse("AFTER_ID_BAD", detail=problem)


def _check_slice_known(ctx: CheckContext) -> None:
    name = ctx.args.get("slice")
    if name and name not in world(ctx.state).manifest.slices:  # type: ignore[arg-type]
        refuse("UNKNOWN_SLICE", slice=name)


def _review(runtime, ctx: CheckContext) -> dict:
    state: ProjectRecord = ctx.state  # type: ignore[assignment]
    w = world(state)
    graph, manifest = w.graph, w.manifest
    layer = ctx.args.get("layer")
    slice_name = ctx.args.get("slice") or None
    after = ctx.args.get("after")
    start = engine._parse(after) if after else None
    cap = max_chars_of(ctx.args)
    inbox = runtime.store.read_inbox()
    members = manifest.slices[slice_name] if slice_name else None

    report = gates_of(state)
    gates = {k: v for k, v in report.items() if k not in ("findings", "cosmetic", "slice_findings")}
    gates["slice_findings"] = [f for f in report["slice_findings"] if slice_name is None or f["slice"] == slice_name]
    per_entry: dict[str, list] = {}
    for kind in ("findings", "cosmetic"):
        for f in report[kind]:
            per_entry.setdefault(f["id"], []).append((kind, f))

    rows: list[dict] = []
    used = len(json.dumps({"project": ctx.project, "layer": layer, "slice": slice_name, "entries": [],
                           "gates": gates, "max_chars": cap, "next_after": "X-0000"}))
    more = False
    for entry in graph._entries():
        if entry.id.layer != layer:
            continue
        if members is not None and entry.id not in members:
            continue
        if start is not None and engine._sort_key(entry.id) <= engine._sort_key(start):
            continue
        if more:
            break
        row = {
            **entry_view(entry, full=True),
            "slice": manifest.slice_of(entry.id),
            "derives_from_titles": [
                {"id": str(i), "title": engine._display_title(graph._get(i))}
                for i in entry.derives_from
                if graph._get(i) is not None
            ],
            "served_by": [str(i) for i in graph._children(entry.id)],
            "comments": [
                message_json(m) for m in messages(inbox, project=ctx.project, kind="comment", target=str(entry.id))
            ],
        }
        cost = len(json.dumps(row)) + len(json.dumps(per_entry.get(str(entry.id), []))) + 2
        if cap and rows and used + cost > cap:
            more = True
            continue
        used += cost
        rows.append(row)

    shown = {r["id"] for r in rows}
    for kind in ("findings", "cosmetic"):
        gates[kind] = [f for f in report[kind] if f["id"] in shown]
    return {
        "project": ctx.project,
        "layer": layer,
        "slice": slice_name,
        "entries": rows,
        "gates": gates,
        "max_chars": cap,
        "next_after": rows[-1]["id"] if more and rows else None,
    }


def review_layer(runtime, args: Mapping[str, object]) -> Outcome:
    order: CheckOrder = (
        ("layer_given", _check_review_layer_given), ("layer", _check_review_layer),
        ("max_chars", check_max_chars), ("after", _check_after), ("project", check_project),
        ("store", store_ok), ("slice", _check_slice_known),
    )
    return answer(runtime, args, order, lambda ctx: _review(runtime, ctx))


def _check_slice_given(ctx: CheckContext) -> None:
    if not ctx.args.get("slice"):
        refuse("SLICE_ARG_REQUIRED")


def _check_context_layer(ctx: CheckContext) -> None:
    layer = ctx.args.get("layer") or SPEC
    if layer not in ALL_LAYERS or layer == INTENT:
        refuse("CONTEXT_LAYER_BAD")


def _check_context_sound(ctx: CheckContext) -> None:
    gates = gates_of(ctx.state)  # type: ignore[arg-type]
    if not gates["sound"]:
        refuse("CUT_UNSOUND", extra={"project": ctx.project, "slice": ctx.args.get("slice"), "issued": False,
                                     "reason": UNSOUND, "gates": gates})


def _slice_context(runtime, ctx: CheckContext) -> dict:
    state: ProjectRecord = ctx.state  # type: ignore[assignment]
    w = world(state)
    graph, manifest = w.graph, w.manifest
    slice_name = ctx.args.get("slice")
    layer = ctx.args.get("layer") or SPEC
    cap = max_chars_of(ctx.args)
    members = manifest.slices[slice_name]
    if layer == TEST:
        write_set = [e for e in graph._entries() if e.id.layer == TEST and any(p in members for p in e.derives_from)]
    else:
        write_set = [e for e in graph._entries() if e.id.layer == layer and e.id in members]
    read_layer = SPEC if layer == TEST else layer

    justification: dict[str, list[dict]] = {}
    for entry in write_set:
        direct = set(entry.derives_from)
        chain = []
        for ident in unit_engine._ancestors(graph, entry.id):
            parent = graph._get(ident)
            if parent is not None:
                chain.append(entry_view(parent, full=ident in direct))
        justification[str(entry.id)] = chain

    read_set = []
    for dep in manifest.dependency_graph(graph).get(slice_name, ()):
        dep_members = manifest.slices.get(dep)
        if dep_members is None:
            continue
        for entry in graph._entries():
            if entry.id.layer == read_layer and entry.id in dep_members:
                view = entry_view(entry, full=False)
                view["slice"] = dep
                read_set.append(view)

    own = {e.id for e in write_set}
    neighbours, seen = [], set()
    for entry in write_set:
        for dep in entry.depends_on:
            found = graph._get(dep)
            if dep in own or dep in seen or found is None:
                continue
            seen.add(dep)
            neighbours.append({"id": str(dep), "title": engine._display_title(found),
                               "slice": manifest.slice_of(dep), "interface": interface(found.body)})

    own_ids = {str(x) for x in own}
    open_issues = [
        issue_header(i) for i in issues(runtime.store.read_issues(), project=ctx.project, status=_ISSUE_OPEN)
        if i.get("target_slice") == slice_name or i["target"] in own_ids
    ]

    scenarios, untested = [], []
    for entry in (write_set if layer == SPEC else []):
        judged = [c for c in graph._children(entry.id) if c.layer == TEST]
        if not judged:
            untested.append(str(entry.id))
        for ident in judged:
            found = graph._get(ident)
            if found is None:
                continue
            view = entry_view(found, full=False)
            view["judges"] = str(entry.id)
            view["implemented"] = bool(implementers(manifest, ident))
            scenarios.append(view)

    result = {
        "project": ctx.project,
        "slice": slice_name,
        "layer": LAYER_NAMES[layer],  # type: ignore[index]
        "issued": True,
        "entries": [entry_view(e, full=True) for e in write_set],
        "justification": justification,
        "read_set": read_set,
        "neighbours": neighbours,
        "open_issues": open_issues,
        "scenarios": sorted(scenarios, key=lambda v: v["id"]),
        "untested": untested,
        "max_chars": cap,
        "truncated": [],
    }
    if cap and len(json.dumps(result)) > cap:
        views = sorted(
            (v for chain in justification.values() for v in chain if "body" in v),
            key=lambda v: ALL_LAYERS.index(engine._parse(v["id"]).layer),  # type: ignore[union-attr]
        )
        truncated: list[str] = result["truncated"]  # type: ignore[assignment]
        for view in views:
            del view["body"]
            if view["id"] not in truncated:
                truncated.append(view["id"])
            if len(json.dumps(result)) <= cap:
                break
    return result


def get_slice_context(runtime, args: Mapping[str, object]) -> Outcome:
    order: CheckOrder = (
        ("slice_given", _check_slice_given), ("layer", _check_context_layer), ("max_chars", check_max_chars),
        ("project", check_project), ("slice", _check_slice_known), ("store", store_ok),
        ("sound", _check_context_sound),
    )
    return answer(runtime, args, order, lambda ctx: _slice_context(runtime, ctx))


def _reconciliation(runtime, ctx: CheckContext) -> dict:
    state: ProjectRecord = ctx.state  # type: ignore[assignment]
    w = world(state)
    graph, manifest = w.graph, w.manifest
    wave_of = engine.waves(w.view)["wave_of"]  # type: ignore[index]

    def owner(issue: Mapping) -> str | None:
        target = engine._parse(issue["target"])
        if target is None:
            return None
        owned = manifest.slice_of(target)
        if owned is None and target.layer == TEST:
            entry = graph._get(target)
            if entry is not None and entry.derives_from:
                owned = manifest.slice_of(entry.derives_from[0])
        return owned

    escalations: list[dict] = []
    routable: list[Mapping] = []
    for issue in issues(runtime.store.read_issues(), project=ctx.project, status=_ISSUE_OPEN):
        row = issue_json(issue)
        if row["round"] > _MAX_ROUNDS:
            escalations.append({"issue": row["id"], "reason": "round_cap", "detail": (
                f"raised in round {row['round']}, past the cap of {_MAX_ROUNDS}. Repairs that keep raising "
                "repairs are oscillating, not converging")})
            continue
        here = wave_of.get(row["raised_by"]) if row["raised_by"] else None
        owned_by = owner(row)
        there = wave_of.get(owned_by) if owned_by else None
        if row["kind"] == _ISSUE_SEMANTIC and here is not None and there is not None and there < here:
            escalations.append({"issue": row["id"], "reason": "reaches_back", "detail": (
                f"{row['raised_by']!r} is in wave {here} and says an entry in {owned_by!r} (wave {there}) means "
                "something else. That wave is already complete, so everything derived from it since is suspect "
                "-- this is the slicing being wrong, not a repair")})
            continue
        if owned_by is None:
            escalations.append({"issue": row["id"], "reason": "unowned", "detail": (
                f"{row['target']!r} belongs to no slice that exists, so no session owns it. Intent is never "
                "sliced, and a batch against a slice that is not in the manifest cannot be dispatched: this is "
                "a question for a human, not a repair")})
            continue
        routable.append(row)

    grouped: dict[str | None, list[Mapping]] = {}
    for routed in routable:
        grouped.setdefault(owner(routed), []).append(routed)

    def rerun(targets: list) -> list[str]:
        out: set[str] = set()
        for raw in targets:
            identifier = engine._parse(raw)
            if identifier is not None:
                out.update(str(i) for i in graph._dependents(identifier))
        return sorted(out, key=lambda s: engine._sort_key(engine._parse(s)))  # type: ignore[arg-type]

    batches = [
        {
            "slice": name or "",
            "wave": wave_of.get(name) if name else None,
            "issues": [issue_header(i) for i in members],
            "rerun": rerun([i["target"] for i in members if i["kind"] == _ISSUE_SEMANTIC]),
        }
        for name, members in grouped.items()
    ]
    batches.sort(key=lambda b: (b["wave"] is None, b["wave"] or 0, b["slice"]))
    return {
        "project": ctx.project,
        "batches": batches,
        "escalations": escalations,
        "next": "run one repair session per batch, in the order given" if batches else "nothing open",
    }


def get_reconciliation(runtime, args: Mapping[str, object]) -> Outcome:
    order: CheckOrder = (("project", check_project), ("store", store_ok))
    return answer(runtime, args, order, lambda ctx: _reconciliation(runtime, ctx))


def check_gates(runtime, args: Mapping[str, object]) -> Outcome:
    order: CheckOrder = (("project", check_project), ("store", store_ok))
    return answer(runtime, args, order, lambda ctx: {"project": ctx.project, **gates_of(ctx.state)})  # type: ignore[arg-type]


def get_waves(runtime, args: Mapping[str, object]) -> Outcome:
    order: CheckOrder = (("project", check_project), ("store", store_ok))
    return answer(runtime, args, order,
                  lambda ctx: {"project": ctx.project, **engine.waves(world(ctx.state).view)})  # type: ignore[arg-type, dict-item]
