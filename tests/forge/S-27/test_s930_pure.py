"""S-930: mu_spec.codec on fixed fixtures (no environment, no unit started, no acceptance copy).

Every encoded line ends in the host newline: the entry's line-end rule makes each 'followed by
b'\\n'' line_end(kind), and line_end(kind) is os.linesep encoded for every kind (S-930#28). Records
and stored documents carry the host newline for each '\\n' of their text. The module under test is
imported inside each test, so its absence fails only the tests that need it.
"""

import ast
import dataclasses
import datetime
import json
import os
import pathlib
import shutil
import subprocess
import sys
import types
from collections.abc import Mapping

import pytest

LE = os.linesep.encode("ascii")
AT = datetime.datetime(2026, 12, 28, 12, 30, 15, 123456, tzinfo=datetime.timezone.utc)
FACTS_SPLITTERS = "a\x85b c d\ne"
LOC = "some/dir/log.jsonl"

# the four ends a held file can have before an append (S-930#11)
B_CASES = {
    "empty": b"",
    "ends-lf": b'{"a": 1}\n',
    "ends-lf-lf": b'{"a": 1}\n\n',
    "torn": b'{"a": 1}\n{"b": tor',
}
DOCS = [{"x": 1, "y": "é", "b": None}, {"z": [1, {"w": True}], "a": "q\"\\"}]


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


def assert_frozen(value, where: str) -> None:
    """Every mapping at every depth refuses item assignment and deletion; no dict or list anywhere."""
    for v in walk(value):
        assert not isinstance(v, (dict, list)), f"{where}: a {type(v).__name__} is held mutable: {v!r}"
        if isinstance(v, Mapping):
            with pytest.raises(TypeError):
                v["__new__"] = 1  # type: ignore[index]
            for k in list(v)[:1]:
                with pytest.raises(TypeError):
                    del v[k]  # type: ignore[attr-defined]


def is_plain(value) -> bool:
    return not any(isinstance(v, (Mapping, tuple)) and not isinstance(v, dict) for v in walk(value))


# ---------------------------------------------------------------- record and paths


RECORD_OBJ = {"b": {"c": [1, {"d": [2, 3]}, [], {}], "a": "x é  "}, "a": 1.5, "e": 100000.0, "n": None, "t": True}


def record_bytes() -> bytes:
    return json.dumps(RECORD_OBJ, indent=2, separators=(",", ": "), ensure_ascii=True).encode("utf-8")


def test_numbers_keep_stored_digits():
    """S-930#24: a decoded doc re-encodes unchanged, its numbers keeping their stored digits (Form)."""
    from mu_spec import codec

    text = record_bytes().decode("utf-8")
    text = text.replace('"a": 1.5', '"a": 1.50').replace('"e": 100000.0', '"e": 1e5')
    assert '"a": 1.50' in text and '"e": 1e5' in text
    b = host(text.encode("utf-8"))
    r = codec.decode_record("p", b)
    assert codec.encode_record(r) == b
    assert codec.encode_record(codec.ProjectRecord.from_doc("p", r.thaw())) == b
    raw = b'{"n": 1.50, "m": 1e5, "k": 12345678901234567890}'
    log = codec.decode_project_log(LOC, raw + b"\n")
    assert codec.encode_project_line(log.lines[0].doc) == raw + LE


def test_record_round_trip_three_ways():
    """S-930#1: encode_record over decode_record, from_doc of the thawed doc and direct construction give the bytes."""
    from mu_spec import codec

    b = host(record_bytes())
    r = codec.decode_record("p", b)
    assert codec.encode_record(r) == b
    t = r.thaw()
    assert codec.encode_record(codec.ProjectRecord.from_doc("p", t)) == b
    direct = codec.ProjectRecord("p", t)
    assert direct.doc is t
    assert codec.encode_record(direct) == b
    # the POSIX-written form decodes to the same record
    assert codec.encode_record(codec.decode_record("p", record_bytes())) == b


