"""S-353 (S-943): unitcheck.replay's pure parts: lines, made projects, classification, start store, cut-body
reading and completion, no-state lines, stored inputs, reads compared, and no environment read.

Every test imports unitcheck.replay inside itself, so while it is absent each test fails on its own.
"""

import ast
import copy
import dataclasses
import inspect
import json
import re

import pytest
from s353_support import (
    IDS,
    LS,
    W,
    L,
    action_path,
    amendment_text,
    clip,
    dumps,
    entries,
    files,
    line_bytes,
    path_of,
    pristine,
    stored_entries,
    stored_inputs_table,
    tool_spec,
    write_entries,
    write_record,
)


@pytest.fixture
def replay(monkeypatch):
    import unitcheck.replay as replay

    monkeypatch.setattr(replay, "STORED_INPUTS", stored_inputs_table(replay))
    return replay


# --- made projects ----------------------------------------------------------------------------------------


def test_made_name_input():
    """S-943#1"""
    from unitcheck.replay import CREATE_TOOL, FORK_TOOL, MADE_NAME_INPUT

    assert (CREATE_TOOL, FORK_TOOL) == ("create_project", "fork_project")
    assert dict(MADE_NAME_INPUT) == {"create_project": "project", "fork_project": "name"}


def test_made_project(replay):
    """S-943#2"""
    create, fork = "create_project", "fork_project"
    cp = tool_spec(create).path
    a = L(0, "a", create, dumps({"project": "a"}), "{}", path=cp)
    assert replay.made_project(a) == "a"
    by_name = L(1, "a", create, dumps({"name": "a"}), "{}", path=cp)
    assert replay.made_project(by_name) is None
    assert replay.line_project(by_name) == "a"
    f = L(2, "x", fork, dumps({"name": "b", "project": "x"}), "{}")
    assert replay.made_project(f) == "b"
    assert replay.line_project(f) == "b"
    refused = L(3, "a", create, dumps({"project": "a"}), "{}", admitted=False, path=cp)
    assert replay.made_project(refused) is None
    early = L(4, "g", create, dumps({"x": "y" * 3000, "project": "a"}), "{}", path=cp)
    assert early.cut is True
    assert replay.made_project(early) is None
    assert replay.line_project(early) == "g"


# --- reads compared ---------------------------------------------------------------------------------------


def test_project_reads_project_only():
    """S-943#3"""
    from mu_spec.declarations import TOOLS
    from unitcheck.replay import project_reads

    po = [t.name for t in TOOLS if t.method == "GET" and "{project}" in t.path
          and set(re.findall(r"\{([^}]+)\}", t.path)) == {"project"}]
    assert po
    cs = project_reads("a b")
    assert [c.name for c in cs] == po
    for c in cs:
        assert (c.kind, c.method, c.body, c.project) == ("tool", "GET", None, "a b"), c
        assert "a%20b" in c.path and "{" not in c.path, c
        assert c.path == tool_spec(c.name).path.replace("{project}", "a%20b"), c


def test_project_reads_further_param():
    """S-943#4"""
    from unitcheck.replay import FURTHER_PARAMS, project_reads

    only_id = [r for r, xs in FURTHER_PARAMS.items() if tuple(xs) == ("id",)]
    assert only_id, FURTHER_PARAMS
    base = project_reads("p")
    more = project_reads("p", {"id": ("S-1", "S-2")})
    assert tuple(more[: len(base)]) == tuple(base)
    added = more[len(base):]
    assert len(added) == 2 * len(only_id), [c.path for c in added]
    for r in only_id:
        want = sorted(tool_spec(r).path.replace("{project}", "p").replace("{id}", v) for v in ("S-1", "S-2"))
        assert sorted(c.path for c in added if c.name == r) == want


def test_param_values():
    """S-943#5"""
    from unitcheck.replay import param_values

    answers = [b'{"entries":[{"id":"S-2","n":{"id":"S-1"}},{"id":"S-2"},{"id":true},{"id":"S-3"},{"id":"S-4"}]}',
               b"not json"]
    assert param_values(answers, ["id", "slice"]) == ({"id": ("S-2", "S-1", "S-3")}, ("slice",))


