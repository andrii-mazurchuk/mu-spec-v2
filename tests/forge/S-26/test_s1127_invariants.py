"""S-1127's six refused invariants differentially: each attempt on a fork gets the running unit's refusal.

Neither unit is imported by this process; mu_spec.codec's record_path names the fork's manifest file, the
only product name read here. Each unit is started alone through the merged harness of
tests/acceptance/test_refusal_catalogue, over its own copy restored from the staged store. P (an acceptance
project), X (a slice of it), E (an entry of X its slice read lists) and Y (an intent entry outside X) are
chosen on the running unit. On each unit a fork of P is made, one amendment is admitted under a key, and
then each attempt is sent with every GET tool read (path parameters filled, further arguments in the query
string) and the manifest's bytes taken before and after it.
"""

import time

import pytest

INV_FORK = "s26-inv"
INV_KEY = "s26-inv-k"
SCORING = "membership_is_set: scoring"
RULES = {
    "id_never_reused": "ENTRY_UNKNOWN_FIELDS",
    "amendment_append_only": "IDEMPOTENCY_CONFLICT",
    "slice_split_never_merge": "SLICE_EXISTS",
    "no_cross_slice_write": "SPLIT_NOT_MEMBERS",
    "slice_dependency_projected": "ENTRY_UNKNOWN_FIELDS",
    "membership_is_set": "TWO_OWNERS",
}
UNCHANGED_READS = ("get_spine", "get_entry", "review_layer", "get_slice_context", "list_issues", "get_proposal")


def _cat():
    import tests.acceptance.test_refusal_catalogue as cat

    return cat


def _choose(cat, harness) -> tuple:
    unit = cat.new_unit(harness, "running", {})
    try:
        for p in unit.projects():
            spine = cat.decode(unit.ok("get_spine", {"project": p}))
            for x in dict.fromkeys(v for v in cat.under(spine, "slice") if isinstance(v, str)):
                status, raw = unit.send("get_slice_context", {"project": p, "slice": x})
                listed = set(cat.strings(cat.decode(raw))) if status == 200 else set()
                entries = cat.spine_entries(spine)
                e = next((o["id"] for o in entries if o.get("slice") == x and o["id"] in listed), None)
                y = next((o["id"] for o in entries if o["id"][0] == "I" and o.get("slice") != x), None)
                if e is not None and y is not None:
                    return p, x, e, y
    finally:
        harness.stop()
    raise AssertionError("no acceptance project holds a slice whose slice read lists an entry of it, "
                         "and an intent entry outside it")


@pytest.fixture(scope="module")
def invariants(acceptance_inputs, tmp_path_factory):
    from mu_spec.codec import record_path
    from startcheck.runner import STORE

    cat = _cat()
    root = tmp_path_factory.mktemp("s26-inv") / "check"
    root.mkdir()
    harness = cat.Harness(acceptance_inputs, root)
    seen: dict = {}
    try:
        P, X, E, Y = _choose(cat, harness)
        for label in ("running", "rebuilt"):
            unit = cat.new_unit(harness, label, {})
            w0 = harness.restored_at
            try:
                record_file = record_path(root / STORE / "projects", INV_FORK)
                mid = unit.fork(P, INV_FORK, "invariant check")
                inv = {"layer": "I", "title": "s26 inv"}
                k = {"project": INV_FORK, "in_response_to": mid, "idempotency_key": INV_KEY, "entries": [inv]}
                unit.ok("submit_amendment", k)
                attempts = {
                    "id_never_reused": ("submit_amendment", {"project": INV_FORK, "in_response_to": mid,
                                                             "entries": [{**inv, "id": Y}]}),
                    "amendment_append_only": ("submit_amendment", {**k, "entries": [{**inv, "title": "s26 inv 2"}]}),
                    "slice_split_never_merge": ("split_slice", {"project": INV_FORK, "slice": X, "into": X,
                                                                "members": [E]}),
                    "no_cross_slice_write": ("split_slice", {"project": INV_FORK, "slice": X, "into": "s26-y",
                                                             "members": [Y]}),
                    "slice_dependency_projected": ("submit_amendment", {
                        "project": INV_FORK, "in_response_to": mid, "entries": [{**inv, "slice_depends_on": [X]}]}),
                    "membership_is_set": ("submit_proposal", {"project": INV_FORK, "proposal": {X: [E, E]}}),
                    SCORING: ("score_slicing", {"project": INV_FORK, "proposal": {X: [E, E]}}),
                }
                steps = {}
                for rule, (name, args) in attempts.items():
                    before = cat.every_read(unit, E, X, record_file)
                    answer = unit.send(name, args)
                    steps[rule] = {"answer": answer, "before": before, "after": cat.every_read(unit, E, X, record_file)}
            finally:
                harness.stop()
            seen[label] = {"steps": steps, "window": (w0 - 1, time.time() + 1)}
    finally:
        harness.stop()
    seen["chosen"] = (P, X, E, Y)
    return seen


