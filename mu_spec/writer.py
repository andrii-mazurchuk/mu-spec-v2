"""One project's writer: a FIFO worker that checks against committed state, then commits (S-848).

Each ProjectWriter owns one queue and one worker thread; every write, dry run and snapshot of its
project is one job on that queue, handled one at a time in arrival order. A job is one of three
kinds of turn: a manifest turn, where the handler changes one thawed document in place and may name
whole-file rewrites of stored files, and the writer commits the manifest and the rewrites in order
by write_record and replace_file inside one publishing block; a root-lines turn, where no project
file changes; or a lines turn, where the handler names one cut or Ship log's new lines and the
writer appends them by append_lines and nothing else. A manifest or root-lines turn then appends its
store-root lines (inbox, issue log) in order, records the events, appends an admitted keyed call's
key line and then the change-log line. A turn allocating an issue identifier runs up to its
store-root lines under the store-wide issue hold. A failed manifest, stored-file, lines, store-root
or key-line write reaches the caller of submit; a failed lifecycle-log append is swallowed and its
record dropped. A refused call that is not a dry run writes nothing and records only what the
handler's refusal_log_records names for it, after the issue hold has been left.
"""

from __future__ import annotations

import contextlib
import datetime
import queue
import threading
import types
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Protocol

from mu_spec.codec import (
    MUTATION_KIND,
    PROJECT_LOGS,
    LogRecord,
    ProjectRecord,
    encode_record,
    stored_form,
)
from mu_spec.keys import REPLAY_STATUS, key_line, lookup, replay_body
from mu_spec.manifest import canonical_manifest
from mu_spec.outside import Clock
from mu_spec.refusals import (
    REASON_KEYS,
    CheckContext,
    CheckOrder,
    Refused,
    refusal_body,
    run_checks,
)
from mu_spec.store import Store

# the running unit's Manifest.allocation: layer -> the last number handed out (storage.allocate)
ALLOCATION_FIELD = "allocation"
_LAYERS = ("I", "B", "A", "S", "T")
_SEPARATOR = "-"
_PAD = 2

# the kinds of turn, as _kind names them; a lines turn is named by its log
_MANIFEST = "<manifest>"
_ROOT_LINES = "<root lines>"
_LINES = "<lines>"


@dataclass(frozen=True)
class Outcome:
    status: int
    body: Mapping[str, object]
    # a non-JSON answer's bytes and Content-Type, both set or both None
    raw: bytes | None = None
    content_type: str | None = None

    def __post_init__(self) -> None:
        if (self.raw is None) != (self.content_type is None):
            raise ValueError("raw and content_type are set together or not at all")


@dataclass(frozen=True)
class WriteCall:
    tool: str
    args: Mapping[str, object]
    actor: str | None
    key: str | None
    dry_run: bool


class IdAllocator:
    """Identifiers from the committed counters, advanced in the very document the turn commits."""

    def __init__(self, doc: dict) -> None:
        self._doc = doc

    @property
    def doc(self) -> dict:
        return self._doc

    def next(self, prefix: str) -> str:
        # storage.allocate: unknown layers refused, the mark only ever moves up
        if prefix not in _LAYERS:
            raise ValueError(f"unknown layer {prefix!r}")
        counters = self._doc.setdefault(ALLOCATION_FIELD, {})
        number = counters.get(prefix, 0) + 1
        counters[prefix] = number
        return f"{prefix}{_SEPARATOR}{number:0{_PAD}d}"


NO_APPENDS: Mapping[str, tuple[Mapping[str, object], ...]] = types.MappingProxyType({})

INBOX_FILE = "inbox"     # the request inbox (store.append_inbox)
ISSUES_FILE = "issues"   # the store-wide issue log (store.append_issues)
ROOT_FILES: tuple[str, ...] = (INBOX_FILE, ISSUES_FILE)
REFUSAL_RECORDS = "refusal_log_records"   # the optional WriteHandler method the refusal path reads


@dataclass(frozen=True)
class RootLines:
    file: str
    docs: tuple[Mapping[str, object], ...]

    def __post_init__(self) -> None:
        if self.file not in ROOT_FILES:
            raise ValueError(f"{self.file!r} is not a store-root file")
        if not self.docs:
            raise ValueError("no store-root lines")