# --- read_lines -------------------------------------------------------------------------------------------


def test_read_lines_method_less(tmp_path):
    """S-943#6"""
    from unitcheck.replay import LOGGED_METHOD, read_lines

    P = pristine(tmp_path / "P", ("a",), [
        ("a", path_of(W, "a"), 200, {"actor": "x"}, {}),
        None,
        ("a", path_of(W, "a"), 200, {"actor": "x", "note": "p" + LS + "q"}, {}),
    ])
    lines = read_lines(str(P))
    assert len(lines) == 2, lines
    assert [line.position for line in lines] == [0, 1]
    assert LOGGED_METHOD == "POST"
    assert [line.call.method for line in lines] == ["POST", "POST"]
    assert [(line.call.kind, line.call.name) for line in lines] == [("tool", W), ("tool", W)]
    assert json.loads(lines[1].call.body.decode("utf-8"))["note"] == "p" + LS + "q"


def test_read_lines_clipped(tmp_path):
    """S-943#7"""
    from unitcheck.replay import CLIP_AT, CLIP_MARK, read_lines

    body = clip(dumps({"actor": "x", "note": "y" * 3000}))
    result = clip(dumps({"note": "z" * 3000}))
    P = pristine(tmp_path / "P", ("a",), [("a", path_of(W, "a"), 200, body, result)])
    (line,) = read_lines(str(P))
    assert line.cut is True
    text = line.call.body.decode("utf-8")
    assert text.endswith(CLIP_MARK) and len(text) == CLIP_AT + len(CLIP_MARK)
    assert text == body
    assert line.result.endswith(CLIP_MARK) and line.result == result


def test_completed_body_has_no_mark(tmp_path, replay):
    """S-943#8"""
    P = tmp_path / "P"
    pristine(P, ("a",), [])
    write_entries(P / "projects", "a", stored_entries())
    lines = (L(0, "a", "submit_amendment", amendment_text(), dumps({"created": list(IDS)})),)
    assert lines[0].cut
    c = replay.completion(str(P), lines, 0)
    assert c.body is not None, c
    text = c.body.decode("utf-8")
    w = replay.whole_of(lines[0].call.body.decode("utf-8")[: -len(replay.CLIP_MARK)])
    assert replay.CLIP_MARK not in text
    assert text[w.end: w.end + len(replay.CLIP_MARK)] != replay.CLIP_MARK
    json.loads(text)


def test_unrouted_line(tmp_path):
    """S-943#9"""
    from unitcheck.replay import REPLAY_SCRIPT, read_lines
    from unitcheck.runs import ReplayHistory, confirm

    P = pristine(tmp_path / "P", (), [(None, "/no/such/route", 404, {}, {"error": "x"})])
    (line,) = read_lines(str(P))
    assert (line.call.kind, line.call.name, line.call.method, line.call.path) == (
        "unrouted", "", "POST", "/no/such/route")
    assert line.admitted is False
    assert confirm(ReplayHistory("u", REPLAY_SCRIPT, (line.call,))) == ()


def test_whole_text_ending_mark_brace_not_cut(tmp_path):
    """S-943#10"""
    from unitcheck.replay import CLIP_AT, CLIP_MARK, read_lines

    raw = ('{"a": "' + "y" * 3000)[: CLIP_AT - 1] + CLIP_MARK + "}"
    assert len(raw) == CLIP_AT + len(CLIP_MARK) and raw.endswith("...}")
    whole = dumps({"t": "y" * 10 + "..."})
    P = pristine(tmp_path / "P", ("a",), [("a", path_of(W, "a"), 200, raw, {}),
                                          ("a", path_of(W, "a"), 200, {"t": "y" * 10 + "..."}, {})])
    one, two = read_lines(str(P))
    assert one.cut is False and one.call.body.decode("utf-8") == raw
    assert two.cut is False and two.call.body.decode("utf-8") == whole


# --- classify and the start store -------------------------------------------------------------------------


