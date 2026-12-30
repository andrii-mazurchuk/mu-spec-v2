"""S-960, unitcheck.invariants facts: stored_projects, the fact tables, gap_ids, facts_of and the two calls.

Answers are written with the keys and paths the contract declares for spine (('spine',), 'list'), detail ((),
'one') and issues (('issues',), 'list', open under 'status'); the requests answer, whose path the contract leaves
to the running unit, is laid at FACT_SOURCES['requests'].path. The module under test is imported inside each test.
"""

import json
import re
from pathlib import Path


def placed(path, value):
    """value nested under the keys of path; path () gives value itself."""
    for step in reversed(tuple(path)):
        value = {step: value}
    return value


def spine_answer(rows):
    return json.dumps({"spine": rows}).encode("utf-8")


def issues_answer(rows):
    return json.dumps({"issues": rows}).encode("utf-8")


def detail_answer(el):
    return json.dumps(el).encode("utf-8")


def requests_answer(rows):
    from unitcheck.invariants import FACT_SOURCES

    return json.dumps(placed(FACT_SOURCES["requests"].path, rows)).encode("utf-8")


def answers(spine_rows, issue_rows):
    from unitcheck.invariants import FACT_SOURCES

    return {FACT_SOURCES["spine"].tool: spine_answer(spine_rows),
            FACT_SOURCES["issues"].tool: issues_answer(issue_rows)}


def row(ident, sl, title=None, derives=("A-01",), depends=()):
    return {"id": ident, "title": title or ident.lower(), "derives_from": list(derives),
            "depends_on": list(depends), "slice": sl}


def spine_rows():
    return [row("S-10", "b", depends=("S-02",)), row("S-02", "a"), row("S-01", "a"), row("B-03", None, derives=("I-01",))]


def issue_rows(second="open"):
    return [{"id": "iss-4", "status": "closed"}, {"id": "iss-9", "status": second}]


S03 = {"id": "S-03", "superseded_by": "S-10"}
S04 = {"id": "S-04", "superseded_by": "S-05"}
REQUESTS = [{"id": "msg-7", "project": "z"}, {"id": "msg-3", "project": "p"}, {"id": "msg-5", "project": "p"}]


def params(path):
    return re.findall(r"\{([^}]*)\}", path)


def tool_paths():
    from mu_spec.declarations import TOOLS

    return {t.name: (t.method, t.path) for t in TOOLS}


def test_stored_projects_manifest_folders(tmp_path):
    """S-960#1: a and b hold manifests, c a folder with none, d a plain file: ('a', 'b')."""
    from unitcheck.invariants import stored_projects

    from mu_spec.codec import record_path
    from mu_spec.outside import PROJECTS_SUBDIR

    store = tmp_path / "store"
    projects = store / PROJECTS_SUBDIR
    for name in ("b", "a"):
        manifest = Path(record_path(projects, name))
        manifest.parent.mkdir(parents=True, exist_ok=True)
        manifest.write_bytes(b"not even json")   # only being a file counts
    (projects / "c").mkdir()
    (projects / "c" / "other.txt").write_bytes(b"x")
    (projects / "d").write_bytes(b"d")
    got = stored_projects(str(store))
    assert tuple(got) == ("a", "b"), got


