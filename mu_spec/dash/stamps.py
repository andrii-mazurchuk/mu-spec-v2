"""The store's InstallObserver and the registry's appearance sink, and the token functions (S-608).

Stamps holds, per record key, the bytes the store boundary last installed (a project's manifest, or
the inbox's or the issue log's whole file bytes), the project log lines and stored files settled beside them, a digest
over all three, the key's commit generation and the generation its lines and files were settled at. It forwards each change,
appearance and appended log record to the one dashboard observer. The token functions turn held
digests into the tokens a page compares; nothing here is ever computed on a read.
"""

from __future__ import annotations

import hashlib
import json
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

from mu_spec.codec import PROJECT_LOGS, LogRecord, ProjectLog, ProjectRecord, StoredFile
from mu_spec.order import names_sorted

TOKEN_VERSION = "dash-1"
INBOX_KEY = "inbox"
ISSUES_KEY = "issues"
PROJECT_PREFIX = "project/"
ALL_KEY = "*"
ROOT_KEYS = (INBOX_KEY, ISSUES_KEY)
APPEARANCES = ("created", "forked")

LogLines = tuple[tuple[str, str, tuple[tuple[int, bytes], ...]], ...]
NO_LINES: LogLines = ()
FileLines = tuple[tuple[str, str, bytes], ...]
NO_FILES: FileLines = ()


def project_key(project: str) -> str:
    return PROJECT_PREFIX + project


def marker_key(name: str | None) -> str:
    return ALL_KEY if name is None else project_key(name)


def record_digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def log_lines(logs: Mapping[str, ProjectLog]) -> LogLines:
    return tuple(
        (name, logs[name].location, tuple((line.n, line.raw) for line in logs[name].lines))
        for name in PROJECT_LOGS
        if name in logs
    )


def file_lines(files: Mapping[str, StoredFile]) -> FileLines:
    return tuple((r, files[r].location, files[r].data) for r in names_sorted(files))


def stamp_digest(data: bytes, lines: LogLines, files: FileLines = NO_FILES) -> str:
    if lines == NO_LINES and files == NO_FILES:
        return record_digest(data)
    v: list[object] = [
        record_digest(data),
        [[name, location, [[n, record_digest(raw)] for n, raw in ls]] for name, location, ls in lines],
    ]
    if files != NO_FILES:
        v.append([[relpath, record_digest(fdata)] for relpath, location, fdata in files])
    return record_digest(canonical(v))


def screen_token(view: str, digests: Sequence[str], marker: tuple[str, int, str | None] | None) -> str:
    return record_digest(canonical([TOKEN_VERSION, view, list(digests), list(marker) if marker is not None else None]))


def list_token(names: Sequence[str]) -> str:
    return record_digest(canonical([TOKEN_VERSION, "list", names_sorted(names)]))


@dataclass(frozen=True)
class Stamp:
    data: bytes
    digest: str
    generation: int
    lines: LogLines = NO_LINES
    settled: int = 0
    files: FileLines = NO_FILES


StampReader = Callable[[str], ProjectRecord | None]


class StampObserver(Protocol):
    def changed(self, key: str) -> None: ...

    def appeared(self, record: ProjectRecord, how: str) -> None: ...

    def appended(self, record: LogRecord) -> None: ...


def _key(project: str | None) -> str:
    return INBOX_KEY if project is None else project_key(project)


class Stamps:
    """Implements the store's InstallObserver; its lock is always the inner one."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._stamps: dict[str, Stamp] = {}
        self._read: StampReader | None = None
        self._observer: StampObserver | None = None

    def installed(self, project: str | None, data: bytes, *, notify: bool) -> None:
        key = _key(project)
        with self._lock:
            held = self._stamps.get(key)
            generation = 0 if held is None else held.generation + 1
            if project is None or not notify or held is None:
                lines, files, settled = NO_LINES, NO_FILES, generation
            else:
                lines, files, settled = held.lines, held.files, held.settled
            self._stamps[key] = Stamp(data, stamp_digest(data, lines, files), generation, lines, settled, files)

    def committed(self, project: str | None) -> None:
        key = _key(project)
        read = self._read
        if project is not None and read is not None:
            with self._lock:
                held = self._stamps.get(key)
            if held is not None:
                g = held.generation
                rec = read(project)
                if rec is not None:
                    self._settle(key, g, rec)
        observer = self._observer
        if observer is not None:
            observer.changed(key)

    def issues_installed(self, data: bytes, *, notify: bool) -> None:
        with self._lock:
            held = self._stamps.get(ISSUES_KEY)
            generation = 0 if held is None else held.generation + 1
            self._stamps[ISSUES_KEY] = Stamp(data, record_digest(data), generation, NO_LINES, generation, NO_FILES)

    def issues_committed(self) -> None:
        observer = self._observer
        if observer is not None:
            observer.changed(ISSUES_KEY)

    def appeared(self, record: ProjectRecord, how: str) -> None:
        read = self._read
        if read is not None:
            key = project_key(record.name)
            with self._lock:
                held = self._stamps.get(key)
            if held is not None:
                g = held.generation
                rec = read(record.name)
                if rec is not None:
                    self._settle(key, g, rec)
        observer = self._observer
        if observer is not None:
            observer.appeared(record, how)

    def appended(self, record: LogRecord) -> None:
        observer = self._observer
        if observer is not None:
            observer.appended(record)

    def attach(self, read: StampReader) -> None:
        with self._lock:
            if self._read is not None:
                raise RuntimeError("a reader is already attached")
            self._read = read
            held = [
                (key, key[len(PROJECT_PREFIX) :], stamp.generation)
                for key, stamp in self._stamps.items()
                if key.startswith(PROJECT_PREFIX)
            ]
        for key, project, g in held:
            rec = read(project)
            if rec is not None:
                self._settle(key, g, rec)

    def _settle(self, key: str, g: int, rec: ProjectRecord) -> None:
        lines = log_lines(rec.logs)
        files = file_lines(rec.files)
        with self._lock:
            held = self._stamps.get(key)
            if held is not None and held.generation == g:
                self._stamps[key] = Stamp(held.data, stamp_digest(held.data, lines, files), g, lines, g, files)

    def get(self, key: str) -> Stamp | None:
        with self._lock:
            return self._stamps.get(key)

    def read(self, keys: Sequence[str]) -> dict[str, Stamp | None]:
        with self._lock:
            return {key: self._stamps.get(key) for key in keys}

    def generation(self, project: str) -> int | None:
        stamp = self.get(project_key(project))
        return None if stamp is None else stamp.generation

    def observe(self, observer: StampObserver) -> None:
        with self._lock:
            if self._observer is not None:
                raise RuntimeError("an observer is already set")
            self._observer = observer