def classify_store(base):
    """A store whose log: 0 create a, 1 a's cut amendment, 2 fork a -> b, 3 fork x -> c, 4 a line of d."""
    CP = tool_spec("create_project").path
    cut = clip(amendment_text())
    return pristine(base, ("a", "b", "c", "d", "x"), [
        ("a", CP, 201, {"project": "a"}, {"project": "a"}),
        ("a", path_of("submit_amendment", "a"), 200, cut, {"created": list(IDS)}),
        ("a", path_of("fork_project", "a"), 201, {"name": "b"}, {"project": "b"}),
        ("x", path_of("fork_project", "x"), 201, {"name": "c"}, {"project": "c"}),
        ("d", path_of(W, "d"), 200, {"actor": "x"}, {}),
    ])


def test_classify(tmp_path):
    """S-943#11"""
    from unitcheck.replay import Completion, classify, read_lines

    lines = read_lines(str(classify_store(tmp_path / "P")))
    assert len(lines) == 5
    ok = {1: Completion(position=1, no_state=None, ids=IDS, body=b"{}", why_not=None)}
    c = classify(lines, ok, ("a", "b", "c", "d", "x"))
    assert tuple(c.replayed) == ("a", "b"), c
    assert dict(c.source) == {"b": "a"}, c
    assert tuple(c.stored_state) == ("c", "d", "x"), c
    assert dict(c.ending) == {} and c.no_project_ending is None, c


def test_create_by_name_replays_nothing(tmp_path):
    """S-943#12"""
    from unitcheck.replay import classify, read_lines

    CP = tool_spec("create_project").path
    P = pristine(tmp_path / "P", ("a",), [("a", CP, 201, {"name": "a"}, {"project": "a"})])
    lines = read_lines(str(P))
    c = classify(lines, {}, ("a",))
    assert tuple(c.replayed) == (), c
    assert tuple(c.stored_state) == ("a",), c


def test_classify_uncompletable(tmp_path):
    """S-943#13"""
    from unitcheck.replay import Completion, classify, read_lines

    lines = read_lines(str(classify_store(tmp_path / "P")))
    bad = {1: Completion(position=1, no_state=None, ids=(), body=None, why_not="ids not stored")}
    c = classify(lines, bad, ("a", "b", "c", "d", "x"))
    assert dict(c.ending) == {"a": 1}, c
    assert tuple(c.replayed) == (), c
    assert dict(c.source) == {}, c
    assert tuple(c.stored_state) == ("a", "b", "c", "d", "x"), c


def test_build_start_store(tmp_path):
    """S-943#14"""
    from mu_spec.codec import inbox_path, issues_path, log_path, record_path
    from unitcheck.replay import build_start_store

    from mu_spec.outside import PROJECTS_SUBDIR

    P = classify_store(tmp_path / "P")
    R = P / PROJECTS_SUBDIR
    before = files(P)
    out = tmp_path / "out"
    build_start_store(str(P), ("a", "b"), str(out))
    gone = [record_path(R, p).parent.relative_to(P).as_posix() + "/" for p in ("a", "b")]
    want = {k: v for k, v in before.items() if not any(k.startswith(g) for g in gone)}
    assert files(out) == want
    for p in ("a", "b"):
        assert not record_path(out / PROJECTS_SUBDIR, p).parent.exists(), p
    for f in (log_path, inbox_path, issues_path):
        rel = f(R).relative_to(P).as_posix()
        assert files(out)[rel] == before[rel], rel
    assert files(P) == before


# --- whole_of, result_ids, same, agrees, complete ----------------------------------------------------------


def test_whole_of(replay):
    """S-943#15"""
    e0, e1, e2 = entries()
    t = amendment_text(key="k")
    assert t.index(dumps(e2)) < replay.CLIP_AT < t.index(dumps(e2)) + len(dumps(e2))
    w = replay.whole_of(t[: replay.CLIP_AT])
    assert list(w.inputs) == ["in_response_to", "actor"], w
    assert dict(w.inputs) == {"in_response_to": "msg-1", "actor": "a"}
    assert w.cut_input == "entries"
    assert tuple(w.elements) == (e0, e1)
    assert w.end == t.index(dumps(e1)) + len(dumps(e1))


