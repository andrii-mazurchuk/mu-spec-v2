"""unitcheck.invariants: the invariants check's facts, builders and tables, and its judgements over scripted units.

test_projects_and_facts judges stored_projects, the fact tables, elements and facts_of over answers built from
FACT_SOURCES by doc(), A(), D() and Q() (T-796); test_facts_runs drives one scripted unit as both units and judges
the facts and details runs' histories and the answers facts_of is given (T-673); test_build judges build and the
declared tables over hand-made Facts (T-797); test_meets judges meets and template_pattern over texts formatted
from CATALOGUE's templates (T-798); test_invariants_judgements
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


def A(spine, issues):
    """The spine and issues tools -> json.dumps of their docs, UTF-8."""
    from unitcheck.invariants import FACT_SOURCES

    return {FACT_SOURCES["spine"].tool: json.dumps(doc("spine", spine)).encode("utf-8"),
            FACT_SOURCES["issues"].tool: json.dumps(doc("issues", issues)).encode("utf-8")}


def D(el):
    """One detail answer: json.dumps of the 'detail' doc of el, UTF-8."""
    return json.dumps(doc("detail", el)).encode("utf-8")


def Q(rows):
    """One store answer: json.dumps of the 'requests' doc of rows, UTF-8."""
    return json.dumps(doc("requests", rows)).encode("utf-8")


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
        FACT_SOURCES,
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

    assert "closed" not in OPEN_VALUES, OPEN_VALUES
    OPEN = OPEN_VALUES[0]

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

    # The tables: one key set, declared shapes, and the parameters each fact tool's path takes.
    assert set(FACT_KEYS) == set(ELEMENT_FIELDS) == set(FACT_SOURCES), (FACT_KEYS, ELEMENT_FIELDS, FACT_SOURCES)
    assert all(src.shape in SHAPES for src in FACT_SOURCES.values()), FACT_SOURCES
    paths = {t.name: t.path for t in TOOLS}

    def params(fact):
        return re.findall(r"\{([^}]*)\}", paths[FACT_SOURCES[fact].tool])

    for fact in PROJECT_FACTS:
        assert params(fact) == ["project"], (fact, FACT_SOURCES[fact])
    assert params(DETAIL_FACT) == ["project", "id"], FACT_SOURCES[DETAIL_FACT]
    assert params(STORE_FACT) == [], FACT_SOURCES[STORE_FACT]
    spine_tool = FACT_SOURCES["spine"].tool

    def spine(extra=()):
        return [{"id": "S-10", "title": "t10", "derives_from": ["A-1"], "depends_on": ["S-2"], "slice": "b"},
                {"id": "S-2", "title": "t2", "derives_from": ["A-1"], "slice": "a"},
                {"id": "S-1", "title": "t1", "derives_from": "A-1", "depends_on": [], "slice": "a"},
                {"id": "B-3", "title": "b3", "derives_from": ["I-1"], "depends_on": [], "slice": None},
                *extra]

    def issues(iss9=OPEN):
        return [{"id": "iss-4", "open": "closed"}, {"id": "iss-9", "open": iss9}]

    s2_detail = D({"id": "S-2", "supersedes": ["S-0"], "superseded_by": None})
    details = (s2_detail,)
    requests = Q([{"id": "msg-7", "project": "z"}, {"id": "msg-3", "project": "p"}])

    def by_id(f, eid):
        (e,) = [e for e in f.entries if e["id"] == eid]
        return e

    # (b) identifier order, (c) layer from the id, (d) slices sorted, (e) successions, (f) the open issue cited,
    # (g) a str list field read as one element.
    f = facts_of("p", A(spine(), issues()), details, requests)
    assert [e["id"] for e in f.entries] == ["B-3", "S-1", "S-2", "S-10"], f.entries
    assert [e["layer"] for e in f.entries] == ["B", "S", "S", "S"], f.entries
    assert tuple(by_id(f, "S-1")["derives_from"]) == ("A-1",), by_id(f, "S-1")
    assert tuple(by_id(f, "S-2")["depends_on"]) == (), by_id(f, "S-2")
    assert f.slices == ("a", "b"), f.slices
    assert {k: tuple(v) for k, v in f.members.items()} == {"a": ("S-1", "S-2"), "b": ("S-10",)}, f.members
    assert f.successions == (("S-0", "S-2"),), f.successions
    assert f.cite == "iss-9", f.cite

    # (e) a succession named from the superseded_by side is listed once, and the replaced entry is not live.
    s0_detail = D({"id": "S-0", "superseded_by": "S-2", "supersedes": []})
    s0 = ({"id": "S-0", "title": "t0", "derives_from": ["A-1"], "depends_on": [], "slice": "a"},)
    g = facts_of("p", A(spine(s0), issues()), (s2_detail, s0_detail), requests)
    assert g.successions == (("S-0", "S-2"),), g.successions
    assert "S-0" not in [e["id"] for e in g.live], g.live
    assert tuple(g.members["a"]) == ("S-0", "S-1", "S-2"), g.members
    # S-2's detail dropped: the succession still comes from S-0's superseded_by.
    g = facts_of("p", A(spine(s0), issues()), (s0_detail,), requests)
    assert g.successions == (("S-0", "S-2"),), g.successions

    # (f) no open issue: the first request of this project; neither: None.
    assert facts_of("p", A(spine(), issues("closed")), details, requests).cite == "msg-3"
    assert facts_of("p", A(spine(), issues("closed")), details, None).cite is None

    # (h) an undecodable spine answer gives no spine facts, never an error; the issues read still stands.
    given = dict(A(spine(), issues()))
    given[spine_tool] = b"not json"
    g = facts_of("p", given, details, requests)
    assert g.entries == () and g.live == () and g.slices == () and g.successions == (), g
    assert dict(g.members) == {}, g.members
    assert g.cite == "iss-9", g.cite

    assert elements(b"not json", "spine") == ()
    mixed = doc("spine", [spine()[2]])
    located(mixed, tuple(FACT_SOURCES["spine"].path)).append(7)
    got = elements(json.dumps(mixed).encode(), "spine")
    assert len(got) == 1 and got[0]["id"] == "S-1", got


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


def test_build():
    from mu_spec.declarations import TOOLS
    from mu_spec.order import id_key
    from mu_spec.refusals import INVARIANT_ALSO, INVARIANT_RULES
    from unitcheck.invariants import (
        ACTOR,
        ATTEMPTS,
        ENTRY_SLICE_KEY,
        NEW_SLICE,
        NO_ATTEMPT_RULES,
        RULES,
        Facts,
        build,
    )

    # The tables: seven attempts over the six guarded rules, each meeting one of its rule's catalogued refusals.
    assert len(ATTEMPTS) == 7, ATTEMPTS
    assert len(RULES) == 6, RULES
    assert set(RULES) == set(INVARIANT_RULES), (RULES, INVARIANT_RULES)
    for rule, attempt, _, refusal, _ in ATTEMPTS:
        assert refusal == INVARIANT_RULES[rule] or refusal in INVARIANT_ALSO.get(rule, ()), (attempt, refusal)
    assert [t for r, _, t, _, _ in ATTEMPTS if r == "membership_is_set"] == ["submit_proposal", "score_slicing"]
    assert len(NO_ATTEMPT_RULES) == 2, NO_ATTEMPT_RULES

    def E(eid, slice_name, title, derives_from, depends_on):
        return {"id": eid, "layer": id_key(eid)[0], "title": title, "derives_from": derives_from,
                "depends_on": depends_on, "slice": slice_name, "superseded_by": None, "supersedes": ()}

    live = (E("B-3", None, "b3", ("I-1",), ()), E("S-1", "a", "t1", ("A-1",), ()),
            E("S-2", "a", "t2", ("A-1",), ("S-1",)), E("S-5", "b", "t5", ("A-1",), ()))

    def F(entries=live, slices=("a", "b"), members=None, successions=(("S-7", "B-3"), ("S-0", "S-2")),
          cite="iss-9"):
        members = {"a": ("S-1", "S-2"), "b": ("S-5",)} if members is None else members
        return Facts(project="p", entries=entries, live=entries, slices=slices, members=members,
                     successions=successions, cite=cite)

    def body(a):
        return json.loads(a.call.body)

    def by_name(attempts):
        return {a.attempt: a for a in attempts}

    tools = {t.name: t for t in TOOLS}

    # Every attempt in ATTEMPTS order, a POST of its tool's route; (f) never a dry run.
    built = build(F())
    assert [a.attempt for a in built] == [x[1] for x in ATTEMPTS], built
    for a, (rule, attempt, tool, _, _) in zip(built, ATTEMPTS):
        assert a.project == "p" and a.rule == rule and a.call is not None, a
        assert a.call.method == "POST", a.call
        doc = body(a)
        assert isinstance(doc, dict), doc
        spec = tools[tool]
        want = spec.path.replace("{project}", "p")
        if "{slice}" in want:
            want = want.replace("{slice}", "a")
        assert a.call.path == want, (attempt, a.call.path, spec.path)
        takes = spec.input_schema.get("properties", {})
        # actor and in_response_to are sent where the tool takes them.
        for key, value in (("actor", ACTOR), ("in_response_to", "iss-9")):
            if key in takes:
                assert doc.get(key) == value, (attempt, key, doc)
        assert "dry_run" not in doc, (attempt, doc)
    n = by_name(built)

    # (b) entry_id from the first live entry, sliced or not.
    first = {"layer": "B", "title": "b3", "derives_from": ["I-1"], "depends_on": [], "id": "B-3"}
    assert body(n["entry_id"])["entries"] == [first], body(n["entry_id"])
    keyed = {k: v for k, v in first.items() if k != "id"}
    keyed[ENTRY_SLICE_KEY] = ["b"]
    assert body(n["entry_slice_key"])["entries"] == [keyed], body(n["entry_slice_key"])

    # (a) second_successor from the first succession whose replacement has a slice, naming that slice.
    second = body(n["second_successor"])
    assert second.get("slice") == "a", second
    assert second["entries"] == [{"supersedes": "S-0", "layer": "S", "title": "t2", "derives_from": ["A-1"],
                                  "depends_on": ["S-1"]}], second

    def source_slice(a):
        if "{slice}" in tools["split_slice"].path:
            return a.call.path == tools["split_slice"].path.replace("{project}", "p").replace("{slice}", "a")
        return body(a).get("slice") == "a"

    into = n["split_into_existing"]
    assert source_slice(into) and body(into)["into"] == "b" and body(into)["members"] == ["S-1"], body(into)
    foreign = n["split_foreign_member"]
    assert source_slice(foreign), foreign.call
    assert body(foreign)["into"] == NEW_SLICE and body(foreign)["members"] == ["S-5"], body(foreign)

    # (c) the repeated member is sent repeated, to proposing and scoring alike.
    for name in ("repeated_member_proposal", "repeated_member_score"):
        assert body(n[name])["proposal"] == {"a": ["S-1", "S-2", "S-1"]}, (name, body(n[name]))

    # (a) only an unsliced succession: second_successor names no slice.
    only = by_name(build(F(successions=(("S-7", "B-3"),))))["second_successor"]
    assert only.call is not None and "slice" not in body(only), only

    # (d) one slice and no succession: only the attempts that need neither.
    one = build(F(slices=("a",), members={"a": ("S-1", "S-2")}, successions=()))
    formed = {a.attempt for a in one if a.call is not None}
    assert formed == {"entry_id", "entry_slice_key", "repeated_member_proposal", "repeated_member_score"}, one
    for a in one:
        if a.call is None:
            assert isinstance(a.why_not, str), a
    assert body(by_name(one)["entry_slice_key"])["entries"][0][ENTRY_SLICE_KEY] == [], by_name(one)

    # No slice: the first live entry repeated in NEW_SLICE.
    bare = by_name(build(F(entries=(E("S-1", None, "t1", ("A-1",), ()),), slices=(), members={},
                           successions=())))
    for name in ("repeated_member_proposal", "repeated_member_score"):
        assert body(bare[name])["proposal"] == {NEW_SLICE: ["S-1", "S-1"]}, (name, bare[name])

    # (e) no cite: nothing formed.
    uncited = build(F(cite=None))
    assert len(uncited) == 7 and all(a.call is None for a in uncited), uncited


def test_meets(monkeypatch):
    import string
    from types import SimpleNamespace

    import unitcheck.invariants
    from mu_spec.refusals import CATALOGUE, REASON_KEYS
    from unitcheck.invariants import ENTRY_SLICE_KEY, meets, template_pattern

    def fields(r):
        return [f for _, f, _, _ in string.Formatter().parse(CATALOGUE[r].template) if f is not None]

    def text(r, **v):
        return CATALOGUE[r].template.format(**{f: v.get(f, "X") for f in fields(r)})

    def key(r):
        return "reason" if r in REASON_KEYS else "error"

    def other(r):
        return "error" if r in REASON_KEYS else "reason"

    def B(k, s):
        return json.dumps({k: s}).encode()

    def st(r):
        return CATALOGUE[r].status

    assert "first" in fields("TWO_OWNERS") and "second" in fields("TWO_OWNERS"), fields("TWO_OWNERS")
    assert "fields" in fields("ENTRY_UNKNOWN_FIELDS"), fields("ENTRY_UNKNOWN_FIELDS")

    # (b) the status, (c) the key, (d) the whole text.
    r = "TWO_OWNERS"
    t = text(r, id="S-1", first="a", second="a")
    assert meets(r, {}, st(r), B(key(r), t)) is True, t
    assert meets(r, {}, st(r) + 1, B(key(r), t)) is False
    assert meets(r, {}, st(r), B(other(r), t)) is False
    assert meets(r, {}, st(r), B(key(r), t + " extra")) is False
    # Another rule's text is not this refusal.
    assert meets("SCORE_TWO_SLICES", {}, st("SCORE_TWO_SLICES"), B(key("SCORE_TWO_SLICES"), t)) is False

    # (a) fixed fields rendered as the template renders them.
    r = "ENTRY_UNKNOWN_FIELDS"
    u = text(r, fields=["id"])
    w = text(r, fields=[ENTRY_SLICE_KEY])
    assert meets(r, {"fields": ["id"]}, st(r), B(key(r), u)) is True, u
    assert meets(r, {"fields": ["id"]}, st(r), B(key(r), w)) is False, w
    assert meets(r, {"fields": [ENTRY_SLICE_KEY]}, st(r), B(key(r), w)) is True, w

    r = "AMENDMENT_BROKEN_EDGE"
    assert meets(r, {}, st(r), B(key(r), text(r))) is True, text(r)

    # (f) nothing that is not a JSON object meets, and nothing raises; no status meets nothing.
    for r in ("TWO_OWNERS", "SCORE_TWO_SLICES", "ENTRY_UNKNOWN_FIELDS", "AMENDMENT_BROKEN_EDGE"):
        assert meets(r, {}, st(r), b"not json") is False, r
        assert meets(r, {}, st(r), b'"text"') is False, r
        assert meets(r, {}, None, B(key(r), text(r))) is False, r

    # (e) '{{' and '}}' are literal braces; a fixed '!r' field is its repr.
    catalogue = dict(unitcheck.invariants.CATALOGUE)
    catalogue["X"] = SimpleNamespace(status=400, template="k {{ {v!r} }}")
    monkeypatch.setattr(unitcheck.invariants, "CATALOGUE", catalogue)
    assert template_pattern("X", {"v": "a"}).fullmatch("k { 'a' }")
    assert not template_pattern("X", {"v": "a"}).fullmatch("k { 'b' }")
    assert template_pattern("X", {}).fullmatch("k { any }")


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
