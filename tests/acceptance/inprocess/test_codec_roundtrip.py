"""The codec round trip in process: stored bytes decoded and re-encoded give the same bytes (S-758, S-655).

In-process checks over the stored copy: the rebuilt mu_spec.codec runs directly over a working copy
of the staged acceptance store, and over written_store, the store the running unit wrote for the
captured calls. Every record, stored file, inbox line and log line is encoded from the frozen form as
decoded and from the thawed form, so a defect in handling either form is told apart from a codec
defect. Records and stored files carry the host newline (S-758); inbox and log lines keep b'\\n'.
Nothing here launches a unit, reads the environment or writes a stored file; a file that fails is
named, never rewritten. The codec is imported inside each test, so its absence fails only these tests.
"""

import os
import shutil
from collections.abc import Mapping
from pathlib import Path

E_FORMS = {
    "e1": "encode_record(decode_record(name, b))",
    "e2": "encode_record(ProjectRecord.from_doc(name, r.thaw()))",
    "e3": "encode_log_line(decode_log_line(l))",
    "e4": "encode_record(ProjectRecord(name, r.thaw()))",
    "e5": "encode_log_line(LogRecord(thaw_value(d.doc)))",
    "e6": "encode_inbox_line(l.doc)",
    "e7": "encode_inbox_line(thaw_value(l.doc))",
    "e8": "encode_stored_file(r, the frozen content)",
    "e9": "encode_stored_file(r, the thawed content)",
}
E_ACUTE_RAW = "é".encode()
E_ACUTE_ESCAPED = b"\\u00e9"


def host(data: bytes) -> bytes:
    """data with each b'\\n' written as the host newline, as records and stored files are written."""
    return data.replace(b"\n", os.linesep.encode("ascii"))


def snapshot(root: Path) -> dict[str, bytes]:
    """{path relative to root, '/' separators: bytes} of every file under root."""
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def walk(value: object):
    """Every value at any depth of a thawed value, value itself first."""
    yield value
    if isinstance(value, dict):
        for v in value.values():
            yield from walk(v)
    elif isinstance(value, list):
        for v in value:
            yield from walk(v)


def strings(value: object) -> list[str]:
    return [v for v in walk(value) if isinstance(v, str)]


def objects(value: object) -> list[Mapping]:
    return [v for v in walk(value) if isinstance(v, Mapping)]


def is_plain(value: object) -> bool:
    """True when value is a dict holding only dicts, lists and scalars at every depth."""
    return isinstance(value, dict) and not any(isinstance(v, (tuple, Mapping)) and not isinstance(v, dict) for v in walk(value))


def unsorted_count(value: object) -> int:
    return sum(1 for o in objects(value) if list(o) != sorted(o))


def first_difference(got: bytes, want: bytes) -> int:
    """The 1-based number of the first b'\\n'-separated line where got and want differ."""
    for i, (g, w) in enumerate(zip(got.split(b"\n"), want.split(b"\n")), 1):
        if g != w:
            return i
    return min(got.count(b"\n"), want.count(b"\n")) + 1


def project_names(codec, store: Path) -> list[str]:
    """Every directory directly under store holding a file at record_path(store, its name)."""
    return sorted(p.name for p in store.iterdir() if p.is_dir() and codec.record_path(store, p.name).is_file())


def stored_files(codec, project_dir: Path) -> list:
    """Each file under project_dir whose '/'-relpath stored_form holds, decoded by decode_stored_file."""
    held = []
    for p in sorted(project_dir.rglob("*")):
        rel = p.relative_to(project_dir).as_posix()
        if p.is_file() and codec.stored_form(rel) is not None:
            held.append(codec.decode_stored_file(rel, str(p), p.read_bytes()))
    return held


def stored_docs(codec, sf) -> list:
    """The thawed documents a stored file holds: its lines' docs (FILE_LINES) or its one doc (FILE_DOC)."""
    if sf.form == codec.FILE_LINES:
        return [codec.thaw_value(line.doc) for line in sf.lines]
    return [codec.thaw_value(sf.doc)]


