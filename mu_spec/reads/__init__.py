"""The read tools' handlers: 25 tools, each a function of its own name in a module of this package.

READ_HANDLERS names each read tool's module and function, so the catalogue binds declared names and
the read set has one owner. 23 are declared GET; score_slicing and audit_diff are declared POST, as
the running unit declares and routes them, and write nothing all the same. Each tool's method and
path are its declaration's in mu_spec.tools.schemas, never written here.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType

READ_HANDLERS: Mapping[str, tuple[str, str]] = MappingProxyType({
    "list_requests": ("mu_spec.reads.requests", "list_requests"),
    "get_request": ("mu_spec.reads.requests", "get_request"),
    "list_projects": ("mu_spec.reads.graph", "list_projects"),
    "get_spine": ("mu_spec.reads.graph", "get_spine"),
    "get_entry": ("mu_spec.reads.graph", "get_entry"),
    "review_layer": ("mu_spec.reads.graph", "review_layer"),
    "get_slice_context": ("mu_spec.reads.graph", "get_slice_context"),
    "get_reconciliation": ("mu_spec.reads.graph", "get_reconciliation"),
    "check_gates": ("mu_spec.reads.graph", "check_gates"),
    "get_waves": ("mu_spec.reads.graph", "get_waves"),
    "list_issues": ("mu_spec.reads.issues", "list_issues"),
    "propose_slicing": ("mu_spec.reads.slicing", "propose_slicing"),
    "score_slicing": ("mu_spec.reads.slicing", "score_slicing"),
    "get_proposal": ("mu_spec.reads.slicing", "get_proposal"),
    "get_insights": ("mu_spec.reads.slicing", "get_insights"),
    "get_units": ("mu_spec.reads.units", "get_units"),
    "get_work_unit": ("mu_spec.reads.units", "get_work_unit"),
    "list_cuts": ("mu_spec.reads.units", "list_cuts"),
    "list_modules": ("mu_spec.reads.units", "list_modules"),
    "get_plan": ("mu_spec.reads.units", "get_plan"),
    "audit_diff": ("mu_spec.reads.audit", "audit_diff"),
    "list_events": ("mu_spec.reads.audit", "list_events"),
    "get_delegation": ("mu_spec.reads.settings", "get_delegation"),
    "get_labels": ("mu_spec.reads.settings", "get_labels"),
    "get_repo": ("mu_spec.reads.settings", "get_repo"),
})
