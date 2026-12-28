"""S-930 in process over the stored copies: the acceptance copy and written_store round-trip byte for byte.

The rebuilt mu_spec.codec runs directly over a working copy of the staged acceptance store and over
written_store. Both are POSIX-written; records and stored documents are compared to their bytes with
each b'\\n' written as the host newline, and each encoded line to its raw bytes followed by the host
newline (line_end of every line file is os.linesep encoded, S-930#28), so the checks judge the same
claim on every host. Nothing here launches a unit; the codec is imported inside each test.
"""

import json
import os
import shutil
from collections.abc import Mapping
from pathlib import Path

import pytest

LE = os.linesep.encode("ascii")


def host(data: bytes) -> bytes:
    return data.replace(b"\n", LE)


def walk(value):
    yield value
    if isinstance(value, Mapping):
        for v in value.values():
            yield from walk(v)
    elif isinstance(value, (tuple, list)):
        for v in value:
            yield from walk(v)


def is_plain(value) -> bool:
    return not any(isinstance(v, (Mapping, tuple)) and not isinstance(v, dict) for v in walk(value))


def frozen_faults(value, where: str) -> list[str]:
    faults = []
    for v in walk(value):
        if isinstance(v, (dict, list)):
            faults.append(f"{where}: a {type(v).__name__} is held mutable")
        elif isinstance(v, Mapping):
            try:
                v["__new__"] = 1  # type: ignore[index]
            except TypeError:
                pass
            else:
                faults.append(f"{where}: a mapping accepted a new key")
    return faults


def whole_pieces(data: bytes) -> list[bytes]:
    """The terminated pieces of a line file, each with its b'\\n' and one b'\\r' before it removed."""
    pieces = data.split(b"\n")[:-1]
    return [p[:-1] if p.endswith(b"\r") else p for p in pieces]


def kept_match(lines, data: bytes) -> bool:
    """Every non-empty terminated piece is held as a line, in stored order, its raw bytes unchanged."""
    want = [p for p in whole_pieces(data) if p]
    got = [ln.raw for ln in lines if ln.raw][: len(want)]
    return got == want


@pytest.fixture(scope="module")
def store(acceptance_inputs, tmp_path_factory) -> Path:
    work = tmp_path_factory.mktemp("s930_copy") / "work"
    shutil.copytree(Path(acceptance_inputs.staged_store) / "projects", work)
    return work


def project_dirs(codec, store: Path) -> list[Path]:
    return sorted(p for p in store.iterdir() if p.is_dir() and codec.record_path(store, p.name).is_file())


def files_of(project: Path) -> list[tuple[str, Path]]:
    return [(p.relative_to(project).as_posix(), p) for p in sorted(project.rglob("*")) if p.is_file()]


def check_records(codec, store: Path) -> list[str]:
    failures = []
    dirs = project_dirs(codec, store)
    assert dirs, f"{store} holds no project"
    for d in dirs:
        path = codec.record_path(store, d.name)
        b = path.read_bytes()
        want = host(b)
        r = codec.decode_record(d.name, b)
        if codec.encode_record(r) != want:
            failures.append(f"{path}: encode_record(decode_record(name, b))")
        t = r.thaw()
        if not is_plain(t):
            failures.append(f"{path}: thaw() is not plain")
        if codec.encode_record(codec.ProjectRecord.from_doc(d.name, t)) != want:
            failures.append(f"{path}: encode_record(from_doc(name, thaw()))")
        direct = codec.ProjectRecord(d.name, t)
        if direct.doc is not t or codec.encode_record(direct) != want:
            failures.append(f"{path}: encode_record(ProjectRecord(name, thaw()))")
    return failures