def test_tables_share_keys():
    """S-960#2: FACT_KEYS, ELEMENT_FIELDS and FACT_SOURCES share keys; detail holds no 'supersedes'."""
    from unitcheck.invariants import ELEMENT_FIELDS, FACT_KEYS, FACT_SOURCES, LIST_FIELDS, SHAPES

    assert tuple(FACT_KEYS) == ("spine", "detail", "issues", "requests"), FACT_KEYS
    assert set(ELEMENT_FIELDS) == set(FACT_KEYS), ELEMENT_FIELDS
    assert set(FACT_SOURCES) == set(FACT_KEYS), FACT_SOURCES
    assert "supersedes" not in ELEMENT_FIELDS["detail"], ELEMENT_FIELDS["detail"]
    assert tuple(ELEMENT_FIELDS["detail"]) == ("id", "superseded_by"), ELEMENT_FIELDS["detail"]
    assert tuple(LIST_FIELDS) == ("derives_from", "depends_on", "superseded_by"), LIST_FIELDS
    assert tuple(SHAPES) == ("list", "one"), SHAPES
    for fact, src in FACT_SOURCES.items():
        assert src.shape in SHAPES, (fact, src)
        assert set(src.keys) == set(ELEMENT_FIELDS[fact]), (fact, src.keys)
    s = FACT_SOURCES
    assert (s["spine"].tool, tuple(s["spine"].path), s["spine"].shape) == ("get_spine", ("spine",), "list")
    assert (s["detail"].tool, tuple(s["detail"].path), s["detail"].shape) == ("get_entry", (), "one")
    assert (s["issues"].tool, tuple(s["issues"].path), s["issues"].shape) == ("list_issues", ("issues",), "list")
    assert (s["requests"].tool, s["requests"].shape) == ("list_requests", "list")
    assert s["issues"].keys["open"] == "status", s["issues"].keys


def test_fact_tool_parameters():
    """S-960#2: PROJECT_FACTS tools take only {project}; the detail tool {project} and {id}; the store tool none."""
    from unitcheck.invariants import DETAIL_FACT, FACT_SOURCES, PROJECT_FACTS, STORE_FACT

    assert tuple(PROJECT_FACTS) == ("spine", "issues"), PROJECT_FACTS
    assert (DETAIL_FACT, STORE_FACT) == ("detail", "requests")
    paths = tool_paths()
    for fact in FACT_SOURCES:
        assert paths[FACT_SOURCES[fact].tool][0] == "GET", fact
    for fact in PROJECT_FACTS:
        assert params(paths[FACT_SOURCES[fact].tool][1]) == ["project"], fact
    assert sorted(params(paths[FACT_SOURCES[DETAIL_FACT].tool][1])) == ["id", "project"]
    store_path = paths[FACT_SOURCES[STORE_FACT].tool][1]
    assert params(store_path) == [] and "{" not in store_path, store_path


def test_gap_ids_padded_below_largest():
    """S-960#3: gaps per plain-id layer, padded to ID_PAD, below each layer's largest; 'S-12-T' is not plain."""
    from unitcheck.invariants import ID_PAD, PLAIN_ID, gap_ids

    assert ID_PAD == 2
    assert PLAIN_ID.match("S-10") and not PLAIN_ID.match("S-12-T")
    got = gap_ids(spine_answer([row(i, None) for i in ("S-10", "S-02", "S-01", "B-03", "S-12-T")]))
    want = ("B-01", "B-02", "S-03", "S-04", "S-05", "S-06", "S-07", "S-08", "S-09")
    # 'S-3' unpadded, or 'S-11'/'S-12' above the largest plain id, would fail this equality.
    assert tuple(got) == want, got
    assert tuple(gap_ids(b"not json")) == ()


def test_facts_of_order_layers_slices_successions_cite():
    """S-960#4: identifier order, layer from the id, slices, members, the one succession from details, the open issue."""
    from unitcheck.invariants import Facts, facts_of

    f = facts_of("p", answers(spine_rows(), issue_rows()), (detail_answer(S03), detail_answer(S04)),
                 requests_answer(REQUESTS))
    assert isinstance(f, Facts)
    assert f.project == "p"
    assert [e["id"] for e in f.entries] == ["B-03", "S-01", "S-02", "S-10"], f.entries
    assert [e["layer"] for e in f.entries] == ["B", "S", "S", "S"], f.entries
    assert [e["id"] for e in f.live] == ["B-03", "S-01", "S-02", "S-10"], f.live
    assert tuple(f.slices) == ("a", "b"), f.slices
    assert tuple(f.members["a"]) == ("S-01", "S-02"), f.members
    assert tuple(f.members["b"]) == ("S-10",), f.members
    assert set(f.members) == {"a", "b"}, f.members
    # Read from the details' superseded_by: reading supersedes would give () here.
    assert tuple(f.successions) == (("S-03", "S-10"),), f.successions
    assert f.cite == "iss-9", f.cite
    s10 = [e for e in f.entries if e["id"] == "S-10"][0]
    assert tuple(s10["depends_on"]) == ("S-02",) and s10["slice"] == "b" and s10["title"] == "s-10", s10


