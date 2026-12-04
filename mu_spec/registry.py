"""The project registry, the one writer of the project set and of the request inbox's new messages, and
build_runtime, the one construction site (S-607).

The Registry owns the set of project names and the inbox: every create, fork and request is one job
on its own queue, handled by one worker thread in arrival order, so of two creates of one name the
second is checked after the first has landed, and a message's identifier is allocated from the inbox
its own append extends. A new project appears with its stored files first and its manifest last
inside its own directory, then the cited message's produced state is appended to the inbox, then the
project is reported to the observer; it gets its writer only once its manifest has landed. The Registry is the only constructor of a
ProjectWriter. A fork reads its
source through the source's own writer, so its snapshot takes its turn behind every write queued
before it. build_runtime turns the configuration into parts, refusing a bad port and then an
unusable projects location before anything else is built, and hands the GitHub client to the Ship
part's builder alone.
"""

from __future__ import annotations

import datetime
import queue
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Protocol

from mu_spec.codec import Inbox, LogRecord, ProjectRecord
from mu_spec.github import GitHubClient
from mu_spec.outside import (
    Clock,
    Config,
    ConfigProblem,
    InstallAssets,
    Prompts,
    SystemClock,
    install_commit,
    load_config,
    location_refusal,
    read_environment,
    read_working_directory,
    start_refusal,
)
from mu_spec.refusals import CheckContext, CheckOrder, Refused, refusal_body, run_checks
from mu_spec.store import InstallObserver, LocationUnusable, Store
from mu_spec.writer import (
    INBOX_FILE,
    BothKinds,
    Built,
    Outcome,
    ProjectWriter,
    WriteCall,
)

APPEARED_HOW: tuple[str, ...] = ("created", "forked")
_CREATED, _FORKED = APPEARED_HOW


@dataclass(frozen=True)
class ForkState:
    target: ProjectRecord | None  # the committed record under the new name, None when the name is free
    source: ProjectRecord | None  # the source's snapshot from its own writer (manifest, logs, key log and stored files), None when the source does not exist


class NameMismatch(Exception):
    """A handler built a record under another name than the one it declared and the checks received."""

    def __init__(self, checked: str, built: str) -> None:
        super().__init__(f"checked {checked!r}, built {built!r}")
        self.checked = checked
        self.built = built


class StartRefused(Exception):
    """The configuration stops the start; line is the one stderr line."""

    def __init__(self, line: str) -> None:
        super().__init__(line)
        self.line = line


class CreateHandler(Protocol):
    check_order: CheckOrder

    def name_of(self, call: WriteCall) -> str: ...

    def build(self, call: WriteCall, at: datetime.datetime) -> tuple[ProjectRecord, Built]: ...

    def log_records(self, call: WriteCall, built: Built, at: datetime.datetime) -> tuple[LogRecord, ...]: ...


class ForkHandler(Protocol):
    check_order: CheckOrder

    def name_of(self, call: WriteCall) -> str: ...

    def source_of(self, call: WriteCall) -> str: ...

    def build(self, state: ForkState, call: WriteCall, at: datetime.datetime) -> tuple[ProjectRecord, Built]: ...

    def log_records(self, call: WriteCall, built: Built, at: datetime.datetime) -> tuple[LogRecord, ...]: ...


class InboxHandler(Protocol):
    check_order: CheckOrder

    def build(self, inbox: Inbox | None, call: WriteCall,
              at: datetime.datetime) -> tuple[tuple[Mapping[str, object], ...], Built]: ...

    def log_records(self, call: WriteCall, built: Built, at: datetime.datetime) -> tuple[LogRecord, ...]: ...


class _Job:
    def __init__(self, fn: Callable[[], Outcome]) -> None:
        self.fn = fn
        self.done = threading.Event()
        self.value: Outcome | None = None
        self.error: BaseException | None = None


