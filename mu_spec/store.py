"""The one boundary that lists, reads, atomically replaces and appends under the store root (S-525).

The store root is config.root, the projects location. Each project is a directory directly under it
holding its manifest and, when present, its cut log and Ship log; the request inbox and the one
lifecycle log are plain files beside them. Store holds one frozen copy per project (manifest and
project logs together) and of the inbox, made at start-up and replaced only by its own writes, so a
read never touches the disk. Every install of a held copy and every appended log record is reported
to the one InstallObserver it is given. Nothing under the state directory outside the root is read
or written, and no other part of the package touches the files.
"""

from __future__ import annotations

import json
import os
import pathlib
import re
import shutil
import threading
import types
from collections.abc import Mapping, Sequence
from typing import Protocol

from mu_spec.codec import (
    EMPTY_LOGS,
    PROJECT_LOGS,
    Inbox,
    LogRecord,
    ProjectLog,
    ProjectRecord,
    RecordUnreadable,
    decode_inbox,
    decode_log_line,
    decode_project_log,
    decode_record,
    encode_inbox_line,
    encode_log_line,
    encode_project_line,
    encode_record,
    inbox_path,
    log_path,
    record_path,
    split_log,
    temp_path,
    with_inbox_lines,
    with_lines,
    with_seq,
)
from mu_spec.order import names_sorted
from mu_spec.outside import Config

MANIFEST_NAME: str = record_path(pathlib.Path(), "p").name
PENDING_NAME: str = "manifest.pending.json"
# the running unit's lifecycle numbers the first record of an empty or absent log 0 + 1
SEQ_START: int = 1

# The running unit's rule for the entries a pending manifest names and where each lies: the journal
# {"ids": [...], "manifest": text} names identifiers, and an identifier is on disk when some entry
# file of the project holds it -- intent.jsonl, tests.jsonl, or <layer dir>/*.jsonl.
_FLAT_ENTRY_FILES = ("intent.jsonl", "tests.jsonl")
_LAYER_DIRS = ("behaviour", "architecture", "spec")
_ENTRY_ID = re.compile("^([A-Z])[-·]([0-9]+)$")
_EDGE_FIELDS = ("derives_from", "depends_on", "emits_into")


class ProjectPresent(Exception):
    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.name = name


class ProjectAbsent(Exception):
    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.name = name


class LocationUnusable(Exception):
    def __init__(self, location: pathlib.Path, error: OSError) -> None:
        super().__init__(f"{location}: {error}")
        self.location = location
        self.error = error


class InstallObserver(Protocol):
    def installed(self, project: str | None, data: bytes, *, notify: bool) -> None: ...

    def committed(self, project: str | None) -> None: ...

    def appended(self, record: LogRecord) -> None: ...


def _held_logs(logs: Mapping[str, ProjectLog]) -> Mapping[str, ProjectLog]:
    """logs in PROJECT_LOGS order, read-only; EMPTY_LOGS itself when there is none."""
    if not logs:
        return EMPTY_LOGS
    return types.MappingProxyType({k: logs[k] for k in PROJECT_LOGS if k in logs})