@dataclass(frozen=True)
class Rewrite:
    relpath: str
    content: object


@dataclass(frozen=True)
class Built:
    body: Mapping[str, object]
    status: int
    appends: Mapping[str, tuple[Mapping[str, object], ...]] = field(default_factory=lambda: NO_APPENDS)
    rewrites: tuple[Rewrite, ...] = ()
    # the manifest is written after the first manifest_at rewrites; None: not written at all
    manifest_at: int | None = 0
    root_lines: tuple[RootLines, ...] = ()


class BothKinds(Exception):
    """A programming error: a handler's Built fits no kind of turn."""

    def __init__(self, tool: str) -> None:
        super().__init__(tool)
        self.tool = tool


class WriteHandler(Protocol):
    check_order: CheckOrder

    def build(self, state: ProjectRecord, call: WriteCall, doc: dict, ids: IdAllocator,
              at: datetime.datetime) -> Built: ...

    def log_records(self, call: WriteCall, built: Built, at: datetime.datetime) -> tuple[LogRecord, ...]: ...

    def replay_log_records(self, call: WriteCall, body: Mapping[str, object],
                           at: datetime.datetime) -> tuple[LogRecord, ...]: ...

    def recast_dry(self, result: Built | Refused) -> Outcome: ...

    # optional: allocates_issue = True for a handler whose build allocates a new issue identifier
    # optional: refusal_log_records(call, refused, at) -> tuple[LogRecord, ...], read by REFUSAL_RECORDS


def _refused_outcome(r: Refused) -> Outcome:
    """The refused answer at r.status: {'error': message}, or for a REASON_KEYS member the reason form,
    r.extra's keys in order with the message under 'reason' (in its slot where extra holds one, else
    right after the first False value, else last)."""
    if r.refusal.name not in REASON_KEYS:
        return Outcome(r.status, refusal_body(r))
    if "reason" in r.extra:
        return Outcome(r.status, {k: (r.message if k == "reason" else v) for k, v in r.extra.items()})
    body: dict[str, object] = {}
    placed = False
    for k, v in r.extra.items():
        body[k] = v
        if not placed and v is False:
            body["reason"] = r.message
            placed = True
    if not placed:
        body["reason"] = r.message
    return Outcome(r.status, body)


@dataclass(frozen=True)
class _Refusal:
    """A refused job that is not a dry run: its answer, and what the handler's records are made from."""

    outcome: Outcome
    refused: Refused
    at: datetime.datetime


class _Job:
    def __init__(self, fn: Callable[[], object]) -> None:
        self.fn = fn
        self.done = threading.Event()
        self.value: object = None
        self.error: BaseException | None = None


