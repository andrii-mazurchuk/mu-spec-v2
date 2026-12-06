"""unitcheck.replay: the replay check's lines, cut-body completion, stored inputs, reads and run (T-657, T-658, T-661..T-663, T-667, T-669).

test_lines_classify_start_store reads a scratch pristine store's log, classifies its lines and builds a start
store from it, each made project read from its own tool's made-name input; test_whole_of_and_agreement, test_complete and test_completion_and_no_state judge the reading of
a cut body, the value agreement, the completion and the lines left out for changing no state over literal
bodies; test_stored_inputs reads a scratch issue log, key log and inbox; test_project_reads_and_param_values
judges the reads compared after each write; test_replay_run_scripted drives run over scripted running and
rebuilt units launched through the shared launch. Each scripted unit's listener is a ThreadingHTTPServer on the
injected host and port. The modules under test are imported inside each test, so while they are absent only
these tests fail.
"""

import copy
import dataclasses
import datetime
import inspect
import json
import os
import re
import time
from collections.abc import Mapping
from pathlib import Path
from urllib.parse import quote

LS = " "  # a line boundary to str.splitlines, never to the log's framing
AT = datetime.datetime(2026, 11, 25, 12, 0, tzinfo=datetime.timezone.utc)  # noqa: UP017 -- one fixed record time
COUNTER = "scripted-counter.json"  # the scripted unit's own file in a project folder, beside the stored record
EXCLUDED_W = ("submit_amendment", "raise_issue", "post_request")  # never W, beside CREATE_TOOL and FORK_TOOL

# A scripted unit, configured by CONFIG. It keeps CONFIG["counter"] in <store root>/<projects>/<p>/ per project;
# a project is present when its folder is. POST CONFIG["create"] makes the project its body names under
# CONFIG["create_input"] (409 when present); POST /projects/<p>/fork makes the one named under
# CONFIG["fork_input"] with <p>'s count (404 when <p> is absent, 409 when the new one is present); any other POST
# under /projects/<p>/ adds one to <p>'s count and any GET there reads it (404 when <p> is absent); any other
# path answers 404. Every answer is its JSON doc, sorted keys. CONFIG["nonce"] adds one random value per process
# to every answer; CONFIG["tweak"] ("<method> <path>") changes one byte of that request's answer. Every request
# but GET /health is noted in CONFIG["requests"] with the status it was answered, after a {"start": true} line
# each process writes first.
UNIT_MAIN = r'''
import json, os, random, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CONFIG = %r
LOCK = threading.Lock()
NONCE = random.SystemRandom().randrange(1, 10 ** 12)


def root():
    return os.path.join(os.environ[CONFIG["state"]], CONFIG["projects"])


def present(project):
    return isinstance(project, str) and project != "" and os.path.isdir(os.path.join(root(), project))


def count(project):
    path = os.path.join(root(), project, CONFIG["counter"])
    if not os.path.exists(path):
        return 0
    with open(path, "rb") as f:
        return json.loads(f.read())["n"]


def keep(project, n):
    with open(os.path.join(root(), project, CONFIG["counter"]), "wb") as f:
        f.write(json.dumps({"n": n}).encode())


def made(name, n):
    if not isinstance(name, str) or not name:
        return 400, {"error": "no name"}
    if present(name):
        return 409, {"error": "exists"}
    os.makedirs(os.path.join(root(), name))
    keep(name, n)
    return 201, {"project": name, "n": n}


def answer(method, path, body):
    try:
        doc = json.loads(body) if body else {}
    except ValueError:
        doc = {}
    if not isinstance(doc, dict):
        doc = {}
    if method == "POST" and path == CONFIG["create"]:
        return made(doc.get(CONFIG["create_input"]), 0)
    parts = path.split("/")
    if len(parts) < 4 or parts[0] != "" or parts[1] != "projects":
        return 404, {"error": "no such route"}
    project, leaf = parts[2], "/".join(parts[3:])
    if not present(project):
        return 404, {"error": "no such project"}
    if method == "POST" and leaf == "fork":
        return made(doc.get(CONFIG["fork_input"]), count(project))
    if method == "POST":
        n = count(project) + 1
        keep(project, n)
        return 200, {"project": project, "n": n, "wrote": leaf}
    return 200, {"project": project, "n": count(project), "read": leaf}


def note(line):
    with LOCK:
        with open(CONFIG["requests"], "a") as f:
            f.write(json.dumps(line) + "\n")


class Handler(BaseHTTPRequestHandler):
    def _answer(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        path = self.path.split("?")[0]
        if self.command == "GET" and path == "/health":
            status, out = 200, b"{}"
        else:
            with LOCK:
                status, doc = answer(self.command, path, body)
            note({"method": self.command, "path": self.path, "body": body.decode("latin-1"), "status": status})
            if CONFIG["nonce"]:
                doc["nonce"] = NONCE
            out = json.dumps(doc, sort_keys=True).encode()
            if CONFIG["tweak"] == self.command + " " + path:
                out = out.replace(b'"n"', b'"m"', 1)
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _answer

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    note({"start": True})
    ThreadingHTTPServer((os.environ[CONFIG["host"]], int(os.environ[CONFIG["port"]])), Handler).serve_forever()
'''


# --- names and texts every test shares -------------------------------------------------------------------


def tool_spec(name):
    from mu_spec.declarations import TOOLS

    (spec,) = [t for t in TOOLS if t.name == name]
    return spec


def path_of(tool, p):
    """That TOOLS entry's path with '{project}' replaced by quote(p, safe='')."""
    return tool_spec(tool).path.replace("{project}", quote(p, safe=""))


def action_path(name, p):
    """The named action's address on p, '{project}' filled and the leading '/' a request carries."""
    from mu_spec.declarations import ACTIONS

    (spec,) = [a for a in ACTIONS if a.name == name]
    return "/" + spec.path.replace("{project}", quote(p, safe="")).lstrip("/")


def w_tool():
    """W: the first TOOLS entry that is a POST on a project and none of the tools these tests give a role."""
    from mu_spec.declarations import TOOLS
    from unitcheck.replay import CREATE_TOOL, FORK_TOOL

    found = [t.name for t in TOOLS if t.method == "POST" and "{project}" in t.path
             and t.name not in (CREATE_TOOL, FORK_TOOL, *EXCLUDED_W)]
    assert found, "no TOOLS entry can serve as W"
    return found[0]


def dumps(v):
    from unitcheck.replay import BODY_SEPARATORS

    return json.dumps(v, separators=BODY_SEPARATORS)


def entries():
    e0 = {"layer": "S", "title": "first", "derives_from": ["A-1"]}
    e1 = {"layer": "S", "title": "second", "derives_from": ["A-1"], "depends_on": ["#0"]}
    e2 = {"layer": "S", "title": "x" * 3000, "derives_from": ["A-1"], "depends_on": ["#1"]}
    return e0, e1, e2


def amendment_text():
    """t: an amendment body whose third entry the cut falls inside."""
    return dumps({"in_response_to": "msg-1", "actor": "a", "entries": list(entries()), "idempotency_key": "k"})


SI = {"submit_amendment": {"in_response_to": "in_response_to", "entries": "entries", "entries.layer": "layer",
                           "entries.title": "title", "entries.derives_from": "derives_from",
                           "entries.depends_on": "depends_on"}}


def stored_values():
    """ST2: the stored inputs ids S-10..S-12 name, agreeing with the amendment B."""
    e0, e1, e2 = entries()
    return {"in_response_to": "msg-1", "entries": [dict(e0, id="S-10"), dict(e1, id="S-11", depends_on=["S-10"]),
                                                   dict(e2, id="S-12", depends_on=["S-11"])]}


