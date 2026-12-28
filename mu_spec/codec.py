"""Lossless decode and encode of every stored record, in the running unit's exact form (S-930).

A project's manifest, its cut log, Ship log and key log, its further stored files (the proposal state
and the entry files), the request inbox, the issue log and the one lifecycle log are decoded into a deeply immutable
form (objects FrozenDoc in stored key order, arrays tuples) and encoded back to the bytes the running
unit writes, so an unchanged record re-encodes to its stored bytes. The log files are split on b'\\n'
only and appended to, never rewritten; a stored file is rewritten whole. Which lines are kept and how
they are numbered follow the running unit's readers of those files.
"""

from __future__ import annotations

import datetime
import json
import os
import pathlib
import re
import types
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

FrozenDoc = types.MappingProxyType

MANIFEST_NAME = "manifest.json"
CUT_LOG_NAME = "units.jsonl"
SHIP_LOG_NAME = "emissions.jsonl"
PROJECT_LOGS: tuple[str, ...] = (CUT_LOG_NAME, SHIP_LOG_NAME)
# the third project log, held apart in ProjectRecord.keys and appended by the writer alone
KEY_LOG_NAME = "idempotency.jsonl"
INBOX_NAME = "inbox.jsonl"
# the store-wide issue log beside the inbox, shared by every project; each line one whole issue state
ISSUES_NAME = "issues.jsonl"
ISSUE_ID_KEY = "id"
ISSUE_PREFIX = "iss-"
ISSUE_MIN_DIGITS = 4
LOG_NAME = "lifecycle.jsonl"

TEMP_PREFIX = "."
TEMP_SUFFIX = ".tmp"

FILE_DOC = "doc"
FILE_LINES = "lines"
FILE_FORMS: tuple[str, ...] = (FILE_DOC, FILE_LINES)
# the running unit's storage layout: PROPOSAL_FILE, INTENT_FILE and TESTS_FILE beside the manifest,
# and one entry file per slice (the holding file _unassigned.jsonl among them) in each sliced layer's
# directory, which its load_all globs as '*.jsonl'
PROPOSAL_NAME = "proposal.json"
_FLAT_ENTRY_FILES = ("intent.jsonl", "tests.jsonl")
_LAYER_DIRS = ("behaviour", "architecture", "spec")
_ENTRY_SUFFIX = ".jsonl"


class RecordUnreadable(Exception):
    """Stored bytes that cannot be decoded; path names what was read, reason the parser's detail."""

    def __init__(self, path: str, reason: str) -> None:
        super().__init__(f"{path}: {reason}")
        self.path = path
        self.reason = reason


# -- the frozen form ------------------------------------------------------------------------------