def test_decoded_docs_frozen_at_every_depth_and_reencode():
    """S-930#24: every decoded doc refuses change at every depth and re-encodes unchanged."""
    from mu_spec import codec

    b = host(record_bytes())
    r = codec.decode_record("p", b)
    assert_frozen(r.doc, "decode_record")
    assert codec.encode_record(r) == b
    fd = codec.ProjectRecord.from_doc("p", json.loads(record_bytes()))
    assert_frozen(fd.doc, "from_doc")

    rec = codec.with_seq(codec.new_log_record(codec.MUTATION_KIND, "p", ["S-1", {"k": [1]}], {"f": {"g": [1, 2]}}, AT), 3)
    line = codec.encode_log_line(rec)
    d = codec.decode_log_line(line[: -len(LE)])
    assert_frozen(d.doc, "decode_log_line")
    assert codec.encode_log_line(d) == line

    pl = codec.encode_project_line({"a": {"b": [1, {"c": 2}]}})
    log = codec.decode_project_log(LOC, pl)
    assert_frozen(log.lines[0].doc, "decode_project_log")
    assert codec.encode_project_line(log.lines[0].doc) == pl
    grown = codec.with_lines(log, LOC, [{"q": [{"r": 1}]}])
    for line_ in grown.lines:
        assert_frozen(line_.doc, "with_lines")

    il = codec.encode_inbox_line({"id": "m", "s": {"t": [1, {"u": 2}]}})
    inbox = codec.decode_inbox(il)
    assert_frozen(inbox.lines[0].doc, "decode_inbox")
    assert codec.encode_inbox_line(inbox.lines[0].doc) == il
    for line_ in codec.with_inbox_lines(inbox, [{"v": [{"w": 1}]}]).lines:
        assert_frozen(line_.doc, "with_inbox_lines")

    isl = codec.encode_issue_line({codec.ISSUE_ID_KEY: "iss-0001", "x": {"y": [1, {"z": 2}]}})
    issues = codec.decode_issues(isl)
    assert_frozen(issues.lines[0].doc, "decode_issues")
    assert codec.encode_issue_line(issues.lines[0].doc) == isl
    for line_ in codec.with_issue_lines(issues, [{codec.ISSUE_ID_KEY: "iss-0002", "v": [{"w": 1}]}]).lines:
        assert_frozen(line_.doc, "with_issue_lines")

    content = {"status": "pending", "proposal": {"x": ["B-01", "B-02"]}, "at": 1.5}
    sb = codec.encode_stored_file(codec.PROPOSAL_NAME, content)
    sf = codec.decode_stored_file(codec.PROPOSAL_NAME, "loc", sb)
    assert_frozen(sf.doc, "decode_stored_file")
    assert codec.encode_stored_file(codec.PROPOSAL_NAME, sf.doc) == sb


def test_thaw_is_independent():
    """S-930#25: thaw and thaw_value give deep mutable copies independent of the frozen doc and of each other."""
    from mu_spec import codec

    r = codec.decode_record("p", record_bytes())
    t1 = r.thaw()
    assert isinstance(t1, dict) and is_plain(t1)
    assert isinstance(t1["b"]["c"], list)
    t1["b"]["c"].append(9)
    t1["b"]["c"][1]["d"].append(4)
    t1["new"] = 1
    t2 = r.thaw()
    assert "new" not in t2 and t2["b"]["c"] == [1, {"d": [2, 3]}, [], {}]
    assert t2 is not t1 and t2["b"] is not t1["b"]
    assert "new" not in r.doc and len(r.doc["b"]["c"]) == 4

    src = {"a": [1, {"b": 2}]}
    frozen = codec.freeze(src)
    src["a"][1]["b"] = 3
    src["c"] = 1
    assert frozen["a"][1]["b"] == 2 and "c" not in frozen, "freeze shares the dict it was given"
    plain = codec.thaw_value(frozen)
    plain["a"][1]["b"] = 5
    assert frozen["a"][1]["b"] == 2
    assert codec.thaw_value(frozen) is not plain


def test_freeze_and_thaw_value_forms():
    """S-930#24: freeze gives FrozenDoc and tuples in key order; thaw_value gives dicts and lists back."""
    from mu_spec import codec

    v = {"z": [1, (2, {"y": 1, "a": 2})], "a": None}
    f = codec.freeze(v)
    assert isinstance(f, types.MappingProxyType)
    assert list(f) == ["z", "a"]
    assert isinstance(f["z"], tuple) and isinstance(f["z"][1], tuple)
    assert list(f["z"][1][1]) == ["y", "a"]
    t = codec.thaw_value(f)
    assert t == {"z": [1, [2, {"y": 1, "a": 2}]], "a": None}
    assert type(t) is dict and type(t["z"]) is list and type(t["z"][1]) is list
    assert codec.freeze(3) == 3 and codec.freeze("s") == "s"