class Recorder:
    """A stand-in for the replay module's stored_inputs: every call kept, each answered by answer(line, ids)."""

    def __init__(self, answer):
        self.answer = answer
        self.calls = []

    def __call__(self, *args, **kwargs):
        from unitcheck.replay import LogLine

        values = [*args, *kwargs.values()]
        (line,) = [v for v in values if isinstance(v, LogLine)]
        (ids,) = [v for v in values if isinstance(v, (tuple, list))]
        self.calls.append((line, tuple(ids)))
        out = self.answer(line, tuple(ids))
        return copy.deepcopy(out)


# --- the scratch pristine store ----------------------------------------------------------------------------


def write_log(projects_dir, records):
    """projects_dir's log: each record (project, path, status, body, result) a mutation record whose facts hold
    exactly LINE_KEYS and no method, None an event record."""
    from mu_spec.codec import EVENT_KINDS, MUTATION_KIND, encode_log_line, log_path, new_log_record, with_seq
    from unitcheck.replay import LINE_KEYS

    event_kind = min(k for k in EVENT_KINDS if k != MUTATION_KIND)
    out = b""
    for seq, rec in enumerate(records, 1):
        if rec is None:
            record = new_log_record(event_kind, None, [], {}, AT)
        else:
            project, path, status, body, result = rec
            route = re.sub(r"\W+", "_", path).strip("_")
            given = {"route": route, "path": path, "actor": "x", "status": status, "body": body,
                     "result": result, "was": None}
            facts = {k: given[k] for k in LINE_KEYS}
            assert "method" not in facts
            record = new_log_record(MUTATION_KIND, project, [], facts, AT)
        out += encode_log_line(with_seq(record, seq))
    log_path(projects_dir).write_bytes(out)


def write_record(projects_dir, project):
    from mu_spec.codec import ProjectRecord, encode_record, record_path

    path = record_path(projects_dir, project)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(encode_record(ProjectRecord(project, {"name": project})))


def pristine(base, projects, records):
    """A scratch pristine store root: a record per project, an inbox and the log of records."""
    from mu_spec.codec import inbox_path

    from mu_spec.outside import PROJECTS_SUBDIR

    projects_dir = base / PROJECTS_SUBDIR
    projects_dir.mkdir(parents=True)
    for p in projects:
        write_record(projects_dir, p)
    inbox_path(projects_dir).write_bytes(b'{"id": "msg-0"}\n')
    write_log(projects_dir, records)
    return base


def files(root):
    """Every file under root by its relative path, with its bytes."""
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


# --- T-656 ------------------------------------------------------------------------------------------------


def test_lines_classify_start_store(tmp_path):
    from mu_spec.codec import log_path, record_path
    from unitcheck.replay import (
        BODY_SEPARATORS,
        CLIP_AT,
        CLIP_MARK,
        CREATE_TOOL,
        ENSURE_ASCII,
        FORK_TOOL,
        LINE_KEYS,
        LOGGED_METHOD,
        MADE_NAME_INPUT,
        REPLAY_SCRIPT,
        Completion,
        build_start_store,
        classify,
        line_project,
        made_project,
        read_lines,
    )
    from unitcheck.runs import ReplayHistory, confirm

    from mu_spec.outside import PROJECTS_SUBDIR

    assert tuple(LINE_KEYS) == ("route", "path", "actor", "status", "body", "result", "was"), LINE_KEYS
    # The running unit's create_project reads body 'project', fork_project body 'name'.
    assert dict(MADE_NAME_INPUT) == {CREATE_TOOL: "project", FORK_TOOL: "name"}, MADE_NAME_INPUT
    CN, FN = MADE_NAME_INPUT[CREATE_TOOL], MADE_NAME_INPUT[FORK_TOOL]
    W = w_tool()
    pr = tool_spec("post_request")
    assert "{project}" not in pr.path, pr.path

    amend = {"in_response_to": "msg-1", "actor": "a",
             "entries": [{"layer": "S", "title": "p" + LS + "q", "derives_from": ["A-1"]}]}
    cut8 = ('{"t": "' + "y" * 3000)[:CLIP_AT] + CLIP_MARK
    body9 = "y" * (CLIP_AT - 1) + CLIP_MARK
    assert len(body9) == CLIP_AT + len(CLIP_MARK) - 1 and body9.endswith(CLIP_MARK)
    body10 = {"t": "z" * CLIP_AT}
    text10 = json.dumps(body10, separators=BODY_SEPARATORS, ensure_ascii=ENSURE_ASCII)
    assert len(text10) > CLIP_AT + len(CLIP_MARK) and text10.endswith('"}'), text10[-10:]
    create = path_of(CREATE_TOOL, "a")
    stored = ("a", "b", "c", "d", "x")
    P = pristine(tmp_path / "P", stored, [
        ("a", create, 201, {CN: "a"}, {"project": "a"}),                                  # 0
        None,                                                                             # an event
        ("a", path_of("submit_amendment", "a"), 200, amend, {"created": ["S-1"]}),        # 1
        ("a", path_of(FORK_TOOL, "a"), 201, {FN: "b"}, {"project": "b"}),                 # 2
        ("x", path_of(FORK_TOOL, "x"), 201, {FN: "c"}, {"project": "c"}),                 # 3
        ("d", path_of(W, "d"), 200, {"actor": "x"}, {}),                                  # 4
        ("e", create, 409, {CN: "e"}, {"error": "exists"}),                               # 5
        (None, "/no/such/route", 404, {}, {"error": "no such route"}),                    # 6
        (None, pr.path, 200, {"type": "comment"}, {"message_id": "msg-2"}),               # 7
        ("a", path_of(W, "a"), 200, cut8, {}),                                            # 8
        ("a", path_of(W, "a"), 200, body9, {}),                                           # 9
        ("a", path_of(W, "a"), 200, body10, {}),                                          # 10
    ])
    # The U+2028 is written raw inside line 1's log line, as S-600 writes it.
    assert LS.encode("utf-8") in log_path(P / PROJECTS_SUBDIR).read_bytes()

    lines = read_lines(str(P))
    assert len(lines) == 11, lines
    assert [line.position for line in lines] == list(range(11)), [line.position for line in lines]
    assert LOGGED_METHOD == "POST"
    assert all(line.call.method == LOGGED_METHOD for line in lines), [line.call.method for line in lines]
    assert json.loads(lines[1].call.body)["entries"][0]["title"] == "p" + LS + "q", lines[1].call.body
    assert lines[0].call.kind == "tool" and lines[0].call.name == CREATE_TOOL, lines[0]
    assert lines[2].call.name == FORK_TOOL and lines[2].project == "a", lines[2]
    six = lines[6].call
    assert (six.kind, six.name, six.path) == ("unrouted", "", "/no/such/route"), six
    assert confirm(ReplayHistory("u", REPLAY_SCRIPT, (six,))) == ()
    # Admitted exactly for a 2xx status: the refused create (409) and the unrouted call (404) are not.
    assert lines[5].admitted is False and lines[6].admitted is False, (lines[5], lines[6])
    assert all(line.admitted is True for i, line in enumerate(lines) if i not in (5, 6)), [
        line.admitted for line in lines]
    assert lines[8].cut is True, lines[8]
    assert lines[9].cut is False and lines[10].cut is False, (lines[9].cut, lines[10].cut)
    assert lines[7].call.body == json.dumps({"type": "comment"}, separators=BODY_SEPARATORS,
                                            ensure_ascii=ENSURE_ASCII).encode("utf-8"), lines[7].call.body

    assert (made_project(lines[0]), made_project(lines[2]), made_project(lines[5])) == ("a", "b", None)
    want = {0: "a", 2: "b", 3: "c", 4: "d", 5: "e", 6: None, 7: None}
    assert {i: line_project(lines[i]) for i in want} == want
    cut0 = ('{"x": "' + "y" * 3000)[:CLIP_AT] + CLIP_MARK
    assert CN not in cut0
    early = dataclasses.replace(lines[0], call=dataclasses.replace(lines[0].call, body=cut0.encode("utf-8")),
                                cut=True, project="g")
    assert made_project(early) is None, early
    assert line_project(early) == "g"

    # Each made project is read from its own tool's made-name input, never the other's.
    P2 = pristine(tmp_path / "P2", (), [
        ("h", create, 201, {"name": "h"}, {"project": "h"}),                              # 0: no 'project'
        ("k", create, 201, {"name": "g", "project": "k"}, {"project": "k"}),              # 1
        ("k", path_of(FORK_TOOL, "k"), 201, {"project": "zz", "name": "m"}, {"project": "m"}),  # 2
    ])
    lines2 = read_lines(str(P2))
    assert len(lines2) == 3, lines2
    assert made_project(lines2[0]) is None and line_project(lines2[0]) == "h", lines2[0]
    assert made_project(lines2[1]) == "k", lines2[1]
    assert made_project(lines2[2]) == "m", lines2[2]
    c2 = classify(lines2, {}, ())
    assert tuple(c2.replayed) == ("k", "m"), c2
    assert dict(c2.source) == {"m": "k"}, c2
    assert tuple(c2.stored_state) == ("h",), c2
    assert dict(c2.ending) == {}, c2
    fields2 = repr((c2.replayed, c2.stored_state, c2.source, c2.ending, c2.no_project_ending))
    assert not standalone("g", fields2) and not standalone("zz", fields2), fields2

    c = classify(lines, {}, stored)
    assert tuple(c.replayed) == ("a", "b"), c
    assert tuple(c.stored_state) == ("c", "d", "e", "x"), c
    assert dict(c.source) == {"b": "a"}, c
    assert dict(c.ending) == {}, c
    assert c.no_project_ending is None, c

    U = Completion(position=8, no_state=None, ids=(), body=None, why_not="x")
    cu = classify(lines, {8: U}, stored)
    assert dict(cu.ending) == {"a": 8}, cu
    assert tuple(cu.replayed) == (), cu
    assert tuple(cu.stored_state) == ("a", "b", "c", "d", "e", "x"), cu
    assert dict(cu.source) == {}, cu

    D = Completion(position=8, no_state="cut_dry_run", ids=(), body=None, why_not=None)
    cd = classify(lines, {8: D}, stored)
    assert (tuple(cd.replayed), tuple(cd.stored_state), dict(cd.source), dict(cd.ending), cd.no_project_ending) == (
        tuple(c.replayed), tuple(c.stored_state), dict(c.source), dict(c.ending), c.no_project_ending), cd

    N = Completion(position=7, no_state=None, ids=(), body=None, why_not="x")
    cn = classify(lines, {7: N}, stored)
    assert cn.no_project_ending == 7, cn
    assert tuple(cn.replayed) == ("a", "b"), cn
    assert dict(cn.ending) == {}, cn

    before = files(P)
    out = tmp_path / "out"
    build_start_store(str(P), ("a", "b"), str(out))
    removed = []
    for p in ("a", "b"):
        assert not record_path(out / PROJECTS_SUBDIR, p).parent.exists(), p
        removed.append(record_path(P / PROJECTS_SUBDIR, p).parent.relative_to(P).as_posix() + "/")
    kept = {rel: data for rel, data in before.items() if not any(rel.startswith(r) for r in removed)}
    for p in ("c", "d", "x"):
        assert record_path(P / PROJECTS_SUBDIR, p).relative_to(P).as_posix() in kept, p
    got = files(out)
    assert set(got) == set(kept), (sorted(got), sorted(kept))
    for rel, data in kept.items():
        assert got[rel] == data, rel
    assert files(P) == before


