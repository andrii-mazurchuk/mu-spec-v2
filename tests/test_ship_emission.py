"""mu_spec.ship.emission: the emission read's derived values (T-643, T-647, T-648).

Every expected value is the S-650 rule walked by hand on the test's own small inputs; each
function is called on deep-copied arguments' originals and checked to leave them unchanged.
"""

import copy
import json

import pytest


def U(entries, modules):
    """One unit of a cut, as test_uses reads it."""
    return {"anchor": entries[0], "entries": entries, "modules": modules, "slices": ["core"], "body_bytes": 10}


def issue(key, number):
    """A recorded issue holding every ISSUE_FIELDS key."""
    from mu_spec.ship.plan import ISSUE_FIELDS

    values = {"id": key, "number": number, "url": f"https://github.com/o/r/issues/{number}",
              "fingerprint": "0" * 64, "contract": "1" * 64, "batch": 1, "labels": ["mu-spec"]}
    record = {field: values[field] for field in ISSUE_FIELDS}
    assert list(record) == list(ISSUE_FIELDS)
    return record


def line_bytes(doc):
    return json.dumps(doc).encode()


def log_of(pieces):
    """The ProjectLog S-600 decodes from the given line bytes, each ended with b'\\n'."""
    from mu_spec.codec import SHIP_LOG_NAME, decode_project_log

    return decode_project_log(SHIP_LOG_NAME, b"\n".join(pieces) + b"\n")


def log(lines):
    return log_of([line_bytes(line) for line in lines])


def test_emission_summaries():
    from mu_spec.ship.emission import SUMMARY_FIELDS, emission_summaries

    L1 = {"seq": 1, "at": 1.5, "cut_seq": 1, "repo": "o/r",
          "issues": {"a": issue("S-1", 41), "b": issue("S-2", 42)}, "wired": ["a<-b"]}
    L2 = {"kind": "rollback", "seq": 2, "at": 2.0, "cut_seq": 1, "repo": "o/r",
          "undone": [1], "closed": {"a": 41}, "failed": []}
    L3 = {"seq": 3, "at": 3.0, "cut_seq": 2, "repo": "x/y", "issues": {"d": issue("S-4", 7)}, "wired": []}

    # 1. no log, an empty log
    assert emission_summaries(None) == []
    assert emission_summaries(log([])) == []

    # 2. one summary per Ship line, every repository, stored order, counts
    s = emission_summaries(log([L1, L2, L3]))
    assert isinstance(s, list)
    assert len(s) == 2
    assert list(SUMMARY_FIELDS) == ["seq", "at", "cut_seq", "repo", "issues", "wired"]
    assert list(s[0]) == list(SUMMARY_FIELDS)
    assert list(s[1]) == list(SUMMARY_FIELDS)
    assert s[0] == {"seq": 1, "at": 1.5, "cut_seq": 1, "repo": "o/r", "issues": 2, "wired": 1}
    assert s[1] == {"seq": 3, "at": 3.0, "cut_seq": 2, "repo": "x/y", "issues": 1, "wired": 0}

    # 3. an unparseable line refuses the read
    bad = log_of([line_bytes(L1), b"{not json", line_bytes(L3)])
    assert [line.doc is None for line in bad.lines] == [False, True, False]
    from mu_spec.refusals import Refused

    with pytest.raises(Refused) as caught:
        emission_summaries(bad)
    assert caught.value.refusal.name == "EMISSION_LOG_BAD"


TEXTS = {
    "S-1-T": [
        "Checks p/w.py", "Reads a.b", "Writes x/y.py with no quotes round it.\nsee Exercises: S-07",
        "", "", "Intro\n  Exercises: S-04, `S-06`, S-09 S-07\nExercises: S-07",
    ],
    "S-8-T": ["", "", "Reads tests/t.py and zz/none.py."],
}

UNITS = {
    "S-1": U(["S-1"], ["x/y.py"]),
    "S-2": U(["S-2"], ["a/b/__init__.py"]),
    "S-3": U(["S-3"], ["a.py"]),
    "S-4": U(["S-4"], ["q.py"]),
    "S-6": U(["S-6"], ["p/w.py"]),
    "S-7": U(["S-7"], ["r.py"]),
    "S-9": U(["S-9"], ["s.py"]),
    "S-1-T": U(["T-1"], ["tests/t.py"]),
    "S-8-T": U(["T-8"], ["tests/u.py"]),
}