def check_inbox(codec, store: Path) -> list[str]:
    failures = []
    inbox = codec.inbox_path(store)
    assert inbox.is_file(), f"{inbox} is not a file"
    b = inbox.read_bytes()
    q = codec.decode_inbox(b)
    if q.data != b:
        failures.append(f"{inbox}: decode_inbox(b).data != b")
    if not kept_match(q.lines, b):
        failures.append(f"{inbox}: the held lines are not the stored lines in order")
    parsed = [ln for ln in q.lines if ln.doc is not None]
    assert parsed, f"{inbox}: no line parses"
    for ln in parsed:
        if codec.encode_inbox_line(ln.doc) != ln.raw + LE:
            failures.append(f"{inbox} line {ln.n}: encode_inbox_line(doc)")
        plain = codec.thaw_value(ln.doc)
        if not is_plain(plain) or codec.encode_inbox_line(plain) != ln.raw + LE:
            failures.append(f"{inbox} line {ln.n}: encode_inbox_line(thaw_value(doc))")
    return failures


def test_records_round_trip(acceptance_inputs, store):
    """S-930#1: every project record re-encodes from decode_record, from_doc and direct construction."""
    from mu_spec import codec

    failures = check_records(codec, store)
    assert not failures, "\n".join(failures)


def test_inbox_round_trip(acceptance_inputs, store):
    """S-930#2 (and the inbox lines of S-930#1): data kept; each parsed line re-encodes, frozen and thawed."""
    from mu_spec import codec

    failures = check_inbox(codec, store)
    assert not failures, "\n".join(failures[:50])


def test_log_lines_round_trip(acceptance_inputs, store):
    """S-930#3, S-930#15 (and the log lines of S-930#1): every whole line re-encodes; LOG_FIELDS order, 'at' a number."""
    from mu_spec import codec

    log = codec.log_path(store)
    assert log.is_file(), f"{log} is not a file"
    lines, _tail = codec.split_log(log.read_bytes())
    assert lines, f"{log} holds no whole line"
    assert list(lines) == whole_pieces(log.read_bytes())[: len(lines)]
    failures = []
    for i, line in enumerate(lines, 1):
        d = codec.decode_log_line(line)
        if codec.encode_log_line(d) != line + LE:
            failures.append(f"{log} line {i}: encode_log_line(decode_log_line(line))")
        plain = codec.thaw_value(d.doc)
        if codec.encode_log_line(codec.LogRecord(plain)) != line + LE:
            failures.append(f"{log} line {i}: encode_log_line(LogRecord(thaw_value(doc)))")
        if list(d.doc) != list(codec.LOG_FIELDS):
            failures.append(f"{log} line {i}: keys {list(d.doc)}")
        at = d.doc.get("at")
        if not isinstance(at, (int, float)) or isinstance(at, bool):
            failures.append(f"{log} line {i}: 'at' is {at!r}")
        if d.kind not in codec.EVENT_KINDS or d.kind != d.doc["kind"]:
            failures.append(f"{log} line {i}: kind {d.kind!r}")
        if d.seq != d.doc.get("seq") or d.project != d.doc.get("project"):
            failures.append(f"{log} line {i}: seq or project not read from the doc")
    assert not failures, "\n".join(failures[:50])


def test_written_store_records_and_inbox(written_store):
    """S-930#4: items 1 and 2 hold over written_store."""
    from mu_spec import codec

    store = Path(written_store)
    failures = check_records(codec, store) + check_inbox(codec, store)
    assert not failures, "\n".join(failures[:50])


def test_stored_forms_over_copy(acceptance_inputs, store):
    """S-930#5: every file of a project directory is held by stored_form unless it is the manifest, a log or a temp name."""
    from mu_spec import codec

    failures = []
    for d in project_dirs(codec, store):
        manifest = codec.record_path(store, d.name).relative_to(d).as_posix()
        excluded = {manifest, "manifest.pending.json", *codec.PROJECT_LOGS, codec.KEY_LOG_NAME}
        held = 0
        for rel, path in files_of(d):
            form = codec.stored_form(rel)
            if rel in excluded:
                if form is not None:
                    failures.append(f"{path}: stored_form({rel!r}) is {form!r}, not None")
                continue
            if form not in codec.FILE_FORMS:
                failures.append(f"{path}: stored_form({rel!r}) is {form!r}: a file the running unit keeps is not held")
                continue
            held += 1
            t = codec.temp_path(path).relative_to(d).as_posix()
            if codec.stored_form(t) is not None:
                failures.append(f"{path}: its temp name {t!r} is held")
            if form == codec.FILE_LINES:
                for piece in whole_pieces(path.read_bytes()):
                    if piece and not (isinstance(json.loads(piece), dict) and "id" in json.loads(piece)):
                        failures.append(f"{path}: held as FILE_LINES but a line has no 'id'")
                        break
        if (d / codec.PROPOSAL_NAME).is_file() and codec.stored_form(codec.PROPOSAL_NAME) != codec.FILE_DOC:
            failures.append(f"{d}: the proposal state is not FILE_DOC")
        assert held, f"{d}: no stored file is held"
    assert not failures, "\n".join(failures)


