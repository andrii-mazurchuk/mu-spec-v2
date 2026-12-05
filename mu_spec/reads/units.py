"""The work-unit reads: get_units, get_work_unit, list_cuts, list_modules and get_plan.

Every work-unit, cut-resolution and drift fact is taken from mu_spec.rules.units, the engine the cut
and the Ship part use, and every graph and gate fact from mu_spec.rules.graph; no handler here ports
its own. get_units is no measurement: it answers the resolved cut, its drift and the live projection,
the live units under 'live' -> 'units', and reads neither the audit records nor the lifecycle log.
"""

from __future__ import annotations

from collections.abc import Mapping

from mu_spec.codec import ProjectRecord
from mu_spec.order import names_sorted
from mu_spec.reads.graph import (
    SPEC,
    TEST,
    UNSOUND,
    answer,
    check_project,
    check_store,
    gates_of,
    id_problem,
    implementers,
    world,
)
from mu_spec.refusals import CheckContext, CheckOrder, Refused, refuse
from mu_spec.rules.graph import _parse, _sort_key
from mu_spec.rules.units import (
    _entry_slices,
    _overlap,
    _projection_waves,
    _read_cuts,
    drift,
    live_units,
    resolved_cut,
    work_unit_answer,
)
from mu_spec.writer import Outcome

UNITS_FIELDS: tuple[str, ...] = ("project", "cut", "drift", "live")  # get_units' answer fields, in order
LIVE_UNITS_FIELD = "units"  # the member of get_units' 'live' object holding live_units(record)

_PLAN_RULE = (
    "any file touched outside editable_paths is a gate failure -- either the planner missed a dependency or "
    "the executor freelanced. Both are worth knowing"
)


# -- get_units ------------------------------------------------------------------------------------


def _check_cut_log(ctx: CheckContext) -> None:
    resolved_cut(ctx.state)  # type: ignore[arg-type]


def _live(state: ProjectRecord) -> dict:
    """The running unit's live projection object, its units from live_units."""
    projection = world(state).projection()
    waves, unschedulable = _projection_waves(projection.units, projection.edges)
    overlap = _overlap(projection.units)
    return {
        LIVE_UNITS_FIELD: list(live_units(state)),
        "edges": {k: list(v) for k, v in sorted(projection.edges.items())},
        "overlap": {k: list(v) for k, v in sorted(overlap.items())},
        "waves": [{"wave": n, "units": list(w), "width": len(w)} for n, w in enumerate(waves)],
        "unschedulable": list(unschedulable),
        "unimplemented": list(projection.unimplemented),
        "stale_modules": list(projection.stale_modules),
        "dangling": list(projection.dangling),
        "untested": list(projection.untested),
        "unimplemented_tests": list(projection.unimplemented_tests),
        "unfollowed_tests": list(projection.unfollowed_tests),
    }


def _units(ctx: CheckContext) -> dict:
    state: ProjectRecord = ctx.state  # type: ignore[assignment]
    cut = resolved_cut(state)
    values = (ctx.project, cut, drift(state, cut) if cut else None, _live(state))
    return dict(zip(UNITS_FIELDS, values))


def get_units(runtime, args: Mapping[str, object]) -> Outcome:
    order: CheckOrder = (("project", check_project), ("cut_log", _check_cut_log), ("store", check_store))
    return answer(runtime, args, order, _units)


# -- get_work_unit --------------------------------------------------------------------------------


def _check_unit_sound(ctx: CheckContext) -> None:
    gates = gates_of(ctx.state)  # type: ignore[arg-type]
    if not gates["sound"]:
        refuse("CUT_UNSOUND", extra={"project": ctx.project, "issued": False, "reason": UNSOUND, "gates": gates})


def _route_key(state: ProjectRecord, entry: object) -> str:
    """The unit key the route names: a live unit's key as given, else the unit holding the entry."""
    units = live_units(state)
    if entry in {u["key"] for u in units}:
        return entry  # type: ignore[return-value]
    problem = id_problem(entry)
    if problem is not None:
        refuse("UNIT_ROUTE_ID_BAD", detail=problem)
    identifier = str(_parse(entry))
    unit_of = {e: u["key"] for u in units for e in u["entries"]}  # type: ignore[attr-defined]
    if identifier not in unit_of:
        refuse("ENTRY_IN_NO_UNIT", id=identifier)
    return unit_of[identifier]  # type: ignore[return-value]


def _check_route(ctx: CheckContext) -> None:
    _route_key(ctx.state, ctx.args.get("entry"))  # type: ignore[arg-type]


def _work_unit(ctx: CheckContext) -> object:
    state: ProjectRecord = ctx.state  # type: ignore[assignment]
    try:
        cut = resolved_cut(state)
    except Refused:
        cut = None  # the running unit's get_work_unit never reads the cut log
    return work_unit_answer(state, cut, _route_key(state, ctx.args.get("entry")))


def get_work_unit(runtime, args: Mapping[str, object]) -> Outcome:
    order: CheckOrder = (
        ("project", check_project), ("store", check_store), ("sound", _check_unit_sound), ("route", _check_route),
    )
    return answer(runtime, args, order, _work_unit)


# -- list_cuts ------------------------------------------------------------------------------------


def _cuts(ctx: CheckContext) -> dict:
    return {
        "project": ctx.project,
        "cuts": [
            {"seq": c.seq, "at": c.at, "note": c.note, "units": len(c.units), "unimplemented": len(c.unimplemented)}
            for c in _read_cuts(ctx.state)  # type: ignore[arg-type]
        ],
    }