def test_result_ids_cut_created(tmp_path, replay):
    """S-943#16"""
    P = tmp_path / "P"
    pristine(P, ("a",), [])
    write_entries(P / "projects", "a", stored_entries())
    res = dumps({"created": [f"S-{i}" for i in range(400)]})
    assert len(res) > replay.CLIP_AT
    lines = (L(0, "a", "submit_amendment", amendment_text(), res),)
    assert replay.result_ids(lines[0]) is None
    c = replay.completion(str(P), lines, 0)
    assert c.body is None and c.why_not, c
    whole = (L(0, "a", "submit_amendment", amendment_text(), dumps({"created": list(IDS)})),)
    assert tuple(replay.result_ids(whole[0])) == IDS


def test_position_reference_completion(tmp_path, replay):
    """S-943#17"""
    lines = (L(0, "a", "submit_amendment", amendment_text(), dumps({"created": list(IDS)})),)
    P = tmp_path / "P"
    pristine(P, ("a",), [])
    write_entries(P / "projects", "a", stored_entries(second_depends=("S-10",)))
    c = replay.completion(str(P), lines, 0)
    assert c.body is not None and c.why_not is None, c
    assert tuple(c.ids) == IDS
    Q = tmp_path / "Q"
    pristine(Q, ("a",), [])
    write_entries(Q / "projects", "a", stored_entries(second_depends=("S-99",)))
    c = replay.completion(str(Q), lines, 0)
    assert c.body is None and c.why_not, c


def test_bool_never_number():
    """S-943#18"""
    from unitcheck.replay import same

    assert same(True, 1, None) is False
    assert same(1, True, None) is False
    assert same(True, True, None) is True


def test_default_agrees_with_absent(replay, monkeypatch):
    """S-943#19"""
    from mu_spec.tools.schemas import BY_NAME

    decl = BY_NAME["submit_amendment"]
    shape = copy.deepcopy(decl.input_schema)
    shape["properties"]["entries"]["items"] = {
        "type": "object", "properties": {"derives_from": {"type": "array", "default": []}}}
    e0 = {"layer": "S", "title": "first"}
    text = dumps({"in_response_to": "m", "entries": [dict(e0, derives_from=[]), {"title": "y" * 3000}]})
    w = replay.whole_of(text[: replay.CLIP_AT])
    stored = {"entries": [dict(e0, id="S-10"), {"title": "y" * 3000, "layer": "S", "id": "S-11"}]}
    no_default = replay.agrees(w, "submit_amendment", copy.deepcopy(stored), ["S-10", "S-11"])
    monkeypatch.setattr(replay, "BY_NAME", {**BY_NAME, "submit_amendment": dataclasses.replace(decl, input_schema=shape)})
    assert replay.agrees(w, "submit_amendment", copy.deepcopy(stored), ["S-10", "S-11"]) is True
    text2 = dumps({"in_response_to": "m", "entries": [dict(e0, derives_from=["I-01"]), {"title": "y" * 3000}]})
    w2 = replay.whole_of(text2[: replay.CLIP_AT])
    assert replay.agrees(w2, "submit_amendment", copy.deepcopy(stored), ["S-10", "S-11"]) is False
    assert no_default is False  # the real items declare no default: a key stored leaves out disagrees


def test_id_and_time_never_compared(replay):
    """S-943#20"""
    t = amendment_text()
    w = replay.whole_of(t[: replay.CLIP_AT])
    stored = {"entries": stored_entries(), "at": 99.0}
    for e, t_ in zip(stored["entries"], (1.0, 2.0, 3.0)):
        e["at"] = t_
    assert replay.agrees(w, "submit_amendment", copy.deepcopy(stored), list(IDS)) is True
    other = copy.deepcopy(stored)
    for e, new in zip(other["entries"], ("S-90", "S-91", "S-92")):
        e["id"], e["at"] = new, 1234.5
    assert replay.agrees(w, "submit_amendment", other, list(IDS)) is True