def freeze(value: object) -> object:
    if isinstance(value, Mapping):
        return FrozenDoc({k: freeze(v) for k, v in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(freeze(v) for v in value)
    return value


def thaw_value(value: object) -> object:
    if isinstance(value, Mapping):
        return {k: thaw_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [thaw_value(v) for v in value]
    return value


class _Stored:
    """A number whose stored text is not the json module's text for its value ('1.50', '1e5', '-0'):
    equal to that value, and encoded back as the stored text, so its digits are kept."""

    __slots__ = ()
    text: str

    def __setattr__(self, name: str, value: object) -> None:
        raise AttributeError(f"a stored number is immutable: {name}")


class _StoredFloat(_Stored, float):
    __slots__ = ("text",)

    def __new__(cls, text: str) -> _StoredFloat:  # noqa: PYI034 -- typing.Self is newer than 3.10
        self = float.__new__(cls, text)
        object.__setattr__(self, "text", text)
        return self


class _StoredInt(_Stored, int):
    def __new__(cls, text: str) -> _StoredInt:  # noqa: PYI034 -- typing.Self is newer than 3.10
        self = int.__new__(cls, text)
        object.__setattr__(self, "text", text)
        return self


def _float(text: str) -> float:
    value = float(text)
    return value if repr(value) == text else _StoredFloat(text)


def _int(text: str) -> int:
    # '-0' is the one JSON integer text whose value the json module writes otherwise
    return _StoredInt(text) if text == "-0" else int(text)


def _loads(text: str) -> object:
    return json.loads(text, parse_float=_float, parse_int=_int)


_NUMBER_MARK = f"mu-spec-number-{uuid.uuid4().hex}-"
_NUMBER_AT = re.compile(rb'"' + re.escape(_NUMBER_MARK.encode("ascii")) + rb'(\d+)"')


def _plain(value: object, texts: list[str]) -> object:
    """value thawed, each stored number replaced by a mark naming its text in texts."""
    if isinstance(value, Mapping):
        return {k: _plain(v, texts) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v, texts) for v in value]
    if isinstance(value, _Stored):
        texts.append(value.text)
        return f"{_NUMBER_MARK}{len(texts) - 1}"
    return value


def _dumps(doc: object, **form: Any) -> bytes:
    """doc, frozen or thawed, through the json module's encoder in the given form, as UTF-8; a
    decoded number is written with its stored digits."""
    texts: list[str] = []
    out = json.dumps(_plain(doc, texts), **form).encode("utf-8")
    if not texts:
        return out
    return _NUMBER_AT.sub(lambda m: texts[int(m.group(1))].encode("ascii"), out)


def _host(text: bytes) -> bytes:
    """text as the running unit's text-mode write puts it on disk: each b'\\n' the host newline.

    The json encoder escapes every newline inside a string, so each b'\\n' here is one it laid out."""
    return text.replace(b"\n", os.linesep.encode("ascii"))


# -- line files -----------------------------------------------------------------------------------

# 'project' is the cut log and the Ship log; the running unit appends all five kinds in text mode
LINE_FILES: tuple[str, ...] = ("project", "key", "inbox", "issues", "log")
TEXT_MODE_LINE_FILES: tuple[str, ...] = LINE_FILES


def line_end(kind: str) -> bytes:
    """The bytes that end each encoded line of a line file of this kind, as its text-mode append writes them."""
    if kind not in LINE_FILES:
        raise ValueError(f"{kind!r} is not a line file kind")
    return _host(b"\n") if kind in TEXT_MODE_LINE_FILES else b"\n"


@dataclass(frozen=True)
class ProjectLine:
    n: int
    raw: bytes
    doc: object | None
    detail: str | None


@dataclass(frozen=True)
class ProjectLog:
    location: str
    lines: tuple[ProjectLine, ...]
    data: bytes = b""


EMPTY_LOGS: Mapping[str, ProjectLog] = types.MappingProxyType({})


@dataclass(frozen=True)
class InboxLine:
    n: int
    raw: bytes
    doc: object | None
    detail: str | None


@dataclass(frozen=True)
class Inbox:
    data: bytes
    lines: tuple[InboxLine, ...]


EMPTY_INBOX = Inbox(b"", ())


def _pieces(data: bytes, first: int) -> list[tuple[int, bytes, object | None, str | None]]:
    """(n, raw, doc, detail) of each kept piece, as the running unit's line readers keep them.

    Those readers split the text on '\\n', count every piece from 1, skip a piece that is blank once
    stripped and parse the rest; a final piece with no terminator is read like any other.
    """
    out = []
    for n, piece in enumerate(data.split(b"\n"), first):
        if piece.endswith(b"\r"):
            piece = piece[:-1]
        if not piece.decode("utf-8", "replace").strip():
            continue
        out.append((n, piece, *_parse(piece)))
    return out


def _parse(data: bytes) -> tuple[object | None, str | None]:
    """(doc, detail) of bytes read as the running unit reads its files: UTF-8 text, then json.loads
    of that text, so a byte order mark or a UTF-16 text is unreadable rather than sniffed."""
    try:
        return freeze(_loads(data.decode("utf-8"))), None
    except ValueError as exc:
        return None, str(exc)


def _appended(data: bytes, added: bytes) -> list[tuple[int, bytes, object | None, str | None]] | None:
    """The pieces added bytes give after held bytes ending in b'\\n' (or empty); None when the held
    bytes end in a piece with no terminator, which the added bytes join, so the whole is decoded."""
    if data and not data.endswith(b"\n"):
        return None
    return _pieces(added, data.count(b"\n") + 1)


def decode_project_log(location: str, data: bytes) -> ProjectLog:
    return ProjectLog(location, tuple(ProjectLine(*p) for p in _pieces(data, 1)), data)


def encode_project_line(doc: Mapping[str, object]) -> bytes:
    return _dumps(doc, ensure_ascii=False) + line_end("project")


def encode_key_line(doc: Mapping[str, object]) -> bytes:
    # the running unit's ProjectStore.remember: json.dumps in its default form
    return _dumps(doc) + line_end("key")


def with_lines(
    log: ProjectLog | None,
    location: str,
    docs: Sequence[Mapping[str, object]],
    encode: Callable[[Mapping[str, object]], bytes] = encode_project_line,
) -> ProjectLog:
    data = log.data if log is not None else b""
    added = b"".join(encode(d) for d in docs)
    pieces = _appended(data, added)
    if pieces is None or log is None:
        return decode_project_log(location, data + added)
    return ProjectLog(location, log.lines + tuple(ProjectLine(*p) for p in pieces), data + added)


def inbox_path(state_dir: pathlib.Path) -> pathlib.Path:
    return state_dir / INBOX_NAME


def decode_inbox(data: bytes) -> Inbox:
    return Inbox(data, tuple(InboxLine(*p) for p in _pieces(data, 1)))


def encode_inbox_line(doc: Mapping[str, object]) -> bytes:
    return _dumps(doc) + line_end("inbox")


def with_inbox_lines(inbox: Inbox | None, docs: Sequence[Mapping[str, object]]) -> Inbox:
    held = inbox if inbox is not None else EMPTY_INBOX
    added = b"".join(encode_inbox_line(d) for d in docs)
    pieces = _appended(held.data, added)
    if pieces is None:
        return decode_inbox(held.data + added)
    return Inbox(held.data + added, held.lines + tuple(InboxLine(*p) for p in pieces))


# -- the issue log --------------------------------------------------------------------------------


@dataclass(frozen=True)
class IssueLog:
    data: bytes
    lines: tuple[InboxLine, ...]


EMPTY_ISSUES = IssueLog(b"", ())


def issues_path(state_dir: pathlib.Path) -> pathlib.Path:
    return state_dir / ISSUES_NAME


def decode_issues(data: bytes) -> IssueLog:
    return IssueLog(data, tuple(InboxLine(*p) for p in _pieces(data, 1)))


def encode_issue_line(doc: Mapping[str, object]) -> bytes:
    # the running unit's IssueLog._append: json.dumps in its default form
    return _dumps(doc) + line_end("issues")


def with_issue_lines(log: IssueLog | None, docs: Sequence[Mapping[str, object]]) -> IssueLog:
    held = log if log is not None else EMPTY_ISSUES
    added = b"".join(encode_issue_line(d) for d in docs)
    pieces = _appended(held.data, added)
    if pieces is None:
        return decode_issues(held.data + added)
    return IssueLog(held.data + added, held.lines + tuple(InboxLine(*p) for p in pieces))


def issue_ids(log: IssueLog | None) -> tuple[str, ...]:
    # the running unit's IssueLog._parse keeps the last state per id; its count is the distinct ids
    if log is None:
        return ()
    seen: dict[str, None] = {}
    for line in log.lines:
        if isinstance(line.doc, Mapping) and ISSUE_ID_KEY in line.doc:
            seen.setdefault(line.doc[ISSUE_ID_KEY], None)  # type: ignore[arg-type]
    return tuple(seen)


def next_issue_id(log: IssueLog | None) -> str:
    return f"{ISSUE_PREFIX}{len(issue_ids(log)) + 1:0{ISSUE_MIN_DIGITS}d}"


# -- stored files ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class StoredFile:
    relpath: str
    form: str
    location: str
    data: bytes
    doc: object | None
    detail: str | None
    lines: tuple[ProjectLine, ...]


EMPTY_FILES: Mapping[str, StoredFile] = types.MappingProxyType({})


def stored_form(relpath: str) -> str | None:
    parts = relpath.split("/")
    name = parts[-1]
    if name.startswith(TEMP_PREFIX) and name.endswith(TEMP_SUFFIX):
        return None
    if len(parts) == 1:
        if name == PROPOSAL_NAME:
            return FILE_DOC
        if name in _FLAT_ENTRY_FILES:
            return FILE_LINES
        return None
    if len(parts) == 2 and parts[0] in _LAYER_DIRS and name.endswith(_ENTRY_SUFFIX):
        return FILE_LINES
    return None


def _form_of(relpath: str) -> str:
    form = stored_form(relpath)
    if form is None:
        raise ValueError(f"{relpath!r} is not a stored file")
    return form


def decode_stored_file(relpath: str, location: str, data: bytes) -> StoredFile:
    form = _form_of(relpath)
    if form == FILE_LINES:
        lines = tuple(ProjectLine(*p) for p in _pieces(data, 1))
        return StoredFile(relpath, form, location, data, None, None, lines)
    return StoredFile(relpath, form, location, data, *_parse(data), ())


def encode_stored_file(relpath: str, content: object) -> bytes:
    if _form_of(relpath) == FILE_DOC:
        # the running unit's service._save_proposal: indent 2, raw UTF-8, no trailing newline, text mode
        return _host(_dumps(content, indent=2, ensure_ascii=False))
    # the running unit's storage.render_entries: one line per entry, each ended by '\n', text mode
    return b"".join(_host(_dumps(d, ensure_ascii=False) + b"\n") for d in content)  # type: ignore[attr-defined]


# -- the project record ---------------------------------------------------------------------------


def _empty_logs() -> Mapping[str, ProjectLog]:
    return EMPTY_LOGS


def _empty_files() -> Mapping[str, StoredFile]:
    return EMPTY_FILES


@dataclass(frozen=True)
class ProjectRecord:
    name: str
    doc: Mapping[str, object]
    logs: Mapping[str, ProjectLog] = field(default_factory=_empty_logs)
    keys: ProjectLog | None = None
    files: Mapping[str, StoredFile] = field(default_factory=_empty_files)

    def thaw(self) -> dict:
        return thaw_value(self.doc)  # type: ignore[return-value]

    @staticmethod
    def from_doc(
        name: str,
        doc: Mapping[str, object],
        logs: Mapping[str, ProjectLog] | None = None,
        keys: ProjectLog | None = None,
        files: Mapping[str, StoredFile] | None = None,
    ) -> ProjectRecord:
        held = EMPTY_LOGS if logs is None else types.MappingProxyType({k: logs[k] for k in PROJECT_LOGS if k in logs})
        stored = EMPTY_FILES if files is None else types.MappingProxyType({k: files[k] for k in sorted(files)})
        return ProjectRecord(name, freeze(doc), held, keys, stored)  # type: ignore[arg-type]


def record_path(state_dir: pathlib.Path, project: str) -> pathlib.Path:
    return state_dir / project / MANIFEST_NAME


def project_name_of(path: pathlib.Path) -> str | None:
    if path.name != MANIFEST_NAME:
        return None
    return path.parent.name


def temp_path(final: pathlib.Path) -> pathlib.Path:
    return final.with_name(TEMP_PREFIX + final.name + TEMP_SUFFIX)


def decode_record(project: str, data: bytes) -> ProjectRecord:
    try:
        doc = _loads(data.decode("utf-8"))
    except ValueError as exc:
        raise RecordUnreadable(project, str(exc)) from exc
    if not isinstance(doc, Mapping):
        raise RecordUnreadable(project, "the manifest is not a JSON object")
    return ProjectRecord(project, freeze(doc))  # type: ignore[arg-type]


def encode_record(record: ProjectRecord) -> bytes:
    # the running unit's Manifest.to_json: indent 2, non-ASCII escaped, no trailing newline, text mode
    return _host(_dumps(record.doc, indent=2, separators=(",", ": ")))


# -- the time of a call ---------------------------------------------------------------------------


def format_time(at: datetime.datetime) -> float:
    return at.timestamp()


# -- the lifecycle log ----------------------------------------------------------------------------

LOG_FIELDS: tuple[str, ...] = ("seq", "at", "project", "kind", "refs", "facts")
MUTATION_KIND = "mutation"
# the running unit's lifecycle.KINDS
EVENT_KINDS: frozenset[str] = frozenset(
    {
        "request",
        "derivation",
        "correction",
        "refusal",
        "slicing",
        "classification",
        "issue_raised",
        "issue_closed",
        "plan",
        "audit",
        "work_units",
        "tickets_emitted",
        "tickets_rolled_back",
        "ship_failed",
        MUTATION_KIND,
        "delegation",
        "auto_ship",
        "forked",
    }
)


@dataclass(frozen=True)
class LogRecord:
    doc: Mapping[str, object]

    @property
    def seq(self) -> int | None:
        return self.doc.get("seq")  # type: ignore[return-value]

    @property
    def kind(self) -> str:
        return self.doc["kind"]  # type: ignore[return-value]

    @property
    def project(self) -> str | None:
        return self.doc["project"]  # type: ignore[return-value]


def new_log_record(
    kind: str, project: str | None, refs: object, facts: Mapping[str, object], at: datetime.datetime
) -> LogRecord:
    if kind not in EVENT_KINDS:
        raise ValueError(f"{kind!r} is not a lifecycle kind")
    return LogRecord({"at": format_time(at), "project": project, "kind": kind, "refs": refs, "facts": facts})


def with_seq(record: LogRecord, seq: int) -> LogRecord:
    fields = {**record.doc, "seq": seq}
    doc = {k: fields[k] for k in LOG_FIELDS if k in fields}
    doc.update((k, v) for k, v in fields.items() if k not in doc)
    return LogRecord(doc if isinstance(record.doc, dict) else FrozenDoc(doc))


def log_path(state_dir: pathlib.Path) -> pathlib.Path:
    return state_dir / LOG_NAME


def encode_log_line(record: LogRecord) -> bytes:
    if record.doc.get("seq") is None:
        raise ValueError("a log record is encoded only once it has a seq")
    return _dumps(record.doc, ensure_ascii=False, default=str) + line_end("log")


def split_log(data: bytes) -> tuple[tuple[bytes, ...], bytes]:
    *whole, tail = data.split(b"\n")
    return tuple(line[:-1] if line.endswith(b"\r") else line for line in whole), tail


def decode_log_line(line: bytes) -> LogRecord:
    try:
        doc = _loads(line.decode("utf-8"))
    except ValueError as exc:
        raise RecordUnreadable(LOG_NAME, str(exc)) from exc
    if not isinstance(doc, Mapping):
        raise RecordUnreadable(LOG_NAME, "the log line is not a JSON object")
    return LogRecord(freeze(doc))  # type: ignore[arg-type]