def test_direct_construction_keeps_doc():
    """S-930#20: ProjectRecord(name, doc) and LogRecord(doc) keep doc, the same object, unfrozen."""
    from mu_spec import codec

    d = {"b": 1, "a": [1, 2]}
    r = codec.ProjectRecord("p", d)
    assert r.doc is d
    assert isinstance(r.doc["a"], list)
    assert len(r.logs) == 0 and r.keys is None and len(r.files) == 0
    assert r.logs == codec.EMPTY_LOGS and r.files == codec.EMPTY_FILES
    ld = {"seq": 1, "at": 1.0, "project": None, "kind": codec.MUTATION_KIND, "refs": [], "facts": {}}
    lr = codec.LogRecord(ld)
    assert lr.doc is ld
    assert lr.seq == 1 and lr.kind == codec.MUTATION_KIND and lr.project is None


def test_from_doc_orders_files_and_refuses_assignment():
    """S-930#21: from_doc keys files in sorted() order and logs in PROJECT_LOGS order, read-only, doc frozen."""
    from mu_spec import codec

    def sf(rel):
        return codec.StoredFile(rel, codec.FILE_LINES, "loc/" + rel, b"", None, None, ())

    names = ["b/x.jsonl", "a.jsonl", "B.json", "_u.jsonl"]
    files = {n: sf(n) for n in names}
    cut = codec.ProjectLog("cut", ())
    ship = codec.ProjectLog("ship", ())
    keys = codec.ProjectLog("keys", ())
    r = codec.ProjectRecord.from_doc("p", {"k": [1, {"m": 2}]}, logs={codec.SHIP_LOG_NAME: ship, codec.CUT_LOG_NAME: cut},
                                     keys=keys, files=files)
    assert list(r.files) == sorted(names)
    assert all(r.files[n] is files[n] for n in names)
    assert list(r.logs) == [codec.CUT_LOG_NAME, codec.SHIP_LOG_NAME]
    assert r.logs[codec.CUT_LOG_NAME] is cut and r.keys is keys
    with pytest.raises(TypeError):
        r.files["z"] = sf("z")  # type: ignore[index]
    with pytest.raises(TypeError):
        r.logs[codec.CUT_LOG_NAME] = ship  # type: ignore[index]
    with pytest.raises(TypeError):
        r.doc["k"] = 2  # type: ignore[index]
    assert isinstance(r.doc["k"], tuple)
    with pytest.raises(dataclasses.FrozenInstanceError):
        r.name = "q"  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        r.files = {}  # type: ignore[misc]
    bare = codec.ProjectRecord.from_doc("p", {"k": 1})
    assert bare.logs == codec.EMPTY_LOGS and bare.files == codec.EMPTY_FILES and bare.keys is None
    only_ship = codec.ProjectRecord.from_doc("p", {}, logs={codec.SHIP_LOG_NAME: ship})
    assert list(only_ship.logs) == [codec.SHIP_LOG_NAME]


def test_log_names():
    """S-930#22: KEY_LOG_NAME is 'idempotency.jsonl' and never a PROJECT_LOGS member; PROJECT_LOGS is cut then Ship."""
    from mu_spec import codec

    assert codec.KEY_LOG_NAME == "idempotency.jsonl"
    assert codec.KEY_LOG_NAME not in codec.PROJECT_LOGS
    assert codec.PROJECT_LOGS == (codec.CUT_LOG_NAME, codec.SHIP_LOG_NAME)
    assert codec.CUT_LOG_NAME != codec.SHIP_LOG_NAME


NAMES = ["plain", ".odd.tmp", "with space", "S-41", "é-proj", ".hidden", "manifest"]


def test_project_name_of_inverts_record_path(tmp_path):
    """S-930#26: project_name_of inverts record_path; None for temp, inbox and issue-log paths."""
    from mu_spec import codec

    d = tmp_path / "store"
    for p in NAMES:
        rp = codec.record_path(d, p)
        assert codec.project_name_of(rp) == p
        assert codec.project_name_of(codec.temp_path(rp)) is None
        assert codec.temp_path(rp) == rp.with_name(codec.TEMP_PREFIX + rp.name + codec.TEMP_SUFFIX)
    for path in (codec.inbox_path(d), codec.issues_path(d), codec.log_path(d)):
        assert codec.project_name_of(path) is None, path
        assert codec.project_name_of(codec.temp_path(path)) is None, path