class Registry:
    def __init__(self, store: Store, clock: Clock, observer: object | None = None) -> None:
        self._store = store
        self._clock = clock
        self._observer = observer
        self._lock = threading.Lock()
        self._writers: dict[str, ProjectWriter] = {}
        self._queue: queue.Queue[_Job] = queue.Queue()
        self._worker = threading.Thread(target=self._work, name="registry", daemon=True)
        self._worker.start()

    # -- the project set ----------------------------------------------------------------------------

    def names(self) -> list[str]:
        return self._store.project_names()

    def writer(self, project: str) -> ProjectWriter | None:
        with self._lock:
            held = self._writers.get(project)
            if held is None and project in self._store.project_names():
                held = ProjectWriter(project, self._store, self._clock)
                self._writers[project] = held
            return held

    # -- the queue ----------------------------------------------------------------------------------

    def _work(self) -> None:
        while True:
            job = self._queue.get()
            try:
                job.value = job.fn()
            except BaseException as exc:  # noqa: BLE001 -- handed to the waiting caller unchanged
                job.error = exc
            finally:
                job.done.set()

    def _run(self, fn: Callable[[], Outcome]) -> Outcome:
        job = _Job(fn)
        self._queue.put(job)
        job.done.wait()
        if job.error is not None:
            raise job.error
        assert job.value is not None
        return job.value

    def create(self, call: WriteCall, handler: CreateHandler) -> Outcome:
        return self._run(lambda: self._create(call, handler))

    def fork(self, call: WriteCall, handler: ForkHandler) -> Outcome:
        return self._run(lambda: self._fork(call, handler))

    def request(self, call: WriteCall, handler: InboxHandler) -> Outcome:
        return self._run(lambda: self._request(call, handler))

    # -- one job ------------------------------------------------------------------------------------

    def _create(self, call: WriteCall, handler: CreateHandler) -> Outcome:
        at = self._clock.now()
        name = handler.name_of(call)
        try:
            run_checks(handler.check_order, CheckContext(name, self._store.read(name), call.args))
            record, built = handler.build(call, at)
        except Refused as r:
            return Outcome(r.status, refusal_body(r))
        return self._land(name, call.tool, record, built, _CREATED, lambda: handler.log_records(call, built, at))

    def _fork(self, call: WriteCall, handler: ForkHandler) -> Outcome:
        at = self._clock.now()
        name = handler.name_of(call)
        try:
            source = self.writer(handler.source_of(call))
            snapshot = source.snapshot() if source is not None else None
            state = ForkState(self._store.read(name), snapshot)
            run_checks(handler.check_order, CheckContext(name, state, call.args))
            record, built = handler.build(state, call, at)
        except Refused as r:
            return Outcome(r.status, refusal_body(r))
        return self._land(name, call.tool, record, built, _FORKED, lambda: handler.log_records(call, built, at))

    def _request(self, call: WriteCall, handler: InboxHandler) -> Outcome:
        at = self._clock.now()
        inbox = self._store.read_inbox()
        project = call.args.get("project")
        try:
            run_checks(handler.check_order,
                       CheckContext(project if isinstance(project, str) else None, inbox, call.args))
            docs, built = handler.build(inbox, call, at)
        except Refused as r:
            return Outcome(r.status, refusal_body(r))
        if docs:
            self._store.append_inbox(docs)
        self._append_logs(handler.log_records(call, built, at))
        return Outcome(built.status, built.body)

    def _append_logs(self, logs: tuple[LogRecord, ...]) -> None:
        for log in logs:
            try:
                self._store.append_log(log)
            except Exception:  # noqa: BLE001, S112 -- a lifecycle record that cannot be written is dropped
                continue

    def _land(self, name: str, tool: str, record: ProjectRecord, built: Built, how: str,
              log_records: Callable[[], tuple[LogRecord, ...]]) -> Outcome:
        if record.name != name:
            raise NameMismatch(name, record.name)
        if (built.appends or built.rewrites or type(built.manifest_at) is not int or built.manifest_at != 0
                or len(built.root_lines) != 1 or built.root_lines[0].file != INBOX_FILE):
            raise BothKinds(tool)
        self._store.create_project(record)
        try:
            self._store.append_inbox(built.root_lines[0].docs)
        finally:
            # the project stands either way, so it is reported even when the produced line failed
            self._appeared(record, how)
        self._append_logs(log_records())
        return Outcome(built.status, built.body)

    def _appeared(self, record: ProjectRecord, how: str) -> None:
        appeared = getattr(self._observer, "appeared", None) if self._observer is not None else None
        if appeared is not None:
            try:
                appeared(record, how)
            except Exception:  # noqa: BLE001, S110 -- an observer failure never changes the answer
                pass


# -- the one construction site ----------------------------------------------------------------------

ShipBuilder = Callable[[GitHubClient], object]


@dataclass(frozen=True)
class Runtime:
    config: Config
    problems: tuple[ConfigProblem, ...]
    clock: Clock
    assets: InstallAssets
    prompts: Prompts
    store: Store
    registry: Registry
    ship: object  # read only by the modules in GITHUB_HOLDERS


def build_runtime(*, ship_builder: ShipBuilder, observer: InstallObserver | None = None,
                  clock: Clock | None = None, github: GitHubClient | None = None) -> Runtime:
    environ = read_environment()
    cwd = read_working_directory()
    config, problems = load_config(environ, cwd, install_commit())
    line = start_refusal(problems)
    if line is not None:
        raise StartRefused(line)
    if clock is None:
        clock = SystemClock()
    try:
        store = Store(config, observer)
    except LocationUnusable as e:
        raise StartRefused(location_refusal(config, e.error)) from e
    registry = Registry(store, clock, observer)
    assets = InstallAssets()
    prompts = Prompts(config.prompts_dir)
    client = github if github is not None else GitHubClient(config.github_token)
    ship = ship_builder(client)
    return Runtime(config, problems, clock, assets, prompts, store, registry, ship)
