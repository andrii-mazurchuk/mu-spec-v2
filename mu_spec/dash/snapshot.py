"""Each view's coverage, the projects a changed key marks, and take_snapshot (S-609).

COVERAGE names, for each view, the records its token covers (the store-wide issue log among them);
marked_by maps a changed record key to the projects it marks, from that same list. take_snapshot
reads a project's stamps (its record, the inbox and the issue log) in one hold of their lock, then
its run marker with its emission view and its progress view as one agreeing state of the run
registry (or, after AGREE_TRIES disagreeing tries, the last try as it stands), then the Ship
part's cached identity, and carries the Ship event records the dispatcher holds.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass

from mu_spec.dash.progress import ProgressView
from mu_spec.dash.projection import VIEWS
from mu_spec.dash.stamps import (
    ALL_KEY,
    INBOX_KEY,
    ISSUES_KEY,
    PROJECT_PREFIX,
    Stamp,
    Stamps,
    project_key,
)
from mu_spec.ship.access import Identity
from mu_spec.ship.runs import PROGRESS_FIELDS

PROJECT = "project"            # the project's own record
INBOX = "inbox"                # the request inbox
ISSUES = "issues"              # the store-wide issue log
MARKER = "marker"              # the run registry's marker, the project's run views, the cached identity and its Ship event records
COVERAGE: Mapping[str, tuple[str, ...]] = {
    "spine":   (PROJECT, INBOX),          # the spine shows the project's request count
    "order":   (PROJECT,),
    "read":    (PROJECT,),
    "waves":   (PROJECT,),
    "modules": (PROJECT,),
    "queues":  (PROJECT, INBOX, ISSUES),  # the queues show the project's own requests and its issues, read from the store-wide issue log
    "ship":    (PROJECT, MARKER),
}
INBOX_VIEWS = tuple(v for v in VIEWS if INBOX in COVERAGE[v])     # ("spine", "queues")
ISSUES_VIEWS = tuple(v for v in VIEWS if ISSUES in COVERAGE[v])   # ("queues",)
SHIP_EVENT_KINDS = ("tickets_emitted", "ship_failed")   # the log record kinds the Ship screen's history shows
AGREE_TRIES = 3                     # attempts at an agreeing run-registry read before the last one is taken

Marker = tuple[str, int, str | None]
MarkedView = Callable[[str], tuple[Marker, Mapping[str, object] | None]]   # ShipPart.marked_view
IdentityOf = Callable[[], Identity | None]                                # ShipPart.identity


def _no_progress(project: str) -> tuple[None, None]:
    return None, None


NO_PROGRESS: ProgressView = _no_progress   # for callers that build no run part


@dataclass(frozen=True)
class Snapshot:
    project: str
    record: Stamp
    inbox: Stamp | None
    marker: Marker
    run: Mapping[str, object] | None
    events: tuple[bytes, ...]
    identity: Identity | None = None
    progress: Mapping[str, object] | None = None
    issues: Stamp | None = None


def strip_progress(pv: Mapping[str, object]) -> dict:
    return {name: value for name, value in pv.items() if name not in PROGRESS_FIELDS}


def marked_by(key: str, projects: Callable[[], list[str]]) -> list[str]:
    if key == INBOX_KEY or key == ISSUES_KEY or key == ALL_KEY:
        return list(projects())
    if key.startswith(PROJECT_PREFIX):
        return [key[len(PROJECT_PREFIX):]]
    return []


def take_snapshot(project: str, stamps: Stamps, marked_view: MarkedView, events: tuple[bytes, ...],
                  identity: IdentityOf = lambda: None, progress_view: ProgressView = NO_PROGRESS) -> Snapshot:
    pkey = project_key(project)
    held = stamps.read([pkey, INBOX_KEY, ISSUES_KEY])
    record = held[pkey]
    if record is None:
        raise KeyError(project)
    for _ in range(AGREE_TRIES):
        m1, v1 = marked_view(project)
        pv = progress_view(project)[0]
        m2, v2 = marked_view(project)
        if m1 == m2 and v1 == v2 and (pv is None or strip_progress(pv) == v2):
            break
    return Snapshot(project, record, held[INBOX_KEY], m2, v2, events, identity(), pv, held[ISSUES_KEY])


def digests(view: str, snap: Snapshot) -> tuple[str, ...]:
    out: list[str] = []
    for part in COVERAGE[view]:
        if part == PROJECT:
            out.append(snap.record.digest)
        elif part == INBOX:
            out.append(snap.inbox.digest if snap.inbox is not None else "")
        elif part == ISSUES:
            out.append(snap.issues.digest if snap.issues is not None else "")
    return tuple(out)