def round_trip(codec, store: Path) -> tuple[list[str], int, int, int]:
    """(failures naming file, line and check, decoded documents, objects with unsorted keys, inbox lines held unparsed)."""
    failures: list[str] = []
    decoded: list[object] = []
    unparsed = 0

    def check(form: str, got: bytes, want: bytes, where: str) -> None:
        if got != want:
            failures.append(f"{where}: {form} = {E_FORMS[form]} differs from the stored bytes")

    for name in project_names(codec, store):
        path = codec.record_path(store, name)
        b = path.read_bytes()
        r = codec.decode_record(name, b)
        check("e1", codec.encode_record(r), host(b), str(path))
        check("e2", codec.encode_record(codec.ProjectRecord.from_doc(name, r.thaw())), host(b), str(path))
        t = r.thaw()
        direct = codec.ProjectRecord(name, t)
        assert direct.doc is t, f"{path}: ProjectRecord(name, t).doc is not the thawed dict passed in"
        assert is_plain(t), f"{path}: r.thaw() is not a plain dict holding lists"
        check("e4", codec.encode_record(direct), host(b), str(path))
        decoded.append(t)

    inbox = codec.inbox_path(store)
    if inbox.is_file():
        ib = inbox.read_bytes()
        q = codec.decode_inbox(ib)
        if q.data != ib:
            failures.append(f"{inbox}: decode_inbox(ib).data differs from the stored bytes")
        parsed = [line for line in q.lines if line.doc is not None]
        unparsed = len(q.lines) - len(parsed)
        if q.lines:
            assert parsed, f"{inbox}: none of its {len(q.lines)} lines has its doc set"
        for line in parsed:
            where = f"{inbox} line {line.n}"
            check("e6", codec.encode_inbox_line(line.doc), line.raw + b"\n", where)
            plain = codec.thaw_value(line.doc)
            assert is_plain(plain), f"{where}: thaw_value(l.doc) is not a plain dict holding lists"
            check("e7", codec.encode_inbox_line(plain), line.raw + b"\n", where)
            decoded.append(plain)

    log = codec.log_path(store)
    if log.is_file():
        lines, _tail = codec.split_log(log.read_bytes())
        for i, line in enumerate(lines, 1):
            where = f"{log} line {i}"
            d = codec.decode_log_line(line)
            check("e3", codec.encode_log_line(d), line + b"\n", where)
            plain = codec.thaw_value(d.doc)
            record = codec.LogRecord(plain)
            assert record.doc is plain, f"{where}: LogRecord(doc).doc is not the dict passed in"
            assert is_plain(plain), f"{where}: thaw_value(d.doc) is not a plain dict holding lists"
            check("e5", codec.encode_log_line(record), line + b"\n", where)
            if list(d.doc) != list(codec.LOG_FIELDS):
                failures.append(f"{where}: keys {list(d.doc)} are not in LOG_FIELDS order {list(codec.LOG_FIELDS)}")
            if d.kind not in codec.EVENT_KINDS:
                failures.append(f"{where}: kind {d.kind!r} is not in EVENT_KINDS")
            at = d.doc.get("at")
            if not isinstance(at, (int, float)) or isinstance(at, bool):
                failures.append(f"{where}: 'at' is {at!r}, not a JSON number")
            decoded.append(plain)

    return failures, len(decoded), sum(unsorted_count(v) for v in decoded), unparsed


def stored_round_trip(codec, files: list) -> list[str]:
    """Failures of e8 and e9 over each stored file, naming the file, the first differing line and the check."""
    failures: list[str] = []
    for sf in files:
        if sf.form == codec.FILE_LINES:
            broken = [line.n for line in sf.lines if line.doc is None]
            if broken:
                failures.append(f"{sf.location}: lines {broken} do not parse, so its content cannot be re-encoded")
                continue
            frozen: object = [line.doc for line in sf.lines]
            thawed: object = [codec.thaw_value(line.doc) for line in sf.lines]
        else:
            if sf.doc is None:
                failures.append(f"{sf.location}: its document does not parse ({sf.detail})")
                continue
            frozen, thawed = sf.doc, codec.thaw_value(sf.doc)
        want = host(sf.data)
        for form, content in (("e8", frozen), ("e9", thawed)):
            got = codec.encode_stored_file(sf.relpath, content)
            if got != want:
                failures.append(
                    f"{sf.location} line {first_difference(got, want)}: {form} = {E_FORMS[form]} differs from the stored bytes"
                )
    return failures