class ProjectWriter:
    def __init__(self, project: str, store: Store, clock: Clock) -> None:
        self._project = project
        self._store = store
        self._clock = clock
        self._queue: queue.Queue[_Job] = queue.Queue()
        self._worker = threading.Thread(target=self._work, name=f"writer:{project}", daemon=True)
        self._worker.start()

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

    def _run(self, fn: Callable[[], object]) -> object:
        job = _Job(fn)
        self._queue.put(job)
        job.done.wait()
        if job.error is not None:
            raise job.error
        return job.value

    def submit(self, call: WriteCall, handler: WriteHandler) -> Outcome:
        return self._run(lambda: self._turn(call, handler))  # type: ignore[return-value]

    def snapshot(self) -> ProjectRecord | None:
        return self._run(lambda: self._store.read(self._project))  # type: ignore[return-value]

    # -- one job ------------------------------------------------------------------------------------

    def _record(self, records: tuple[LogRecord, ...] | list[LogRecord]) -> None:
        for record in records:
            try:
                self._store.append_log(record)
            except Exception:  # noqa: BLE001, S112 -- a lifecycle record that cannot be written is dropped
                continue

    def _kind(self, call: WriteCall, state: ProjectRecord, doc: dict, built: Built) -> str:
        """_MANIFEST, _ROOT_LINES, or the one log of a lines turn; BothKinds for anything else."""
        def unchanged() -> bool:
            return encode_record(ProjectRecord.from_doc(self._project, doc)) == encode_record(state)

        if not built.appends:
            relpaths = [r.relpath for r in built.rewrites]
            if any(stored_form(p) is None for p in relpaths) or len(set(relpaths)) != len(relpaths):
                raise BothKinds(call.tool)
            at = built.manifest_at
            if at is None:
                if not unchanged():
                    raise BothKinds(call.tool)
                if built.rewrites:
                    return _MANIFEST
                if built.root_lines:
                    return _ROOT_LINES
                raise BothKinds(call.tool)
            if isinstance(at, bool) or not isinstance(at, int) or not 0 <= at <= len(built.rewrites):
                raise BothKinds(call.tool)
            return _MANIFEST
        if len(built.appends) != 1 or built.rewrites or built.root_lines or call.key is not None:
            raise BothKinds(call.tool)
        (log, lines), = built.appends.items()
        if log not in PROJECT_LOGS or not lines:
            raise BothKinds(call.tool)
        if not unchanged():
            raise BothKinds(call.tool)
        return log

    def _commit(self, doc: dict, built: Built) -> None:
        """The manifest and the rewrites, in order, inside one publishing block."""
        project, store = self._project, self._store
        rewrites = built.rewrites
        with store.publishing(project):
            for i in range(len(rewrites) + 1):
                if i == built.manifest_at:
                    store.write_record(ProjectRecord.from_doc(project, canonical_manifest(doc)))
                if i < len(rewrites):
                    store.replace_file(project, rewrites[i].relpath, rewrites[i].content)

    def _append_root(self, built: Built) -> None:
        """The store-root lines, in order, each durable before the next."""
        for r in built.root_lines:
            if r.file == INBOX_FILE:
                self._store.append_inbox(r.docs)
            else:
                self._store.append_issues(r.docs)

    def _turn(self, call: WriteCall, handler: WriteHandler) -> Outcome:
        # an issue-allocating turn holds the store-wide issue hold up to its store-root lines
        hold = (self._store.allocating_issues() if getattr(handler, "allocates_issue", False)
                else contextlib.nullcontext())
        with hold:
            landed = self._land(call, handler)
        if isinstance(landed, Outcome):
            return landed
        if isinstance(landed, _Refusal):
            # the handler's records for this refusal, once the issue hold has been left
            refusal_records = getattr(handler, REFUSAL_RECORDS, None)
            if refusal_records is not None:
                self._record(refusal_records(call, landed.refused, landed.at))
            return landed.outcome
        kind, built, at = landed
        records = handler.log_records(call, built, at)
        self._record([r for r in records if r.kind != MUTATION_KIND])
        if kind != _LINES and call.key is not None:
            self._store.append_key_line(self._project, key_line(call.key, call.tool, call.args, built.body))
        self._record([r for r in records if r.kind == MUTATION_KIND])
        return Outcome(built.status, built.body)

    def _land(self, call: WriteCall,
              handler: WriteHandler) -> Outcome | _Refusal | tuple[str, Built, datetime.datetime]:
        """Steps 1 to 6b: an Outcome or a _Refusal when the job ends early, else the kind of turn landed."""
        project, store = self._project, self._store
        at = self._clock.now()
        state = store.read(project)
        assert state is not None, project  # a writer exists only for a project in the store
        try:
            if call.key is not None and not call.dry_run:
                rec = lookup(state, call.tool, call.key, call.args)
                if rec is not None:
                    body = replay_body(rec)
                    self._record(handler.replay_log_records(call, body, at))
                    return Outcome(REPLAY_STATUS[call.tool], body)
            run_checks(handler.check_order, CheckContext(project, state, call.args))
            doc = state.thaw()
            ids = IdAllocator(doc)
            built = handler.build(state, call, doc, ids, at)
        except Refused as r:
            if call.dry_run:
                return handler.recast_dry(r)
            return _Refusal(_refused_outcome(r), r, at)
        kind = self._kind(call, state, doc, built)
        if call.dry_run:
            return handler.recast_dry(built)

        if kind == _MANIFEST:
            self._commit(doc, built)
        elif kind != _ROOT_LINES:
            store.append_lines(project, kind, built.appends[kind])
            return _LINES, built, at
        self._append_root(built)
        return kind, built, at
