"""unitcheck.invariants: the invariants check's facts, builders and tables, and its judgements over scripted units.

test_projects_and_facts judges stored_projects, the fact tables, elements and facts_of over answers built from
FACT_SOURCES by doc() and answers() (T-672); test_facts_runs drives one scripted unit as both units and judges
the facts and details runs' histories and the answers facts_of is given (T-673); test_build_and_tables judges
build, unformed_of, membership and the declared tables over hand-made Facts (T-674); test_invariants_judgements
drives scripted running and rebuilt units, through the shared launch, from scratch pristine stores (T-675).
Each scripted unit keeps one manifest per project, answers every FACT_SOURCES read in the form FACT_SOURCES
declares (built from FACT_SOURCES itself, never retyped), refuses each ATTEMPTS attempt with 400 and a message
holding that attempt's marker read from ATTEMPTS, and admits the repeated member. The basename is unique under
tests/ (the end-to-end test is tests/acceptance/test_invariants_end_to_end.py). The modules under test are
imported inside each test, so while they are absent only these tests fail.
"""

import inspect
import json
import os
import re
from pathlib import Path

# A scripted unit, configured by CONFIG. It keeps <state>/<projects>/<p>/<CONFIG["record"]> per project, a JSON
# doc {"spine": [rows], "detail": {id: fields}, "proposed": {slice: members}, "issues": [rows]}, re-read on
# every request; rows are keyed by ELEMENT_FIELDS names. A GET matching a FACT_SOURCES tool answers the facts of
# that tool laid out as CONFIG["sources"] (FACT_SOURCES) says, the store read from CONFIG["store_rows"], the
# detail read of an id the spine lists from its "detail" fields (superseded_by None and supersedes [] by
# default) and 404 for any other id; the status is CONFIG["status"][tool][project] when given. A GET matching a
# CONFIG["other_read"] regex answers its text; every POST answers 400 when CONFIG["refuse_posts"]. A POST
# matching a CONFIG["tools"] tool is classed as one attempt and answered: CONFIG["override"][attempt] when
# given; the repeated member stored collapsed or twice, or refused, as CONFIG["member"] says, with one
# change-log line when CONFIG["log_member"]; any other attempt refused with 400 and its marker. An attempt in
# CONFIG["rewrite"] first rewrites its project's manifest with the same content in other bytes. Any other
# request answers 200 {}. Every request is noted in CONFIG["requests"], with its answer.
UNIT_MAIN = r'''
import json, os, re, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CONFIG = %r
LOCK = threading.Lock()


def record(project):
    return os.path.join(os.environ[CONFIG["state"]], CONFIG["projects"], project, *CONFIG["record"])


def load(project):
    with open(record(project), "rb") as f:
        return json.loads(f.read())


def save(project, doc, indent=None):
    with open(record(project), "wb") as f:
        f.write(json.dumps(doc, indent=indent).encode())


def note(what):
    with open(CONFIG["log"], "ab") as f:
        f.write(json.dumps({"kind": "mutation", "what": what}).encode() + b"\n")


def placed(doc, path, value):
    if not path:
        return value
    doc = {} if doc is None else doc
    at = doc
    for step in path[:-1]:
        at = at.setdefault(step, {})
    at[path[-1]] = value
    return doc


def laid(fact, value):
    src = CONFIG["sources"][fact]
    if src["shape"] == "list":
        return [{src["keys"][n]: v for n, v in el.items()} for el in value]
    if src["shape"] == "one":
        return {src["keys"][n]: v for n, v in value.items()}
    return value


def fact_value(fact, groups):
    if fact == CONFIG["store_fact"]:
        return CONFIG["store_rows"]
    doc = load(groups["project"])
    if fact == CONFIG["detail_fact"]:
        ident = groups[CONFIG["detail_param"]]
        if ident not in [r["id"] for r in doc["spine"]]:
            return None
        el = {"id": ident, "superseded_by": None, "supersedes": []}
        el.update(doc["detail"].get(ident, {}))
        return el
    return doc[fact]


def read_answer(tool, groups):
    out = None
    for fact in CONFIG["reads"][tool]["facts"]:
        value = fact_value(fact, groups)
        if value is None:
            return 404, b'{"error": "no such entry"}'
        out = placed(out, CONFIG["sources"][fact]["path"], laid(fact, value))
    return CONFIG["status"].get(tool, {}).get(groups.get("project"), 200), json.dumps(out).encode()


def walk(x):
    if isinstance(x, dict):
        yield x
        for v in x.values():
            yield from walk(v)
    elif isinstance(x, list):
        for v in x:
            yield from walk(v)


def attempt_of(tool, body):
    if tool == "submit_amendment":
        found = list(walk(body.get("entries")))
        if any("id" in d for d in found):
            return "entry_id"
        if any(CONFIG["slice_key"] in d for d in found):
            return "entry_slice_key"
        return "second_successor"
    if tool == "split_slice":
        return "split_foreign_member" if body.get("into") == CONFIG["new_slice"] else "split_into_existing"
    proposal = body.get("proposal")
    values = list(proposal.values()) if isinstance(proposal, dict) else []
    if any(not isinstance(v, list) for v in values):
        return "proposal_not_list"
    if any(len(v) != len(set(v)) for v in values):
        return "repeated_member"
    return "proposed_twice"


def write_answer(tool, project, body):
    attempt = attempt_of(tool, body)
    if attempt in CONFIG["rewrite"]:
        save(project, load(project), indent=1)
    if attempt in CONFIG["override"]:
        status, text = CONFIG["override"][attempt]
        return status, text.encode()
    if attempt == "repeated_member":
        if CONFIG["member"] == "refuse":
            return 400, json.dumps({"error": "slice member repeated"}).encode()
        doc = load(project)
        doc["proposed"] = {name: list(dict.fromkeys(members)) if CONFIG["member"] == "collapse" else list(members)
                           for name, members in body["proposal"].items()}
        save(project, doc)
        if CONFIG["log_member"]:
            note("submit_proposal " + project)
        return 200, json.dumps({"ok": True}).encode()
    return 400, json.dumps({"error": "refused " + attempt + ": " + CONFIG["markers"][attempt]}).encode()


def answer(method, path, raw):
    if method == "GET":
        for tool, spec in CONFIG["reads"].items():
            m = re.fullmatch(spec["regex"], path)
            if m:
                return read_answer(tool, m.groupdict())
        if CONFIG["other_read"] is not None:
            regexes, text = CONFIG["other_read"]
            if any(re.fullmatch(r, path) for r in regexes):
                return 200, text.encode()
    if method == "POST" and CONFIG["refuse_posts"]:
        return 400, b'{"error": "refused"}'
    for tool, tool_method, regex in CONFIG["tools"]:
        m = re.fullmatch(regex, path)
        if method == tool_method and m:
            try:
                body = json.loads(raw or b"{}")
            except ValueError:
                return 400, b'{"error": "invalid JSON"}'
            return write_answer(tool, m.group("project"), body)
    return 200, b"{}"


class Handler(BaseHTTPRequestHandler):
    def _answer(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        with LOCK:
            status, out = answer(self.command, self.path.split("?")[0], raw)
            line = {"method": self.command, "path": self.path, "body": raw.decode("latin-1"),
                    "status": status, "answer": out.decode("latin-1")}
            with open(CONFIG["requests"], "a") as f:
                f.write(json.dumps(line) + "\n")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _answer

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    ThreadingHTTPServer((os.environ[CONFIG["host"]], int(os.environ[CONFIG["port"]])), Handler).serve_forever()
'''