def _fsync_dir(d: pathlib.Path) -> None:
    """os.fsync on directory d where the platform allows a directory to be opened for it."""
    try:
        fd = os.open(d, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _append_durably(path: pathlib.Path, data: bytes, parent: pathlib.Path) -> None:
    """data appended to path in one write call, flushed and fsync'd; parent fsync'd when path is new."""
    existed = path.is_file()
    with open(path, "ab") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    if not existed:
        _fsync_dir(parent)


# -- the pending manifest, settled by the running unit's rule ---------------------------------------


class _Unsettled(Exception):
    """The pending manifest or an entry file cannot be read: the running unit raises and settles nothing."""


def _entry_id(text: object) -> tuple[str, int]:
    match = _ENTRY_ID.match(text.strip() if isinstance(text, str) else "")
    if match is None:
        raise _Unsettled(f"malformed identifier: {text!r}")
    return match.group(1), int(match.group(2))


def _ids_in(path: pathlib.Path) -> list[tuple[str, int]]:
    """The identifiers of every entry in one entry file, as the running unit's parse_entries reads it."""
    try:
        text = path.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise _Unsettled(str(exc)) from exc
    out = []
    for line in text.split("\n"):
        if not line.strip():
            continue
        try:
            raw = json.loads(line)
        except ValueError as exc:
            raise _Unsettled(str(exc)) from exc
        if not isinstance(raw, dict) or "id" not in raw:
            raise _Unsettled("an entry line is not an object with an 'id'")
        out.append(_entry_id(str(raw["id"])))
        for name in _EDGE_FIELDS:
            edges = raw.get(name)
            if edges is not None:
                if not isinstance(edges, list):
                    raise _Unsettled(f"{name} must be a list")
                for edge in edges:
                    _entry_id(str(edge))
        if raw.get("supersedes") is not None:
            _entry_id(str(raw["supersedes"]))
    return out


def _ids_on_disk(d: pathlib.Path) -> set[tuple[str, int]]:
    found: set[tuple[str, int]] = set()
    for name in _FLAT_ENTRY_FILES:
        if (d / name).exists():
            found.update(_ids_in(d / name))
    for layer in _LAYER_DIRS:
        directory = d / layer
        if directory.exists():
            for path in sorted(directory.glob("*.jsonl")):
                found.update(_ids_in(path))
    return found


def _settle_pending(d: pathlib.Path) -> None:
    """Roll d's pending manifest forward when every entry it names is on disk, else remove it."""
    pending = d / PENDING_NAME
    try:
        journal = json.loads(pending.read_bytes().decode("utf-8"))
        named = [_entry_id(str(i)) for i in journal["ids"]]
        manifest = journal["manifest"]
        on_disk = _ids_on_disk(d)
    except (_Unsettled, OSError, ValueError, KeyError, TypeError):
        return
    if all(i in on_disk for i in named):
        final = d / MANIFEST_NAME
        tmp = temp_path(final)
        # the running unit writes the journal's manifest text as a UTF-8 text file
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(manifest)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, final)
    os.remove(pending)
    _fsync_dir(d)


# -- the store --------------------------------------------------------------------------------------