def list_cuts(runtime, args: Mapping[str, object]) -> Outcome:
    return answer(runtime, args, (("project", check_project),), _cuts)


# -- list_modules ---------------------------------------------------------------------------------


def _relatives(manifest, graph, path: str, want_tests: bool) -> list[str]:
    hop = graph._parents if want_tests else graph._children
    out: set[str] = set()
    for identifier in manifest.modules.get(path, ()):
        for other in hop(identifier):
            if want_tests and other.layer != SPEC:
                continue
            if not want_tests and other.layer != TEST:
                continue
            out.update(implementers(manifest, other))
    out.discard(path)
    return names_sorted(out)


def _modules(ctx: CheckContext) -> dict:
    w = world(ctx.state)  # type: ignore[arg-type]
    graph, manifest = w.graph, w.manifest
    resolved = _entry_slices(w)
    rows = []
    for path, ids in sorted(manifest.modules.items()):
        ordered = sorted(ids, key=_sort_key)
        counted: dict[str, int] = {}
        for identifier in ids:
            name = resolved.get(identifier)
            if name:
                counted[name] = counted.get(name, 0) + 1
        row: dict[str, object] = {
            "path": path,
            "implements": [str(i) for i in ordered],
            "slices": [name for name, _ in sorted(counted.items(), key=lambda kv: (-kv[1], kv[0]))],
        }
        if ordered and ordered[0].layer == TEST:
            row["covers"] = _relatives(manifest, graph, path, want_tests=True)
        else:
            row["covered_by"] = _relatives(manifest, graph, path, want_tests=False)
        rows.append(row)
    entries = graph._entries()
    return {
        "project": ctx.project,
        "modules": rows,
        "unimplemented_tests": [str(e.id) for e in entries if e.id.layer == TEST and not implementers(manifest, e.id)],
        "untested": [
            str(e.id) for e in entries
            if e.id.layer == SPEC and not any(c.layer == TEST for c in graph._children(e.id))
        ],
        "uncovered_tests": [r["path"] for r in rows if r.get("covers") == []],
    }


def list_modules(runtime, args: Mapping[str, object]) -> Outcome:
    return answer(runtime, args, (("project", check_project), ("store", check_store)), _modules)


# -- get_plan -------------------------------------------------------------------------------------


def since_of(raw: object) -> int:
    try:
        return int(raw) if raw not in (None, "") else 0  # type: ignore[call-overload]
    except (TypeError, ValueError):
        refuse("SINCE_NOT_NUMBER")


def plan_of(state: ProjectRecord, mark: int) -> dict:
    """planning.plan over planning.spec_diff(graph, mark): the write set, read set and audit rule."""
    w = world(state)
    graph, manifest = w.graph, w.manifest
    superseding, added, retired = [], [], []
    for entry in graph._entries():
        if entry.id.layer != SPEC or entry.id.number <= mark:
            continue
        if entry.supersedes is None:
            added.append(entry.id)
        else:
            superseding.append(entry.id)
            retired.append(entry.supersedes)
    superseding.sort(key=_sort_key)
    retired.sort(key=_sort_key)
    added.sort(key=_sort_key)
    changed = set(superseding + added)

    write: dict[str, set] = {}
    for identifier in sorted(changed, key=_sort_key) + retired:
        for path in implementers(manifest, identifier):
            write.setdefault(path, set()).add(identifier)
    consumers: set = set()
    for identifier in changed | set(retired):
        consumers.update(i for i in graph._dependents(identifier) if i not in changed)
    read: dict[str, set] = {}
    for identifier in consumers:
        for path in implementers(manifest, identifier):
            if path not in write:
                read.setdefault(path, set()).add(identifier)

    def rows(mapping: dict[str, set]) -> list[dict]:
        return [
            {"path": path, "implements": sorted(str(i) for i in ids),
             "slice": manifest.slice_of(min(ids, key=_sort_key))}
            for path, ids in sorted(mapping.items())
        ]

    return {
        "diff": {"added": [str(i) for i in added], "superseding": [str(i) for i in superseding],
                 "retired": [str(i) for i in retired]},
        "write_set": rows(write),
        "read_set": rows(read),
        "unimplemented": sorted(str(i) for i in added if not implementers(manifest, i)),
        "audit": {"editable_paths": sorted(write), "rule": _PLAN_RULE},
    }


def _check_since(ctx: CheckContext) -> None:
    since_of(ctx.args.get("since"))


def _check_plan_sound(ctx: CheckContext) -> None:
    gates = gates_of(ctx.state)  # type: ignore[arg-type]
    if not gates["sound"]:
        refuse("PLAN_UNSOUND", extra={"project": ctx.project, "since": since_of(ctx.args.get("since")),
                                      "issued": False, "reason": UNSOUND, "gates": gates})


def _plan(ctx: CheckContext) -> dict:
    state: ProjectRecord = ctx.state  # type: ignore[assignment]
    mark = since_of(ctx.args.get("since"))
    allocation = state.doc.get("allocation") or {}
    return {
        "project": ctx.project,
        "since": mark,
        "mark": allocation.get(SPEC, 0),  # type: ignore[attr-defined]
        "issued": True,
        **plan_of(state, mark),
    }


def get_plan(runtime, args: Mapping[str, object]) -> Outcome:
    order: CheckOrder = (
        ("since", _check_since), ("project", check_project), ("store", check_store), ("sound", _check_plan_sound),
    )
    return answer(runtime, args, order, _plan)