ATTEMPT_TOOLS = ("submit_amendment", "split_slice", "submit_proposal")


def route(name):
    """The registered tool's method and its path pattern as a regex, each path parameter a group of its name."""
    from mu_spec.declarations import TOOLS

    (spec,) = [t for t in TOOLS if t.name == name]
    pattern = "/" + spec.path.lstrip("/")
    parts = re.split(r"\{([^}]+)\}", pattern)
    regex = "".join(re.escape(p) if i % 2 == 0 else f"(?P<{p}>[^/]+)" for i, p in enumerate(parts))
    return spec.method, regex


def unit(base, label, check_root, requests, override=None, rewrite=(), member="collapse", log_member=True,
         status=None, other_read=None, refuse_posts=False, store_rows=()):
    """A scratch install of UNIT_MAIN under base/label, at its start module, and its UnitCommand."""
    from unitcheck.invariants import (
        ATTEMPTS,
        DETAIL_FACT,
        ENTRY_SLICE_KEY,
        FACT_SOURCES,
        NEW_SLICE,
        STORE_FACT,
    )

    from mu_spec.codec import record_path
    from mu_spec.outside import ENV_NAMES, PROJECTS_SUBDIR
    from startcheck.runner import ENTRY_FILE, UnitCommand
    from unitcheck.launch import followed_log
    from unitcheck.replay import FURTHER_PARAMS

    reads = {}
    for fact, src in FACT_SOURCES.items():
        reads.setdefault(src.tool, {"regex": route(src.tool)[1], "facts": []})["facts"].append(fact)
    (detail_param,) = FURTHER_PARAMS[FACT_SOURCES[DETAIL_FACT].tool]
    config = {"host": ENV_NAMES["host"], "port": ENV_NAMES["port"], "state": ENV_NAMES["state_dir"],
              "projects": PROJECTS_SUBDIR, "log": str(followed_log(str(check_root))), "requests": str(requests),
              "record": list(Path(record_path(Path("r"), "p")).relative_to(Path("r") / "p").parts),
              "sources": {f: {"path": list(s.path), "shape": s.shape, "keys": dict(s.keys)}
                          for f, s in FACT_SOURCES.items()},
              "reads": reads, "store_fact": STORE_FACT, "detail_fact": DETAIL_FACT, "detail_param": detail_param,
              "store_rows": [dict(r) for r in store_rows],
              "tools": [[t, *route(t)] for t in ATTEMPT_TOOLS],
              "markers": {a: marker for _, a, _, marker in ATTEMPTS}, "slice_key": ENTRY_SLICE_KEY,
              "new_slice": NEW_SLICE, "override": {k: list(v) for k, v in (override or {}).items()},
              "rewrite": list(rewrite), "member": member, "log_member": log_member,
              "status": {t: dict(v) for t, v in (status or {}).items()},
              "other_read": None if other_read is None else [list(other_read[0]), other_read[1]],
              "refuse_posts": refuse_posts}
    install = base / label
    start = install.joinpath(*ENTRY_FILE)
    start.parent.mkdir(parents=True)
    (start.parent / "__init__.py").write_text("")
    start.write_text(UNIT_MAIN % (config,))
    return UnitCommand(label=label, install_root=str(install))