class Store:
    def __init__(self, config: Config, observer: InstallObserver | None = None) -> None:
        self._root = config.root
        self._root_text = config.root_text
        self._observer = observer
        self._map_lock = threading.Lock()
        self._inbox_lock = threading.Lock()
        self._log_lock = threading.Lock()
        self._map: dict[str, ProjectRecord | RecordUnreadable] = {}
        self._inbox: Inbox | None = None
        self._last_seq = SEQ_START - 1
        self._unreadable = False

        root = self._root
        try:
            os.makedirs(root, exist_ok=True)
        except OSError as error:
            raise LocationUnusable(root, error) from error
        try:
            names = os.listdir(root)
        except OSError:
            self._unreadable = True
            return
        for name in names_sorted(names):
            d = root / name
            if not d.is_dir():
                continue
            if (d / PENDING_NAME).exists():
                _settle_pending(d)
            self._load_project(name)
        ip = inbox_path(root)
        if ip.is_file():
            data = ip.read_bytes()
            with self._map_lock:
                self._inbox = decode_inbox(data)
                if self._observer is not None:
                    self._observer.installed(None, data, notify=False)
        lp = log_path(root)
        if lp.is_file():
            self._last_seq = self._seq_of_last(split_log(lp.read_bytes())[0])

    def _location(self, project: str, log: str) -> str:
        # the running unit's {location} for a project log: its root as given, then the project and file
        return str(pathlib.Path(self._root_text) / project / log)

    def _load_project(self, name: str) -> None:
        final = record_path(self._root, name)
        if not final.is_file():
            return
        data = final.read_bytes()
        try:
            decoded = decode_record(name, data)
        except RecordUnreadable as unreadable:
            with self._map_lock:
                self._map[name] = unreadable
            return
        logs = {}
        for log in PROJECT_LOGS:
            path = final.parent / log
            if path.is_file():
                logs[log] = decode_project_log(self._location(name, log), path.read_bytes())
        with self._map_lock:
            self._map[name] = ProjectRecord(name, decoded.doc, _held_logs(logs))
            if self._observer is not None:
                self._observer.installed(name, data, notify=False)

    @staticmethod
    def _seq_of_last(lines: Sequence[bytes]) -> int:
        """The seq of the last whole line that holds one; SEQ_START - 1 when none does."""
        for line in reversed(lines):
            if not line.strip():
                continue
            try:
                seq = decode_log_line(line).seq
            except RecordUnreadable:
                continue
            if isinstance(seq, int) and not isinstance(seq, bool):
                return seq
        return SEQ_START - 1

    # -- reads ---------------------------------------------------------------------------------------

    def projects_unreadable(self) -> bool:
        return self._unreadable

    def project_names(self) -> list[str]:
        with self._map_lock:
            names = list(self._map)
        return names_sorted(names)

    def read(self, project: str) -> ProjectRecord | None:
        with self._map_lock:
            held = self._map.get(project)
        if isinstance(held, RecordUnreadable):
            raise held
        return held

    def read_inbox(self) -> Inbox | None:
        with self._map_lock:
            return self._inbox

    # -- the manifest --------------------------------------------------------------------------------

    def _write_manifest(self, record: ProjectRecord, *, notify: bool) -> None:
        """write_record's steps 1 to 3: temp copy, fsync, replace, install and report, fsync the directory.

        A save (notify) carries the held copy's project logs forward; a create holds none.
        """
        final = record_path(self._root, record.name)
        tmp = temp_path(final)
        data = encode_record(record)
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, final)
        with self._map_lock:
            held = self._map.get(record.name)
            logs = held.logs if isinstance(held, ProjectRecord) and notify else EMPTY_LOGS
            self._map[record.name] = ProjectRecord.from_doc(record.name, record.doc, logs or None)
            if self._observer is not None:
                self._observer.installed(record.name, data, notify=notify)
        _fsync_dir(final.parent)

    def write_record(self, record: ProjectRecord) -> None:
        with self._map_lock:
            known = record.name in self._map
        if not known:
            raise ProjectAbsent(record.name)
        self._write_manifest(record, notify=True)
        if self._observer is not None:
            self._observer.committed(record.name)

    def create_project(self, record: ProjectRecord) -> None:
        if record.logs:
            raise ValueError("a new project carries no project log")
        with self._map_lock:
            present = record.name in self._map
        if present:
            raise ProjectPresent(record.name)
        d = record_path(self._root, record.name).parent
        if d.is_dir():
            # what a crashed attempt left: it holds no manifest, else it would be in the map
            for child in os.listdir(d):
                path = d / child
                if path.is_dir() and not path.is_symlink():
                    shutil.rmtree(path)
                else:
                    os.remove(path)
        else:
            os.mkdir(d)
        _fsync_dir(self._root)
        self._write_manifest(record, notify=False)

    # -- the project logs ----------------------------------------------------------------------------

    def append_lines(self, project: str, log: str, docs: Sequence[Mapping[str, object]]) -> None:
        if log not in PROJECT_LOGS:
            raise ValueError(f"{log!r} is not a project log")
        if not docs:
            raise ValueError("no lines to append")
        with self._map_lock:
            held = self._map.get(project)
        if not isinstance(held, ProjectRecord):
            raise ProjectAbsent(project)
        d = record_path(self._root, project).parent
        _append_durably(d / log, b"".join(encode_project_line(x) for x in docs), d)
        with self._map_lock:
            held = self._map[project]
            assert isinstance(held, ProjectRecord)
            logs = dict(held.logs)
            logs[log] = with_lines(held.logs.get(log), self._location(project, log), docs)
            # the doc object is carried as held: only the lines changed
            self._map[project] = ProjectRecord(project, held.doc, _held_logs(logs))
            if self._observer is not None:
                self._observer.installed(project, encode_record(held), notify=True)
        if self._observer is not None:
            self._observer.committed(project)

    # -- the inbox -----------------------------------------------------------------------------------

    def append_inbox(self, docs: Sequence[Mapping[str, object]]) -> None:
        if not docs:
            raise ValueError("no inbox lines to append")
        with self._inbox_lock:
            _append_durably(inbox_path(self._root), b"".join(encode_inbox_line(x) for x in docs), self._root)
            with self._map_lock:
                self._inbox = with_inbox_lines(self._inbox, docs)
                if self._observer is not None:
                    self._observer.installed(None, self._inbox.data, notify=True)
        if self._observer is not None:
            self._observer.committed(None)

    # -- the lifecycle log ---------------------------------------------------------------------------

    def append_log(self, record: LogRecord) -> LogRecord:
        with self._log_lock:
            numbered = with_seq(record, self._last_seq + 1)
            line = encode_log_line(numbered)
            with open(log_path(self._root), "ab") as f:
                f.write(line)
                f.flush()
            self._last_seq += 1
        if self._observer is not None:
            self._observer.appended(numbered)
        return numbered

    def read_log(self, project: str | None = None, kind: str | None = None) -> list[LogRecord]:
        with self._log_lock:
            try:
                data = log_path(self._root).read_bytes()
            except FileNotFoundError:
                return []
        out = []
        for line in split_log(data)[0]:
            if not line.strip():
                continue
            record = decode_log_line(line)
            if project is not None and record.project != project:
                continue
            if kind is not None and record.kind != kind:
                continue
            out.append(record)
        return out
