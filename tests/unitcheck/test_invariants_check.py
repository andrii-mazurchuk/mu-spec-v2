"""unitcheck.invariants: the invariants check's facts, builders and recogniser, and its run over faked unit runs.

test_projects_and_facts judges stored_projects, the fact tables, elements and facts_of over answers built from
FACT_SOURCES by doc(), A(), D() and Q() (T-796); test_build judges build and the declared tables over hand-made
Facts (T-797); test_meets judges meets and template_pattern over texts formatted from CATALOGUE's templates
(T-798); test_facts_runs_and_history judges the facts and details runs, the attempts they form and the one
judged history both units receive (T-799); test_judgements judges each attempt's verdict (T-800). The last two
replace open_session, unit_run and outbound_faults, as the module calls them, by fakes (faked()) answering every
call from a table built from FACT_SOURCES and CATALOGUE, never retyped. The basename is unique under tests/ (the
end-to-end test is tests/acceptance/test_invariants_end_to_end.py). The modules under test are imported inside
each test, so while they are absent only these tests fail.
"""

import inspect
import json
import re
from pathlib import Path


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


def row(eid, slice_name):
    """A spine row keyed by ELEMENT_FIELDS names."""
    return {"id": eid, "title": "t" + eid, "derives_from": ["A-1"], "depends_on": [], "slice": slice_name}


def manifests(base, names):
    """A scratch store under base holding one manifest folder per name; its path as a str."""
    from mu_spec.codec import record_path
    from mu_spec.outside import PROJECTS_SUBDIR

    for name in names:
        manifest = Path(record_path(base / PROJECTS_SUBDIR, name))
        manifest.parent.mkdir(parents=True)
        manifest.write_bytes(b"{}")
    return str(base)


def fact_table(spines, issues, details):
    """answer(call) for the facts and details runs, every answer built from FACT_SOURCES.

    spines: project -> (status, rows); issues: project -> rows, answered 200; details: (project, id) -> the
    detail element, answered 200; the store read 200 with no request. Any other call: None (400 b'{}').
    """
    from unitcheck.invariants import FACT_SOURCES, detail_call, store_call

    detail_paths = {(detail_call(p, x).name, detail_call(p, x).path): el for (p, x), el in details.items()}

    def answer(call):
        if call.name == FACT_SOURCES["spine"].tool and call.project in spines:
            status, rows = spines[call.project]
            return status, json.dumps(doc("spine", rows)).encode()
        if call.name == FACT_SOURCES["issues"].tool and call.project in issues:
            return 200, json.dumps(doc("issues", issues[call.project])).encode()
        if (call.name, call.path) in detail_paths:
            return 200, json.dumps(doc("detail", detail_paths[(call.name, call.path)])).encode()
        if call == store_call():
            return 200, json.dumps(doc("requests", [])).encode()
        return None

    return answer


class FakeSession:
    """open_session's stand-in: no stand-in or neighbour, close counted."""

    def __init__(self):
        self.standin = None
        self.neighbour = None
        self.closed = 0

    def close(self):
        self.closed += 1


def faked(monkeypatch, answer, outbound=lambda r: ()):
    """Replace open_session, unit_run and outbound_faults as unitcheck.invariants calls them.

    unit_run keeps (history, cmd, setting, start_store, the UnitRun it gave) and answers call i of a history with
    answer(cmd.label, setting.label, calls, i): a dict of CallResult fields over status 400, body b'{}', events
    and wide (200, b'[]'), no log line and nothing changed. The UnitRun's unit is cmd.label.
    """
    import unitcheck.invariants
    import unitcheck.runs
    from unitcheck.runs import CallResult, UnitRun

    real = unitcheck.runs.unit_run
    runs, sessions = [], []

    def opening(*args, **kwargs):
        sessions.append(FakeSession())
        return sessions[-1]

    def running(*args, **kwargs):
        a = inspect.signature(real).bind(*args, **kwargs).arguments
        history, cmd, setting = a["history"], a["cmd"], a["setting"]
        results = []
        for i in range(len(history.calls)):
            got = {"status": 400, "body": b"{}", "events": (200, b"[]"), "wide": (200, b"[]"), "log_lines": (),
                   "changed": ()}
            got.update(answer(cmd.label, setting.label, history.calls, i))
            results.append(CallResult(index=i, elapsed_s=0.0, ended=True, window=None, read_s=(0.0, 0.0),
                                      state=(), **got))
        out = UnitRun(history=history.name, unit=cmd.label, setting=setting, not_driven=(), digest_ok=True,
                      calls=tuple(results), final=None, attempts=(), records=(), breaks=(), requests=(), reached=(),
                      login_lookups=0)
        runs.append((history, cmd, setting, a["start_store"], out))
        return out

    monkeypatch.setattr(unitcheck.invariants, "open_session", opening)
    monkeypatch.setattr(unitcheck.invariants, "unit_run", running)
    monkeypatch.setattr(unitcheck.invariants, "outbound_faults", outbound)
    return runs, sessions


