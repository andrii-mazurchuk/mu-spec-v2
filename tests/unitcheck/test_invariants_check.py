"""unitcheck.invariants: the invariants check's attempts, built from a project's facts, and their recogniser.

test_build judges build and the declared tables over hand-made Facts (T-1058); test_meets judges meets and
template_pattern over texts formatted from CATALOGUE's templates (T-798). Only these two tests live here. The
basename is unique under tests/ (the end-to-end test is tests/acceptance/test_invariants_end_to_end.py). The
modules under test are imported inside each test, so while they are absent only these tests fail.
"""

import json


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
