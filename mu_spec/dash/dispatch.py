"""Dispatcher, the one writer of Published (S-814).

The dispatcher is the dashboard's StampObserver and the run marker's observer. It publishes the
project list at start-up and in the registry's turn at each appearance, keeps two dirty queues of
projects, urgent (marks naming one project) and backlog (store-wide and start-up marks), each in
first-marked order since their last hand-over, and runs one build thread that takes their heads in
turn, urgent first, hands the worker one snapshot at a time and publishes each projection it
answers. A project
created empty is built in-process in its creation's turn, from the records the store boundary
already holds, so it never answers 'being prepared'. After every snapshot with no identity it calls
learn once, the dashboard's one caller of the Ship part's learn_identity.

The dispatcher's lock is the innermost it takes: under it nothing calls Stamps, the run registry,
the Ship part, learn, the worker, read_inbox, read_issues or Published.
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from collections.abc import Callable

from mu_spec.codec import Inbox, IssueLog, LogRecord, ProjectRecord, encode_log_line
from mu_spec.dash.progress import ProgressView
from mu_spec.dash.projection import ProjectList, Published
from mu_spec.dash.projector import build
from mu_spec.dash.readsource import Given
from mu_spec.dash.snapshot import (
    NO_PROGRESS,
    SHIP_EVENT_KINDS,
    IdentityOf,
    MarkedView,
    Snapshot,
    marked_by,
    take_snapshot,
)
from mu_spec.dash.stamps import (
    ROOT_KEYS,
    Stamps,
    canonical,
    list_token,
    marker_key,
    project_key,
)
from mu_spec.dash.worker import BuildFailed, Worker, WorkerLost
from mu_spec.order import names_sorted
from mu_spec.outside import Clock, Config
from mu_spec.ship.runs import RunMarker

__all__ = ["LEARN_FAILURE", "Dispatcher", "IdentityLearner", "ReadInbox", "ReadIssues", "WorkerFactory"]

ReadInbox = Callable[[], Inbox | None]              # Store.read_inbox: the held Inbox, or None with no inbox file
ReadIssues = Callable[[], IssueLog | None]          # Store.read_issues: the held IssueLog, or None with no issue-log file
WorkerFactory = Callable[[Config, Clock], Worker]   # Worker itself, or a test's fake
IdentityLearner = Callable[[], None]                # the Ship part's learn_identity bound to the runtime
LEARN_FAILURE = "<learn_identity>"                  # the failures() key for an exception raised by learn


def _project_list(names: list[str]) -> ProjectList:
    ordered = names_sorted(names)
    return ProjectList(tuple(ordered), list_token(names), canonical(ordered))


class Dispatcher:
    """Implements S-608 StampObserver; the one writer of its Published."""

    def __init__(self, stamps: Stamps, marked_view: MarkedView, marker: RunMarker, names: list[str],
                 config: Config, clock: Clock, read_inbox: ReadInbox,
                 worker: WorkerFactory = Worker,
                 identity: IdentityOf = lambda: None,
                 progress_view: ProgressView = NO_PROGRESS,
                 learn: IdentityLearner = lambda: None,
                 read_issues: ReadIssues = lambda: None) -> None:
        self.published = Published()
        self._stamps = stamps
        self._marked_view = marked_view
        self._marker = marker
        self._config = config
        self._clock = clock
        self._read_inbox = read_inbox
        self._read_issues = read_issues
        self._factory = worker
        self._identity = identity
        self._progress_view = progress_view
        self._learn = learn
        self._worker: Worker | None = None
        self._lock = threading.Lock()
        self._wake = threading.Condition(self._lock)
        self._names: list[str] = list(names)
        self._urgent: OrderedDict[str, None] = OrderedDict()
        self._backlog: OrderedDict[str, None] = OrderedDict()
        self._took_urgent = False  # the last pick, made with both queues non-empty, was urgent's head
        self._events: dict[str, tuple[bytes, ...]] = {}
        self._root_changes = 0
        self._failures: dict[str, str] = {}
        self._started = False

    def start(self, log: list[LogRecord]) -> None:
        with self._lock:
            if self._started:
                raise RuntimeError("the dispatcher is already started")
            self._started = True
        events: dict[str, list[bytes]] = {}
        for record in log:
            if record.kind in SHIP_EVENT_KINDS and record.project is not None:
                events.setdefault(record.project, []).append(encode_log_line(record))
        with self._lock:
            self._events = {project: tuple(lines) for project, lines in events.items()}
        self.published.publish_list(_project_list(self._names_now()))
        self._stamps.observe(self)
        self._marker.observe(lambda n: self._mark(marked_by(marker_key(n), self._names_now), urgent=n is not None))
        self._mark([n for n in names_sorted(self._names_now()) if self._stamps.get(project_key(n)) is not None],
                   urgent=False)
        self._worker = self._factory(self._config, self._clock)
        threading.Thread(target=self._run, name="dash-dispatch", daemon=True).start()

    def changed(self, key: str) -> None:
        root = key in ROOT_KEYS
        if root:
            with self._lock:
                self._root_changes += 1
        self._mark(marked_by(key, self._names_now), urgent=not root)

    def appeared(self, record: ProjectRecord, how: str) -> None:
        name = record.name
        if how == "created":
            with self._lock:
                c0 = self._root_changes
            inbox = self._read_inbox()
            issues = self._read_issues()
            built = True
            try:
                snap = take_snapshot(name, self._stamps, self._marked_view, (), self._identity, self._progress_view)
                self._learn_unknown(snap)
                p = build(snap, self._config, self._clock, Given(record, inbox, issues))
            except Exception as e:  # noqa: BLE001 -- nothing reaches the creation's caller; the worker tries again
                with self._lock:
                    self._failures[name] = repr(e)
                built = False
            if built and self.published.projection(name) is None:
                try:
                    self.published.publish(p)
                except ValueError:  # a newer projection of the project landed first
                    pass
            with self._lock:
                if name not in self._names:
                    self._names.append(name)
                moved = self._root_changes != c0
                names = list(self._names)
            self.published.publish_list(_project_list(names))
            if moved or not built:
                self._mark([name], urgent=False)
        else:
            with self._lock:
                if name not in self._names:
                    self._names.append(name)
                names = list(self._names)
            self.published.publish_list(_project_list(names))
            self._mark([name], urgent=True)

    def appended(self, record: LogRecord) -> None:
        if record.kind not in SHIP_EVENT_KINDS:
            return
        line = encode_log_line(record)
        with self._lock:
            if record.project in self._names:
                self._events[record.project] = self._events.get(record.project, ()) + (line,)

    def failures(self) -> dict[str, str]:
        with self._lock:
            return dict(self._failures)

    def _names_now(self) -> list[str]:
        with self._lock:
            return list(self._names)

    def _mark(self, projects: list[str], urgent: bool) -> None:
        """A one-project mark moves each to the urgent tail unless already urgent; a store-wide or
        start-up mark adds each to the backlog tail only when it is in neither queue."""
        with self._lock:
            for project in projects:
                if urgent:
                    if project not in self._urgent:
                        self._backlog.pop(project, None)
                        self._urgent[project] = None
                elif project not in self._urgent and project not in self._backlog:
                    self._backlog[project] = None
            if self._urgent or self._backlog:
                self._wake.notify()

    def _pop(self) -> tuple[str, bool]:
        """Under the lock: the next project by the tiers, and whether it was urgent's head. Urgent's
        and backlog's heads are taken in turn while both are non-empty, urgent first."""
        if self._urgent and self._backlog:
            from_urgent = not self._took_urgent
            self._took_urgent = from_urgent
        else:
            from_urgent = bool(self._urgent)
            self._took_urgent = False
        queue = self._urgent if from_urgent else self._backlog
        project, _ = queue.popitem(last=False)
        return project, from_urgent

    def _learn_unknown(self, snap: Snapshot) -> None:
        """learn() once for a snapshot with no identity; on the caller's thread, outside the lock."""
        if snap.identity is not None:
            return
        try:
            self._learn()
        except Exception as e:  # noqa: BLE001 -- kept in failures(), never stops a build
            with self._lock:
                self._failures[LEARN_FAILURE] = repr(e)

    def _run(self) -> None:
        worker = self._worker
        assert worker is not None
        while True:
            with self._wake:
                while not (self._urgent or self._backlog):
                    self._wake.wait()
                project, from_urgent = self._pop()
                events = self._events.get(project, ())
            try:
                snap = take_snapshot(project, self._stamps, self._marked_view, events,
                                     self._identity, self._progress_view)
            except KeyError:  # listed but holding no project stamp: never built
                continue
            self._learn_unknown(snap)
            try:
                p = worker.build(snap)
            except WorkerLost:
                worker.restart()
                self._mark([project], urgent=from_urgent)
                continue
            except BuildFailed as e:
                with self._lock:
                    self._failures[project] = e.reason
                continue
            try:
                self.published.publish(p)
            except ValueError:  # a newer projection of the project landed first
                pass
            with self._lock:
                self._failures.pop(project, None)