def test_issues_path_is_never_a_project(tmp_path):
    """S-930#37: project_name_of(issues_path(d)) is None; issues_path is d / 'issues.jsonl'."""
    from mu_spec import codec

    for d in (tmp_path / "store", tmp_path / "issues.jsonl", tmp_path):
        assert codec.ISSUES_NAME == "issues.jsonl"
        assert codec.issues_path(d) == d / "issues.jsonl"
        assert codec.project_name_of(codec.issues_path(d)) is None


# ---------------------------------------------------------------- stored forms


def test_stored_form_none_for_files_not_held(tmp_path):
    """S-930#5: None for the manifest, PROJECT_LOGS members, KEY_LOG_NAME, 'manifest.pending.json', temp names."""
    from mu_spec import codec

    assert codec.FILE_DOC == "doc" and codec.FILE_LINES == "lines"
    assert codec.FILE_FORMS == (codec.FILE_DOC, codec.FILE_LINES)
    assert codec.PROPOSAL_NAME == "proposal.json"
    assert codec.stored_form(codec.PROPOSAL_NAME) == codec.FILE_DOC
    manifest = codec.record_path(tmp_path, "p").name
    for rel in (manifest, "manifest.pending.json", *codec.PROJECT_LOGS, codec.KEY_LOG_NAME):
        assert codec.stored_form(rel) is None, rel
    proj = tmp_path / "p"
    for rel in (codec.PROPOSAL_NAME, manifest, "manifest.pending.json", "x/y.jsonl", "spec.jsonl"):
        t = codec.temp_path(proj / rel).relative_to(proj).as_posix()
        assert codec.stored_form(t) is None, t
    assert codec.stored_form(".anything.tmp") is None


def test_stored_file_value_error():
    """S-930#8: decode_stored_file and encode_stored_file raise ValueError for paths stored_form does not hold."""
    from mu_spec import codec

    bad = ["manifest.pending.json", codec.KEY_LOG_NAME, *codec.PROJECT_LOGS, "." + codec.PROPOSAL_NAME + ".tmp"]
    for rel in bad:
        assert codec.stored_form(rel) is None
        with pytest.raises(ValueError):
            codec.decode_stored_file(rel, "loc", b"{}")
        with pytest.raises(ValueError):
            codec.encode_stored_file(rel, {})


def test_proposal_doc_round_trip():
    """S-930#6: a FILE_DOC file decodes keeping data and re-encodes from the frozen and thawed doc; unparsed held."""
    from mu_spec import codec

    content = {"status": "pending", "proposal": {"y": ["B-02"], "x": ["B-01"]}, "note": "é → x", "at": 1798492286.4928653}
    want = host(json.dumps(content, indent=2, ensure_ascii=False).encode("utf-8"))
    assert codec.encode_stored_file(codec.PROPOSAL_NAME, content) == want
    sf = codec.decode_stored_file(codec.PROPOSAL_NAME, "loc", want)
    assert sf.data == want and sf.form == codec.FILE_DOC and sf.lines == () and sf.detail is None
    assert sf.relpath == codec.PROPOSAL_NAME and sf.location == "loc"
    assert list(sf.doc) == list(content) and list(sf.doc["proposal"]) == ["y", "x"]
    assert codec.encode_stored_file(codec.PROPOSAL_NAME, sf.doc) == want
    assert codec.encode_stored_file(codec.PROPOSAL_NAME, codec.thaw_value(sf.doc)) == want
    broken = codec.decode_stored_file(codec.PROPOSAL_NAME, "loc", b"{bad")
    assert broken.doc is None and broken.data == b"{bad"
    try:
        json.loads("{bad")
    except ValueError as e:
        assert broken.detail == str(e)


# ---------------------------------------------------------------- line files


def test_u2028_line_is_one_project_line():
    """S-930#10: a line holding U+2028 raw is one ProjectLine."""
    from mu_spec import codec

    raw = '{"a": "x y\x85z w"}'.encode()
    log = codec.decode_project_log(LOC, raw + b"\n")
    assert len(log.lines) == 1
    line = log.lines[0]
    assert isinstance(line, codec.ProjectLine)
    assert line.raw == raw and line.doc["a"] == "x y\x85z w" and line.detail is None
    assert log.data == raw + b"\n" and log.location == LOC
    crlf = codec.decode_project_log(LOC, raw + b"\r\n")
    assert len(crlf.lines) == 1 and crlf.lines[0].raw == raw