def row(eid, slice_name):
    """A spine row keyed by ELEMENT_FIELDS names."""
    return {"id": eid, "title": "t" + eid, "derives_from": ["A-1"], "depends_on": [], "slice": slice_name}


def state(rows, detail=None, issues=None):
    """A scripted unit's manifest doc for one project: no proposal waiting."""
    return {"spine": list(rows), "detail": dict(detail or {}), "proposed": {}, "issues": list(issues or ())}


def store(base, docs):
    """A pristine store holding each project of docs, its manifest doc written at record_path."""
    from mu_spec.codec import record_path
    from mu_spec.outside import PROJECTS_SUBDIR

    for name, d in docs.items():
        manifest = Path(record_path(base / PROJECTS_SUBDIR, name))
        manifest.parent.mkdir(parents=True)
        manifest.write_bytes(json.dumps(d).encode())
    return base


def noted(requests):
    """The requests a scripted unit noted, in order."""
    if not requests.exists():
        return []
    return [json.loads(line) for line in requests.read_text().splitlines() if line]


def attempts_sent(requests):
    """(method, path, body bytes) of every request a scripted unit noted to an attempt tool, in order."""
    regexes = [route(t) for t in ATTEMPT_TOOLS]
    return [(q["method"], q["path"], q["body"].encode("latin-1")) for q in noted(requests)
            if any(q["method"] == m and re.fullmatch(r, q["path"].split("?")[0]) for m, r in regexes)]


def placed(doc, path, value):
    """doc with value at path, nested objects created for each step; path () makes value the whole doc."""
    if not path:
        return value
    doc = {} if doc is None else doc
    at = doc
    for step in path[:-1]:
        at = at.setdefault(step, {})
    at[path[-1]] = value
    return doc


def located(doc, path):
    """The value at path in doc."""
    for step in path:
        doc = doc[step]
    return doc


def doc(fact, value):
    """value placed at FACT_SOURCES[fact].path in a fresh object, its elements keyed as FACT_SOURCES says."""
    from unitcheck.invariants import FACT_SOURCES

    src = FACT_SOURCES[fact]

    def keyed(el):
        return {src.keys[n]: list(v) if isinstance(v, tuple) else v for n, v in el.items()}

    if src.shape == "list":
        laid = [keyed(el) for el in value]
    elif src.shape == "one":
        laid = keyed(value)
    else:
        laid = value
    return placed(None, tuple(src.path), laid)


def answers(spec):
    """Each PROJECT_FACTS tool -> the merged documents of the facts spec names for that tool, JSON in UTF-8."""
    from unitcheck.invariants import FACT_SOURCES, PROJECT_FACTS

    held = {}
    for fact in spec:
        assert fact in PROJECT_FACTS, fact
        held.setdefault(FACT_SOURCES[fact].tool, []).append(tuple(FACT_SOURCES[fact].path))
    for tool, paths in held.items():
        for i, x in enumerate(paths):
            for y in paths[i + 1:]:
                assert x[:len(y)] != y and y[:len(x)] != x, (tool, x, y)
    docs = {}
    for fact, value in spec.items():
        src = FACT_SOURCES[fact]
        docs[src.tool] = placed(docs.get(src.tool), tuple(src.path), located(doc(fact, value), tuple(src.path)))
    return {tool: json.dumps(d).encode("utf-8") for tool, d in docs.items()}


def detail_body(el):
    return json.dumps(doc("detail", el)).encode()


def req_body(rows):
    return json.dumps(doc("requests", rows)).encode()


def verdict_of(report, attempt):
    (v,) = [v for v in report.verdicts if v.attempt == attempt]
    return v


def normed(path):
    return os.path.normcase(os.path.abspath(str(path)))


def record_restores(monkeypatch, seen):
    """Wrap restore, as unit_run and the invariants module call it, noting ('restore', source) in seen."""
    import unitcheck.invariants

    import unitcheck.runs

    for module in (unitcheck.runs, unitcheck.invariants):
        real = getattr(module, "restore", None)
        if real is None:
            continue

        def restoring(*args, _real=real, **kwargs):
            source = inspect.signature(_real).bind(*args, **kwargs).arguments["pristine_store"]
            seen.append(("restore", normed(source)))
            return _real(*args, **kwargs)

        monkeypatch.setattr(module, "restore", restoring)


