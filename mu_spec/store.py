"""The one boundary that lists, reads, replaces and appends under the store root (S-556).

The store root is config.root, the projects location. Each project is a directory directly under it
holding its manifest and, when present, its cut log, its Ship log and its key log; the request inbox
and the one lifecycle log are plain files beside the project directories. Every project and the inbox
are read once, at start-up, into held, deeply immutable copies; from then on reads answer from those
copies alone and every write installs what it wrote, so the copies always equal what a fresh start
over the files would give. Each change is an operation of its own: a manifest replace, one log's
line append, one key line, the inbox's lines, a new project, one lifecycle record.
"""

from __future__ import annotations

import dataclasses
import json
import os
import pathlib
import threading
import types
from collections.abc import Mapping, Sequence
from typing import Protocol

from mu_spec.codec import (
    KEY_LOG_NAME,
    PROJECT_LOGS,
    Inbox,
    LogRecord,
    ProjectRecord,
    RecordUnreadable,
    decode_inbox,
    decode_log_line,
    decode_project_log,
    decode_record,
    encode_inbox_line,
    encode_key_line,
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

MANIFEST_NAME: str = record_path(pathlib.Path("r"), "p").name
PENDING_NAME: str = "manifest.pending.json"
# the running unit's journal keys (storage.ProjectStore.append)
JOURNAL_IDS: str = "ids"
JOURNAL_MANIFEST: str = "manifest"
# the running unit numbers the first record of an empty or absent log 1 (lifecycle._last_seq + 1)
SEQ_START: int = 1

# where the running unit keeps a project's entries (storage.ProjectStore.load_all): two flat files,
# then one directory per sliced layer holding one file per slice
_ENTRY_FILES = ("intent.jsonl", "tests.jsonl")
_ENTRY_DIRS = ("behaviour", "architecture", "spec")
_ENTRY_GLOB = "*.jsonl"
_ID_FIELDS = ("derives_from", "depends_on", "emits_into")
_LAYERS = ("I", "B", "A", "S", "T")
_SEPARATORS = ("-", "·")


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


# -- the running unit's settling of a pending journal ---------------------------------------------


class _EntryUnreadable(ValueError):
    """An entry file the running unit's settling reads and refuses (its MalformedEntryFile)."""


def _identifier(text: object) -> tuple[str, int]:
    """The running unit's identifiers.parse: (layer, number), or ValueError where it raises."""
    s = text.strip() if isinstance(text, str) else ""
    if len(s) >= 3 and s[0] in _LAYERS and s[1] in _SEPARATORS and s[2:].isascii() and s[2:].isdigit():
        number = int(s[2:])
        if number >= 1:
            return s[0], number
    raise ValueError(f"malformed identifier: {text!r}")


def _entry_ids(path: pathlib.Path) -> list[tuple[str, int]]:
    """The identifiers of one entry file's entries, raising where the running unit's parse raises."""
    if not path.exists():
        return []
    text = path.read_text(encoding="utf-8")
    ids = []
    for number, line in enumerate(text.split("\n"), start=1):
        if not line.strip():
            continue
        try:
            raw = json.loads(line)
        except ValueError as exc:
            raise _EntryUnreadable(f"line {number}: not valid JSON: {exc}") from exc
        if not isinstance(raw, dict) or "id" not in raw:
            raise _EntryUnreadable(f"line {number}: not an entry")
        try:
            ids.append(_identifier(str(raw["id"])))
            for name in _ID_FIELDS:
                edge = raw.get(name)
                if edge is not None:
                    if not isinstance(edge, list):
                        raise ValueError(f"{name} must be a list")
                    for x in edge:
                        _identifier(str(x))
            if raw.get("supersedes") is not None:
                _identifier(str(raw["supersedes"]))
        except ValueError as exc:
            raise _EntryUnreadable(f"line {number}: {exc}") from exc
    return ids


def _on_disk(d: pathlib.Path) -> set[tuple[str, int]]:
    found = set()
    for name in _ENTRY_FILES:
        found.update(_entry_ids(d / name))
    for name in _ENTRY_DIRS:
        directory = d / name
        if directory.exists():
            for file in sorted(directory.glob(_ENTRY_GLOB)):
                found.update(_entry_ids(file))
    return found


def _fsync_dir(d: pathlib.Path) -> None:
    """os.fsync on a directory where the platform lets one be opened for it."""
    try:
        fd = os.open(d, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _replace_file(final: pathlib.Path, data: bytes) -> None:
    """data written in full to final's temp copy, made durable, then moved onto final."""
    tmp = temp_path(final)
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, final)


def _append_file(path: pathlib.Path, data: bytes) -> None:
    """data appended with one write call and made durable; the directory too when path was created."""
    existed = path.is_file()
    with open(path, "ab") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    if not existed:
        _fsync_dir(path.parent)


def _settle(d: pathlib.Path) -> None:
    """Settle d's pending journal as the running unit's _recover does; raises where it raises."""
    pending = d / PENDING_NAME
    journal = json.loads(pending.read_text(encoding="utf-8"))
    on_disk = _on_disk(d)
    if all(_identifier(str(i)) in on_disk for i in journal[JOURNAL_IDS]):
        final = d / MANIFEST_NAME
        _replace_file(final, journal[JOURNAL_MANIFEST].encode("utf-8"))
    pending.unlink()
    _fsync_dir(d)


# -- the store ------------------------------------------------------------------------------------


class Store:
    def __init__(self, config: Config, observer: InstallObserver | None = None) -> None:
        self._root = config.root
        self._location_root = pathlib.Path(config.root_text)
        self._observer = observer
        self._map_lock = threading.Lock()
        self._inbox_lock = threading.Lock()
        self._log_lock = threading.Lock()
        self._map: dict[str, ProjectRecord | Exception] = {}
        self._inbox: Inbox | None = None
        self._last_seq = SEQ_START - 1
        self._unreadable = False

        try:
            os.makedirs(self._root, exist_ok=True)
        except OSError as error:
            raise LocationUnusable(self._root, error) from error
        try:
            names = names_sorted(os.listdir(self._root))
        except OSError:
            self._unreadable = True
            return

        for name in names:
            d = self._root / name
            if not d.is_dir():
                continue
            manifest = record_path(self._root, name)
            if (d / PENDING_NAME).exists() and manifest.is_file():
                try:
                    _settle(d)
                except Exception as exc:  # noqa: BLE001 -- remembered, raised on every read
                    self._map[name] = exc
                    continue
            if not manifest.is_file():
                continue
            data = manifest.read_bytes()
            try:
                decoded = decode_record(name, data)
            except RecordUnreadable as exc:
                self._map[name] = exc
                continue
            logs = {}
            for log in PROJECT_LOGS:
                if (d / log).is_file():
                    logs[log] = decode_project_log(self._location(name, log), (d / log).read_bytes())
            keys = None
            if (d / KEY_LOG_NAME).is_file():
                keys = decode_project_log(self._location(name, KEY_LOG_NAME), (d / KEY_LOG_NAME).read_bytes())
            with self._map_lock:
                self._map[name] = ProjectRecord.from_doc(name, decoded.doc, logs or None, keys)
                if observer is not None:
                    observer.installed(name, data, notify=False)

        inbox = inbox_path(self._root)
        if inbox.is_file():
            data = inbox.read_bytes()
            with self._map_lock:
                self._inbox = decode_inbox(data)
                if observer is not None:
                    observer.installed(None, data, notify=False)

        held_log = log_path(self._root)
        if held_log.is_file():
            lines = [line for line in split_log(held_log.read_bytes())[0] if line.strip()]
            if lines:
                try:
                    self._last_seq = int(decode_log_line(lines[-1]).seq)  # type: ignore[arg-type]
                except (RecordUnreadable, TypeError, ValueError):
                    self._last_seq = SEQ_START - 1 + len(lines)

    def _location(self, project: str, name: str) -> str:
        # the running unit's own path text for the file, its root as it was given
        return str(self._location_root / project / name)

    def _held(self, project: str) -> ProjectRecord:
        with self._map_lock:
            held = self._map.get(project)
        if not isinstance(held, ProjectRecord):
            raise ProjectAbsent(project)
        return held

    # -- reads, from memory alone -------------------------------------------------------------------

    def projects_unreadable(self) -> bool:
        return self._unreadable

    def project_names(self) -> list[str]:
        with self._map_lock:
            names = list(self._map)
        return names_sorted(names)

    def read(self, project: str) -> ProjectRecord | None:
        with self._map_lock:
            held = self._map.get(project)
        if isinstance(held, Exception):
            raise held
        return held

    def read_inbox(self) -> Inbox | None:
        with self._map_lock:
            return self._inbox

    # -- the manifest -------------------------------------------------------------------------------

    def write_record(self, record: ProjectRecord) -> None:
        with self._map_lock:
            if record.name not in self._map:
                raise ProjectAbsent(record.name)
        final = record_path(self._root, record.name)
        data = encode_record(record)
        _replace_file(final, data)
        with self._map_lock:
            held = self._map.get(record.name)
            installed = ProjectRecord.from_doc(record.name, record.doc)
            if isinstance(held, ProjectRecord):
                # the held logs and key log carried forward as the same objects
                installed = dataclasses.replace(installed, logs=held.logs, keys=held.keys)
            self._map[record.name] = installed
            if self._observer is not None:
                self._observer.installed(record.name, data, notify=True)
        if self._observer is not None:
            self._observer.committed(record.name)
        _fsync_dir(final.parent)

    # -- the project logs ---------------------------------------------------------------------------

    def append_lines(self, project: str, log: str, docs: Sequence[Mapping[str, object]]) -> None:
        if log not in PROJECT_LOGS:
            raise ValueError(f"{log!r} is not a project log")
        if not docs:
            raise ValueError("no lines to append")
        held = self._held(project)
        path = record_path(self._root, project).parent / log
        _append_file(path, b"".join(encode_project_line(x) for x in docs))
        location = self._location(project, log)
        logs = dict(held.logs)
        logs[log] = with_lines(held.logs.get(log), location, docs)
        # the held doc carried forward as the same object, the logs in PROJECT_LOGS order
        ordered = types.MappingProxyType({k: logs[k] for k in PROJECT_LOGS if k in logs})
        self._install_lines(project, dataclasses.replace(held, logs=ordered))

    def append_key_line(self, project: str, doc: Mapping[str, object]) -> None:
        held = self._held(project)
        path = record_path(self._root, project).parent / KEY_LOG_NAME
        _append_file(path, encode_key_line(doc))
        keys = with_lines(held.keys, self._location(project, KEY_LOG_NAME), [doc], encode=encode_key_line)
        self._install_lines(project, dataclasses.replace(held, keys=keys))

    def _install_lines(self, project: str, record: ProjectRecord) -> None:
        with self._map_lock:
            self._map[project] = record
            if self._observer is not None:
                self._observer.installed(project, encode_record(record), notify=True)
        if self._observer is not None:
            self._observer.committed(project)

    # -- a new project ------------------------------------------------------------------------------

    def create_project(self, record: ProjectRecord) -> None:
        if record.logs or record.keys is not None:
            raise ValueError("a new project carries no project log")
        with self._map_lock:
            if record.name in self._map:
                raise ProjectPresent(record.name)
        final = record_path(self._root, record.name)
        d = final.parent
        if d.exists():
            for child in sorted(d.rglob("*"), key=lambda p: len(p.parts), reverse=True):
                if child.is_dir() and not child.is_symlink():
                    child.rmdir()
                else:
                    child.unlink()
        else:
            d.mkdir()
        _fsync_dir(self._root)
        data = encode_record(record)
        _replace_file(final, data)
        with self._map_lock:
            self._map[record.name] = ProjectRecord.from_doc(record.name, record.doc)
            if self._observer is not None:
                self._observer.installed(record.name, data, notify=False)
        _fsync_dir(d)

    # -- the request inbox --------------------------------------------------------------------------

    def append_inbox(self, docs: Sequence[Mapping[str, object]]) -> None:
        if not docs:
            raise ValueError("no inbox lines to append")
        with self._inbox_lock:
            _append_file(inbox_path(self._root), b"".join(encode_inbox_line(x) for x in docs))
            with self._map_lock:
                self._inbox = with_inbox_lines(self._inbox, docs)
                if self._observer is not None:
                    self._observer.installed(None, self._inbox.data, notify=True)
        if self._observer is not None:
            self._observer.committed(None)

    # -- the lifecycle log --------------------------------------------------------------------------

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