LINE_KINDS = {
    "project": ("decode_project_log", "with_lines", "encode_project_line"),
    "inbox": ("decode_inbox", "with_inbox_lines", "encode_inbox_line"),
    "issues": ("decode_issues", "with_issue_lines", "encode_issue_line"),
}


def _grow(codec, kind, held, docs):
    dec, grow, enc = (getattr(codec, n) for n in LINE_KINDS[kind])
    if kind == "project":
        return grow(held, LOC, docs), (lambda data: dec(LOC, data)), enc
    return grow(held, docs), dec, enc


@pytest.mark.parametrize("kind", list(LINE_KINDS))
@pytest.mark.parametrize("case", list(B_CASES))
def test_with_lines_equal_decoding_grown_file(kind, case):
    """S-930#11: with_lines, with_inbox_lines and with_issue_lines equal decoding the grown file, for each end of B."""
    from mu_spec import codec

    dec_name, _, enc_name = LINE_KINDS[kind]
    enc = getattr(codec, enc_name)

    def dec(data):
        return codec.decode_project_log(LOC, data) if kind == "project" else getattr(codec, dec_name)(data)

    b = B_CASES[case]
    docs = DOCS
    if kind == "issues":
        docs = [dict(d, **{codec.ISSUE_ID_KEY: f"iss-000{i + 1}"}) for i, d in enumerate(DOCS)]
    held = dec(b)
    assert held.data == b
    grown_bytes = b + b"".join(enc(d) for d in docs)
    got, _, _ = _grow(codec, kind, held, docs)
    want = dec(grown_bytes)
    assert got == want
    assert got.data == grown_bytes
    assert got is not held and held.data == b, "the held file was changed by the append"
    if case == "torn":
        # the torn piece and the first appended line read as one piece, which does not parse
        joined = [ln for ln in got.lines if ln.raw.startswith(b'{"b": tor')]
        assert len(joined) == 1 and joined[0].doc is None and joined[0].detail
        assert sum(1 for ln in got.lines if ln.doc is not None) == 2  # {"a": 1} and the second doc
    else:
        parsed = [codec.thaw_value(ln.doc) for ln in got.lines if ln.doc is not None]
        assert parsed[-len(docs):] == docs
    if case == "empty":
        none_got, _, _ = _grow(codec, kind, None, docs)
        assert none_got == want


@pytest.mark.parametrize("case", list(B_CASES))
def test_with_lines_key_log(case):
    """S-930#12: with_lines(log, loc, docs, encode=encode_key_line) equals decoding the grown key log."""
    from mu_spec import codec

    docs = [{"key": "k1", "tool": "raise_issue", "result": {"id": "iss-0001"}}, {"key": "S-4:T", "x": "é"}]
    b = B_CASES[case]
    held = codec.decode_project_log(LOC, b)
    grown_bytes = b + b"".join(codec.encode_key_line(d) for d in docs)
    got = codec.with_lines(held, LOC, docs, encode=codec.encode_key_line)
    assert got == codec.decode_project_log(LOC, grown_bytes)
    assert got.data == grown_bytes and held.data == b
    none_got = codec.with_lines(None, LOC, docs, encode=codec.encode_key_line)
    assert none_got == codec.decode_project_log(LOC, b"".join(codec.encode_key_line(d) for d in docs))


def test_encode_inbox_line_form():
    """S-930#13: encode_inbox_line is json's default form (', ', ': ', non-ASCII escaped) and the host newline."""
    from mu_spec import codec

    doc = {"type": "initiate", "title": "café → x", "n": [1, 2.5, None, True], "nested": {"b": 1, "a": 'q"\\'}}
    want = json.dumps(doc).encode("ascii") + LE
    assert codec.encode_inbox_line(doc) == want
    assert codec.encode_inbox_line(codec.freeze(doc)) == want
    assert b"\\u00e9" in want and b"\\u2192" in want
    assert codec.encode_inbox_line({"t": "a b\nc"}).count(b"\n") == 1