def test_complete(replay):
    """S-943#21"""
    e0, e1, e2 = entries()
    clipped = amendment_text()[: replay.CLIP_AT]
    w = replay.whole_of(clipped)
    stored = {"entries": stored_entries(), "slice": "s", "idempotency_key": "k", "closes_issue": False}
    c = replay.complete(clipped, w, "submit_amendment", copy.deepcopy(stored), list(IDS))
    assert c.startswith(clipped[: w.end])
    d = json.loads(c)
    assert d["entries"][:2] == [e0, e1]
    third = d["entries"][2]
    assert third["depends_on"] == ["#1"] and "id" not in third and third["title"] == "x" * 3000, third
    keys = [k for k, _ in json.loads(c, object_pairs_hook=list)]
    assert keys == ["in_response_to", "actor", "entries", "slice", "idempotency_key", "closes_issue"], keys


# --- no-state lines ---------------------------------------------------------------------------------------


def test_cut_dry_run(tmp_path, replay):
    """S-943#22"""
    dry = dumps({replay.DRY_RESULT[0]: replay.DRY_RESULT[1], "created": [f"S-{i}" for i in range(400)]})
    lines = (L(0, "a", "submit_amendment", amendment_text(), dry),)
    assert lines[0].cut and lines[0].result.endswith(replay.CLIP_MARK)
    P = tmp_path / "P"
    pristine(P, ("a",), [])  # the created ids are not stored
    assert replay.is_dry(lines[0]) is True
    assert replay.no_state(lines, 0) == "cut_dry_run"
    c = replay.completion(str(P), lines, 0)
    assert (c.no_state, tuple(c.ids), c.body, c.why_not) == ("cut_dry_run", (), None, None), c
    CP = tool_spec("create_project").path
    create = L(0, "a", "create_project", dumps({"project": "a"}), "{}", path=CP)
    two = (create, dataclasses.replace(lines[0], position=1))
    k = replay.classify(two, {1: dataclasses.replace(c, position=1)}, ("a",))
    assert tuple(k.replayed) == ("a",) and dict(k.ending) == {}, k


def test_cut_keyed_repeat_marker(replay):
    """S-943#23"""
    res = dumps({"created": list(IDS), replay.REPLAYED_RESULT[0]: replay.REPLAYED_RESULT[1]})
    lines = (L(0, "a", "submit_amendment", amendment_text(), res),)
    assert replay.is_repeat(lines[0]) is True
    assert replay.no_state(lines, 0) == "cut_keyed_repeat"


def test_cut_keyed_repeat_by_key(replay):
    """S-943#24"""
    e0 = entries()[0]
    key_first = dumps({"idempotency_key": "k1", "in_response_to": "msg-1", "actor": "a",
                       "entries": list(entries())})
    short = dumps({"idempotency_key": "k1", "in_response_to": "msg-1", "actor": "a", "entries": [e0]})
    dry_short = dumps({"dry_run": True, "idempotency_key": "k1", "in_response_to": "msg-1", "entries": [e0]})
    cut_res = dumps({"note": "r" * 3000, "created": list(IDS)})
    assert len(cut_res) > replay.CLIP_AT
    later = L(1, "a", "submit_amendment", key_first, cut_res)
    assert later.cut and replay.line_key(later) == "k1"
    first = L(0, "a", "submit_amendment", short, dumps({"created": ["S-1"]}))
    assert replay.no_state((first, later), 1) == "cut_keyed_repeat"
    elsewhere = L(0, "z", "submit_amendment", short, dumps({"created": ["S-1"]}))
    assert replay.no_state((elsewhere, later), 1) is None
    dry = L(0, "a", "submit_amendment", dry_short, dumps({"created": ["S-1"]}))
    assert replay.no_state((dry, later), 1) is None


# --- stored inputs ----------------------------------------------------------------------------------------


