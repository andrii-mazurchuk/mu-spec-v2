"""ReadRuntime, a read-only stand-in for the runtime over one snapshot, and run_read (S-611).

SnapshotStore answers the store's read members from one snapshot: the project's record (its
manifest, project log lines and stored files from the stamp, no key log), the inbox and the issue
log decoded from their stamps' bytes, and the snapshot's Ship event records. In the serving process
a Given carries the records the store boundary already holds, answered without decoding anything.
Every write member of the store raises ReadOnly. SnapshotShip answers the Ship part's three read
members from the snapshot. run_read answers a registered read tool through the tool dispatch on a
ReadRuntime, as the tool answers on the real runtime.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace

from mu_spec.codec import (
    Inbox,
    IssueLog,
    LogRecord,
    ProjectLog,
    ProjectRecord,
    StoredFile,
    decode_inbox,
    decode_issues,
    decode_log_line,
    decode_project_log,
    decode_record,
    decode_stored_file,
)
from mu_spec.dash.snapshot import Snapshot
from mu_spec.dash.stamps import FileLines, LogLines, canonical
from mu_spec.outside import Clock, Config
from mu_spec.ship.access import Identity
from mu_spec.tools.catalogue import dispatch

WRITE_MEMBERS = ("write_record", "replace_file", "append_lines", "append_key_line", "create_project",
                 "append_inbox", "append_issues", "allocating_issues", "append_log")   # every write member of Store


class ReadOnly(Exception):
    pass


@dataclass(frozen=True)
class Given:
    """Records the store boundary already holds, for a build in the serving process."""

    record: ProjectRecord
    inbox: Inbox | None
    issues: IssueLog | None = None


def project_logs(lines: LogLines) -> Mapping[str, ProjectLog]:
    return {
        name: ProjectLog(location, tuple(
            replace(decode_project_log(location, raw + b"\n").lines[0], n=n) for n, raw in ls))
        for name, location, ls in lines
    }


def stored_files(files: FileLines) -> Mapping[str, StoredFile]:
    return {relpath: decode_stored_file(relpath, location, data) for relpath, location, data in files}


def _refuse(member: str) -> None:
    raise ReadOnly(f"{member} on a read-only store")


class SnapshotStore:
    """The read members of Store, answered from one snapshot."""

    def __init__(self, snap: Snapshot, given: Given | None = None) -> None:
        if given is not None and snap.events:
            raise ValueError("given records come with no Ship event")
        self._snap = snap
        self._given = given
        self._record: ProjectRecord | None = None
        self._inbox: Inbox | None = None
        self._issues: IssueLog | None = None
        self._log: list[LogRecord] | None = None

    def project_names(self) -> list[str]:
        return [self._snap.project]

    def read(self, project: str) -> ProjectRecord | None:
        if project != self._snap.project:
            return None
        if self._given is not None:
            return self._given.record
        if self._record is None:
            stamp = self._snap.record
            self._record = ProjectRecord.from_doc(
                self._snap.project, decode_record(self._snap.project, stamp.data).doc,
                logs=project_logs(stamp.lines), keys=None, files=stored_files(stamp.files))
        return self._record

    def read_inbox(self) -> Inbox | None:
        if self._given is not None:
            return self._given.inbox
        if self._inbox is None and self._snap.inbox is not None:
            self._inbox = decode_inbox(self._snap.inbox.data)
        return self._inbox

    def read_issues(self) -> IssueLog | None:
        if self._given is not None:
            return self._given.issues
        if self._issues is None and self._snap.issues is not None:
            self._issues = decode_issues(self._snap.issues.data)
        return self._issues

    def read_log(self, project: str | None = None, kind: str | None = None) -> list[LogRecord]:
        if self._log is None:
            self._log = [decode_log_line(line) for line in self._snap.events]
        return [
            record for record in self._log
            if (project is None or record.project == project) and (kind is None or record.kind == kind)
        ]

    def write_record(self, *a: object, **k: object) -> None:
        _refuse("write_record")

    def replace_file(self, *a: object, **k: object) -> None:
        _refuse("replace_file")

    def append_lines(self, *a: object, **k: object) -> None:
        _refuse("append_lines")

    def append_key_line(self, *a: object, **k: object) -> None:
        _refuse("append_key_line")

    def create_project(self, *a: object, **k: object) -> None:
        _refuse("create_project")

    def append_inbox(self, *a: object, **k: object) -> None:
        _refuse("append_inbox")

    def append_issues(self, *a: object, **k: object) -> None:
        _refuse("append_issues")

    def allocating_issues(self, *a: object, **k: object) -> None:
        _refuse("allocating_issues")   # at the call, so a `with` over it never enters its block

    def append_log(self, *a: object, **k: object) -> None:
        _refuse("append_log")


class SnapshotShip:
    """The read members of the Ship part, answered from one snapshot; sends nothing."""

    def __init__(self, snap: Snapshot) -> None:
        self._snap = snap

    def run_view(self, project: str) -> dict | None:
        if project != self._snap.project or self._snap.run is None:
            return None
        return dict(self._snap.run)

    def marked_view(self, project: str) -> tuple[tuple[str, int, str | None], dict | None]:
        return self._snap.marker, self.run_view(project)

    def identity(self) -> Identity | None:
        return self._snap.identity


class ReadRuntime:
    """Stands where Runtime stands, for read tools only."""

    registry: None = None

    def __init__(self, snap: Snapshot, config: Config, clock: Clock, given: Given | None = None) -> None:
        self.config = config
        self.clock = clock
        self.store = SnapshotStore(snap, given)
        self.registry = None
        self.ship = SnapshotShip(snap)


def run_read(rt: ReadRuntime, tool: str, args: Mapping[str, object]) -> bytes:
    o = dispatch(rt, tool, {"project": rt.store.project_names()[0], **args})  # type: ignore[arg-type]
    return canonical({"status": o.status, "body": o.body})