def test_format_time_float_unquoted():
    """S-930#14: format_time is a float equal to at.timestamp(), encoded as an unquoted JSON number."""
    from mu_spec import codec

    v = codec.format_time(AT)
    assert type(v) is float and v == AT.timestamp()
    rec = codec.new_log_record(codec.MUTATION_KIND, "p", [], {}, AT)
    assert rec.doc["at"] == AT.timestamp() and type(rec.doc["at"]) is float
    line = codec.encode_log_line(codec.with_seq(rec, 1))
    assert type(json.loads(line)["at"]) is float and json.loads(line)["at"] == AT.timestamp()
    assert b'"at": "' not in line and b'"at":"' not in line


def test_new_log_record_fields_order():
    """S-930#15: new_log_record's keys, then LOG_FIELDS order after with_seq; 'at' a number; kind in EVENT_KINDS."""
    from mu_spec import codec

    assert codec.LOG_FIELDS == ("seq", "at", "project", "kind", "refs", "facts")
    assert codec.MUTATION_KIND == "mutation"
    assert isinstance(codec.EVENT_KINDS, frozenset) and codec.MUTATION_KIND in codec.EVENT_KINDS
    for kind in sorted(codec.EVENT_KINDS):
        rec = codec.new_log_record(kind, "p", ["S-1"], {"k": 1}, AT)
        assert list(rec.doc) == ["at", "project", "kind", "refs", "facts"]
        s = codec.with_seq(rec, 4)
        assert list(s.doc) == list(codec.LOG_FIELDS)
        assert s.kind == kind and s.project == "p" and s.seq == 4
        assert isinstance(s.doc["at"], float)
        parsed = json.loads(codec.encode_log_line(s))
        assert list(parsed) == list(codec.LOG_FIELDS) and parsed["kind"] == kind


def test_splitters_in_facts_never_split():
    """S-930#16: U+0085, U+2028, U+2029 and newline in facts never split a line, in any reader."""
    from mu_spec import codec

    rec = codec.with_seq(codec.new_log_record(codec.MUTATION_KIND, "p", [], {"t": FACTS_SPLITTERS}, AT), 1)
    line = codec.encode_log_line(rec)
    assert line.endswith(LE) and line.count(b"\n") == 1
    assert " ".encode() in line and "\x85".encode() in line and " ".encode() in line
    lines, tail = codec.split_log(line + line)
    assert len(lines) == 2 and tail == b""
    assert codec.decode_log_line(lines[0]).doc["facts"]["t"] == FACTS_SPLITTERS
    raw = json.dumps({"t": FACTS_SPLITTERS}, ensure_ascii=False).encode("utf-8")
    for decoded in (codec.decode_project_log(LOC, raw + b"\n"), codec.decode_inbox(raw + b"\n"),
                    codec.decode_issues(raw + b"\n")):
        assert len(decoded.lines) == 1 and decoded.lines[0].doc["t"] == FACTS_SPLITTERS
    for enc in (codec.encode_project_line, codec.encode_key_line, codec.encode_inbox_line, codec.encode_issue_line):
        out = enc({"t": FACTS_SPLITTERS})
        assert out.endswith(LE) and out.count(b"\n") == 1, enc.__name__


def test_split_log_torn_tail():
    """S-930#17: split_log(b'A\\nB\\r\\nC') gives (b'A', b'B') and torn tail b'C'."""
    from mu_spec import codec

    assert codec.split_log(b"A\nB\r\nC") == ((b"A", b"B"), b"C")
    assert codec.split_log(b"") == ((), b"")
    assert codec.split_log(b"A\n") == ((b"A",), b"")


def test_unknown_kind_and_missing_seq():
    """S-930#18: ValueError for an unknown kind and for encoding a record without seq."""
    from mu_spec import codec

    assert "no-such-kind" not in codec.EVENT_KINDS
    with pytest.raises(ValueError):
        codec.new_log_record("no-such-kind", "p", [], {}, AT)
    with pytest.raises(ValueError):
        codec.encode_log_line(codec.new_log_record(codec.MUTATION_KIND, "p", [], {}, AT))


def test_with_seq_copies():
    """S-930#19: with_seq gives a new record; the record given keeps no seq."""
    from mu_spec import codec

    r = codec.new_log_record(codec.MUTATION_KIND, None, [], {"a": 1}, AT)
    s = codec.with_seq(r, 7)
    assert s is not r and s.doc is not r.doc
    assert s.seq == 7 and r.seq is None and "seq" not in r.doc
    t = codec.with_seq(s, 8)
    assert t.seq == 8 and s.seq == 7
    assert s.doc["facts"] == r.doc["facts"] and s.project is None