# --- T-657 ------------------------------------------------------------------------------------------------


def test_whole_of_and_agreement(monkeypatch):
    from unitcheck import replay
    from unitcheck.replay import CLIP_AT, STORED_INPUTS, agrees, same, whole_of

    e0, e1, e2 = entries()

    # whole_of: the whole inputs and whole elements before the cut, and the offset just after the last.
    t = amendment_text()
    assert t.index(dumps(e2)) < CLIP_AT < t.index(dumps(e2)) + len(dumps(e2))
    w = whole_of(t[:CLIP_AT])
    assert list(w.inputs) == ["in_response_to", "actor"], w
    assert (w.inputs["in_response_to"], w.inputs["actor"]) == ("msg-1", "a"), w
    assert w.cut_input == "entries", w
    assert tuple(w.elements) == (e0, e1), w.elements
    assert w.end == t.index(dumps(e1)) + len(dumps(e1)), (w.end, CLIP_AT)

    whole = whole_of(t)
    assert list(whole.inputs) == ["in_response_to", "actor", "entries", "idempotency_key"], whole
    assert whole.cut_input is None, whole

    t2 = dumps({"actor": "a", "in_response_to": "x" * 3000})
    w2 = whole_of(t2[:CLIP_AT])
    assert dict(w2.inputs) == {"actor": "a"}, w2
    assert w2.cut_input is None and tuple(w2.elements) == (), w2
    assert w2.end == t2.index(dumps("a")) + len(dumps("a")), w2.end

    t3 = dumps({"actor": "a", "entries": [e2]})
    w3 = whole_of(t3[:CLIP_AT])
    assert w3.cut_input == "entries" and tuple(w3.elements) == (), w3
    assert w3.end == t3.index("[") + 1, w3.end

    # same: values, never text; '#N' by the given ids; bool never a number; objects by the given keys.
    ids = ["S-10", "S-11"]
    assert same("#0", "S-10", ids) is True
    assert same("#1", "S-10", ids) is False
    assert same("#2", "S-10", ids) is False
    assert same("#0", "#0", None) is True
    assert same("#01", "S-10", ["S-10"]) is False
    assert same(True, 1, None) is False
    assert same(1, 1.0, None) is True
    assert same("a", "a", None) is True
    assert same(None, None, None) is True
    assert same({"a": 1}, {"a": 1, "b": 2}, None) is True
    assert same({"a": 1, "c": 0}, {"a": 1}, None) is False
    assert same([1], [1, 2], None) is False

    # agrees: only the inputs STORED_INPUTS lists, '#N' by the ids the result names.
    assert "submit_amendment" in STORED_INPUTS
    monkeypatch.setattr(replay, "STORED_INPUTS", SI)
    ST = {"in_response_to": "msg-1", "entries": [dict(e0, id="S-20", body=""), dict(e1, id="S-21", depends_on=["S-20"]),
                                                 dict(e2, id="S-22", depends_on=["S-21"])]}
    ids = ["S-20", "S-21", "S-22"]
    assert agrees(w, "submit_amendment", copy.deepcopy(ST), ids) is True
    assert agrees(w, "submit_amendment", dict(copy.deepcopy(ST), actor="b"), ids) is True
    assert agrees(w, "submit_amendment", dict(copy.deepcopy(ST), in_response_to="msg-2"), ids) is False
    other = copy.deepcopy(ST)
    other["entries"][1]["depends_on"] = ["S-9"]
    assert agrees(w, "submit_amendment", other, ids) is False
    short = copy.deepcopy(ST)
    short["entries"] = short["entries"][:1]
    assert agrees(w, "submit_amendment", short, ids) is False
    ST3 = copy.deepcopy(ST)
    for entry, new in zip(ST3["entries"], ("S-90", "S-91", "S-92")):
        entry["id"] = new
    assert agrees(w, "submit_amendment", ST3, ids) is True
    assert agrees(w, "submit_amendment", copy.deepcopy(ST), ["S-30", "S-21", "S-22"]) is False