def commands(tmp_path):
    """The running and the rebuilt UnitCommand; neither is ever launched."""
    from startcheck.runner import UnitCommand

    return (UnitCommand(label="running", install_root=str(tmp_path / "running")),
            UnitCommand(label="rebuilt", install_root=str(tmp_path / "rebuilt")))


def spine_read(project_reads):
    """R(p): one fixed GET call naming p, the spine read of p."""
    from unitcheck.invariants import FACT_SOURCES

    def R(p):
        (c,) = [c for c in project_reads(p) if c.name == FACT_SOURCES["spine"].tool]
        return (c,)

    return R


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


def test_facts_runs_and_history(tmp_path, monkeypatch):
    from unitcheck.invariants import (
        ATTEMPTS,
        INVARIANTS_SCRIPT,
        JUDGED_LABEL,
        OPEN_VALUES,
        bracket,
        detail_call,
        run,
        store_call,
    )
    from unitcheck.replay import FURTHER_PARAMS, param_values, project_reads
    from unitcheck.runs import confirm

    P = manifests(tmp_path / "P", ("a", "b"))
    prompts = tmp_path / "prompts"
    prompts.mkdir()
    running, rebuilt = commands(tmp_path)
    rows = [row("S-10", "b"), row("S-2", "a")]
    # b's spine read is refused with the very rows a's holds: read anyway, b would form attempts.
    facts = fact_table(spines={"a": (200, rows), "b": (404, rows)},
                       issues={"a": [{"id": "iss-1", "open": OPEN_VALUES[0]}]},
                       details={("a", x): {"id": x, "superseded_by": None, "supersedes": []} for x in ("S-2", "S-10")})

    def answer(unit, label, calls, i):
        got = facts(calls[i])
        return {} if got is None else {"status": got[0], "body": got[1]}

    runs, sessions = faked(monkeypatch, answer)
    R = spine_read(project_reads)
    report = run(running, rebuilt, str(tmp_path / "root"), P, str(prompts), {}, read_calls=R)

    # (a), (e) the facts run sends project_reads of each stored project then the store read; the details run the
    # spine ids of the projects whose spine read is 200, in identifier order.
    assert len(runs) == 4, [(c.label, s.label) for _, c, s, _, _ in runs]
    (fh, fcmd, fset, _, facts_run), (dh, dcmd, dset, _, _) = runs[0], runs[1]
    assert (fcmd, fset.label) == (running, "facts"), (fcmd, fset)
    assert (dcmd, dset.label) == (running, "details"), (dcmd, dset)
    assert fh.calls == project_reads("a") + project_reads("b") + (store_call(),), fh.calls
    assert dh.calls == (detail_call("a", "S-2"), detail_call("a", "S-10")), dh.calls

    # (b) b's refused spine read forms nothing; a has no succession, so no second_successor.
    assert len(report.attempts) == 14, report.attempts
    of = {(x.project, x.attempt): x for x in report.attempts}
    assert len(of) == 14, report.attempts
    for _, name, _, _, _ in ATTEMPTS:
        assert of[("b", name)].call is None, of[("b", name)]
        if name == "second_successor":
            assert of[("a", name)].call is None, of[("a", name)]
        else:
            assert of[("a", name)].call is not None, of[("a", name)]

    # (c), (d), (f) one judged history, the same on both units, each formed attempt between a's reads.
    (jh, jcmd, jset, _, _), (bh, bcmd, bset, _, _) = runs[2], runs[3]
    assert (jcmd, bcmd) == (running, rebuilt), (jcmd, bcmd)
    for s in (jset, bset):
        assert s.label == JUDGED_LABEL and s.keep_files is True, s
    assert jh.script == INVARIANTS_SCRIPT, jh.script
    assert jh == bh, (jh, bh)
    assert confirm(jh) == (), confirm(jh)
    want = ()
    for _, name, _, _, _ in ATTEMPTS:
        if of[("a", name)].call is not None:
            want += R("a") + (of[("a", name)].call,) + R("a")
    assert len(want) == 18, want
    assert jh.calls == want, jh.calls

    # Every run from the pristine copy; one session, closed once.
    assert [start for _, _, _, start, _ in runs] == [P] * 4, [start for _, _, _, start, _ in runs]
    assert len(sessions) == 1 and sessions[0].closed == 1, sessions

    # bracket: a's project_reads, then its reads with further parameters filled from the facts run's answers.
    answered = facts_run.calls[:len(project_reads("a"))]
    names = tuple(dict.fromkeys(x for further in FURTHER_PARAMS.values() for x in further))
    v = param_values([c.body for c in answered], names)[0]
    assert bracket("a", answered, None) == project_reads("a") + tuple(
        c for c in project_reads("a", v) if FURTHER_PARAMS[c.name]), bracket("a", answered, None)
    assert bracket("a", (), R) == R("a"), bracket("a", (), R)