def test_uses_and_test_lists():
    from mu_spec.ship.emission import (
        TEXT_FIELDS,
        body_paths,
        dotted_tries,
        exercised_ids,
        test_uses,
        unassigned_tests,
        undeclared_test_paths,
    )

    assert TEXT_FIELDS == ("title", "purpose", "body")

    # 1. the test-use map: tuples sorted in str order, test units never owners
    units, texts = copy.deepcopy(UNITS), copy.deepcopy(TEXTS)
    uses = test_uses(units, texts)
    assert uses == {"S-1-T": ("S-1", "S-2", "S-3", "S-4")}
    assert isinstance(uses["S-1-T"], tuple)
    assert units == UNITS and texts == TEXTS

    # 2. the helpers
    assert dotted_tries("a.b.c") == ["a/b/c", "a/b", "a"]
    assert [p for p, _ in body_paths("see p/x.py and a/b.toml, tests/fixtures/ too")] == [
        "p/x.py", "a/b.toml", "tests/fixtures/"]
    assert body_paths("x.py and/or a.b/c") == []
    body = "x\n  Exercises: S-04, S" + chr(0x00B7) + "05, `S-06`, S-01 S-02\nExercises: S-09"
    assert exercised_ids(body) == [("S", 4), ("S", 5)]
    assert exercised_ids("see Exercises: S-04") == []
    assert exercised_ids("a" + chr(0x20) + "Exercises: S-07") == []
    assert exercised_ids("  Exercises: S-07") == [("S", 7)]
    LS = "a" + chr(0x2028) + "Exercises: S-07"
    assert LS.splitlines() == ["a", "Exercises: S-07"]
    assert exercised_ids(LS) == [("S", 7)]

    # 3. unassigned tests in identifier order
    assert sorted(["T-3", "T-10"]) == ["T-10", "T-3"]
    live_tests, modules = ["T-10", "T-2", "T-3"], {"m.py": ["S-1", "T-2"]}
    assert unassigned_tests(live_tests, modules) == ["T-3", "T-10"]
    assert live_tests == ["T-10", "T-2", "T-3"] and modules == {"m.py": ["S-1", "T-2"]}

    # 4. undeclared test paths
    M = {"x/z.py": ["S-9"]}

    def alone(text):
        tests, m = [("T-5", text)], copy.deepcopy(M)
        answer = undeclared_test_paths(tests, m)
        assert tests == [("T-5", text)] and m == M
        return answer

    listed = [{"t": "T-5", "path": "x/y.py"}]
    assert alone("create x/y.py") == listed
    assert alone("must not create `x/y.py`") == []
    assert alone("never x/y.py; later write x/y.py") == listed
    assert alone("nothing x/y.py") == listed
    assert alone("NOT x/y.py") == []
    assert alone("not said, but here: x/y.py") == listed
    assert alone("q/y.py") == []
    assert alone("x/z.py") == []
    assert alone("x/") == []
    assert alone("x/w/") == [{"t": "T-5", "path": "x/w/"}]
    assert alone("write x/b.py then x/a.py") == [{"t": "T-5", "path": "x/b.py"}, {"t": "T-5", "path": "x/a.py"}]
    pair = [("T-10", "create x/y.py"), ("T-2", "create x/w.py")]
    assert undeclared_test_paths(pair, M) == [{"t": "T-2", "path": "x/w.py"}, {"t": "T-10", "path": "x/y.py"}]
    assert pair == [("T-10", "create x/y.py"), ("T-2", "create x/w.py")] and M == {"x/z.py": ["S-9"]}


A = {"members": ["S-1", "S-1-T", "S-2", "S-2-T", "S-3"],
     "edges": {"S-1": ["S-1-T"], "S-1-T": [], "S-2": ["S-2-T", "S-1"], "S-2-T": [], "S-3": ["S-2"]}}
B = {"members": ["S-5", "S-5-T"], "edges": {"S-5": ["S-5-T"], "S-5-T": []}}
C = {"members": ["S-9", "S-10"], "edges": {"S-9": [], "S-10": []}}
D = {"members": ["S-2", "S-3"], "edges": {"S-2": ["S-3"], "S-3": []}}


def test_shipped_selection():
    from mu_spec.ship.emission import PREVIEW_FIELDS, shipped_preview, shipped_selection

    assert list(PREVIEW_FIELDS) == ["create", "held"]

    def P(cut, live, uses):
        """shipped_preview, with step 7's checks on it and on shipped_selection for the same inputs."""
        live = frozenset(live)
        before = (copy.deepcopy(cut), copy.deepcopy(live), copy.deepcopy(uses))
        preview = shipped_preview(cut, live, uses)
        selection = shipped_selection(cut, live, uses)
        assert (cut, live, uses) == before
        assert list(preview) == list(PREVIEW_FIELDS)
        assert isinstance(selection, tuple)
        assert selection == tuple(sorted(selection))
        assert set(selection) <= {m for m in cut["members"] if m not in live}
        assert preview["create"] == list(selection)
        return preview

    # 1. nothing live creates nothing
    assert P(A, [], {}) == {"create": [], "held": 5}
    assert shipped_selection(A, frozenset(), {}) == ()
    # 2. rule (1): the own test is live
    assert P(A, ["S-1-T"], {}) == {"create": ["S-1"], "held": 3}
    # 3. rule (3) transitively, then the leaf pass
    assert P(A, ["S-2"], {}) == {"create": ["S-1", "S-1-T", "S-2-T", "S-3"], "held": 0}
    # 4. the leaf pass's implementation-and-test pair
    assert P(B, ["S-99"], {}) == {"create": ["S-5", "S-5-T"], "held": 0}
    # 5. str order, not cut order
    assert sorted(["S-9", "S-10"]) == ["S-10", "S-9"] != C["members"]
    assert P(C, ["S-99"], {}) == {"create": ["S-10", "S-9"], "held": 0}
    assert P(C, [], {}) == {"create": [], "held": 2}
    # 6. rule (2): used by a live test
    assert P(D, ["S-5-T"], {"S-5-T": ["S-2"]}) == {"create": ["S-2", "S-3"], "held": 0}
    assert P(D, ["S-5-T"], {}) == {"create": [], "held": 2}