# --- T-658 ------------------------------------------------------------------------------------------------


def without_defaults(v):
    """v, deep-copied, with every 'default' key removed at any depth."""
    if isinstance(v, Mapping):
        return {k: without_defaults(x) for k, x in v.items() if k != "default"}
    if isinstance(v, list):
        return [without_defaults(x) for x in v]
    return copy.deepcopy(v)


def test_complete(monkeypatch):
    from unitcheck import replay
    from unitcheck.replay import CLIP_AT, KEY_INPUT, complete, whole_of

    from mu_spec.tools.schemas import BY_NAME as DECL_ALL

    e0, e1, e2 = entries()
    t = amendment_text()
    clipped = t[:CLIP_AT]
    w = whole_of(clipped)
    ids = ["S-10", "S-11", "S-12"]
    ST = {"in_response_to": "msg-1", "actor": "a", "slice": "s", "dry_run": False, KEY_INPUT: "k",
          "zz_not_in_shape": 1,
          "entries": [dict(e0, id="S-10"), dict(e1, id="S-11", depends_on=["S-10"]),
                      dict(e2, id="S-12", depends_on=["S-11"], body="")]}

    DECL = DECL_ALL["submit_amendment"]
    SHAPE = copy.deepcopy(DECL.input_schema)
    P0 = without_defaults(SHAPE)
    P1 = copy.deepcopy(P0)
    P1["properties"]["dry_run"]["default"] = False
    items = P1["properties"]["entries"].setdefault("items", {})
    items.setdefault("properties", {})["body"] = {"type": "string", "default": ""}

    def expected_keys(S):
        props = S["properties"]
        return [k for k in props if k in ST and k not in w.inputs and k != "entries"
                and not ("default" in props[k] and ST[k] == props[k]["default"])]

    def after_entries(d):
        keys = list(d)
        return keys[keys.index("entries") + 1:]

    def under(S):
        monkeypatch.setattr(replay, "BY_NAME", {**DECL_ALL, "submit_amendment": dataclasses.replace(DECL, input_schema=S)})
        return complete(clipped, w, "submit_amendment", copy.deepcopy(ST), ids)

    # Under the real shape: the clipped text kept, the rest from ST in the shape's order.
    c = complete(clipped, w, "submit_amendment", copy.deepcopy(ST), ids)
    assert c.startswith(clipped[: w.end]), (w.end, c[w.end - 20: w.end + 40])
    d = json.loads(c)
    assert d["entries"][:2] == [e0, e1], d["entries"][:2]
    third = d["entries"][2]
    assert "id" not in third, third
    assert third["title"] == "x" * 3000
    assert third["depends_on"] == ["#1"], third["depends_on"]
    assert after_entries(d) == expected_keys(SHAPE), (after_entries(d), expected_keys(SHAPE))
    assert "id" not in d and "zz_not_in_shape" not in d, d
    assert set(d) <= set(SHAPE["properties"]), set(d) - set(SHAPE["properties"])
    top = [k for k, _ in json.loads(c, object_pairs_hook=list)]
    assert top.count("actor") == 1 and top.index("actor") == 1 and d["actor"] == "a", top

    # P0 declares no default: a falsy or empty value is written all the same.
    c0 = under(P0)
    d0 = json.loads(c0)
    assert d0.get("dry_run", "absent") is False, d0
    assert d0["entries"][2].get("body", "absent") == "", d0["entries"][2]
    assert after_entries(d0) == expected_keys(P0), (after_entries(d0), expected_keys(P0))
    assert "dry_run" in expected_keys(P0) and KEY_INPUT in expected_keys(P0), expected_keys(P0)

    # P1 declares dry_run's default False and an item default body '': both are left out, nothing else.
    c1 = under(P1)
    d1 = json.loads(c1)
    assert "dry_run" not in d1, d1
    assert "body" not in d1["entries"][2], d1["entries"][2]
    assert KEY_INPUT in d1, d1
    assert after_entries(d1) == expected_keys(P1), (after_entries(d1), expected_keys(P1))
    assert c0.startswith(clipped[: w.end]) and c1.startswith(clipped[: w.end])
    monkeypatch.setattr(replay, "BY_NAME", DECL_ALL)

    # No input added: a stored value the caller's inputs lack is not invented.
    less = {k: v for k, v in copy.deepcopy(ST).items() if k != KEY_INPUT}
    assert KEY_INPUT not in json.loads(complete(clipped, w, "submit_amendment", less, ids))

    # No leading separator when no element was whole.
    t3 = dumps({"actor": "a", "entries": [e2]})
    c3 = complete(t3[:CLIP_AT], whole_of(t3[:CLIP_AT]), "submit_amendment",
                  {"actor": "a", "entries": [dict(e2, id="S-12", depends_on=["S-11"])]}, ["S-12"])
    assert c3.startswith(t3[: t3.index("[") + 1] + "{"), c3[: t3.index("[") + 10]
    assert json.loads(c3)["entries"][0]["depends_on"] == ["S-11"]


# --- T-661 ------------------------------------------------------------------------------------------------


