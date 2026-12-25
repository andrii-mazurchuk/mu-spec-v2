"""The one boundary that lists, reads, replaces and appends under the store root (S-700).

The store root is config.root, the projects location. Each project is a directory directly under it
holding its manifest and, when present, its cut log, its Ship log, its key log and its stored files
(the proposal state and the entry files); the request inbox, the issue log and the one lifecycle log
are plain files beside the project directories. Every project, the inbox and the issue log are read
once, at start-up, into held, deeply immutable copies; from then on reads answer from those copies
alone and every write installs what it wrote, at once or at its publishing block's end, so outside an
open block the copies equal what a fresh start over the files would give. Each change is an operation
of its own: a manifest replace, one stored file's replace, one log's line append, one key line, the
inbox's lines, the issue log's lines, a new project, one lifecycle record.
"""

from __future__ import annotations

import contextlib
import dataclasses
import json
import os
import pathlib
import threading
import types
from collections.abc import Iterator, Mapping, Sequence
from typing import Protocol

from mu_spec.codec import (
    FILE_DOC,
    KEY_LOG_NAME,
    PROJECT_LOGS,
    Inbox,
    IssueLog,
    LogRecord,
    ProjectRecord,
    RecordUnreadable,
    StoredFile,
    decode_inbox,
    decode_issues,
    decode_log_line,
    decode_project_log,
    decode_record,
    decode_stored_file,
    encode_inbox_line,
    encode_issue_line,
    encode_key_line,
    encode_log_line,
    encode_project_line,
    encode_record,
    encode_stored_file,
    freeze,
    inbox_path,
    issues_path,
    log_path,
    record_path,
    split_log,
    stored_form,
    temp_path,
    with_inbox_lines,
    with_issue_lines,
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
# the optional observer methods the issue log is reported through
ISSUES_OBSERVED: tuple[str, str] = ("issues_installed", "issues_committed")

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


class BlockMisuse(Exception):
    def __init__(self, project: str) -> None:
        super().__init__(project)
        self.project = project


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


def _replace_file(final: pathlib.Path, data: bytes, make_parent: bool = False) -> None:
    """data written in full to final's temp copy, made durable, then moved onto final."""
    if make_parent:
        os.makedirs(final.parent, exist_ok=True)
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
        tmp = temp_path(final)
        # text mode with write_text's arguments (encoding utf-8, newline None), so its newline
        # translation is the running unit's too
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(journal[JOURNAL_MANIFEST])
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, final)
    pending.unlink()
    _fsync_dir(d)


def _stored_relpaths(d: pathlib.Path) -> list[str]:
    """The relpaths of the regular files under d that stored_form holds, d walked once."""
    out = []
    for here, dirnames, filenames in os.walk(d):
        dirnames[:] = names_sorted(dirnames)
        parts = pathlib.Path(here).relative_to(d).parts
        for name in names_sorted(filenames):
            relpath = "/".join((*parts, name))
            if stored_form(relpath) is not None and os.path.isfile(os.path.join(here, name)):
                out.append(relpath)
    return out


def _content(stored: StoredFile) -> object:
    """A stored file's content as encode_stored_file takes it."""
    if stored.form == FILE_DOC:
        return stored.doc
    return [line.doc for line in stored.lines]


@dataclasses.dataclass
class _Block:
    """An open publishing block: the pending doc and files, and whether a replace has landed."""

    doc: Mapping[str, object]
    files: dict[str, StoredFile]
    manifest: bytes
    landed: bool = False


# -- the store ------------------------------------------------------------------------------------