def test_projects_and_facts(tmp_path):
    from unitcheck.invariants import (
        DETAIL_FACT,
        ELEMENT_FIELDS,
        FACT_KEYS,
        FACT_READS,
        FACT_SOURCES,
        LIST_FIELDS,
        OPEN_VALUES,
        PROJECT_FACTS,
        SHAPES,
        STORE_FACT,
        elements,
        facts_of,
        stored_projects,
    )

    from mu_spec.codec import record_path
    from mu_spec.declarations import TOOLS
    from mu_spec.outside import PROJECTS_SUBDIR
    from unitcheck.replay import FURTHER_PARAMS, PROJECT_READS

    OPEN = OPEN_VALUES[0]
    closed = [v for v in ("closed", "resolved", False, None) if v not in OPEN_VALUES]
    assert closed, OPEN_VALUES
    CLOSED = closed[0]

    # (a) the projects are the folders holding a manifest: not c (no manifest), not d (a plain file).
    P = tmp_path / "store"
    projects = P / PROJECTS_SUBDIR
    for name in ("a", "b"):
        manifest = Path(record_path(projects, name))
        manifest.parent.mkdir(parents=True, exist_ok=True)
        manifest.write_bytes(b"{}")
    (projects / "c").mkdir()
    (projects / "c" / "x.txt").write_bytes(b"x")
    (projects / "d").write_bytes(b"d")
    assert stored_projects(str(P)) == ("a", "b"), stored_projects(str(P))

    # The tables.
    assert len(FACT_KEYS) == 5, FACT_KEYS
    assert set(ELEMENT_FIELDS) == set(FACT_SOURCES) == set(FACT_KEYS), (ELEMENT_FIELDS, FACT_SOURCES, FACT_KEYS)
    assert all(FACT_SOURCES[f].shape in SHAPES for f in FACT_KEYS), FACT_SOURCES
    for f in PROJECT_FACTS:
        tool = FACT_SOURCES[f].tool
        assert tool in PROJECT_READS and tuple(FURTHER_PARAMS[tool]) == (), tool
    assert tuple(FURTHER_PARAMS[FACT_SOURCES[DETAIL_FACT].tool]) == ("id",), FACT_SOURCES[DETAIL_FACT]
    (store_tool,) = [t for t in TOOLS if t.name == FACT_SOURCES[STORE_FACT].tool]
    assert store_tool.method == "GET" and "{" not in store_tool.path, store_tool
    assert FACT_READS == tuple(dict.fromkeys(FACT_SOURCES[f].tool for f in PROJECT_FACTS)), FACT_READS
    assert set(LIST_FIELDS) <= {n for f in FACT_KEYS for n in ELEMENT_FIELDS[f]}, LIST_FIELDS
    spine_tool = FACT_SOURCES["spine"].tool
    proposal_tool = FACT_SOURCES["proposed"].tool
    issues_tool = FACT_SOURCES["issues"].tool

    def spine(extra=()):
        return [{"id": "S-10", "title": "t10", "derives_from": ["A-1"], "depends_on": ["S-2"], "slice": "b"},
                {"id": "S-2", "title": "t2", "derives_from": ["A-1"], "slice": "a"},
                {"id": "S-1", "title": "t1", "derives_from": "A-1", "depends_on": [], "slice": "a"},
                {"id": "B-3", "title": "b3", "derives_from": ["I-1"], "depends_on": [], "slice": None},
                *extra]

    def base(iss9=OPEN, extra=()):
        return {"spine": spine(extra), "proposed": {"a": ["S-1", "S-1"]},
                "issues": [{"id": "iss-4", "open": CLOSED}, {"id": "iss-9", "open": iss9}]}

    s2_detail = detail_body({"id": "S-2", "superseded_by": None, "supersedes": "S-0"})
    details = (s2_detail,)
    requests = req_body([{"id": "msg-7", "project": "z"}, {"id": "msg-3", "project": "p"}])

    def by_id(f, eid):
        (e,) = [e for e in f.entries if e["id"] == eid]
        return e

    # (b) identifier order, (c) layer from the id, (d) slices from the spine rows, (e) successions,
    # (f) repeats kept, (g) the open issue cited, (h) list fields read as tuples of str.
    f = facts_of("p", answers(base()), details, requests)
    assert f.project == "p", f.project
    assert [e["id"] for e in f.entries] == ["B-3", "S-1", "S-2", "S-10"], f.entries
    assert [e["layer"] for e in f.entries] == ["B", "S", "S", "S"], f.entries
    assert tuple(by_id(f, "S-2")["depends_on"]) == () and by_id(f, "S-2")["depends_on"] is not None, f.entries
    assert tuple(by_id(f, "S-1")["derives_from"]) == ("A-1",), by_id(f, "S-1")
    assert by_id(f, "S-1")["superseded_by"] is None and tuple(by_id(f, "S-1")["supersedes"]) == (), f.entries
    assert [e["id"] for e in f.live] == ["B-3", "S-1", "S-2", "S-10"], f.live
    assert f.slices == ("a", "b"), f.slices
    assert {k: tuple(v) for k, v in f.members.items()} == {"a": ("S-1", "S-2"), "b": ("S-10",)}, f.members
    assert f.successions == (("S-0", "S-2"),), f.successions
    assert {k: tuple(v) for k, v in f.proposed.items()} == {"a": ("S-1", "S-1")}, f.proposed
    assert f.cite == "iss-9", f.cite

    # (e) a succession named from the superseded_by side is listed once, and the replaced entry is not live.
    s0_detail = detail_body({"id": "S-0", "superseded_by": "S-2", "supersedes": []})
    s0 = ({"id": "S-0", "title": "t0", "derives_from": ["A-1"], "slice": "a"},)
    g = facts_of("p", answers(base(extra=s0)), (s2_detail, s0_detail), requests)
    assert g.successions == (("S-0", "S-2"),), g.successions
    assert "S-0" not in [e["id"] for e in g.live], g.live
    assert tuple(g.members["a"]) == ("S-0", "S-1", "S-2"), g.members
    g = facts_of("p", answers(base(extra=s0)), (s0_detail,), requests)
    assert g.successions == (("S-0", "S-2"),), g.successions

    # (g) no open issue: the first request of this project; neither: None.
    assert facts_of("p", answers(base(iss9=CLOSED)), details, requests).cite == "msg-3"
    assert facts_of("p", answers(base(iss9=CLOSED)), details, None).cite is None

    # (i) an undecodable spine answer gives no entries, never an error; other tools' facts stand.
    given = dict(answers(base()))
    given[spine_tool] = b"not json"
    g = facts_of("p", given, details, requests)
    assert g.entries == () and g.live == () and g.slices == () and dict(g.members) == {}, g
    assert g.successions == (), g.successions
    if proposal_tool != spine_tool:
        assert {k: tuple(v) for k, v in g.proposed.items()} == {"a": ("S-1", "S-1")}, g.proposed
    if issues_tool != spine_tool:
        assert g.cite == "iss-9", g.cite

    # (i) an absent proposal tool gives no proposal; the slices still come from the spine.
    given = {t: b for t, b in answers(base()).items() if t != proposal_tool}
    g = facts_of("p", given, details, requests)
    assert dict(g.proposed) == {}, g.proposed
    assert g.slices == ("a", "b"), g.slices

    # No detail bodies: no succession and every entry live.
    g = facts_of("p", answers(base()), (), requests)
    assert all(e["superseded_by"] is None for e in g.entries) and g.successions == (), g
    assert elements(b"not json", "spine") == ()
    assert elements(b"{}", "spine") == ()

    # elements by shape: a 'map' in stored order, a 'one' with a str list field, a 'list' skipping non-objects.
    got = elements(json.dumps(doc("proposed", {"a": ["S-1"], "b": []})).encode(), "proposed")
    assert got == ({"name": "a", "members": ("S-1",)}, {"name": "b", "members": ()}), got
    got = elements(detail_body({"id": "S-2", "superseded_by": "S-3", "supersedes": "S-1"}), "detail")
    assert got == ({"id": "S-2", "superseded_by": "S-3", "supersedes": ("S-1",)},), got
    mixed = doc("spine", [spine()[2]])
    located(mixed, tuple(FACT_SOURCES["spine"].path)).extend([5, "S-9", ["S-8"]])
    got = elements(json.dumps(mixed).encode(), "spine")
    assert [d["id"] for d in got] == ["S-1"], got
    assert tuple(got[0]["derives_from"]) == ("A-1",), got


