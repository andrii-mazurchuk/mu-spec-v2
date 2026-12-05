"""The settings reads: get_delegation, get_labels and get_repo, from the held manifest alone.

Each reads its project's manifest as the running unit's Manifest.from_json reads it: delegation an
object or nothing (nothing answering {'enabled': False}), labels and pickup lists, repo a non-empty
value or None. None of them reads an entry file, so no stored-file refusal reaches them.
"""

from __future__ import annotations

from collections.abc import Mapping

from mu_spec.reads.graph import answer, check_project
from mu_spec.refusals import CheckContext, CheckOrder
from mu_spec.writer import Outcome

_ORDER: CheckOrder = (("project", check_project),)


def _doc(ctx: CheckContext) -> Mapping:
    return ctx.state.doc  # type: ignore[union-attr]


def get_delegation(runtime, args: Mapping[str, object]) -> Outcome:
    def form(ctx: CheckContext) -> dict:
        held = _doc(ctx).get("delegation")
        return {"project": ctx.project, "delegation": (held if isinstance(held, Mapping) else None) or {"enabled": False}}

    return answer(runtime, args, _ORDER, form)


def get_labels(runtime, args: Mapping[str, object]) -> Outcome:
    def form(ctx: CheckContext) -> dict:
        doc = _doc(ctx)
        return {"project": ctx.project, "labels": list(doc.get("labels") or ()), "pickup": list(doc.get("pickup") or ())}

    return answer(runtime, args, _ORDER, form)


def get_repo(runtime, args: Mapping[str, object]) -> Outcome:
    return answer(runtime, args, _ORDER, lambda ctx: {"project": ctx.project, "repo": _doc(ctx).get("repo") or None})
