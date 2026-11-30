"""unitcheck.replay: the replay check's lines, cut-body rebuild and run (T-319, T-320, T-550, T-324).

test_lines_classify_start_store reads a scratch pristine store's log, classifies its lines and builds a start
store from it; test_whole_of_and_agreement and test_complete_and_rebuild judge the reading of a cut body, the
value agreement and the completion over literal bodies and records; test_replay_run_scripted drives run over
scripted running and rebuilt units launched through the shared launch. Each scripted unit's listener is a
ThreadingHTTPServer on the injected host and port. The modules under test are imported inside each test, so
while they are absent only these tests fail.
"""

import copy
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
CALL_INPUTS = ("in_response_to", "actor")  # the inputs every write carries beside its own
COUNTER = "scripted-counter.json"  # the scripted unit's own file in a project folder, beside the stored record

# A scripted unit, configured by CONFIG. It keeps CONFIG["counter"] in <store root>/<projects>/<p>/ per project;
# a project is present when its folder is. POST CONFIG["create"] makes the project its body names under
# CONFIG["create_input"] (409 when present); POST /projects/<p>/fork makes the one named under
# CONFIG["fork_input"] with <p>'s count (404 when <p> is absent, 409 when the new one is present); any other POST
# under /projects/<p>/ adds one to <p>'s count and any GET there reads it (404 when <p> is absent); any other
# path answers 404. Every answer is its JSON doc, sorted keys. CONFIG["nonce"] adds one random value per process
# to every answer; CONFIG["tweak"] ("<method> <path>") changes one byte of that request's answer. Every request
# but GET /health is noted in CONFIG["requests"], after a {"start": true} line each process writes first.
UNIT_MAIN = r'''
import json, os, random, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CONFIG = %r
LOCK = threading.Lock()
NONCE = random.SystemRandom().randrange(1, 10 ** 12)


def root():
    return os.path.join(os.environ[CONFIG["state"]], CONFIG["projects"])


def present(project):
    return os.path.isdir(os.path.join(root(), project))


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
            note({"method": self.command, "path": self.path, "body": body.decode("latin-1")})
            with LOCK:
                status, doc = answer(self.command, path, body)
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


def filled(path, project):
    return "/" + re.sub(r"\{[^}]+\}", quote(project, safe=""), path).lstrip("/")


def tool_route(name, project):
    """(method, path) of the named tool on project, its pattern filled."""
    from mu_spec.declarations import TOOLS

    (spec,) = [t for t in TOOLS if t.name == name]
    return spec.method, filled(spec.path, project)


def action_route(name, project):
    """(method, path) of the named action on project, its pattern filled."""
    from mu_spec.declarations import ACTIONS

    (spec,) = [a for a in ACTIONS if a.name == name]
    return spec.method, filled(spec.path, project)


def named_input(tool, besides=()):
    """The tool's one required input naming a project, other than besides and the call inputs."""
    from mu_spec.tools.schemas import BY_NAME

    shape = BY_NAME[tool].input_schema
    (named,) = [k for k in shape.get("required", ()) if k not in besides and k not in CALL_INPUTS]
    return named


def body_text(doc):
    """A body in the text form a mutation record holds it in."""
    from unitcheck.replay import BODY_SEPARATORS

    return json.dumps(doc, separators=BODY_SEPARATORS, ensure_ascii=False)


def dumps(v):
    from unitcheck.replay import BODY_SEPARATORS

    return json.dumps(v, separators=BODY_SEPARATORS)


def clipped_text(doc):
    """doc's body text as a mutation record keeps it when clipped: the first CLIP_AT characters, then CLIP_MARK."""
    from unitcheck.replay import CLIP_AT, CLIP_MARK

    text = body_text(doc)
    assert len(text) > CLIP_AT, len(text)
    return text[:CLIP_AT] + CLIP_MARK


# Each mutation line: (project, method, path, body text, status).
def create_line(project, status=201):
    from unitcheck.replay import CREATE_TOOL

    method, path = tool_route(CREATE_TOOL, project)
    doc = {named_input(CREATE_TOOL): project, "in_response_to": "msg-0", "actor": "x"}
    return project, method, path, body_text(doc), status


def fork_line(source, project, status=201):
    from unitcheck.replay import FORK_SOURCE_INPUT, FORK_TOOL

    method, path = tool_route(FORK_TOOL, source)
    doc = {FORK_SOURCE_INPUT: source, named_input(FORK_TOOL, (FORK_SOURCE_INPUT,)): project,
           "in_response_to": "msg-0", "actor": "x"}
    return project, method, path, body_text(doc), status


def write_line(project):
    method, path = tool_route("raise_issue", project)
    return project, method, path, body_text({"title": "w", "actor": "x"}), 200


def amend_line(project, text, status):
    method, path = tool_route("submit_amendment", project)
    return project, method, path, text, status


def emit_line(project):
    method, path = action_route("emit_tickets", project)
    return project, method, path, body_text({}), 202


def unrouted_line():
    return None, "POST", "/no/such/route", body_text({}), 404


def write_log(projects_dir, lines):
    """projects_dir's log: each line a mutation record under LINE_FIELDS, None an event record."""
    from mu_spec.codec import (
        EVENT_KINDS,
        MUTATION_KIND,
        encode_log_line,
        log_path,
        new_log_record,
        with_seq,
    )
    from unitcheck.replay import LINE_FIELDS

    event_kind = min(k for k in EVENT_KINDS if k != MUTATION_KIND)
    out = b""
    for seq, line in enumerate(lines, 1):
        if line is None:
            record = new_log_record(event_kind, None, [], {}, AT)
        else:
            project, method, path, body, status = line
            facts = {LINE_FIELDS["method"]: method, LINE_FIELDS["path"]: path, LINE_FIELDS["body"]: body,
                     LINE_FIELDS["status"]: status}
            record = new_log_record(MUTATION_KIND, project, [], facts, AT)
        out += encode_log_line(with_seq(record, seq))
    log_path(projects_dir).write_bytes(out)


def write_record(projects_dir, project):
    from mu_spec.codec import ProjectRecord, encode_record, record_path

    path = record_path(projects_dir, project)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(encode_record(ProjectRecord(project, {"name": project})))


def pristine(base, projects, lines):
    """A scratch pristine store root: a record per project, an inbox and the log of lines."""
    from mu_spec.codec import inbox_path

    from mu_spec.outside import PROJECTS_SUBDIR

    projects_dir = base / PROJECTS_SUBDIR
    projects_dir.mkdir(parents=True)
    for p in projects:
        write_record(projects_dir, p)
    inbox_path(projects_dir).write_bytes(b'{"id": "msg-0"}\n')
    write_log(projects_dir, lines)
    return base


def files(root):
    """Every file under root by its relative path, with its bytes."""
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def entries():
    e0 = {"layer": "S", "title": "first", "derives_from": ["A-1"]}
    e1 = {"layer": "S", "title": "second", "derives_from": ["A-1"], "depends_on": ["#0"]}
    e2 = {"layer": "S", "title": "x" * 3000, "derives_from": ["A-1"], "depends_on": ["#1"]}
    return e0, e1, e2


def amendment_doc():
    return {"in_response_to": "msg-1", "actor": "a", "entries": list(entries()), "idempotency_key": "k"}


def stored_amendment():
    """R: the stored amendment the cut amendment body came from."""
    e0, e1, e2 = entries()
    return {"id": "am-9", "in_response_to": "msg-1", "actor": "a", "slice": "s", "at": 1764100000.5,
            "entries": [dict(e0, id="S-10", body=""), dict(e1, id="S-11", depends_on=["S-10"]),
                        dict(e2, id="S-12", depends_on=["S-11"])]}


def test_lines_classify_start_store(tmp_path):
    from mu_spec.codec import inbox_path, log_path, record_path
    from unitcheck.replay import (
        CREATE_TOOL,
        REPLAY_SCRIPT,
        build_start_store,
        classify,
        read_lines,
    )
    from unitcheck.runs import ReplayHistory, confirm

    from mu_spec.outside import PROJECTS_SUBDIR

    body = body_text({"in_response_to": "msg-1", "actor": "a",
                      "entries": [{"layer": "S", "title": "one" + LS + "two", "derives_from": ["A-1"]}]})
    assert LS in body
    P = pristine(tmp_path / "P", ("a", "b", "c", "d", "x"), [
        create_line("a"),
        None,
        amend_line("a", body, 200),
        fork_line("a", "b"),
        fork_line("x", "c"),
        write_line("d"),
        create_line("e", status=409),
        unrouted_line(),
    ])

    lines = read_lines(str(P))
    assert len(lines) == 7, lines
    assert [line.position for line in lines] == list(range(7)), lines
    assert [line.project for line in lines] == ["a", "a", "b", "c", "d", "e", None], lines
    # The U+2028 stays inside line 1's body: the log is split on newline only.
    assert LS in lines[1].call.body.decode("utf-8"), lines[1].call.body
    assert lines[0].call.kind == "tool" and lines[0].call.name == CREATE_TOOL, lines[0]
    assert lines[6].call.kind == "unrouted" and lines[6].call.name == "", lines[6]
    assert confirm(ReplayHistory("one", REPLAY_SCRIPT, (lines[6].call,))) == ()
    assert lines[5].admitted is False, lines[5]
    assert [line.admitted for line in lines[:5]] == [True] * 5, lines

    c = classify(lines, ("a", "b", "c", "d", "x"))
    assert tuple(c.replayed) == ("a", "b"), c
    assert tuple(c.stored_state) == ("c", "d", "e", "x"), c
    assert dict(c.source) == {"b": "a"}, c

    out = tmp_path / "out"
    build_start_store(str(P), ("a", "b"), str(out))
    removed = []
    for p in ("a", "b"):
        assert not record_path(out / PROJECTS_SUBDIR, p).parent.exists(), p
        removed.append(record_path(P / PROJECTS_SUBDIR, p).parent.relative_to(P).as_posix() + "/")
    want = {rel: b for rel, b in files(P).items() if not any(rel.startswith(r) for r in removed)}
    for kept in (inbox_path(P / PROJECTS_SUBDIR), log_path(P / PROJECTS_SUBDIR)):
        assert kept.relative_to(P).as_posix() in want, kept
    got = files(out)
    assert set(got) == set(want), (sorted(got), sorted(want))
    for rel, data in want.items():
        assert got[rel] == data, rel


def test_whole_of_and_agreement():
    from unitcheck.replay import CLIP_AT, agrees, same, whole_of

    e0, e1, e2 = entries()

    # whole_of: the whole inputs and whole elements before the cut, and the offset just after the last.
    t = dumps({"in_response_to": "msg-1", "actor": "a", "entries": [e0, e1, e2], "idempotency_key": "k"})
    w = whole_of(t[:CLIP_AT])
    assert list(w.inputs) == ["in_response_to", "actor"], w
    assert (w.inputs["in_response_to"], w.inputs["actor"]) == ("msg-1", "a"), w
    assert w.cut_input == "entries", w
    assert tuple(w.elements) == (e0, e1), w.elements
    assert w.end == t.index(dumps(e1)) + len(dumps(e1)), (w.end, CLIP_AT)

    t2 = dumps({"actor": "a", "in_response_to": "x" * 3000})
    w2 = whole_of(t2[:CLIP_AT])
    assert dict(w2.inputs) == {"actor": "a"}, w2
    assert w2.cut_input is None and tuple(w2.elements) == (), w2
    assert w2.end == t2.index(dumps("a")) + len(dumps("a")), w2.end

    t3 = dumps({"actor": "a", "entries": [e2]})
    w3 = whole_of(t3[:CLIP_AT])
    assert w3.cut_input == "entries" and tuple(w3.elements) == (), w3
    assert w3.end == t3.index("[") + 1, w3.end

    # same: values, never text; '#N' by allocated id; bool never a number; objects by the given keys.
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

    # agrees: a slice beyond the cut, a stored time and a stored body '' the caller omitted are not compared.
    R = stored_amendment()
    assert agrees(w, "submit_amendment", R) is True
    other = copy.deepcopy(R)
    other["entries"][1]["depends_on"] = ["S-9"]
    assert agrees(w, "submit_amendment", other) is False
    assert agrees(w, "submit_amendment", dict(copy.deepcopy(R), actor="b")) is False
    assert agrees(w, "submit_amendment", dict(copy.deepcopy(R), entries=R["entries"][:1])) is False


def without_defaults(v):
    """v, deep-copied, with every 'default' key removed at any depth."""
    if isinstance(v, Mapping):
        return {k: without_defaults(x) for k, x in v.items() if k != "default"}
    if isinstance(v, list):
        return [without_defaults(x) for x in v]
    return copy.deepcopy(v)


def test_complete_and_rebuild(monkeypatch):
    import dataclasses

    from unitcheck import replay
    from unitcheck.replay import (
        CLIP_AT,
        CLIP_MARK,
        REBUILDABLE,
        LogLine,
        complete,
        rebuild,
        whole_of,
    )
    from unitcheck.runs import Call

    from mu_spec.tools.schemas import BY_NAME

    e0, e1, _ = entries()
    t = dumps(amendment_doc())
    clipped = t[:CLIP_AT]
    w = whole_of(clipped)
    R = stored_amendment()
    R["dry_run"] = False
    R["idempotency_key"] = "k"
    R["entries"][2]["body"] = ""

    DECL = BY_NAME["submit_amendment"]
    SHAPE = DECL.input_schema
    P0 = without_defaults(SHAPE)
    P1 = copy.deepcopy(P0)
    P1["properties"]["dry_run"]["default"] = False
    items = P1["properties"]["entries"].setdefault("items", {})
    items.setdefault("properties", {})["body"] = {"type": "string", "default": ""}

    def expected_keys(S):
        props = S["properties"]
        return [k for k in props if k in R and k not in ("in_response_to", "actor", "entries")
                and not ("default" in props[k] and R[k] == props[k]["default"])]

    def after_entries(d):
        keys = list(d)
        return keys[keys.index("entries") + 1:]

    def under(S):
        monkeypatch.setattr(replay, "BY_NAME", {**BY_NAME, "submit_amendment": dataclasses.replace(DECL, input_schema=S)})
        return complete(clipped, w, "submit_amendment", R)

    # Under the real shape: the clipped text kept, the rest from R in the shape's order.
    c = complete(clipped, w, "submit_amendment", R)
    assert c.startswith(clipped[: w.end]), (w.end, c[: w.end + 40])
    d = json.loads(c)
    assert d["entries"][:2] == [e0, e1], d["entries"][:2]
    third = d["entries"][2]
    assert "id" not in third, third
    assert third["title"] == "x" * 3000
    assert third["depends_on"] == ["#1"], third["depends_on"]
    assert after_entries(d) == expected_keys(SHAPE), (after_entries(d), expected_keys(SHAPE))
    assert "id" not in d and "at" not in d, d
    assert set(d) <= set(SHAPE["properties"]), set(d) - set(SHAPE["properties"])

    # P0 declares no default: a falsy or empty value is written all the same.
    c0 = under(P0)
    d0 = json.loads(c0)
    assert d0.get("dry_run", "absent") is False, d0
    assert d0["entries"][2].get("body", "absent") == "", d0["entries"][2]
    assert after_entries(d0) == expected_keys(P0), (after_entries(d0), expected_keys(P0))
    assert "dry_run" in expected_keys(P0) and "idempotency_key" in expected_keys(P0), expected_keys(P0)

    # P1 declares dry_run's default False and an item default body '': both are left out, nothing else.
    c1 = under(P1)
    d1 = json.loads(c1)
    assert "dry_run" not in d1, d1
    assert "body" not in d1["entries"][2], d1["entries"][2]
    assert "idempotency_key" in d1, d1
    assert after_entries(d1) == expected_keys(P1), (after_entries(d1), expected_keys(P1))
    assert c0.startswith(clipped[: w.end]) and c1.startswith(clipped[: w.end])
    monkeypatch.setattr(replay, "BY_NAME", BY_NAME)

    assert REBUILDABLE == {"submit_amendment": "amendment", "raise_issue": "issue", "post_request": "request"}
    method, path = tool_route("submit_amendment", "p")
    line = LogLine(position=2, project="p", call=Call("tool", "submit_amendment", method, path,
                                                      (clipped + CLIP_MARK).encode("utf-8"), "p"),
                   admitted=True, cut=True)

    claimed = set()
    r = rebuild(line, [R], claimed)
    assert r is not None
    assert (r.body, r.record_id, r.ambiguous) == (c.encode("utf-8"), "am-9", False), r
    assert claimed == {"am-9"}, claimed

    R2 = dict(R, id="am-10")
    claimed = set()
    r = rebuild(line, [R, R2], claimed)
    assert r is not None and (r.record_id, r.ambiguous) == ("am-9", True), r
    r = rebuild(line, [R, R2], claimed)
    assert r is not None and (r.record_id, r.ambiguous) == ("am-10", False), r

    assert rebuild(line, [dict(R, actor="b")], set()) is None
    relabelled = LogLine(position=2, project="p", call=Call("tool", "set_labels", method, path,
                                                            (clipped + CLIP_MARK).encode("utf-8"), "p"),
                         admitted=True, cut=True)
    assert rebuild(relabelled, [R], set()) is None


def unit(base, name, label, requests, nonce=False, tweak=None):
    """A scratch install of UNIT_MAIN under base/name, at its start module, and its UnitCommand."""
    from unitcheck.replay import CREATE_TOOL, FORK_SOURCE_INPUT, FORK_TOOL

    from mu_spec.outside import ENV_NAMES, PROJECTS_SUBDIR
    from startcheck.runner import ENTRY_FILE, UnitCommand

    config = {"host": ENV_NAMES["host"], "port": ENV_NAMES["port"], "state": ENV_NAMES["state_dir"],
              "projects": PROJECTS_SUBDIR, "counter": COUNTER, "create": tool_route(CREATE_TOOL, "q")[1],
              "create_input": named_input(CREATE_TOOL), "fork_input": named_input(FORK_TOOL, (FORK_SOURCE_INPUT,)),
              "requests": str(requests), "nonce": nonce, "tweak": tweak}
    install = base / name
    start = install.joinpath(*ENTRY_FILE)
    start.parent.mkdir(parents=True)
    (start.parent / "__init__.py").write_text("")
    start.write_text(UNIT_MAIN % (config,))
    return UnitCommand(label=label, install_root=str(install))


def segments(requests):
    """The (method, path, body) of each request a scripted unit noted, one list per process, in order."""
    out = []
    for text in requests.read_text(encoding="utf-8").split("\n"):
        if not text:
            continue
        doc = json.loads(text)
        if doc.get("start"):
            out.append([])
        else:
            out[-1].append((doc["method"], doc["path"], doc["body"].encode("latin-1")))
    return out


def same_path(a, b):
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def standalone(word, text):
    return re.search(r"(?<![\w-])" + re.escape(word) + r"(?![\w-])", text) is not None


def test_replay_run_scripted(tmp_path, monkeypatch):
    import unitcheck.replay
    from mu_spec.codec import record_path
    from unitcheck.replay import (
        DECLARATION_GAP_S,
        GATE_READS,
        NO_PROJECT,
        REPLAY_SCRIPT,
        read_lines,
        rebuild,
        run,
    )
    from unitcheck.runs import Call, confirm

    from mu_spec.outside import PROJECTS_SUBDIR
    from startcheck.runner import UnitCommand

    cut =clipped_text(amendment_doc())
    P = pristine(tmp_path / "P", ("a", "b", "d"), [
        create_line("a"),                 # 0
        write_line("a"),                  # 1
        amend_line("a", cut, 200),        # 2: cut, admitted
        amend_line("a", cut, 400),        # 3: cut, refused
        emit_line("a"),                   # 4
        fork_line("a", "b"),              # 5
        write_line("b"),                  # 6
        write_line("d"),                  # 7: 'd' has no creation line
        unrouted_line(),                  # 8
    ])
    lines = read_lines(str(P))
    assert len(lines) == 9, lines
    prompts = tmp_path / "prompts"
    prompts.mkdir()
    own_env = dict(os.environ)

    def read_calls(p):
        method, path = tool_route("get_units", p)
        return (Call("tool", "get_units", method, path, None, p),)

    real_launch, real_restore, real_stop = unitcheck.replay.launch, unitcheck.replay.restore, unitcheck.replay.stop
    count = [0]

    def drive(records, running_kw=None, rebuilt_kw=None):
        """run over fresh scripted units, P's amendments of 'a' being records; the report, output and records."""
        count[0] += 1
        here = tmp_path / f"case{count[0]}"
        check_root, work = here / "check", here / "work"
        check_root.mkdir(parents=True)
        work.mkdir()
        requests = {"running": here / "running.jsonl", "rebuilt": here / "rebuilt.jsonl"}
        running = unit(here, "running-install", "running", requests["running"], **(running_kw or {}))
        rebuilt = unit(here, "rebuilt-install", "rebuilt", requests["rebuilt"], **(rebuilt_kw or {}))
        noted, asked = [], []

        # P's stored amendments of 'a', as stored_records gives them, are the records of this case.
        def stored_records(pristine_store, project, kind):
            asked.append((project, kind))
            if (project, kind) == ("a", "amendment"):
                return tuple(copy.deepcopy(r) for r in records)
            return ()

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
            m.setattr(unitcheck.replay, "stored_records", stored_records)
            m.setattr(unitcheck.replay, "restore", restoring)
            m.setattr(unitcheck.replay, "launch", launching)
            m.setattr(unitcheck.replay, "stop", stopping)
            report, out = run(running, rebuilt, str(check_root), str(P), str(prompts), own_env,
                              read_calls=read_calls, work=str(work))
        return {"report": report, "out": out, "noted": noted, "asked": asked, "work": work,
                "running": running, "rebuilt": rebuilt,
                "requests": {k: segments(v) if v.exists() else [] for k, v in requests.items()}}

    R = stored_amendment()
    case = drive([R])
    report, out = case["report"], case["out"]
    assert report.passed is True, report
    assert ("a", "amendment") in case["asked"], case["asked"]
    tally_a = report.replayed["a"]
    assert (tally_a.rebuilt, tuple(tally_a.ambiguous), tuple(tally_a.left_out)) == (1, (), (3, 4)), tally_a
    assert report.replayed["a"].sent + report.replayed["b"].sent == 5, report.replayed
    assert dict(report.stored_state) == {"d": 1}, report.stored_state
    assert tuple(report.unrouted) == (8,), report.unrouted

    # What the units received: never the left-out lines or the stored-state write; line 2 rebuilt.
    rebuilt_body = rebuild(lines[2], [R], set()).body
    run_segments, rebuilt_segments = case["requests"]["running"], case["requests"]["rebuilt"]
    assert len(run_segments) >= 2 and len(rebuilt_segments) >= 1, (len(run_segments), len(rebuilt_segments))
    r1, r2, b = run_segments[0], run_segments[1], rebuilt_segments[0]
    emit = action_route("emit_tickets", "a")
    amend = tool_route("submit_amendment", "a")
    write_d = tool_route("raise_issue", "d")
    for label, sent in (("r1", r1), ("r2", r2), ("b", b)):
        routes = [(m, p) for m, p, _ in sent]
        assert emit not in routes, label
        assert write_d not in routes, label
        assert [body for m, p, body in sent if (m, p) == amend] == [rebuilt_body], label
        assert ("POST", "/no/such/route") in routes, label
        last = routes.index(("POST", "/no/such/route"))
        after = routes[last + 1:]
        for p in ("a", "b", "d"):
            for gate in GATE_READS:
                assert tool_route(gate, p) in after, (label, gate, p)
    assert r1 == b, "the two units were sent different requests"
    assert r1 == r2, "the two declaration runs were sent different requests"

    # The hand-off: one history per replayed project, a fork's prefixed by its source's, then NO_PROJECT.
    def sig(call):
        return call.kind, call.name, call.method, call.path, call.body

    line2 = lines[2].call
    want_a = [sig(lines[0].call), sig(lines[1].call),
              (line2.kind, line2.name, line2.method, line2.path, rebuilt_body)]
    assert out is not None
    assert [h.name for h in out.histories] == ["a", "b", NO_PROJECT], out.histories
    h_a, h_b, h_none = out.histories
    assert [sig(c) for c in h_a.calls] == want_a, h_a.calls
    assert [sig(c) for c in h_b.calls] == want_a + [sig(lines[5].call), sig(lines[6].call)], h_b.calls
    assert [sig(c) for c in h_none.calls] == [sig(lines[8].call)], h_none.calls
    for h in out.histories:
        assert h.script == REPLAY_SCRIPT, h.name
        assert confirm(h) == (), (h.name, confirm(h))

    start = Path(out.start_store) / PROJECTS_SUBDIR
    for p in ("a", "b"):
        assert not record_path(start, p).parent.exists(), p
    d_start = record_path(start, "d").parent
    d_pristine = record_path(P / PROJECTS_SUBDIR, "d").parent
    assert files(d_start) == files(d_pristine)

    # The declaration gap, and the swap both ways.
    events = case["noted"]
    launches = [(i, what) for i, (kind, what, _) in enumerate(events) if kind == "launch"]
    assert len(launches) >= 5, events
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

    # Variants, each a fresh run.
    case = drive([R, dict(copy.deepcopy(R), id="am-10")])
    assert case["report"].passed is True, case["report"]
    assert tuple(case["report"].replayed["a"].ambiguous) == (2,), case["report"].replayed["a"]

    case = drive([dict(copy.deepcopy(R), actor="b")])
    assert case["report"].passed is False, case["report"]
    assert any(standalone("a", f) and standalone("2", f) for f in case["report"].failures), case["report"].failures
    assert case["out"] is None

    write_b = tool_route("raise_issue", "b")
    case = drive([R], rebuilt_kw={"tweak": f"{write_b[0]} {write_b[1]}"})
    assert case["report"].passed is False, case["report"]
    assert any(standalone("b", f) and standalone("6", f) and "raise_issue" in f
               for f in case["report"].failures), case["report"].failures
    assert case["out"] is None

    case = drive([R], running_kw={"nonce": True})
    assert case["report"].passed is False, case["report"]
    assert any("nonce" in f for f in case["report"].failures), case["report"].failures
    assert case["out"] is None