def _fixed(rule: str, chosen: tuple) -> dict:
    P, X, E, Y = chosen
    return {
        "id_never_reused": {"i": 0, "fields": ["id"], "slice_note": ""},
        "amendment_append_only": {"key": INV_KEY, "project": INV_FORK, "write": "amendment"},
        "slice_split_never_merge": {"into": X},
        "no_cross_slice_write": {"ids": Y, "verb": "is", "slice": X},
        "slice_dependency_projected": {"i": 0, "fields": ["slice_depends_on"], "slice_note": ""},
        "membership_is_set": {"id": E, "first": X, "second": X},
        SCORING: {"id": E, "first": X, "second": X},
    }[rule]


def _judge(seen: dict, rule: str, key: str) -> None:
    cat = _cat()
    status, template = cat.CALL_TABLE[key]
    run, reb = seen["running"], seen["rebuilt"]
    r, b = run["steps"][rule], reb["steps"][rule]
    msg = cat.message(r["answer"][1])
    fixed = _fixed(rule, seen["chosen"])
    assert r["answer"][0] == status and msg is not None and cat.pattern(template, fixed).match(msg), \
        f"{rule}: the running unit answered {r['answer'][0]} {r['answer'][1]!r}, not {key} with {fixed!r}"
    assert b["answer"] == r["answer"], f"{rule}: running {r['answer']!r} vs rebuilt {b['answer']!r}"
    changed = {}
    for label, s in (("running", r), ("rebuilt", b)):
        names = [x[0] for x in s["before"][0]]
        assert names == [y[0] for y in s["after"][0]], (rule, label)
        assert "get_spine" in names, (rule, label, names)
        assert s["after"][1] == s["before"][1], f"{label}: {rule}: the refused attempt changed the manifest"
        changed[label] = [x[0] for x, y in zip(s["before"][0], s["after"][0]) if x != y]
        graph = sorted(set(changed[label]) & set(UNCHANGED_READS))
        assert not graph, f"{label}: {rule}: the refused attempt changed {graph}"
    assert changed["rebuilt"] == changed["running"], (rule, changed)
    after_r = {x[0]: x for x in r["after"][0]}
    after_b = {x[0]: x for x in b["after"][0]}
    for name in changed["running"]:
        (_, s_r, b_r), (_, s_b, b_b) = after_r[name], after_b[name]
        assert s_r == s_b and cat.agree(b_r, b_b, run["window"], reb["window"]), \
            f"{rule}: {name} after the attempt: running {s_r} {b_r!r} vs rebuilt {s_b} {b_b!r}"


@pytest.mark.parametrize("rule", list(RULES))
def test_refused_invariant_attempt(invariants, rule):
    """S-1127#13: on a fork, the invariant's attempt gets the running unit's refusal, equal bytes on both units;
    the manifest and the graph reads are unchanged, and the reads that change agree on both units."""
    _judge(invariants, rule, RULES[rule])


@pytest.mark.parametrize("rule,key", [("membership_is_set", "TWO_OWNERS"), (SCORING, "SCORE_TWO_SLICES")])
def test_repeated_member_in_one_slice(invariants, rule, key):
    """S-1127#14: submit_proposal and score_slicing listing one entry twice in one slice get TWO_OWNERS and
    SCORE_TWO_SLICES, equal bytes on both units, reads unchanged."""
    _judge(invariants, rule, key)