class Store:
    def __init__(self, config: Config, observer: InstallObserver | None = None) -> None:
        self._root = config.root
        self._location_root = pathlib.Path(config.root_text)
        self._observer = observer
        self._map_lock = threading.Lock()
        self._inbox_lock = threading.Lock()
        self._log_lock = threading.Lock()
        # reentrant: append_issues inside an allocating_issues block on the same thread proceeds
        self._issue_lock = threading.RLock()
        self._map: dict[str, ProjectRecord | Exception] = {}
        # each held record's manifest bytes, exactly as read or written: what an install reports
        self._manifests: dict[str, bytes] = {}
        self._blocks: dict[str, _Block] = {}
        self._inbox: Inbox | None = None
        self._issues: IssueLog | None = None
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
            files = {}
            for relpath in _stored_relpaths(d):
                path = d.joinpath(*relpath.split("/"))
                files[relpath] = decode_stored_file(relpath, self._location(name, relpath), path.read_bytes())
            with self._map_lock:
                self._map[name] = ProjectRecord.from_doc(name, decoded.doc, logs or None, keys, files or None)
                self._manifests[name] = data
                if observer is not None:
                    observer.installed(name, data, notify=False)

        inbox = inbox_path(self._root)
        if inbox.is_file():
            data = inbox.read_bytes()
            with self._map_lock:
                self._inbox = decode_inbox(data)
                if observer is not None:
                    observer.installed(None, data, notify=False)

        issues = issues_path(self._root)
        if issues.is_file():
            data = issues.read_bytes()
            with self._map_lock:
                self._issues = decode_issues(data)
                reported = getattr(observer, ISSUES_OBSERVED[0], None)
                if reported is not None:
                    reported(data, notify=False)

        held_log = log_path(self._root)
        if held_log.is_file():
            lines = [line for line in split_log(held_log.read_bytes())[0] if line.strip()]
            if lines:
                try:
                    self._last_seq = int(decode_log_line(lines[-1]).seq)  # type: ignore[arg-type]
                except (RecordUnreadable, TypeError, ValueError):
                    self._last_seq = SEQ_START - 1 + len(lines)

    def _location(self, project: str, relpath: str) -> str:
        # the running unit's own path text for the file, its root as it was given
        return str(self._location_root.joinpath(project, *relpath.split("/")))

    def _held(self, project: str, unblocked: bool = False) -> ProjectRecord:
        with self._map_lock:
            held = self._map.get(project)
            if not isinstance(held, ProjectRecord):
                raise ProjectAbsent(project)
            if unblocked and project in self._blocks:
                raise BlockMisuse(project)
        return held

    def _install(self, project: str, record: ProjectRecord, data: bytes | None = None) -> None:
        """record held for project and reported (data, else its manifest bytes), then committed."""
        with self._map_lock:
            self._map[project] = record
            if data is None:
                data = self._manifests[project]
            self._manifests[project] = data
            if self._observer is not None:
                self._observer.installed(project, data, notify=True)
        if self._observer is not None:
            self._observer.committed(project)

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

    def read_issues(self) -> IssueLog | None:
        with self._map_lock:
            return self._issues

    # -- the manifest -------------------------------------------------------------------------------

    def write_record(self, record: ProjectRecord) -> None:
        with self._map_lock:
            if record.name not in self._map:
                raise ProjectAbsent(record.name)
        final = record_path(self._root, record.name)
        data = encode_record(record)
        _replace_file(final, data)
        with self._map_lock:
            block = self._blocks.get(record.name)
            if block is not None:
                block.doc = record.doc
                block.manifest = data
                block.landed = True
        if block is None:
            held = self._map.get(record.name)
            installed = ProjectRecord.from_doc(record.name, record.doc)
            if isinstance(held, ProjectRecord):
                # the held logs, key log and stored files carried forward as the same objects
                installed = dataclasses.replace(installed, logs=held.logs, keys=held.keys, files=held.files)
            self._install(record.name, installed, data)
        _fsync_dir(final.parent)

    # -- the stored files ---------------------------------------------------------------------------

    def replace_file(self, project: str, relpath: str, content: object) -> None:
        if stored_form(relpath) is None:
            raise ValueError(f"{relpath!r} is not a stored file")
        self._held(project)
        final = record_path(self._root, project).parent.joinpath(*relpath.split("/"))
        data = encode_stored_file(relpath, content)
        _replace_file(final, data, make_parent=True)
        stored = decode_stored_file(relpath, self._location(project, relpath), data)
        with self._map_lock:
            block = self._blocks.get(project)
            if block is not None:
                block.files[relpath] = stored
                block.landed = True
        if block is None:
            held = self._held(project)
            files = types.MappingProxyType({k: v for k, v in sorted({**held.files, relpath: stored}.items())})
            # the held doc, logs and key log carried forward as the same objects
            self._install(project, dataclasses.replace(held, files=files))
        _fsync_dir(final.parent)

    @contextlib.contextmanager
    def publishing(self, project: str) -> Iterator[None]:
        with self._map_lock:
            held = self._map.get(project)
            if not isinstance(held, ProjectRecord):
                raise ProjectAbsent(project)
            if project in self._blocks:
                raise BlockMisuse(project)
            block = self._blocks[project] = _Block(held.doc, dict(held.files), self._manifests[project])
        try:
            yield
        finally:
            with self._map_lock:
                del self._blocks[project]
                if block.landed:
                    # the held logs and key log carried forward, the pending doc and files taken
                    files = types.MappingProxyType({k: v for k, v in sorted(block.files.items())})
                    doc = block.doc if block.doc is held.doc else freeze(block.doc)
                    installed = dataclasses.replace(held, doc=doc, files=files)  # type: ignore[arg-type]
                    self._map[project] = installed
                    self._manifests[project] = block.manifest
                    if self._observer is not None:
                        self._observer.installed(project, block.manifest, notify=True)
            if block.landed and self._observer is not None:
                self._observer.committed(project)

    # -- the project logs ---------------------------------------------------------------------------

    def append_lines(self, project: str, log: str, docs: Sequence[Mapping[str, object]]) -> None:
        if log not in PROJECT_LOGS:
            raise ValueError(f"{log!r} is not a project log")
        if not docs:
            raise ValueError("no lines to append")
        held = self._held(project, unblocked=True)
        path = record_path(self._root, project).parent / log
        _append_file(path, b"".join(encode_project_line(x) for x in docs))
        location = self._location(project, log)
        logs = dict(held.logs)
        logs[log] = with_lines(held.logs.get(log), location, docs)
        # the held doc carried forward as the same object, the logs in PROJECT_LOGS order
        ordered = types.MappingProxyType({k: logs[k] for k in PROJECT_LOGS if k in logs})
        self._install(project, dataclasses.replace(held, logs=ordered))

    def append_key_line(self, project: str, doc: Mapping[str, object]) -> None:
        held = self._held(project, unblocked=True)
        path = record_path(self._root, project).parent / KEY_LOG_NAME
        _append_file(path, encode_key_line(doc))
        keys = with_lines(held.keys, self._location(project, KEY_LOG_NAME), [doc], encode=encode_key_line)
        self._install(project, dataclasses.replace(held, keys=keys))

    # -- a new project ------------------------------------------------------------------------------

    def create_project(self, record: ProjectRecord) -> None:
        if record.logs or record.keys is not None:
            raise ValueError("a new project carries no project log")
        with self._map_lock:
            if record.name in self._map:
                raise ProjectPresent(record.name)
        final = record_path(self._root, record.name)
        d = final.parent
        # every file's bytes formed before anything is written
        written = {relpath: encode_stored_file(relpath, _content(record.files[relpath])) for relpath in sorted(record.files)}
        data = encode_record(record)
        if d.exists():
            for child in sorted(d.rglob("*"), key=lambda p: len(p.parts), reverse=True):
                if child.is_dir() and not child.is_symlink():
                    child.rmdir()
                else:
                    child.unlink()
        else:
            d.mkdir()
        _fsync_dir(self._root)
        files = {}
        for relpath, content in written.items():
            path = d.joinpath(*relpath.split("/"))
            _replace_file(path, content, make_parent=True)
            _fsync_dir(path.parent)
            files[relpath] = decode_stored_file(relpath, self._location(record.name, relpath), content)
        _replace_file(final, data)
        with self._map_lock:
            self._map[record.name] = ProjectRecord.from_doc(record.name, record.doc, None, None, files or None)
            self._manifests[record.name] = data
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

    # -- the issue log ------------------------------------------------------------------------------

    @contextlib.contextmanager
    def allocating_issues(self) -> Iterator[None]:
        # one hold across a new issue's identifier count and its line's append; writes nothing
        with self._issue_lock:
            yield

    def append_issues(self, docs: Sequence[Mapping[str, object]]) -> None:
        if not docs:
            raise ValueError("no issue lines to append")
        with self._issue_lock:
            _append_file(issues_path(self._root), b"".join(encode_issue_line(x) for x in docs))
            with self._map_lock:
                self._issues = with_issue_lines(self._issues, docs)
                reported = getattr(self._observer, ISSUES_OBSERVED[0], None)
                if reported is not None:
                    reported(self._issues.data, notify=True)
        committed = getattr(self._observer, ISSUES_OBSERVED[1], None)
        if committed is not None:
            committed()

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