def issue_store(base, key_lines):
    from mu_spec.codec import KEY_LOG_NAME, issues_path

    P = pristine(base, ("a",), [])
    R = P / "projects"
    first = {"id": "iss-1", "target": "S-1", "kind": "semantic", "claim": "c" * 3000, "status": "open"}
    later = dict(first, claim="closed now", kind="additive", status="closed")
    other = {"id": "iss-2", "target": "S-2", "kind": "additive", "claim": "d", "status": "open"}
    third = {"id": "iss-3", "target": "S-3", "kind": "additive", "claim": "e", "status": "open"}
    issues_path(R).write_bytes(b"".join(line_bytes(d) for d in (first, later, other, third)))
    (write_record(R, "a") / KEY_LOG_NAME).write_bytes(b"".join(line_bytes(d) for d in key_lines))
    return P, first


def key_line(key, result):
    from mu_spec.keys import KEY_LINE_FIELDS

    return dict(zip(KEY_LINE_FIELDS, (key, "x", "d", result)))


def issue_line(key=None):
    body = {"target": "S-1", "kind": "semantic", "claim": "c" * 3000}
    if key is not None:
        body["idempotency_key"] = key
    return L(0, "a", "raise_issue", dumps(body), dumps({"id": "iss-1"}))


def test_raise_issue_first_line(tmp_path, replay):
    """S-943#26"""
    P, first = issue_store(tmp_path / "P", [])
    got = replay.stored_inputs(str(P), issue_line(), ("iss-1",))
    assert got is not None and got["claim"] == first["claim"] and got["kind"] == "semantic", got
    assert replay.stored_inputs(str(P), issue_line(), ("iss-9",)) is None
    c = replay.completion(str(P), (issue_line(),), 0)
    assert c.body is not None, c
    d = json.loads(c.body.decode("utf-8"))
    assert d["claim"] == "c" * 3000 and d["kind"] == "semantic" and d["target"] == "S-1", d
    assert "status" not in d and "id" not in d, d


def test_raise_issue_key_from_key_log(tmp_path, replay):
    """S-943#27"""
    P, _ = issue_store(tmp_path / "P", [key_line("k-other", {"id": "iss-2"}), key_line("k-list", ["iss-1"]),
                                         key_line("k-iss", {"id": "iss-1"})])
    got = replay.stored_inputs(str(P), issue_line(), ("iss-1",))
    assert got[replay.KEY_INPUT] == "k-iss", got
    assert replay.stored_inputs(str(P), issue_line(), ("iss-2",))[replay.KEY_INPUT] == "k-other"
    assert replay.KEY_INPUT not in replay.stored_inputs(str(P), issue_line(), ("iss-3",))
    line = issue_line(key="k-iss")
    assert line.cut and replay.line_key(line) is None
    c = replay.completion(str(P), (line,), 0)
    d = json.loads(c.body.decode("utf-8"))
    assert d[replay.KEY_INPUT] == "k-iss", d
    keys = [k for k, _ in json.loads(c.body.decode("utf-8"), object_pairs_hook=list)]
    assert keys == ["target", "kind", "claim", replay.KEY_INPUT], keys
    Q, _ = issue_store(tmp_path / "Q", [key_line("k-other", {"id": "iss-2"})])
    assert replay.KEY_INPUT not in replay.stored_inputs(str(Q), issue_line(), ("iss-1",))


def test_post_request_first_inbox_line(tmp_path, replay):
    """S-943#28"""
    from mu_spec.codec import inbox_path

    MK = replay.MESSAGE_ID_KEY
    P = pristine(tmp_path / "P", (), [])
    first = {MK: "msg-1", "type": "comment", "title": "T", "body": "b" * 3000}
    inbox_path(P / "projects").write_bytes(line_bytes(first) + line_bytes(dict(first, body="later"))
                                           + line_bytes({MK: "msg-2", "type": "question", "title": "U",
                                                         "body": "u"}))
    line = L(0, None, "post_request", dumps({"type": "comment", "title": "T", "body": "b" * 3000}),
             dumps({"message_id": "msg-1"}), path=tool_spec("post_request").path)
    assert line.cut
    got = replay.stored_inputs(str(P), line, ("msg-1",))
    assert got == {"type": "comment", "title": "T", "body": "b" * 3000}, got
    assert replay.stored_inputs(str(P), line, ("msg-9",)) is None
    c = replay.completion(str(P), (line,), 0)
    assert c.body is not None, c
    assert json.loads(c.body.decode("utf-8")) == {"type": "comment", "title": "T", "body": "b" * 3000}