# ---------------------------------------------------------------- line ends


def test_line_ends():
    """S-930#28: TEXT_MODE_LINE_FILES == LINE_FILES; line_end(k) is os.linesep encoded; ValueError for 'x'."""
    from mu_spec import codec

    assert codec.LINE_FILES == ("project", "key", "inbox", "issues", "log")
    assert codec.TEXT_MODE_LINE_FILES == codec.LINE_FILES
    for k in codec.LINE_FILES:
        assert codec.line_end(k) == os.linesep.encode()
    with pytest.raises(ValueError):
        codec.line_end("x")
    rec = codec.with_seq(codec.new_log_record(codec.MUTATION_KIND, "p", [], {}, AT), 1)
    for out in (codec.encode_project_line({"a": 1}), codec.encode_key_line({"a": 1}),
                codec.encode_inbox_line({"a": 1}), codec.encode_issue_line({"a": 1}), codec.encode_log_line(rec)):
        assert out.endswith(LE) and not out[: -len(LE)].endswith(b"\r")
    # a stored document carries the host newline for each '\n' of its text
    assert codec.encode_stored_file(codec.PROPOSAL_NAME, {"a": [1]}) == host(json.dumps({"a": [1]}, indent=2).encode())


# ---------------------------------------------------------------- issue log


def issue_doc(codec, iid: str, status: str = "open") -> dict:
    return {codec.ISSUE_ID_KEY: iid, "project": "p", "status": status, "claim": "c é"}


def test_next_issue_id_none():
    """S-930#32: next_issue_id(None) == 'iss-0001'; the prefix and digit count."""
    from mu_spec import codec

    assert codec.ISSUE_PREFIX == "iss-" and codec.ISSUE_MIN_DIGITS == 4
    assert codec.next_issue_id(None) == "iss-0001"
    assert codec.next_issue_id(codec.EMPTY_ISSUES) == "iss-0001"
    assert codec.issue_ids(None) == ()
    assert codec.EMPTY_ISSUES == codec.IssueLog(b"", ())


def test_nine_ids_one_twice():
    """S-930#33: 9 distinct identifiers, one of them twice, give issue_ids in first-seen order and 'iss-0010'."""
    from mu_spec import codec

    order = ["iss-0003", "iss-0001", "iss-0002", "iss-0004", "iss-0005", "iss-0006", "iss-0007", "iss-0008", "iss-0009"]
    docs = [issue_doc(codec, i) for i in order]
    docs.insert(5, issue_doc(codec, "iss-0002", "resolved"))
    log = codec.decode_issues(b"".join(codec.encode_issue_line(d) for d in docs))
    assert len(log.lines) == 10
    assert codec.issue_ids(log) == tuple(order)
    assert codec.next_issue_id(log) == "iss-0010"
    assert codec.next_issue_id(codec.with_issue_lines(None, docs)) == "iss-0010"


def test_many_ids_widen_past_min_digits():
    """S-930#34: 9999 distinct identifiers give 'iss-10000'; 99 give 'iss-0100'."""
    from mu_spec import codec

    docs = [issue_doc(codec, f"iss-{i:04d}") for i in range(1, 10000)]
    log = codec.decode_issues(b"".join(codec.encode_issue_line(d) for d in docs))
    assert codec.next_issue_id(log) == "iss-10000"
    assert len(codec.issue_ids(log)) == 9999
    assert codec.next_issue_id(codec.decode_issues(b"".join(codec.encode_issue_line(d) for d in docs[:99]))) == "iss-0100"


def test_with_issue_lines_none():
    """S-930#35: with_issue_lines(None, docs) == decode_issues(b''.join(encode_issue_line(d) for d in docs))."""
    from mu_spec import codec

    docs = [issue_doc(codec, "iss-0001"), issue_doc(codec, "iss-0002"), issue_doc(codec, "iss-0001", "resolved")]
    joined = b"".join(codec.encode_issue_line(d) for d in docs)
    got = codec.with_issue_lines(None, docs)
    assert got == codec.decode_issues(joined)
    assert got.data == joined and len(got.lines) == 3
    assert isinstance(got, codec.IssueLog) and all(isinstance(ln, codec.InboxLine) for ln in got.lines)
    assert [codec.thaw_value(ln.doc) for ln in got.lines] == docs


