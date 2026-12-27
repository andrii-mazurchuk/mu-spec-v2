"""The slicing and insight reads: propose_slicing, score_slicing, get_proposal and get_insights.

The three measuring tools call exactly the mu_spec.measure functions its CALLERS gives them, over the
held record and after their checks have passed, and place each returned value where the running unit
places that measurement; nothing here computes a measurement of its own. score_slicing is declared
POST, as the running unit declares it, and writes nothing. get_proposal refuses an unheld project
(UNKNOWN_PROJECT), else shows the stored proposal state ('none' when no readable file is held) and, for a pending proposal, the answer score_slicing gives for it (None where that refuses),
so the score it attaches is that tool's and never a second computation.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from mu_spec.codec import PROPOSAL_NAME
from mu_spec.measure import (
    candidates,
    change_locality,
    corrections_by_layer,
    score,
    structural,
)
from mu_spec.reads.graph import (
    answer,
    canonical,
    check_project,
    id_problem,
    issues,
    store_ok,
    world,
)
from mu_spec.refusals import CheckContext, CheckOrder, refuse
from mu_spec.rules.graph import _parse
from mu_spec.rules.graph import waves as wave_projection
from mu_spec.writer import Outcome

# the layer the running unit's propose_slicing groups: slicing.candidates' default, the call naming none
CANDIDATE_LAYER = "B"
# the members of a candidates answer the running unit scores as proposals: none at 5556b7f
SCORED_MEMBERS: tuple[str, ...] = ()
_OPEN = "open"
_SEMANTIC = "semantic"
_INSIGHTS_NOTE = (
    "inputs to a judgement, not a judgement. Nothing here blocks anything, and no gate ever fires on these numbers"
)


# -- propose_slicing ------------------------------------------------------------------------------


def propose_slicing(runtime, args: Mapping[str, object]) -> Outcome:
    def form(ctx: CheckContext) -> dict:
        found = dict(candidates(ctx.state, CANDIDATE_LAYER))  # type: ignore[arg-type, call-overload]
        for member in SCORED_MEMBERS:
            found[member] = [score(ctx.state, proposal) for proposal in found[member]]  # type: ignore[arg-type]
        return {"project": ctx.project, **found}

    return answer(runtime, args, (("project", check_project), ("store", store_ok)), form)


# -- score_slicing --------------------------------------------------------------------------------


def _check_proposal(ctx: CheckContext) -> None:
    """slicing._parse_proposal: a non-empty object of slice -> identifiers, each an entry live or
    retired, each in one slice only."""
    proposal = ctx.args.get("proposal")
    if not isinstance(proposal, Mapping) or not proposal:
        refuse("PROPOSAL_NOT_OBJECT")
    graph = world(ctx.state).graph  # type: ignore[arg-type]
    seen: dict[str, object] = {}
    for name, ids in proposal.items():
        if not isinstance(ids, (list, tuple)):
            refuse("SCORE_MEMBERS_NOT_LIST", name=name)
        for raw in ids:
            problem = id_problem(str(raw))
            if problem is not None:
                refuse("SCORE_ID_BAD", name=name, detail=problem)
            identifier = canonical(raw)
            if graph._get(_parse(identifier)) is None:
                refuse("SCORE_ID_ABSENT", name=name, id=identifier)
            if identifier in seen:
                refuse("SCORE_TWO_SLICES", id=identifier, first=seen[identifier], second=name)
            seen[identifier] = name


def score_slicing(runtime, args: Mapping[str, object]) -> Outcome:
    def form(ctx: CheckContext) -> dict:
        proposal: Mapping[str, Sequence[str]] = ctx.args["proposal"]  # type: ignore[assignment]
        return {"project": ctx.project, **score(ctx.state, proposal)}  # type: ignore[arg-type, dict-item]

    order: CheckOrder = (("project", check_project), ("store", store_ok), ("proposal", _check_proposal))
    return answer(runtime, args, order, form)


# -- get_proposal ---------------------------------------------------------------------------------


def _proposal_state(ctx: CheckContext) -> Mapping:
    """The stored proposal state; {} where the running unit's read finds no file or no JSON."""
    stored = ctx.state.files.get(PROPOSAL_NAME) if ctx.state is not None else None  # type: ignore[attr-defined]
    if stored is None or stored.detail is not None or stored.doc is None:
        return {}
    return stored.doc


def get_proposal(runtime, args: Mapping[str, object]) -> Outcome:
    def form(ctx: CheckContext) -> dict:
        state = _proposal_state(ctx)
        out: dict[str, object] = {
            "project": ctx.project,
            "status": state.get("status", "none"),
            "proposal": state.get("proposal", {}),
            "note": state.get("note", ""),
            "last_rejection": state.get("last_rejection"),
        }
        if out["status"] == "pending":
            scored = score_slicing(runtime, {"project": ctx.project, "proposal": out["proposal"]})
            out["score"] = (
                {k: v for k, v in scored.body.items() if k != "project"} if scored.status == 200 else None
            )
        return out

    # UNKNOWN_PROJECT first: the running unit's proposal path refuses an unheld project before reading
    return answer(runtime, args, (("project", check_project),), form)


# -- get_insights ---------------------------------------------------------------------------------


def _issue_pairs(rows: Sequence[Mapping]) -> list[dict]:
    pairs: dict[tuple, dict] = {}
    for issue in rows:
        raised_by, target_slice = issue.get("raised_by"), issue.get("target_slice")
        if not raised_by or not target_slice:
            continue
        row = pairs.setdefault((raised_by, target_slice),
                               {"from": raised_by, "to": target_slice, "total": 0, "semantic": 0})
        row["total"] += 1
        if issue.get("kind", "additive") == _SEMANTIC:
            row["semantic"] += 1
    return sorted(pairs.values(), key=lambda r: (-r["total"], r["from"]))


def get_insights(runtime, args: Mapping[str, object]) -> Outcome:
    def form(ctx: CheckContext) -> dict:
        state = ctx.state
        log = runtime.store.read_issues()
        open_issues = issues(log, project=ctx.project, status=_OPEN)
        all_issues = issues(log, project=ctx.project)
        inbox = runtime.store.read_inbox()
        return {
            "project": ctx.project,
            "change_locality": change_locality(state, inbox),  # type: ignore[arg-type]
            "corrections": corrections_by_layer(state, inbox),  # type: ignore[arg-type]
            **structural(state),  # type: ignore[arg-type, dict-item]
            "issues": {
                "open": len(open_issues),
                "total": len(all_issues),
                "semantic": sum(1 for i in all_issues if i.get("kind", "additive") == _SEMANTIC),
                "pairs": _issue_pairs(all_issues),
            },
            "waves": wave_projection(world(state).view)["waves"],  # type: ignore[arg-type, index]
            "note": _INSIGHTS_NOTE,
        }

    return answer(runtime, args, (("project", check_project), ("store", store_ok)), form)
