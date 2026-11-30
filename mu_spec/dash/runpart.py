"""The run part every answer and projection that carries a Ship run holds, and its serialiser (S-417).

Every view argument is a progress view (RunRegistry.progress_view's first element, or a snapshot's
copy of it), never the emission read's view: that carries no admitted, stage, stage_done,
stage_total or percent, so passing one raises KeyError. Every value is copied from the view as the
registry gives it; nothing here derives a value, and the run part carries no time left.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import cast

from mu_spec.dash.stamps import canonical

RUN_NONE = b"null"
RUN_ID_SEP = ":"
RUN_PART_FIELDS = ("id", "phase", "step", "stage", "stage_done", "stage_total", "percent",
                   "total", "processed", "created", "skipped", "failed", "started_at")
VIEW_SOURCE = {
    "phase": "phase", "step": "step", "stage": "stage", "stage_done": "stage_done",
    "stage_total": "stage_total", "percent": "percent", "total": "total",
    "processed": "processed", "created": "created", "skipped": "skipped", "failed": "failed",
    "started_at": "started_at",
}


def run_id(nonce: str, admitted: int) -> str:
    return nonce + RUN_ID_SEP + str(admitted)


def in_progress(view: Mapping[str, object] | None) -> bool:
    return view is not None and view["running"] is True


def run_fields(view: Mapping[str, object], nonce: str) -> dict[str, object]:
    fields: dict[str, object] = {"id": run_id(nonce, cast(int, view["admitted"]))}
    for name in RUN_PART_FIELDS[1:]:
        fields[name] = view[VIEW_SOURCE[name]]
    return fields


def run_part(view: Mapping[str, object] | None, nonce: str) -> bytes:
    if view is None or not in_progress(view):
        return RUN_NONE
    return canonical(run_fields(view, nonce))
