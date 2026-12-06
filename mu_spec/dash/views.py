"""The reads every screen is drawn from and how each view carries them (S-610).

BUNDLE is today's page's bundle less list_projects; the entry and layer reads are ENTRY_TOOL and
LAYER_TOOL. HEAD and REST name, per view, the bundle reads its first request carries and those its
fill-in carries: the head holds what the status and title lines are drawn from and every effect read
of the controls the view draws, so queues has no rest and its head holds the spine (ratify's effect
read). INBOX_READS, ISSUES_READS and MARKER_READS name the reads of each store-wide record.
SERVER_FILTER is the one filter a view's read answers; LOCAL_FILTERS the page answers alone.
"""

from __future__ import annotations

from collections.abc import Mapping

from mu_spec.dash.projection import VIEWS
from mu_spec.dash.snapshot import (
    COVERAGE,
    INBOX,
    INBOX_VIEWS,
    ISSUES,
    ISSUES_VIEWS,
    MARKER,
)

BUNDLE: Mapping[str, tuple[str, Mapping[str, object]]] = {   # read name -> (registered tool, inputs besides project)
    "spine": ("get_spine", {}),        "gates": ("check_gates", {}),      "waves": ("get_waves", {}),
    "insights": ("get_insights", {}),  "issues": ("list_issues", {}),     "requests": ("list_requests", {}),
    "modules": ("list_modules", {}),   "proposal": ("get_proposal", {}),  "units": ("get_units", {}),
    "cuts": ("list_cuts", {}),         "repo": ("get_repo", {}),          "labels": ("get_labels", {}),
    "emission": ("get_emission", {}),  "delegation": ("get_delegation", {}),
    "emitted": ("list_events", {"kind": "tickets_emitted"}), "ship_failed": ("list_events", {"kind": "ship_failed"}),
}
ENTRY_TOOL = "get_entry"           # inputs: project, id
LAYER_TOOL = "review_layer"        # inputs: project, layer, after (paged until no next page remains, bodies included)
LAYERS = ("I", "B", "A", "S", "T")
DEFAULT_LAYER = "B"
INBOX_READS = ("requests",)        # the BUNDLE reads that read the request inbox
ISSUES_READS = ("issues",)         # the BUNDLE reads that read the store-wide issue log
MARKER_READS = ("emission", "emitted", "ship_failed")   # the BUNDLE reads that read the run state, the login or the Ship events
HEAD: Mapping[str, tuple[str, ...]] = {
    "spine":   ("spine", "modules", "gates", "units", "requests"),
    "order":   ("units", "modules", "spine"),
    "read":    (),                                   # the layer read: LAYER_TOOL pages for the chosen layer
    "waves":   ("waves", "insights"),
    "modules": ("modules", "spine"),
    "queues":  ("requests", "issues", "proposal", "spine"),   # spine: ratify's effect read
    "ship":    ("units", "emission", "gates", "modules", "repo", "labels", "delegation"),
}
REST: Mapping[str, tuple[str, ...]] = {
    "spine": (), "order": (), "read": (), "waves": ("spine",), "modules": (),
    "queues": (), "ship": ("cuts", "emitted", "ship_failed", "spine"),
}
SERVER_FILTER: Mapping[str, str | None] = {   # the one filter a view's read answers; None: the view has none
    "spine": "entry",    # an entry id of the project: the focused entry
    "order": "unit",     # a work unit key from the units read: the selected unit
    "read": "layer",     # one of LAYERS
    "waves": None, "modules": None, "queues": None, "ship": None,
}
LOCAL_FILTERS: Mapping[str, tuple[str, ...]] = {   # answered by the page from what it holds; they send no request
    "spine": ("edges", "test", "search"), "order": (), "read": ("find", "jump"), "waves": (),
    "modules": ("file", "fold"), "queues": ("list", "sort", "request"), "ship": ("horizon", "unit"),
}

# Consistency with the snapshot entry: inbox reads are drawn exactly in INBOX_VIEWS, issue-log reads
# exactly in ISSUES_VIEWS, run-state reads only where coverage holds the marker.
assert set(HEAD) == set(REST) == set(VIEWS)
assert {v for v in VIEWS for n in HEAD[v] + REST[v] if n in INBOX_READS} == set(INBOX_VIEWS)
assert {v for v in VIEWS for n in HEAD[v] + REST[v] if n in ISSUES_READS} == set(ISSUES_VIEWS)
assert all(INBOX in COVERAGE[v] for v in VIEWS for n in HEAD[v] + REST[v] if n in INBOX_READS)
assert all(ISSUES in COVERAGE[v] for v in VIEWS for n in HEAD[v] + REST[v] if n in ISSUES_READS)
assert all(MARKER in COVERAGE[v] for v in VIEWS for n in HEAD[v] + REST[v] if n in MARKER_READS)