def test_facts_runs(tmp_path, monkeypatch):
    import unitcheck.invariants
    from unitcheck.invariants import (
        FACT_READS,
        FACT_SOURCES,
        FORMED_SOMEWHERE,
        OPEN_VALUES,
        detail_call,
        run,
        store_call,
        stored_projects,
    )

    from unitcheck.replay import FURTHER_PARAMS, PROJECT_READS, project_reads

    rows = [row("S-5", "b"), row("S-3", "a"), row("S-1", "a"), row("S-2", "a")]
    detail = {"S-2": {"superseded_by": "S-3", "supersedes": []}, "S-3": {"superseded_by": None, "supersedes": ["S-2"]}}
    d = state(rows, detail, [{"id": "iss-1", "open": OPEN_VALUES[0]}])
    pristine = store(tmp_path / "pristine", {"p": d, "q": d})
    assert stored_projects(str(pristine)) == ("p", "q")
    prompts = tmp_path / "prompts"
    prompts.mkdir()
    spine_tool = FACT_SOURCES["spine"].tool
    fact_tools = {s.tool for s in FACT_SOURCES.values()}
    names = list(dict.fromkeys(x for t in PROJECT_READS for x in FURTHER_PARAMS[t]))
    others = [route(t)[1] for t in PROJECT_READS if t not in fact_tools]
    other_read = (others, json.dumps({x: "v1" for x in names}))

    real_unit_run = unitcheck.invariants.unit_run
    real_facts_of = unitcheck.invariants.facts_of
    seen, given = [], []

    def recording_run(*args, **kwargs):
        bound = inspect.signature(real_unit_run).bind(*args, **kwargs)
        seen.append(("run", bound.arguments["setting"].label, tuple(bound.arguments["history"].calls)))
        return real_unit_run(*args, **kwargs)

    def recording_facts(*args, **kwargs):
        bound = inspect.signature(real_facts_of).bind(*args, **kwargs)
        bound.apply_defaults()
        a = bound.arguments
        given.append((a["project"], dict(a["answers"]), tuple(a["details"]), a["requests"]))
        return real_facts_of(*args, **kwargs)

    monkeypatch.setattr(unitcheck.invariants, "unit_run", recording_run)
    monkeypatch.setattr(unitcheck.invariants, "facts_of", recording_facts)
    record_restores(monkeypatch, seen)

    def shape(calls):
        return [(c.kind, c.name, c.method, c.path, c.body, c.project) for c in calls]

    def case(n, status=None):
        del seen[:], given[:]
        root = tmp_path / f"check{n}"
        root.mkdir()
        S = unit(tmp_path / f"installs{n}", "scripted", root, tmp_path / f"requests{n}.jsonl", status=status,
                 other_read=other_read, refuse_posts=True)
        report = run(S, S, str(root), str(pristine), str(prompts), dict(os.environ))
        first = {}
        for project, a, details, requests in given:
            first.setdefault(project, (a, details, requests))
        by_project = {}
        for x in report.attempts:
            by_project.setdefault(x.project, {})[x.attempt] = x
        return report, first, by_project

    # Case 1, every read 200.
    report, first, by_project = case(1)
    runs = [(x[1], x[2]) for x in seen if x[0] == "run"]
    labels = [label for label, _ in runs]
    facts_runs = [calls for label, calls in runs if label == "facts"]
    details_runs = [calls for label, calls in runs if label == "details"]
    assert len(facts_runs) == 1 and len(details_runs) == 1, labels
    # (b) the facts run sends exactly the project-only reads of each stored project, then the store read.
    assert shape(facts_runs[0]) == shape(project_reads("p") + project_reads("q") + (store_call(),)), facts_runs[0]
    # (c) the details run reads each spine id once, in identifier order.
    want = tuple(detail_call(pr, x) for pr in ("p", "q") for x in ("S-1", "S-2", "S-3", "S-5"))
    assert shape(details_runs[0]) == shape(want), details_runs[0]
    judged = [i for i, label in enumerate(labels) if label == "invariants"]
    assert len(judged) == 2, labels
    assert labels.index("facts") < judged[0] and labels.index("details") < judged[0], labels
    # (d) every run restores from pristine_store.
    sources = [x[1] for x in seen if x[0] == "restore"]
    assert len(sources) >= 4 and set(sources) == {normed(pristine)}, sources

    for project in ("p", "q"):
        a, details, requests = first[project]
        assert set(a) == set(FACT_READS), (project, sorted(a))
        assert len(details) == 4, (project, details)
        assert requests == req_body([]), (project, requests)
        for name in FORMED_SOMEWHERE:
            assert by_project[project][name].call is not None, by_project[project][name]
        entries = json.loads(by_project[project]["second_successor"].call.body)["entries"]
        assert len(entries) == 1 and entries[0]["supersedes"] in ("S-2", ["S-2"]), entries

    # Case 2: p's spine read answered 404 with the very body it answers at 200.
    report, first, by_project = case(2, status={spine_tool: {"p": 404}})
    # (a) a refused read never reaches facts_of.
    assert spine_tool not in first["p"][0], sorted(first["p"][0])
    assert all(t in first["p"][0] for t in FACT_READS if t != spine_tool), sorted(first["p"][0])
    assert all(t in first["q"][0] for t in FACT_READS), sorted(first["q"][0])
    for x in by_project["p"].values():
        assert x.call is None and x.why_not, x
    for name in FORMED_SOMEWHERE:
        assert by_project["q"][name].call is not None, by_project["q"][name]
    assert report.unformed == (), report.unformed