def test_completion_and_no_state(tmp_path, monkeypatch):
    from unitcheck import replay
    from unitcheck.replay import (
        CLIP_AT,
        CLIP_MARK,
        DRY_RESULT,
        DRY_RUN_INPUT,
        KEY_INPUT,
        REPLAYED_RESULT,
        RESULT_IDS,
        LogLine,
        complete,
        completion,
        is_dry,
        is_repeat,
        line_key,
        no_state,
        result_ids,
        whole_of,
    )
    from unitcheck.runs import Call

    e0, e1, e2 = entries()

    def rec(text):
        return (text[:CLIP_AT] + CLIP_MARK, True) if len(text) > CLIP_AT else (text, False)

    def L(pos, project, tool, body, result, admitted=True):
        return LogLine(position=pos, project=project,
                       call=Call("tool", tool, "POST", path_of(tool, project), rec(body)[0].encode("utf-8"), project),
                       admitted=admitted, cut=rec(body)[1], result=rec(result)[0])

    B = dumps({KEY_INPUT: "k1", "in_response_to": "msg-1", "actor": "a", "entries": [e0, e1, e2]})
    assert len(B) > CLIP_AT and B.index(dumps("k1")) + len(dumps("k1")) < CLIP_AT
    BW = dumps({KEY_INPUT: "k1", "in_response_to": "msg-1", "actor": "a", "entries": [e0]})
    assert len(BW) <= CLIP_AT
    RES = dumps({"created": ["S-10", "S-11", "S-12"]})
    LONG = [f"S-{i}" for i in range(300)]
    RL = dumps({"created": LONG})
    assert len(RL) > CLIP_AT

    assert dict(RESULT_IDS) == {"submit_amendment": "created", "raise_issue": "id", "post_request": "message_id"}
    assert DRY_RESULT[0] != "created"
    assert tuple(REPLAYED_RESULT) == ("replayed", True)

    monkeypatch.setattr(replay, "STORED_INPUTS", SI)
    P = str(tmp_path / "P")
    ids = ("S-10", "S-11", "S-12")

    def recorder(answer=None):
        r = Recorder(lambda line, got: stored_values() if answer is None else answer)
        monkeypatch.setattr(replay, "stored_inputs", r)
        return r

    def done(body_text):
        cut = body_text[:CLIP_AT]
        return complete(cut, whole_of(cut), "submit_amendment", stored_values(), list(ids)).encode("utf-8")

    # 1. A cut amendment completed from the ids its whole result names.
    lines = (L(0, "a", "submit_amendment", B, RES),)
    assert tuple(result_ids(lines[0])) == ids
    r = recorder()
    c = completion(P, lines, 0)
    assert (c.no_state, tuple(c.ids), c.why_not) == (None, ids, None), c
    assert c.body == done(B), c.body
    assert [got for _, got in r.calls] == [ids], r.calls

    # 2. Its created list cut: nothing names the stored inputs.
    lines = (L(0, "a", "submit_amendment", B, RL),)
    assert result_ids(lines[0]) is None
    r = recorder()
    c = completion(P, lines, 0)
    assert c.body is None and c.why_not, c
    assert r.calls == [], r.calls

    # 3. The ids are not stored.
    lines = (L(0, "a", "submit_amendment", B, RES),)
    r = Recorder(lambda line, got: None)
    monkeypatch.setattr(replay, "stored_inputs", r)
    c = completion(P, lines, 0)
    assert c.body is None and c.why_not, c

    # 4. A stored value disagrees.
    bad = stored_values()
    bad["entries"][1]["depends_on"] = ["S-9"]
    recorder(bad)
    c = completion(P, lines, 0)
    assert c.body is None and c.why_not, c

    # 5. A tool with no RESULT_IDS key.
    lines = (L(0, "a", "submit_proposal", B, RES),)
    assert result_ids(lines[0]) is None
    recorder()
    c = completion(P, lines, 0)
    assert c.body is None and c.why_not, c

    # 6. A cut dry run, by the result's first member.
    lines = (L(0, "a", "submit_amendment", B, dumps({DRY_RESULT[0]: DRY_RESULT[1], "created": LONG})),)
    assert lines[0].result.endswith(CLIP_MARK)
    assert is_dry(lines[0]) is True
    assert no_state(lines, 0) == "cut_dry_run"
    r = recorder()
    c = completion(P, lines, 0)
    assert (c.no_state, tuple(c.ids), c.body, c.why_not) == ("cut_dry_run", (), None, None), c
    assert r.calls == [], r.calls

    # 7. A cut dry run, by the body's dry_run.
    dry_body = dumps({DRY_RUN_INPUT: True, KEY_INPUT: "k1", "in_response_to": "msg-1", "entries": [e0, e1, e2]})
    assert len(dry_body) > CLIP_AT
    lines = (L(0, "a", "submit_amendment", dry_body, RES),)
    assert no_state(lines, 0) == "cut_dry_run"
    r = recorder()
    assert completion(P, lines, 0).no_state == "cut_dry_run"
    assert r.calls == [], r.calls

    # 8. The dry marker not first in the result.
    lines = (L(0, "a", "submit_amendment", B, dumps({"created": list(ids), DRY_RESULT[0]: DRY_RESULT[1]})),)
    assert is_dry(lines[0]) is False
    assert no_state(lines, 0) is None

    # 9. A cut keyed repeat, by the replayed marker.
    lines = (L(0, "a", "submit_amendment", B, dumps({"created": ["S-10"], "replayed": True})),)
    assert is_repeat(lines[0]) is True
    assert no_state(lines, 0) == "cut_keyed_repeat"

    # 10. A cut keyed repeat, by a key an earlier admitted line of the same project used.
    lines = (L(0, "a", "submit_amendment", BW, dumps({"created": ["S-1"]})), L(1, "a", "submit_amendment", B, RES))
    assert line_key(lines[1]) == "k1"
    assert no_state(lines, 1) == "cut_keyed_repeat"
    r = recorder()
    assert completion(P, lines, 1).no_state == "cut_keyed_repeat"
    assert r.calls == [], r.calls

    # 11. Near misses of 10: none of them makes the cut line a repeat.
    dry_bw = dumps({DRY_RUN_INPUT: True, KEY_INPUT: "k1", "in_response_to": "msg-1", "actor": "a", "entries": [e0]})
    k2 = dumps({KEY_INPUT: "k2", "in_response_to": "msg-1", "actor": "a", "entries": [e0]})
    near = {
        "other project": ((L(0, "z", "submit_amendment", BW, dumps({"created": ["S-1"]})),
                           L(1, "a", "submit_amendment", B, RES)), 1),
        "dry run": ((L(0, "a", "submit_amendment", dry_bw, dumps({"created": ["S-1"]})),
                     L(1, "a", "submit_amendment", B, RES)), 1),
        "refused": ((L(0, "a", "submit_amendment", BW, dumps({"error": "x"}), admitted=False),
                     L(1, "a", "submit_amendment", B, RES)), 1),
        "other key": ((L(0, "a", "submit_amendment", k2, dumps({"created": ["S-1"]})),
                       L(1, "a", "submit_amendment", B, RES)), 1),
        "keyed line after": ((L(0, "a", "submit_amendment", B, RES),
                              L(1, "a", "submit_amendment", BW, dumps({"created": ["S-1"]}))), 0),
    }
    for label, (lines, i) in near.items():
        assert no_state(lines, i) is None, label
        recorder()
        c = completion(P, lines, i)
        assert c.no_state is None and c.body == done(B), (label, c)


# --- T-662 ------------------------------------------------------------------------------------------------