def test_succession_list_and_repeat_once():
    """S-960#5: superseded_by ['S-10'] as a list gives the succession once; two equal details add it once."""
    from unitcheck.invariants import facts_of

    a = answers(spine_rows(), issue_rows())
    listed = {"id": "S-03", "superseded_by": ["S-10"]}
    g = facts_of("p", a, (detail_answer(listed),), requests_answer(REQUESTS))
    assert tuple(g.successions) == (("S-03", "S-10"),), g.successions
    h = facts_of("p", a, (detail_answer(S03), detail_answer(S03)), requests_answer(REQUESTS))
    assert tuple(h.successions) == (("S-03", "S-10"),), h.successions
    # A detail of a live id adds nothing.
    k = facts_of("p", a, (detail_answer({"id": "S-02", "superseded_by": "S-10"}),), requests_answer(REQUESTS))
    assert tuple(k.successions) == (), k.successions


def test_cite_falls_back_to_own_request():
    """S-960#6: no open issue: this project's first request; no such request or requests None: None."""
    from unitcheck.invariants import facts_of

    a = answers(spine_rows(), issue_rows("closed"))
    d = (detail_answer(S03),)
    assert facts_of("p", a, d, requests_answer(REQUESTS)).cite == "msg-3"
    assert facts_of("z", a, d, requests_answer(REQUESTS)).cite == "msg-7"
    assert facts_of("q", a, d, requests_answer(REQUESTS)).cite is None
    assert facts_of("p", a, d, None).cite is None


def test_undecodable_answer_gives_nothing():
    """S-960#7: an answer that does not decode or fit its shape gives no elements and raises nothing."""
    from unitcheck.invariants import FACT_KEYS, elements, facts_of

    for fact in FACT_KEYS:
        assert tuple(elements(b"not json", fact)) == (), fact
        assert tuple(elements(b"\xff\xfe", fact)) == (), fact
    assert tuple(elements(json.dumps({"other": []}).encode(), "spine")) == ()

    a = answers(spine_rows(), issue_rows())
    a["get_spine"] = b"not json"
    g = facts_of("p", a, (detail_answer(S03),), requests_answer(REQUESTS))
    assert tuple(g.entries) == () and tuple(g.live) == () and tuple(g.slices) == (), g
    assert tuple(g.successions) == () and dict(g.members) == {}, g
    assert g.cite == "iss-9", g.cite

    a = answers(spine_rows(), issue_rows())
    a["list_issues"] = b"{"
    g = facts_of("p", a, (b"not json",), b"not json")
    assert g.cite is None, g.cite
    assert tuple(g.successions) == (), g.successions
    assert [e["id"] for e in g.entries] == ["B-03", "S-01", "S-02", "S-10"], g.entries


def test_detail_call_quotes():
    """S-960#8: detail_call('a b', 'S-01') holds 'a%20b' and no '{'; store_call names no project."""
    from unitcheck.invariants import FACT_SOURCES, detail_call, store_call

    paths = tool_paths()
    c = detail_call("a b", "S-01")
    assert "a%20b" in c.path and "{" not in c.path, c.path
    tool = FACT_SOURCES["detail"].tool
    assert c.path == paths[tool][1].replace("{project}", "a%20b").replace("{id}", "S-01"), c.path
    assert (c.kind, c.name, c.method, c.body, c.project) == ("tool", tool, "GET", None, "a b"), c
    s = store_call()
    store_tool = FACT_SOURCES["requests"].tool
    assert (s.kind, s.name, s.method, s.path, s.body, s.project) == (
        "tool", store_tool, "GET", paths[store_tool][1], None, None), s