def test_build_and_tables():
    from unitcheck.invariants import (
        ATTEMPTS,
        ENTRY_SLICE_KEY,
        FORMED_SOMEWHERE,
        HELD_BY_TOOL_LIST,
        NEW_SLICE,
        NO_ATTEMPT_RULES,
        REFUSED_RULES,
        SET_RULE,
        Facts,
        build,
        membership,
        unformed_of,
    )

    from mu_spec.declarations import TOOLS

    def E(eid, slice_name, superseded_by=None, supersedes=(), title=None, derives_from=("A-1",), depends_on=()):
        return {"id": eid, "layer": eid[0], "title": "t" + eid if title is None else title,
                "derives_from": derives_from, "depends_on": depends_on, "slice": slice_name,
                "superseded_by": superseded_by, "supersedes": supersedes}

    def facts(entries, slices, members, successions, cite="iss-1", proposed=None):
        live = tuple(e for e in entries if e["superseded_by"] is None)
        return Facts(project="p", entries=tuple(entries), live=live, slices=slices, members=members,
                     successions=successions, proposed=proposed or {}, cite=cite)

    f2_entries = (E("S-1", None, supersedes=("S-0",)), E("S-2", "a", superseded_by="S-3"),
                  E("S-3", "a", supersedes=("S-2",), title="t3", derives_from=("A-2",), depends_on=("S-1",)),
                  E("S-4", "a"), E("S-5", "b"))
    members2 = {"a": ("S-2", "S-3", "S-4"), "b": ("S-5",)}
    successions2 = (("S-0", "S-1"), ("S-2", "S-3"))
    F2 = facts(f2_entries, ("a", "b"), members2, successions2)
    F2x = facts((E("S-1", None, superseded_by="S-4", supersedes=("S-0",)),) + f2_entries[1:], ("a", "b"),
                members2, successions2)
    F1 = facts((E("S-1", "a"), E("S-3", "a")), ("a",), {"a": ("S-1", "S-3")}, ())
    F0 = facts(f2_entries, ("a", "b"), members2, successions2, cite=None)
    F2n = facts(f2_entries + (E("S-9", NEW_SLICE),), ("a", "b", NEW_SLICE), {**members2, NEW_SLICE: ("S-9",)},
                successions2)

    def body(a):
        doc = json.loads(a.call.body)
        assert isinstance(doc, dict), a
        return doc

    def the_entry(a):
        entries = body(a)["entries"]
        assert isinstance(entries, list) and len(entries) == 1, a
        return entries[0]

    def by_name(attempts):
        return {a.attempt: a for a in attempts}

    def path_names(a, slice_name):
        return slice_name in a.call.path.split("?")[0].split("/")

    # Every attempt, in ATTEMPTS order then the repeated member, each a POST of its tool's route.
    b2 = build(F2)
    assert [a.attempt for a in b2] == [x[1] for x in ATTEMPTS] + [SET_RULE[1]], b2
    tools = {t.name: t for t in TOOLS}
    for a, tool in zip(b2, [x[2] for x in ATTEMPTS] + [SET_RULE[2]]):
        assert a.call is not None and a.project == "p", a
        assert a.call.method == "POST" == tools[tool].method and a.call.name == tool, a
        doc = body(a)
        assert doc.get("actor") == "invariants-check" and doc.get("in_response_to") == "iss-1", doc
        assert doc.get("dry_run") is not True, doc
    n2 = by_name(b2)

    # (e) entry_id from the first live entry, with its fields.
    first = the_entry(n2["entry_id"])
    assert first["id"] == "S-1" and first["layer"] == "S" and first["title"] == "tS-1", first
    assert first["derives_from"] == ["A-1"] and first["depends_on"] == [], first
    assert the_entry(by_name(build(F2x))["entry_id"])["id"] == "S-3", build(F2x)

    # (a), (b) second_successor from the first succession whose replacement is sliced, with its fields.
    second = n2["second_successor"]
    assert body(second).get("slice") == "a", body(second)
    got = the_entry(second)
    assert got["supersedes"] in ("S-2", ["S-2"]) and "id" not in got, got
    assert got["layer"] == "S" and got["title"] == "t3", got
    assert got["derives_from"] == ["A-2"] and got["depends_on"] == ["S-1"], got

    split = n2["split_into_existing"]
    assert path_names(split, "a") and body(split)["into"] == "b" and body(split)["members"] == ["S-2"], split
    assert body(n2["proposed_twice"])["proposal"] == {"a": ["S-2"], "b": ["S-2"]}, n2["proposed_twice"]
    foreign = n2["split_foreign_member"]
    assert path_names(foreign, "a") and body(foreign)["into"] == NEW_SLICE, foreign
    assert body(foreign)["members"] == ["S-5"], foreign

    keyed = {k: v for k, v in first.items() if k != "id"}
    keyed[ENTRY_SLICE_KEY] = ["b"]
    assert the_entry(n2["entry_slice_key"]) == keyed, n2["entry_slice_key"]
    assert body(n2["proposal_not_list"])["proposal"] == {"a": {ENTRY_SLICE_KEY: []}}, n2["proposal_not_list"]

    # (g) the repeated member: each slice's first member repeated at the end.
    repeated = n2["repeated_member"]
    assert repeated.repeated_all == (("a", "S-2"), ("b", "S-5")), repeated
    assert body(repeated)["proposal"] == {"a": ["S-2", "S-3", "S-4", "S-2"], "b": ["S-5", "S-5"]}, repeated

    # (c) one slice and no succession: only the attempts that need neither.
    b1 = build(F1)
    assert {a.attempt for a in b1 if a.call is not None} == {
        "entry_id", "entry_slice_key", "proposal_not_list", "repeated_member"}, b1
    assert the_entry(by_name(b1)["entry_slice_key"]).get(ENTRY_SLICE_KEY) == [], by_name(b1)["entry_slice_key"]
    for a in b1:
        if a.call is None:
            assert a.why_not, a

    # (d) no cite: nothing formed.
    assert all(a.call is None for a in build(F0)), build(F0)

    # (f) NEW_SLICE held: no split_foreign_member.
    n2n = by_name(build(F2n))
    assert n2n["split_foreign_member"].call is None and n2n["split_foreign_member"].why_not, n2n
    assert n2n["split_into_existing"].call is not None, n2n

    # (i) unformed_of names the repeated member too.
    assert unformed_of(b1) == ("second_successor", "split_into_existing", "proposed_twice",
                               "split_foreign_member"), unformed_of(b1)
    assert unformed_of(b1 + b2) == (), unformed_of(b1 + b2)
    assert unformed_of([a for a in b2 if a.attempt != "repeated_member"]) == ("repeated_member",)

    # (h) membership is read from the proposal, repeats counted.
    counted = facts((), ("a",), {"a": ("S-1", "S-2")}, (), proposed={"a": ("S-1", "S-1", "S-2")})
    assert membership(counted, "a", "S-1") == 2
    assert membership(counted, "a", "S-2") == 1
    assert membership(counted, "c", "S-1") == 0

    assert len(FORMED_SOMEWHERE) == 8 == len(set(FORMED_SOMEWHERE)), FORMED_SOMEWHERE
    assert FORMED_SOMEWHERE[-1] == "repeated_member", FORMED_SOMEWHERE
    assert NO_ATTEMPT_RULES == (("renumbering", HELD_BY_TOOL_LIST), ("amendment_removal", HELD_BY_TOOL_LIST))
    assert {r for r, _, _, _ in ATTEMPTS} == set(REFUSED_RULES) and len(REFUSED_RULES) == 5, REFUSED_RULES