def test_judgements(tmp_path, monkeypatch):
    import string

    from mu_spec.refusals import CATALOGUE, REASON_KEYS
    from unitcheck.invariants import (
        ATTEMPTS,
        ENTRY_SLICE_KEY,
        JUDGED_LABEL,
        NEW_SLICE,
        NO_ATTEMPT_RULES,
        OPEN_VALUES,
        run,
    )
    from unitcheck.replay import project_reads

    P = manifests(tmp_path / "P", ("a",))
    prompts = tmp_path / "prompts"
    prompts.mkdir()
    running, rebuilt = commands(tmp_path)
    R = spine_read(project_reads)
    none = {"superseded_by": None, "supersedes": []}
    facts = fact_table(spines={"a": (200, [row("S-0", "a"), row("S-2", "a"), row("S-5", "b")])},
                       issues={"a": [{"id": "iss-1", "open": OPEN_VALUES[0]}]},
                       details={("a", "S-0"): {"id": "S-0", **none},
                                ("a", "S-2"): {"id": "S-2", "superseded_by": None, "supersedes": ["S-0"]},
                                ("a", "S-5"): {"id": "S-5", **none}})
    spec = {name: (tool, refusal, fixed) for _, name, tool, refusal, fixed in ATTEMPTS}
    names = [name for _, name, _, _, _ in ATTEMPTS]

    def attempt_of(call):
        """The ATTEMPTS name of a POST, from its tool and body."""
        body = json.loads(call.body)
        named = [n for n in names if spec[n][0] == call.name]
        if len(named) == 1:
            return named[0]
        if "into" in body:
            return "split_foreign_member" if body["into"] == NEW_SLICE else "split_into_existing"
        (entry,) = body["entries"]
        return "entry_id" if "id" in entry else "entry_slice_key" if ENTRY_SLICE_KEY in entry else "second_successor"

    def refusal(name, **extra):
        """The catalogued status and body of name's refusal: its template, fixed values and 'X' for the rest."""
        _, r, fixed = spec[name]
        fields = [f for _, f, _, _ in string.Formatter().parse(CATALOGUE[r].template) if f is not None]
        text = CATALOGUE[r].template.format(**{f: fixed.get(f, "X") for f in fields})
        return {"status": CATALOGUE[r].status,
                "body": json.dumps({"reason" if r in REASON_KEYS else "error": text, **extra}).encode()}

    def case(attempts=None, reads=None, outbound=lambda r: ()):
        """One fresh run; attempts(unit, name) and reads(unit, after, name) give answers over the baseline."""
        def answer(unit, label, calls, i):
            call = calls[i]
            if label != JUDGED_LABEL:
                got = facts(call)
                return {} if got is None else {"status": got[0], "body": got[1]}
            if call.method == "POST":
                name = attempt_of(call)
                got = {**refusal(name), "log_lines": (b'{"kind":"mutation"}',)}
                got.update((attempts or (lambda u, n: {}))(unit, name))
                return got
            after = i > 0 and calls[i - 1].method == "POST"
            nearest = calls[i - 1] if after else calls[i + 1] if i + 1 < len(calls) else None
            near = attempt_of(nearest) if nearest is not None and nearest.method == "POST" else None
            got = {"status": 200, "body": b'{"r":1}'}
            got.update((reads or (lambda u, a, n: {}))(unit, after, near))
            return got

        faked(monkeypatch, answer, outbound)
        report = run(running, rebuilt, str(tmp_path / "root"), P, str(prompts), {}, read_calls=R)
        assert report.no_attempt == NO_ATTEMPT_RULES, report.no_attempt
        return report

    def verdict(report, name):
        (v,) = [v for v in report.verdicts if v.attempt == name]
        return v

    def only_fault(report, name):
        for v in report.verdicts:
            assert bool(v.faults) == (v.attempt == name), (name, v)
        assert report.passed is False, report

    # 1. Both units refuse each attempt as catalogued: every rule reached, nothing faults.
    report = case()
    assert len(report.verdicts) == 7, report.verdicts
    assert all(v.own_rule is True and v.faults == () for v in report.verdicts), report.verdicts
    assert (report.other_rule, report.unreached, report.outbound) == ((), (), ()), report
    assert report.passed is True, report

    # 2. (a) an admitted attempt is no refusal of its rule.
    report = case(attempts=lambda u, n: {"status": 200, "body": b'{"ok": true}'} if n == "split_into_existing"
                  else {})
    assert any("wrong attempt" in f for f in verdict(report, "split_into_existing").faults), report.verdicts
    assert report.unreached == ("split_into_existing",), report.unreached
    assert report.passed is False, report

    # 3. (a), (b) a 4xx of another rule: reported, not a fault, and the rule unreached.
    report = case(attempts=lambda u, n: {"status": 400, "body": b'{"error": "invalid JSON"}'} if n == "entry_id"
                  else {})
    assert report.other_rule == ("a/entry_id",), report.other_rule
    assert verdict(report, "entry_id").faults == (), verdict(report, "entry_id")
    assert report.unreached == ("entry_id",), report.unreached
    assert report.passed is False, report

    # 4. (c) refusals compared byte for byte, a masked field included.
    report = case(attempts=lambda u, n: refusal(n, at=1.5 if u == "running" else 2.5) if n == "entry_slice_key"
                  else {})
    only_fault(report, "entry_slice_key")

    # 5. The rebuilt unit admits what the running unit refuses.
    report = case(attempts=lambda u, n: {"status": 200, "body": b'{"ok": true}'}
                  if (u, n) == ("rebuilt", "repeated_member_score") else {})
    only_fault(report, "repeated_member_score")

    # 6. (d) a rebuilt attempt changing a store file faults, and every later verdict is after_landed.
    report = case(attempts=lambda u, n: {"changed": (("x", b"1"),)}
                  if (u, n) == ("rebuilt", "split_foreign_member") else {})
    only_fault(report, "split_foreign_member")
    at = report.verdicts.index(verdict(report, "split_foreign_member"))
    assert [v.after_landed for v in report.verdicts] == [False] * (at + 1) + [True] * (6 - at), report.verdicts

    # 7. (g) the running unit's read after entry_id differs from before: judged on the running side too.
    report = case(reads=lambda u, after, n: {"body": b'{"r":2}'} if (u, after, n) == ("running", True, "entry_id")
                  else {})
    only_fault(report, "entry_id")

    # 8. (f) a missing rebuilt log line.
    report = case(attempts=lambda u, n: {"log_lines": ()} if (u, n) == ("rebuilt", "repeated_member_proposal")
                  else {})
    only_fault(report, "repeated_member_proposal")

    # 9. (e) brackets compared under mask: a time field moving between the reads is no fault.
    report = case(reads=lambda u, after, n: {"body": b'{"computed_at": 2.0}' if after else b'{"computed_at": 1.0}'})
    assert all(v.faults == () for v in report.verdicts), report.verdicts
    assert report.passed is True, report

    # 10. (h) an outbound fault of the rebuilt judged run.
    report = case(outbound=lambda r: ("f",) if (r.unit, r.setting.label) == ("rebuilt", JUDGED_LABEL) else ())
    assert "f" in report.outbound, report.outbound
    assert report.passed is False, report