def test_stored_inputs(tmp_path):
    from mu_spec.codec import ISSUE_ID_KEY, KEY_LOG_NAME, inbox_path, issues_path, record_path
    from mu_spec.keys import KEY_LINE_FIELDS
    from unitcheck.replay import KEY_INPUT, MESSAGE_ID_KEY, RESULT_IDS, STORED_INPUTS, LogLine, stored_inputs
    from unitcheck.runs import Call

    from mu_spec.outside import PROJECTS_SUBDIR

    assert "raise_issue" in STORED_INPUTS and "post_request" in STORED_INPUTS
    IK, MK = STORED_INPUTS["raise_issue"], STORED_INPUTS["post_request"]

    def line_bytes(doc):
        return json.dumps(doc).encode("utf-8") + b"\n"

    def state(prefix, values, id_key, id_value):
        doc = {k: prefix + k for k in values if k != id_key}
        doc[id_key] = id_value
        return doc

    P = tmp_path / "P"
    R = P / PROJECTS_SUBDIR
    manifest = record_path(R, "a")
    manifest.parent.mkdir(parents=True)
    manifest.write_bytes(b'{"name": "a"}')
    issues_path(R).write_bytes(line_bytes(state("first-", IK.values(), ISSUE_ID_KEY, "iss-1"))
                               + line_bytes(state("later-", IK.values(), ISSUE_ID_KEY, "iss-1"))
                               + line_bytes(state("other-", IK.values(), ISSUE_ID_KEY, "iss-2")))
    key_line = {f: "x" for f in KEY_LINE_FIELDS}
    key_line[KEY_LINE_FIELDS[0]] = "k-iss"
    key_line[KEY_LINE_FIELDS[3]] = {RESULT_IDS["raise_issue"]: "iss-1"}
    (manifest.parent / KEY_LOG_NAME).write_bytes(line_bytes(key_line))
    inbox_path(R).write_bytes(line_bytes(state("first-", MK.values(), MESSAGE_ID_KEY, "msg-1"))
                              + line_bytes(state("later-", MK.values(), MESSAGE_ID_KEY, "msg-1")))
    before = files(P)

    cut = '{"target":"' + "y" * 3000
    LI = LogLine(position=0, project="a",
                 call=Call("tool", "raise_issue", "POST", path_of("raise_issue", "a"), cut.encode("utf-8"), "a"),
                 admitted=True, cut=True, result=json.dumps({RESULT_IDS["raise_issue"]: "iss-1"}))
    pr = tool_spec("post_request")
    LM = LogLine(position=1, project=None,
                 call=Call("tool", "post_request", "POST", pr.path, cut.encode("utf-8"), None),
                 admitted=True, cut=True, result=json.dumps({RESULT_IDS["post_request"]: "msg-1"}))

    got = stored_inputs(str(P), LI, ("iss-1",))
    want = {**{i: "first-" + k for i, k in IK.items() if k != ISSUE_ID_KEY},
            **{i: "iss-1" for i, k in IK.items() if k == ISSUE_ID_KEY}, KEY_INPUT: "k-iss"}
    assert got == want, got

    got = stored_inputs(str(P), LI, ("iss-2",))
    assert got == {**{i: "other-" + k for i, k in IK.items() if k != ISSUE_ID_KEY},
                   **{i: "iss-2" for i, k in IK.items() if k == ISSUE_ID_KEY}}, got
    assert KEY_INPUT not in got, got

    assert stored_inputs(str(P), LI, ("iss-9",)) is None

    got = stored_inputs(str(P), LM, ("msg-1",))
    assert got == {**{i: "first-" + k for i, k in MK.items() if k != MESSAGE_ID_KEY},
                   **{i: "msg-1" for i, k in MK.items() if k == MESSAGE_ID_KEY}}, got
    assert KEY_INPUT not in got, got

    assert stored_inputs(str(P), LM, ("msg-9",)) is None
    assert files(P) == before


# --- T-663 ------------------------------------------------------------------------------------------------


def test_project_reads_and_param_values():
    import itertools

    from mu_spec.declarations import TOOLS
    from unitcheck.replay import FURTHER_PARAMS, PROJECT_PARAM, PROJECT_READS, READ_VALUES_MAX, param_values, project_reads

    assert tuple(PROJECT_READS) == tuple(t.name for t in TOOLS if t.method == "GET" and "{project}" in t.path)
    assert set(FURTHER_PARAMS) == set(PROJECT_READS)
    for r in PROJECT_READS:
        names = re.findall(r"\{([^}]+)\}", tool_spec(r).path)
        assert tuple(FURTHER_PARAMS[r]) == tuple(n for n in names if n != PROJECT_PARAM), r
    assert READ_VALUES_MAX == 3
    PO = [r for r in PROJECT_READS if tuple(FURTHER_PARAMS[r]) == ()]
    PF = [r for r in PROJECT_READS if FURTHER_PARAMS[r]]

    cs = project_reads("a b")
    assert [c.name for c in cs] == PO, [c.name for c in cs]
    for c in cs:
        assert (c.kind, c.method, c.body, c.project) == ("tool", "GET", None, "a b"), c
        assert c.path == tool_spec(c.name).path.replace("{project}", "a%20b") and "{" not in c.path, c

    V = {x: ("S-1", "S/1") for r in PF for x in FURTHER_PARAMS[r]}
    cs = project_reads("p", V)
    assert len(cs) == len(PO) + sum(2 ** len(FURTHER_PARAMS[r]) for r in PF), [c.path for c in cs]
    assert [c.name for c in cs[: len(PO)]] == PO
    for c in cs[: len(PO)]:
        assert c.path == tool_spec(c.name).path.replace("{project}", "p"), c
    for c in cs[len(PO):]:
        assert c.name in PF, c
        assert "{" not in c.path, c
        pattern = re.escape(tool_spec(c.name).path.replace("{project}", "p"))
        for x in FURTHER_PARAMS[c.name]:
            pattern = pattern.replace(re.escape("{" + x + "}"), "(?:S-1|S%2F1)")
        assert re.fullmatch(pattern, c.path), c
    for r in PF:
        got = sorted(c.path for c in cs if c.name == r)
        names = FURTHER_PARAMS[r]
        want = []
        for combo in itertools.product(("S-1", "S%2F1"), repeat=len(names)):
            path = tool_spec(r).path.replace("{project}", "p")
            for x, v in zip(names, combo):
                path = path.replace("{" + x + "}", v)
            want.append(path)
        assert got == sorted(want), r

    assert tuple(project_reads("p", None)) == tuple(project_reads("p"))
    if PF:
        n = FURTHER_PARAMS[PF[0]][0]
        less = {k: v for k, v in V.items() if k != n}
        assert not [c for c in project_reads("p", less) if n in FURTHER_PARAMS[c.name]], n

    answers = [b'{"entries":[{"id":"S-2","n":{"id":"S-1"}},{"id":"S-2"},{"id":true},{"id":"S-3"},{"id":"S-4"}]}',
               b"not json"]
    assert param_values(answers, ["id", "slice"]) == ({"id": ("S-2", "S-1", "S-3")}, ("slice",))
    assert param_values([b'{"id": 7, "x": {"id": "7"}, "y": {"id": 1.5}}'], ["id"]) == ({"id": ("7",)}, ())
    assert param_values([], ["id"]) == ({}, ("id",))


# --- T-659 ------------------------------------------------------------------------------------------------


def unit(base, name, label, requests, nonce=False, tweak=None):
    """A scratch install of UNIT_MAIN under base/name, at its start module, and its UnitCommand. Like the
    running unit, it reads a create's project from body 'project' and a fork's from body 'name'."""
    from unitcheck.replay import CREATE_TOOL

    from mu_spec.outside import ENV_NAMES, PROJECTS_SUBDIR
    from startcheck.runner import ENTRY_FILE, UnitCommand

    config = {"host": ENV_NAMES["host"], "port": ENV_NAMES["port"], "state": ENV_NAMES["state_dir"],
              "projects": PROJECTS_SUBDIR, "counter": COUNTER, "create": tool_spec(CREATE_TOOL).path,
              "create_input": "project", "fork_input": "name", "requests": str(requests), "nonce": nonce,
              "tweak": tweak}
    install = base / name
    start = install.joinpath(*ENTRY_FILE)
    start.parent.mkdir(parents=True)
    (start.parent / "__init__.py").write_text("")
    start.write_text(UNIT_MAIN % (config,))
    return UnitCommand(label=label, install_root=str(install))


def segments(requests, with_status=False):
    """The (method, path, body) of each request a scripted unit noted, one list per process, in order; with
    with_status, (method, path, body, status)."""
    out = []
    for text in requests.read_text(encoding="utf-8").split("\n"):
        if not text:
            continue
        doc = json.loads(text)
        if doc.get("start"):
            out.append([])
        else:
            seen = (doc["method"], doc["path"], doc["body"].encode("latin-1"))
            out[-1].append((*seen, doc["status"]) if with_status else seen)
    return out


def same_path(a, b):
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def standalone(word, text):
    return re.search(r"(?<![\w-])" + re.escape(word) + r"(?![\w-])", text) is not None