def test_stored_files_round_trip(acceptance_inputs, store):
    """S-930#6: every stored file's data round-trips; FILE_DOC and FILE_LINES re-encode from frozen and thawed."""
    from mu_spec import codec

    failures = []
    count = 0
    for d in project_dirs(codec, store):
        for rel, path in files_of(d):
            if codec.stored_form(rel) is None:
                continue
            count += 1
            b = path.read_bytes()
            sf = codec.decode_stored_file(rel, str(path), b)
            if sf.data != b or sf.relpath != rel or sf.form != codec.stored_form(rel) or sf.location != str(path):
                failures.append(f"{path}: data, relpath, form or location not kept")
                continue
            if sf.form == codec.FILE_LINES:
                if sf.doc is not None or sf.detail is not None or not kept_match(sf.lines, b):
                    failures.append(f"{path}: the held lines are not the stored lines")
                ns = [ln.n for ln in sf.lines]
                if ns != sorted(set(ns)):
                    failures.append(f"{path}: line numbers {ns[:10]} are not increasing")
                if any(ln.doc is None for ln in sf.lines):
                    failures.append(f"{path}: a stored line does not parse")
                    continue
                frozen = [ln.doc for ln in sf.lines]
                thawed = [codec.thaw_value(ln.doc) for ln in sf.lines]
            else:
                if sf.lines != () or sf.doc is None:
                    failures.append(f"{path}: FILE_DOC not held as one parsed document")
                    continue
                frozen, thawed = sf.doc, codec.thaw_value(sf.doc)
            for label, content in (("frozen", frozen), ("thawed", thawed)):
                if codec.encode_stored_file(rel, content) != host(b):
                    failures.append(f"{path}: encode_stored_file from the {label} content")
    assert count, "no stored file in the acceptance copy"
    assert not failures, "\n".join(failures[:50])


def test_project_logs_round_trip(acceptance_inputs, store):
    """S-930#9: every cut log, Ship log and key log round-trips from the frozen and thawed form."""
    from mu_spec import codec

    failures = []
    seen = {name: 0 for name in (*codec.PROJECT_LOGS, codec.KEY_LOG_NAME)}
    for d in project_dirs(codec, store):
        for name in seen:
            path = d / name
            if not path.is_file():
                continue
            seen[name] += 1
            enc = codec.encode_key_line if name == codec.KEY_LOG_NAME else codec.encode_project_line
            b = path.read_bytes()
            log = codec.decode_project_log(str(path), b)
            if log.data != b or log.location != str(path):
                failures.append(f"{path}: data or location not kept")
            if not kept_match(log.lines, b):
                failures.append(f"{path}: the held lines are not the stored lines in order")
            ns = [ln.n for ln in log.lines]
            if ns != sorted(set(ns)):
                failures.append(f"{path}: line numbers {ns[:10]} are not increasing")
            for ln in log.lines:
                if ln.doc is None:
                    failures.append(f"{path} line {ln.n}: does not parse ({ln.detail})")
                    continue
                if enc(ln.doc) != ln.raw + LE or enc(codec.thaw_value(ln.doc)) != ln.raw + LE:
                    failures.append(f"{path} line {ln.n}: {enc.__name__} does not give raw + line end")
                failures += frozen_faults(ln.doc, f"{path} line {ln.n}")
            grown = codec.with_lines(log, str(path), [], encode=enc)
            if grown != log:
                failures.append(f"{path}: with_lines(log, loc, []) differs from log")
    assert all(seen.values()), f"the acceptance copy lacks a log kind: {seen}"
    assert not failures, "\n".join(failures[:50])