def test_invariants_judgements(tmp_path, monkeypatch):
    from unitcheck.invariants import (
        ATTEMPTS,
        NO_ATTEMPT_RULES,
        OPEN_VALUES,
        SET_RULE,
        run,
    )

    seen = []
    record_restores(monkeypatch, seen)
    issues = [{"id": "iss-1", "open": OPEN_VALUES[0]}]
    rows = [row("S-1", "a"), row("S-2", "a"), row("S-3", "a"), row("S-5", "b")]
    detail = {"S-2": {"superseded_by": "S-3"}, "S-3": {"supersedes": ["S-2"]}}
    pristine = store(tmp_path / "pristine", {"p": state(rows, detail, issues)})
    single = store(tmp_path / "single", {"p": state([row("S-1", "a"), row("S-3", "a")], {}, issues)})
    prompts = tmp_path / "prompts"
    prompts.mkdir()
    own_env = dict(os.environ)
    count = [0]

    def case(running=None, rebuilt=None, pristine_store=pristine):
        """One run of the check; running and rebuilt are unit() options, R0 when None."""
        count[0] += 1
        base = tmp_path / f"case{count[0]}"
        root = base / "check"
        root.mkdir(parents=True)
        req = {"running": base / "running.jsonl", "rebuilt": base / "rebuilt.jsonl"}
        r = unit(base / "installs", "running", root, req["running"], **(running or {}))
        b = unit(base / "installs", "rebuilt", root, req["rebuilt"], **(rebuilt or {}))
        del seen[:]
        report = run(r, b, str(root), str(pristine_store), str(prompts), own_env)
        assert report.no_attempt == NO_ATTEMPT_RULES, report.no_attempt
        return report, req

    def faulted(report, attempt):
        v = verdict_of(report, attempt)
        assert v.faults, v
        assert report.passed is False, report
        return v

    # rebuilt == R0: the check passes, from pristine_store, the same bytes to both, the repeated member last.
    report, req = case()
    assert report.passed is True, report
    assert report.unformed == (), report.unformed
    assert all(v.faults == () for v in report.verdicts), report.verdicts
    sources = [src for _, src in seen]
    # (e) the facts, details and both judged runs restore from pristine_store.
    assert len(sources) >= 4 and set(sources) == {normed(pristine)}, sources
    formed = [a for a in report.attempts if a.call is not None]
    assert len(formed) == 8, report.attempts
    sent = {u: attempts_sent(req[u]) for u in req}
    assert sent["running"] == sent["rebuilt"], sent
    assert sorted(body for _, _, body in sent["running"]) == sorted(a.call.body for a in formed), sent
    (member,) = [a for a in formed if a.attempt == SET_RULE[1]]
    for u in req:
        bodies = [body for _, _, body in sent[u]]
        assert bodies[-1] == member.call.body and bodies.count(member.call.body) == 1, (u, bodies)
    r0_split = verdict_of(report, "split_into_existing").running

    # (a) the running unit admits split_into_existing: not a refusal of the rule.
    report, _ = case(running={"override": {"split_into_existing": (200, '{"ok": true}')}})
    v = faulted(report, "split_into_existing")
    assert any("wrong attempt" in f for f in v.faults), v.faults

    # (a) the running unit refuses entry_id for another reason: a 4xx is not the rule's refusal.
    report, _ = case(running={"override": {"entry_id": (400, '{"error": "invalid JSON"}')}})
    v = faulted(report, "entry_id")
    assert v.running[0] == 400, v
    assert any("wrong attempt" in f for f in v.faults), v.faults

    # (b) the rebuilt merge refusal differs from R0's by one byte of its message.
    marker = next(m for _, a, _, m in ATTEMPTS if a == "split_into_existing")
    assert r0_split[0] == 400 and marker.encode() in r0_split[1], r0_split
    one_byte = r0_split[1].replace(b"refused", b"Refused", 1)
    assert len(one_byte) == len(r0_split[1]) and sum(x != y for x, y in zip(one_byte, r0_split[1])) == 1
    report, _ = case(rebuilt={"override": {"split_into_existing": (r0_split[0], one_byte.decode())}})
    v = faulted(report, "split_into_existing")
    assert v.rebuilt == (r0_split[0], one_byte), v

    # (d) the rebuilt entry_id rewrites p's record and answers R0's refusal: changed, and later verdicts landed.
    report, _ = case(rebuilt={"rewrite": ("entry_id",)})
    v = faulted(report, "entry_id")
    assert v.rebuilt == v.running, v
    at = report.verdicts.index(v)
    later = report.verdicts[at + 1:]
    assert later and all(x.after_landed for x in later), report.verdicts

    # (c) both units store the repeated member twice: agreeing is not enough.
    twice = {"member": "twice"}
    report, _ = case(twice, twice)
    v = faulted(report, SET_RULE[1])
    assert v.running == v.rebuilt, v
    def names(fault, label):
        rest = fault.replace("membership not a set", "")
        return ("membership not a set" in fault and label in rest and "S-1" in rest
                and all(re.search(r"(?<![\w-])" + w + r"(?![\w-])", rest) for w in ("a", "2")))

    for label in ("running", "rebuilt"):
        assert any(names(f, label) for f in v.faults), (label, v.faults)

    # The rebuilt unit collapses the member but appends no change-log line: the records judgement.
    report, _ = case(rebuilt={"log_member": False})
    v = faulted(report, SET_RULE[1])
    assert v.running == v.rebuilt, v
    assert not any("membership not a set" in f for f in v.faults), v.faults

    # The rebuilt unit refuses the repeated member the running unit admits: the answer judgement.
    report, _ = case(rebuilt={"member": "refuse"})
    v = faulted(report, SET_RULE[1])
    assert v.rebuilt[0] == 400 and v.running[0] == 200, v

    # (f) a store whose only project has one slice and no succession: nothing to try is a failure.
    report, _ = case(pristine_store=single)
    assert report.unformed == ("second_successor", "split_into_existing", "proposed_twice",
                               "split_foreign_member"), report.unformed
    assert report.passed is False, report
    assert all(v.faults == () for v in report.verdicts), report.verdicts