def run_records():
    """The scripted store's log, positions 0..9."""
    from unitcheck.replay import CLIP_AT, CLIP_MARK, CREATE_TOOL, DRY_RESULT, FORK_TOOL, MADE_NAME_INPUT

    CN, FN = MADE_NAME_INPUT[CREATE_TOOL], MADE_NAME_INPUT[FORK_TOOL]
    e0, e1, e2 = entries()
    W = w_tool()
    B = dumps({"in_response_to": "msg-1", "actor": "a", "entries": [e0, e1, e2]})
    assert len(B) > CLIP_AT
    cut = B[:CLIP_AT] + CLIP_MARK
    res = {"created": ["S-10", "S-11", "S-12"]}
    dry = dumps({DRY_RESULT[0]: DRY_RESULT[1], "created": [f"S-{i}" for i in range(300)]})
    assert len(dry) > CLIP_AT and dry.index('"created"') < CLIP_AT
    amend = path_of("submit_amendment", "a")
    return [
        ("a", path_of(CREATE_TOOL, "a"), 201, {CN: "a"}, {"project": "a"}),                # 0
        ("a", path_of(W, "a"), 200, {"actor": "x", "pos": 1}, {}),                          # 1
        ("a", amend, 200, cut, res),                                                        # 2: cut, admitted
        ("a", amend, 409, cut, {"error": "conflict"}),                                      # 3: cut, refused
        ("a", action_path("emit_tickets", "a"), 202, {}, {}),                               # 4: ship
        ("a", path_of(FORK_TOOL, "a"), 201, {FN: "b"}, {"project": "b"}),                   # 5
        ("b", path_of(W, "b"), 200, {"actor": "x", "pos": 6}, {}),                          # 6
        ("d", path_of(W, "d"), 200, {"actor": "x", "pos": 7}, {}),                          # 7: 'd' never created
        (None, "/no/such/route", 404, {}, {"error": "no such route"}),                      # 8
        ("a", amend, 200, cut, dry[:CLIP_AT] + CLIP_MARK),                                  # 9: cut dry run
    ]