def test_staged_store_round_trips(acceptance_inputs, tmp_path):
    from mu_spec import codec

    work = tmp_path / "work"
    shutil.copytree(acceptance_inputs.staged_store, work)
    store = work / "projects"
    names = project_names(codec, store)
    assert names, f"{store} holds no project: the staged acceptance store is empty"
    log = codec.log_path(store)
    if log.is_file():
        assert b"\r" not in log.read_bytes(), f"{log} holds a CR byte: the live store's log is LF-ended"
    for name in names:
        path = codec.record_path(store, name)
        assert b"\r" not in path.read_bytes(), f"{path} holds a CR byte: the acceptance copy is POSIX-written"
    snap0 = snapshot(work)

    failures, count, unsorted, unparsed = round_trip(codec, store)

    print(f"staged store: {unsorted} decoded objects have keys not in sorted order, across {count} documents")
    print(f"staged store: {unparsed} inbox lines are held with doc None")
    assert not failures, "\n".join(failures)
    assert snapshot(work) == snap0, "the codec wrote under the working copy"


def test_written_store_round_trips(written_store):
    from mu_spec import codec
    from tests.acceptance.inprocess.conftest import (
        WRITTEN_BODY,
        WRITTEN_PROJECT,
        WRITTEN_TITLE,
    )

    store = Path(written_store)
    snap0 = snapshot(store)
    capture = f"the capture of the running unit's store for {WRITTEN_PROJECT!r}"
    x_path = codec.record_path(store, WRITTEN_PROJECT)

    # 1. the fixture project's record, its stored files, and the body in an entry file
    assert x_path.is_file(), f"{x_path} is not a file: {capture} holds no record"
    x_doc = codec.decode_record(WRITTEN_PROJECT, x_path.read_bytes()).thaw()
    files = stored_files(codec, store / WRITTEN_PROJECT)
    entry = next(
        (
            sf
            for sf in files
            if sf.form == codec.FILE_LINES and any(WRITTEN_BODY in strings(codec.thaw_value(line.doc)) for line in sf.lines)
        ),
        None,
    )
    assert entry is not None, f"{capture}: no entry file under {store / WRITTEN_PROJECT} holds a string equal to WRITTEN_BODY"
    # 2. a stored key order that is not sorted, in the manifest or a stored file
    docs = [x_doc] + [d for sf in files for d in stored_docs(codec, sf)]
    assert any(list(o) != sorted(o) for d in docs for o in objects(d)), (
        f"{capture}: neither {x_path} nor its stored files hold an object with unsorted keys"
    )
    # 3. one form for the e-acute in the entry file
    b_e = entry.data
    if E_ACUTE_ESCAPED in b_e and E_ACUTE_RAW not in b_e:
        print(f"written store: the running unit escapes non-ASCII text in {entry.relpath} ({E_ACUTE_ESCAPED!r})")
    elif E_ACUTE_RAW in b_e and E_ACUTE_ESCAPED not in b_e:
        print(f"written store: the running unit writes non-ASCII text raw in {entry.relpath} ({E_ACUTE_RAW!r})")
    else:
        raise AssertionError(f"{entry.location}: {capture} holds the e-acute in neither form alone, or in both")
    # 4. the inbox and a log with a whole line
    inbox, log = codec.inbox_path(store), codec.log_path(store)
    assert inbox.is_file(), f"{inbox} is not a file: {capture} holds no inbox"
    assert log.is_file(), f"{log} is not a file: {capture} holds no lifecycle log"
    q = codec.decode_inbox(inbox.read_bytes())
    unparsed = [line.n for line in q.lines if line.doc is None]
    assert not unparsed, f"{inbox}: {capture} holds inbox lines {unparsed} that do not parse"
    assert any(WRITTEN_TITLE in strings(codec.thaw_value(line.doc)) for line in q.lines), (
        f"{inbox}: {capture} holds no inbox line with WRITTEN_TITLE"
    )
    assert codec.split_log(log.read_bytes())[0], f"{log}: {capture} holds no whole log line"
    # 5. the node's LF-only form
    with_cr = [rel for rel, data in snap0.items() if b"\r" in data]
    assert not with_cr, f"{capture} holds a CR byte in {with_cr}"
    assert WRITTEN_PROJECT in project_names(codec, store), f"{capture}: {WRITTEN_PROJECT!r} is not listed as a project"

    failures, _count, _unsorted, _unparsed = round_trip(codec, store)
    failures += stored_round_trip(codec, files)

    assert not failures, "\n".join(failures)
    assert snapshot(store) == snap0, "the codec wrote under the written store"