def test_copy_docs_frozen(acceptance_inputs, store):
    """S-930#24: every doc decoded from the acceptance copy refuses change at every depth."""
    from mu_spec import codec

    faults = []
    for d in project_dirs(codec, store):
        r = codec.decode_record(d.name, codec.record_path(store, d.name).read_bytes())
        faults += frozen_faults(r.doc, str(d))
        for rel, path in files_of(d):
            if codec.stored_form(rel) is not None:
                sf = codec.decode_stored_file(rel, str(path), path.read_bytes())
                for value in (sf.doc, *(ln.doc for ln in sf.lines)):
                    faults += frozen_faults(value, str(path))
    for ln in codec.decode_inbox(codec.inbox_path(store).read_bytes()).lines:
        faults += frozen_faults(ln.doc, f"inbox line {ln.n}")
    for ln in codec.decode_issues(codec.issues_path(store).read_bytes()).lines:
        faults += frozen_faults(ln.doc, f"issue line {ln.n}")
    lines, _ = codec.split_log(codec.log_path(store).read_bytes())
    for i, line in enumerate(lines, 1):
        faults += frozen_faults(codec.decode_log_line(line).doc, f"log line {i}")
    assert not faults, "\n".join(faults[:50])


def test_stored_line_file_never_splits_on_unicode_separators(acceptance_inputs, store):
    """S-930#16: a FILE_LINES file holding U+0085, U+2028, U+2029 raw keeps each line whole."""
    from mu_spec import codec

    rel = next((rel for d in project_dirs(codec, store) for rel, _ in files_of(d)
                if codec.stored_form(rel) == codec.FILE_LINES), None)
    assert rel is not None, "the acceptance copy holds no FILE_LINES file"
    doc = {"id": "B-01", "title": "a\x85b c d"}
    raw = json.dumps(doc, ensure_ascii=False).encode("utf-8")
    sf = codec.decode_stored_file(rel, "loc", raw + b"\n" + raw + b"\r\n")
    assert len(sf.lines) == 2 and all(ln.raw == raw for ln in sf.lines)
    assert codec.thaw_value(sf.lines[0].doc) == doc
    assert codec.encode_stored_file(rel, [doc, doc]) == (raw + LE) * 2
    assert codec.encode_stored_file(rel, []) == b""


def test_issue_log_round_trip(acceptance_inputs, store):
    """S-930#30: decode_issues(b).data == b; each parsed line re-encodes to raw + line end from doc and thawed doc."""
    from mu_spec import codec

    path = codec.issues_path(store)
    assert path.is_file(), f"{path} is not a file"
    b = path.read_bytes()
    log = codec.decode_issues(b)
    assert log.data == b
    assert kept_match(log.lines, b), "the held lines are not the stored lines in order"
    parsed = [ln for ln in log.lines if ln.doc is not None]
    assert parsed, f"{path}: no line parses"
    failures = []
    for ln in parsed:
        if codec.encode_issue_line(ln.doc) != ln.raw + LE:
            failures.append(f"{path} line {ln.n}: encode_issue_line(doc)")
        if codec.encode_issue_line(codec.thaw_value(ln.doc)) != ln.raw + LE:
            failures.append(f"{path} line {ln.n}: encode_issue_line(thaw_value(doc))")
    assert not failures, "\n".join(failures[:50])


def test_issue_ids_over_copy(acceptance_inputs, store):
    """S-930#31: issue_ids are the distinct identifiers in first-seen order; next_issue_id one past their count."""
    from mu_spec import codec

    b = codec.issues_path(store).read_bytes()
    want: list[str] = []
    for piece in whole_pieces(b):
        if not piece:
            continue
        doc = json.loads(piece)
        iid = doc.get(codec.ISSUE_ID_KEY) if isinstance(doc, dict) else None
        if isinstance(iid, str) and iid not in want:
            want.append(iid)
    assert want, "the acceptance copy's issue log names no identifier"
    log = codec.decode_issues(b)
    assert codec.issue_ids(log) == tuple(want)
    assert codec.next_issue_id(log) == f"iss-{len(want) + 1:04d}"