def test_replay_run_scripted(tmp_path, monkeypatch):
    import unitcheck.replay
    from mu_spec.codec import record_path
    from startcheck.ownenv import own_env as launch_env
    from unitcheck.replay import (
        CLIP_AT,
        CLIP_MARK,
        CREATE_TOOL,
        DECLARATION_GAP_S,
        FORK_TOOL,
        GATE_READS,
        INCOMPLETE,
        MADE_NAME_INPUT,
        NO_PROJECT,
        REPLAY_SCRIPT,
        ReplayTally,
        completion,
        read_lines,
        run,
    )
    from unitcheck.runs import Call, confirm

    from mu_spec.outside import PROJECTS_SUBDIR
    from startcheck.runner import UnitCommand

    # The running unit's create_project reads body 'project', fork_project body 'name'.
    CN, FN = MADE_NAME_INPUT[CREATE_TOOL], MADE_NAME_INPUT[FORK_TOOL]
    assert (CN, FN) == ("project", "name"), (CN, FN)
    monkeypatch.setattr(unitcheck.replay, "STORED_INPUTS", SI)
    W = w_tool()
    pr = tool_spec("post_request")
    prompts = tmp_path / "prompts"
    prompts.mkdir()
    own_env = launch_env()

    def read_calls(p):
        return (Call("tool", "get_units", "GET", path_of("get_units", p), None, p),)

    real_launch, real_restore, real_stop = unitcheck.replay.launch, unitcheck.replay.restore, unitcheck.replay.stop
    count = [0]

    def drive(records, answer_for, running_kw=None, rebuilt_kw=None):
        """run over fresh scripted units and a fresh store of records; the report, output and what was seen."""
        count[0] += 1
        here = tmp_path / f"case{count[0]}"
        P = pristine(here / "P", ("a", "b", "d"), records)
        check_root, work = here / "check", here / "work"
        check_root.mkdir(parents=True)
        work.mkdir()
        requests = {"running": here / "running.jsonl", "rebuilt": here / "rebuilt.jsonl"}
        running = unit(here, "running-install", "running", requests["running"], **(running_kw or {}))
        rebuilt = unit(here, "rebuilt-install", "rebuilt", requests["rebuilt"], **(rebuilt_kw or {}))
        noted = []
        recorder = Recorder(lambda line, ids: answer_for(line.position))

        def restoring(*args, **kwargs):
            source = inspect.signature(real_restore).bind(*args, **kwargs).arguments["pristine_store"]
            noted.append(("restore", str(source), time.monotonic()))
            return real_restore(*args, **kwargs)

        def launching(*args, **kwargs):
            bound = inspect.signature(real_launch).bind(*args, **kwargs).arguments
            (cmd,) = [v for v in bound.values() if isinstance(v, UnitCommand)]
            noted.append(("launch", cmd.install_root, time.monotonic()))
            return real_launch(*args, **kwargs)

        def stopping(*args, **kwargs):
            out = real_stop(*args, **kwargs)
            noted.append(("stop", None, time.monotonic()))
            return out

        with monkeypatch.context() as m:
            m.setattr(unitcheck.replay, "stored_inputs", recorder)
            m.setattr(unitcheck.replay, "restore", restoring)
            m.setattr(unitcheck.replay, "launch", launching)
            m.setattr(unitcheck.replay, "stop", stopping)
            report, out = run(running, rebuilt, str(check_root), str(P), str(prompts), own_env,
                              read_calls=read_calls, work=str(work))
            lines = read_lines(str(P))
            completed2 = completion(str(P), lines, 2).body if len(lines) > 2 else None
        got = {k: segments(v) if v.exists() else [] for k, v in requests.items()}
        assert len(got["running"]) >= 2 and len(got["rebuilt"]) >= 1, {k: len(v) for k, v in got.items()}
        # The replay runs: the running unit's first two processes and the rebuilt unit's first; the later ones
        # are the swap runs.
        return {"report": report, "out": out, "noted": noted, "recorder": recorder, "work": work, "P": P,
                "lines": lines, "completed2": completed2, "running": running, "rebuilt": rebuilt,
                "requests": got,
                "replay_runs": {"r1": got["running"][0], "r2": got["running"][1], "b": got["rebuilt"][0]},
                "statuses": {k: segments(v, with_status=True) for k, v in requests.items()},
                "swap_runs": got["running"][2:] + got["rebuilt"][1:]}

    def answer_main(position):
        return stored_values() if position == 2 else None

    def sig(call, body=None):
        return call.method, call.path, call.body if body is None else body

    def posts(segment):
        return sorted((m, p, b) for m, p, b in segment if m == "POST")

    case = drive(run_records(), answer_main)
    report, out, lines = case["report"], case["out"], case["lines"]
    assert len(lines) == 10, lines
    assert report.passed is True, report
    assert report.replayed["a"] == ReplayTally(sent=3, completed=1,
                                               left_out=((3, "cut_refused"), (4, "ship"), (9, "cut_dry_run"))), report.replayed
    assert report.replayed["b"] == ReplayTally(sent=2, completed=0, left_out=()), report.replayed
    assert report.replayed[NO_PROJECT].sent == 1, report.replayed
    assert dict(report.stored_state) == {"d": 1}, report.stored_state
    assert dict(report.ending) == {}, report.ending
    assert report.no_project_ending is None, report.no_project_ending
    assert report.no_project_not_sent == 0, report.no_project_not_sent
    assert tuple(report.unrouted) == (8,), report.unrouted

    # What the units received: never a left-out or stored-state line; line 2 completed, line 9 never asked for.
    body2 = case["completed2"]
    assert body2 is not None
    want_posts = sorted([sig(lines[0].call), sig(lines[1].call), sig(lines[2].call, body2), sig(lines[5].call),
                         sig(lines[6].call), sig(lines[8].call)])
    assert all(line.position != 9 for line, _ in case["recorder"].calls), case["recorder"].calls
    replay_runs = case["replay_runs"]
    r1, r2, b = replay_runs["r1"], replay_runs["r2"], replay_runs["b"]
    create_path = lines[0].call.path
    for label, which, i in (("r1", "running", 0), ("r2", "running", 1), ("b", "rebuilt", 0)):
        made = [(body, status) for m, p, body, status in case["statuses"][which][i] if (m, p) == ("POST", create_path)]
        assert made and json.loads(made[0][0]) == {CN: "a"}, (label, made)
        assert 200 <= made[0][1] < 300, (label, made)  # the start store lacks a
    for label, sent in (("r1", r1), ("r2", r2), ("b", b)):
        assert posts(sent) == want_posts, (label, posts(sent))
        routes = [(m, p) for m, p, _ in sent]
        assert ("POST", "/no/such/route") in routes, label
        after = [(m, p) for m, p in routes[routes.index(("POST", "/no/such/route")) + 1:] if m == "GET"]
        for p in ("a", "b", "d"):
            for gate in GATE_READS:
                pattern = re.escape(path_of(gate, p))
                pattern = re.sub(r"\\\{[^}]+\\\}", "[^/]+", pattern)
                assert any(re.fullmatch(pattern, got) for _, got in after), (label, gate, p)
    assert r1 == b, "the two units were sent different requests"
    assert r1 == r2, "the two declaration runs were sent different requests"

    # The hand-off: one history per replayed project, a fork's prefixed by its source's, then NO_PROJECT.
    def hsig(call):
        return call.kind, call.name, call.method, call.path, call.body

    two = lines[2].call
    want_a = [hsig(lines[0].call), hsig(lines[1].call), (two.kind, two.name, two.method, two.path, body2)]
    assert out is not None
    assert [h.name for h in out.histories] == ["a", "b", NO_PROJECT], out.histories
    h_a, h_b, h_none = out.histories
    assert [hsig(c) for c in h_a.calls] == want_a, h_a.calls
    assert [hsig(c) for c in h_b.calls] == want_a + [hsig(lines[5].call), hsig(lines[6].call)], h_b.calls
    assert [hsig(c) for c in h_none.calls] == [hsig(lines[8].call)], h_none.calls
    for h in out.histories:
        assert h.script == REPLAY_SCRIPT, h.name
        assert confirm(h) == (), (h.name, confirm(h))

    P = case["P"]
    start = Path(out.start_store) / PROJECTS_SUBDIR
    for p in ("a", "b"):
        assert not record_path(start, p).parent.exists(), p
    assert files(record_path(start, "d").parent) == files(record_path(P / PROJECTS_SUBDIR, "d").parent)

    # The declaration gap, and the swap both ways.
    events = case["noted"]
    launches = [(i, what) for i, (kind, what, _) in enumerate(events) if kind == "launch"]
    assert len(launches) >= 4, events
    first_launch, second_launch = launches[0][0], launches[1][0]
    stops = [i for i, (kind, _, _) in enumerate(events) if kind == "stop" and first_launch < i < second_launch]
    assert stops, events
    assert events[second_launch][2] - events[stops[0]][2] >= DECLARATION_GAP_S, events

    def source_of(i):
        return [what for kind, what, _ in events[:i] if kind == "restore"][-1]

    work = case["work"]
    assert any(same_path(root, case["running"].install_root) and same_path(source_of(i), work / "b")
               for i, root in launches), events
    assert any(same_path(root, case["rebuilt"].install_root) and same_path(source_of(i), work / "r1")
               for i, root in launches), events

    # The swap runs send only read_calls' reads and GATE_READS, never a line of the sequence.
    def read_pattern(tool, p):
        return re.sub(r"\\\{[^}]+\\\}", "[^/]+", re.escape(path_of(tool, p)))

    allowed = [read_pattern(tool, p) for tool in ("get_units", *GATE_READS) for p in ("a", "b", "d")]
    assert case["swap_runs"], "no swap run"
    for sent in case["swap_runs"]:
        for m, p, body in sent:
            assert m == "GET" and any(re.fullmatch(a, p.split("?")[0]) for a in allowed), (m, p, body)

    # V1: line 2 cannot be completed; a and its fork b end at stored state, and the check still passes.
    case = drive(run_records(), lambda position: None)
    report, out = case["report"], case["out"]
    assert report.passed is True, report
    assert out is not None
    assert dict(report.ending) == {"a": 2}, report.ending
    assert dict(report.stored_state) == {"a": 6, "b": 2, "d": 1}, report.stored_state
    for p, n in report.stored_state.items():
        print(f"{p}: {INCOMPLETE} ({n} lines not sent)")
    assert set(report.replayed) == {NO_PROJECT}, report.replayed
    for label, sent in case["replay_runs"].items():
        assert posts(sent) == [sig(case["lines"][8].call)], (label, posts(sent))
    assert [h.name for h in out.histories] == [NO_PROJECT], out.histories
    P = case["P"]
    start = Path(out.start_store) / PROJECTS_SUBDIR
    for p in ("a", "b"):
        assert files(record_path(start, p).parent) == files(record_path(P / PROJECTS_SUBDIR, p).parent), p

    # V2: an uncompletable no-project line ends the no-project history; the projects replay on.
    cut_pr = dumps({"type": "comment", "title": "x" * 3000})
    assert len(cut_pr) > CLIP_AT
    extra = [
        (None, pr.path, 200, cut_pr[:CLIP_AT] + CLIP_MARK, {"message_id": "msg-5"}),   # 10
        (None, pr.path, 200, {"type": "comment", "title": "t"}, {"message_id": "msg-6"}),  # 11
        (None, "/no/such/route2", 404, {}, {"error": "no such route"}),             # 12
        ("b", path_of(W, "b"), 200, {"actor": "x", "pos": 13}, {}),                 # 13
    ]
    case = drive(run_records() + extra, answer_main)
    report, lines = case["report"], case["lines"]
    assert report.passed is True, report
    assert report.no_project_ending == 10, report.no_project_ending
    assert report.no_project_not_sent == 3, report.no_project_not_sent
    for label, sent in case["replay_runs"].items():
        paths = [p for _, p, _ in sent]
        assert pr.path not in paths and "/no/such/route2" not in paths, (label, paths)
        assert sig(lines[8].call) in sent and sig(lines[13].call) in sent, label

    # V3: the rebuilt unit answers line 6 with one byte changed.
    case = drive(run_records(), answer_main, rebuilt_kw={"tweak": f"POST {path_of(W, 'b')}"})
    assert case["report"].passed is False, case["report"]
    assert any(standalone("b", str(f)) and standalone("6", str(f)) and W in str(f)
               for f in case["report"].failures), case["report"].failures
    assert case["out"] is None

    # V4: the running unit adds a per-run random value to every answer, a field nothing declares.
    case = drive(run_records(), answer_main, running_kw={"nonce": True})
    assert case["report"].passed is False, case["report"]
    assert any(re.search(r"nonce(?![\w-])", str(f)) for f in case["report"].failures), case["report"].failures
    assert case["out"] is None