def test_issue_line_doc_refuses_assignment():
    """S-930#36: a doc in an IssueLog line refuses assignment."""
    from mu_spec import codec

    log = codec.with_issue_lines(None, [dict(issue_doc(codec, "iss-0001"), produced=["S-1"], extra={"a": 1})])
    doc = log.lines[0].doc
    with pytest.raises(TypeError):
        doc[codec.ISSUE_ID_KEY] = "iss-0002"
    with pytest.raises(TypeError):
        doc["extra"]["a"] = 2
    assert isinstance(doc["produced"], tuple)
    with pytest.raises(dataclasses.FrozenInstanceError):
        log.lines[0].doc = {}  # type: ignore[misc]
    log2 = codec.decode_issues(codec.encode_issue_line(issue_doc(codec, "iss-0001")))
    with pytest.raises(TypeError):
        log2.lines[0].doc["status"] = "closed"


# ---------------------------------------------------------------- Python versions

NEWER_TYPING = {"Self", "Never", "LiteralString", "TypeVarTuple", "Unpack", "assert_never", "assert_type",
                "reveal_type", "override", "dataclass_transform", "Required", "NotRequired", "get_overloads",
                "clear_overloads", "TypeAliasType", "ReadOnly", "TypeIs"}
NEWER_MODULES = {"tomllib"}
CLASSES = ("RecordUnreadable", "ProjectLine", "ProjectLog", "StoredFile", "InboxLine", "Inbox", "IssueLog",
           "ProjectRecord", "LogRecord")


def _interpreters_310() -> list[str]:
    found = []
    for name in ("python3.10", "python310"):
        p = shutil.which(name)
        if p:
            found.append(p)
    py = shutil.which("py")
    if py:
        r = subprocess.run([py, "-3.10", "-c", "import sys; print(sys.executable)"], capture_output=True, text=True)
        if r.returncode == 0 and r.stdout.strip():
            found.append(r.stdout.strip())
    return found


def _import_check(python: str) -> subprocess.CompletedProcess:
    code = (
        "import mu_spec.codec as c; "
        f"missing = [n for n in {CLASSES!r} if not isinstance(getattr(c, n, None), type)]; "
        "assert not missing, missing; print('ok')"
    )
    root = str(pathlib.Path(__file__).resolve().parents[3])
    return subprocess.run([python, "-c", code], cwd=root, capture_output=True, text=True,
                          env={**os.environ, "PYTHONPATH": root})


def test_classes_import_on_310_and_newest():
    """S-930#23: the classes import on Python 3.10 and on the newest supported Python."""
    import mu_spec.codec as c

    r = _import_check(sys.executable)
    assert r.returncode == 0, r.stderr
    for name in CLASSES:
        assert isinstance(getattr(c, name), type), name
    found = _interpreters_310()
    if found:
        r = _import_check(found[0])
        assert r.returncode == 0, f"Python 3.10 at {found[0]}: {r.stderr}"
        return
    # no 3.10 interpreter on this host: the module must parse under 3.10's grammar and use no newer names
    source = pathlib.Path(c.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source, feature_version=(3, 10))
    for node in ast.walk(tree):
        assert not isinstance(node, getattr(ast, "TryStar", ())), "except* needs Python 3.11"
        assert not isinstance(node, getattr(ast, "TypeAlias", ())), "a type statement needs Python 3.12"
        if isinstance(node, ast.ImportFrom) and node.module in ("typing", "typing_extensions"):
            newer = {a.name for a in node.names} & NEWER_TYPING
            assert node.module == "typing_extensions" or not newer, f"typing names newer than 3.10: {newer}"
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            mods = {a.name for a in node.names} if isinstance(node, ast.Import) else {node.module}
            assert not (mods & NEWER_MODULES), mods
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            assert not (node.value.id == "typing" and node.attr in NEWER_TYPING), node.attr
            assert not (node.value.id == "datetime" and node.attr == "UTC"), "datetime.UTC needs Python 3.11"
        if isinstance(node, ast.ImportFrom) and node.module == "datetime":
            assert "UTC" not in {a.name for a in node.names}, "datetime.UTC needs Python 3.11"
        if isinstance(node, ast.ImportFrom) and node.module == "enum":
            assert "StrEnum" not in {a.name for a in node.names}, "enum.StrEnum needs Python 3.11"