def test_amendment_key_from_key_log(tmp_path, replay):
    """S-943#29"""
    from mu_spec.codec import KEY_LOG_NAME, record_path

    line = L(0, "a", "submit_amendment", amendment_text(key="k-am"), dumps({"created": list(IDS)}))
    assert line.cut and replay.line_key(line) is None
    P = pristine(tmp_path / "P", ("a",), [])
    write_entries(P / "projects", "a", stored_entries())
    (record_path(P / "projects", "a").parent / KEY_LOG_NAME).write_bytes(
        line_bytes(key_line("k-part", {"created": ["S-10", "S-11"]}))
        + line_bytes(key_line("k-order", {"created": ["S-11", "S-10", "S-12"]}))
        + line_bytes(key_line("k-am", {"created": list(IDS)})))
    got = replay.stored_inputs(str(P), line, IDS)
    assert got[replay.KEY_INPUT] == "k-am", got
    assert [e["id"] for e in got["entries"]] == list(IDS), got
    c = replay.completion(str(P), (line,), 0)
    d = json.loads(c.body.decode("utf-8"))
    assert d[replay.KEY_INPUT] == "k-am" and len(d["entries"]) == 3, d
    Q = pristine(tmp_path / "Q", ("a",), [])
    write_entries(Q / "projects", "a", stored_entries())
    (record_path(Q / "projects", "a").parent / KEY_LOG_NAME).write_bytes(
        line_bytes(key_line("k-part", {"created": ["S-10", "S-11"]})))
    c = replay.completion(str(Q), (line,), 0)
    d = json.loads(c.body.decode("utf-8"))
    assert replay.KEY_INPUT not in d and len(d["entries"]) == 3, d


# --- the module reads no environment variable --------------------------------------------------------------


def test_reads_no_environment(tmp_path, monkeypatch):
    """S-943#37"""
    import os

    import unitcheck.replay as replay

    tree = ast.parse(inspect.getsource(replay))
    names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    attrs = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    imported = {a.name for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module == "os"
                for a in n.names}
    for bad in ("environ", "environb", "getenv", "getenvb"):
        assert bad not in names and bad not in attrs and bad not in imported, bad

    touched = []

    class Watched(dict):
        def __getitem__(self, k):
            touched.append(k)
            return super().__getitem__(k)

        def get(self, k, d=None):
            touched.append(k)
            return super().get(k, d)

        def __contains__(self, k):
            touched.append(k)
            return super().__contains__(k)

    monkeypatch.setattr(os, "environ", Watched(os.environ))
    monkeypatch.setattr(os, "getenv", lambda *a, **k: touched.append(a) or None)
    P = classify_store(tmp_path / "P")
    lines = replay.read_lines(str(P))
    replay.classify(lines, {}, ("a", "b", "c", "d", "x"))
    replay.build_start_store(str(P), ("a", "b"), str(tmp_path / "out"))
    replay.project_reads("a")
    assert touched == [], touched


def test_action_paths_route():
    """S-943#33 (the Ship lines are routed as the actions and tool LEFT_OUT names)"""
    from unitcheck.replay import LEFT_OUT, LEFT_OUT_REASONS

    assert tuple(LEFT_OUT) == (("action", "emit_tickets"), ("action", "rollback_tickets"), ("tool", "auto_ship"))
    assert tuple(LEFT_OUT_REASONS) == ("ship", "cut_refused", "cut_dry_run", "cut_keyed_repeat")
    from mu_spec.declarations import find_action, find_tool

    assert find_action("POST", action_path("emit_tickets", "a"))[0].name == "emit_tickets"
    assert find_tool("POST", path_of("auto_ship", "a"))[0].name == "auto_ship"
