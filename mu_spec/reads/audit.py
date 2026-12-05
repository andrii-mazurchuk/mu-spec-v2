"""The audit reads: audit_diff and list_events.

audit_diff is declared POST, as the running unit declares it, and writes nothing: it matches the
touched paths against the declared write set with mu_spec.diffaudit's matching. With neither
'editable_paths' nor a 'since' above 0 the declared set is the record's own; otherwise it is the set
the call names or the plan since its mark derives, matched as text the same way. list_events reads
the one lifecycle log through the store's read_log, in order, after 'since'.
"""

from __future__ import annotations

from collections.abc import Mapping

from mu_spec.codec import FrozenDoc, ProjectRecord, thaw_value
from mu_spec.diffaudit import match
from mu_spec.reads.graph import answer, check_project, check_store
from mu_spec.reads.units import plan_of, since_of
from mu_spec.refusals import CheckContext, CheckOrder, refuse
from mu_spec.writer import Outcome

# the spec identifier a stand-in declaration names, so diffaudit reads each given path as declared
_DECLARED = ("S-01",)


def _check_touched(ctx: CheckContext) -> None:
    if not isinstance(ctx.args.get("touched"), (list, tuple)):
        refuse("TOUCHED_NOT_LIST")


def _derives(ctx: CheckContext) -> bool:
    return ctx.args.get("editable_paths") is None


def _check_project_if_derived(ctx: CheckContext) -> None:
    if _derives(ctx):
        check_project(ctx)


def _check_store_if_derived(ctx: CheckContext) -> None:
    if _derives(ctx):
        check_store(ctx)


def _check_since_if_derived(ctx: CheckContext) -> None:
    if _derives(ctx):
        since_of(ctx.args.get("since", 0))


def _check_editable(ctx: CheckContext) -> None:
    editable = ctx.args.get("editable_paths")
    if editable is not None and not isinstance(editable, (list, tuple)):
        refuse("EDITABLE_NOT_LIST")


def _audit(ctx: CheckContext) -> object:
    touched = list(ctx.args.get("touched"))  # type: ignore[call-overload]
    editable = ctx.args.get("editable_paths")
    if editable is None:
        state: ProjectRecord = ctx.state  # type: ignore[assignment]
        mark = since_of(ctx.args.get("since", 0))
        if mark == 0:
            return match(state, touched)
        editable = plan_of(state, mark)["audit"]["editable_paths"]
    declared = FrozenDoc({path: _DECLARED for path in editable})  # type: ignore[attr-defined]
    return match(ProjectRecord.from_doc(ctx.project, FrozenDoc({"modules": declared})), touched)  # type: ignore[arg-type]


def audit_diff(runtime, args: Mapping[str, object]) -> Outcome:
    order: CheckOrder = (
        ("touched", _check_touched), ("project", _check_project_if_derived), ("store", _check_store_if_derived),
        ("since", _check_since_if_derived), ("editable", _check_editable),
    )
    return answer(runtime, args, order, _audit, held=not isinstance(args.get("editable_paths"), (list, tuple)))


def _check_events_since(ctx: CheckContext) -> None:
    _events_since(ctx.args)


def _events_since(args: Mapping[str, object]) -> int:
    try:
        return int(args.get("since") or 0)  # type: ignore[call-overload]
    except (TypeError, ValueError):
        refuse("SINCE_NOT_NUMBER")


def list_events(runtime, args: Mapping[str, object]) -> Outcome:
    def form(ctx: CheckContext) -> dict:
        since = _events_since(ctx.args)
        rows = [
            r.doc for r in runtime.store.read_log(ctx.project or None, ctx.args.get("kind") or None)
            if r.doc["seq"] > since
        ]
        return {
            "project": ctx.project,
            "events": [
                {"seq": d["seq"], "at": d.get("at", 0.0), "project": d.get("project"), "kind": d["kind"],
                 "refs": list(d.get("refs") or ()), "facts": thaw_value(d.get("facts") or {})}
                for d in rows
            ],
            "next_since": rows[-1]["seq"] if rows else since,
        }

    return answer(runtime, args, (("since", _check_events_since),), form, held=False)
