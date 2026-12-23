"""The refusal catalogue's own rules, mu_spec.refusals (S-723), as a plain unit test (T-783).

No running unit and no acceptance store are used. run_checks stops at the first failing check, in the
order given; every template names only identifier fields and formats with them; the listed names
carry their statuses; INVARIANT_RULES is exactly the six refused invariants. Modules under test are
imported inside the test, so a module not yet written fails only the tests that need it.
"""

import string

import pytest


def test_run_checks_templates_and_invariant_names():
    from mu_spec.refusals import (
        CATALOGUE,
        INVARIANT_ALSO,
        INVARIANT_RULES,
        REASON_KEYS,
        UNREFUSED_INVARIANTS,
        CheckContext,
        Refusal,
        Refused,
        refusal_body,
        refuse,
        run_checks,
    )

    calls = []

    def c1(ctx):
        calls.append("c1")
        refuse("UNKNOWN_PROJECT", project="p")

    def c2(ctx):
        calls.append("c2")
        refuse("ENTRY_ABSENT", id="S-1")

    def c3(ctx):
        calls.append("c3")

    # 1. the first failing check decides; later checks are not run
    with pytest.raises(Refused) as first:
        run_checks((("a", c3), ("b", c1), ("c", c2)), CheckContext("p", None, {}))
    assert first.value.refusal.name == "UNKNOWN_PROJECT"
    assert first.value.status == 404
    assert first.value.message == "unknown project 'p'"
    assert calls == ["c3", "c1"]

    # 2. the given order, never a priority by status: c2 (400) runs before c1 (404)
    with pytest.raises(Refused) as second:
        run_checks((("c", c2), ("b", c1)), CheckContext("p", None, {}))
    assert second.value.refusal.name == "ENTRY_ABSENT"
    assert second.value.status == 400
    assert second.value.message == "S-1 does not exist"
    assert refusal_body(second.value) == {"error": "S-1 does not exist"}

    # 3. every template names identifier fields only and formats with them
    for name, r in CATALOGUE.items():
        assert isinstance(r, Refusal) and r.name == name
        names = [field for _, field, _, _ in string.Formatter().parse(r.template) if field is not None]
        assert all(n.isidentifier() for n in names), (name, r.template, names)
        r.template.format(**{n: "v" for n in names})

    # 4. no generic shape refusal; the listed names carry their statuses
    assert "INPUT_SHAPE" not in CATALOGUE
    expected = {"SHIP_BUILD_MISMATCH": 409, "SHIP_DEAD_END": 400, "SHIP_UNIT_CYCLE": 400, "EMISSION_RUNNING": 409}
    for name in ("DELEGATED_REFUSED", "DELEGATED_CUT_REFUSED", "CUT_UNSOUND", "CUT_NO_MODULES", "PLAN_UNSOUND",
                 "AMENDMENT_BROKEN_EDGE", "AMENDMENT_BREAKS_SLICES", "SPLIT_BREAKS_SLICES", "IDEMPOTENCY_CONFLICT",
                 "PROJECT_EXISTS"):
        expected[name] = 409
    for name in ("UNKNOWN_TOOL", "UNKNOWN_PROJECT", "NO_DOCUMENT", "NO_PROMPT", "NO_DASHBOARD"):
        expected[name] = 404
    expected["METHOD_NOT_ALLOWED"] = 405
    for name in ("NO_PROPOSAL_WAITING", "BREAKS_STRUCTURE", "REPO_REQUIRED", "REPO_NOT_STRING", "NOT_A_REPOSITORY",
                 "LABELS_REQUIRED", "LABELS_NOT_LIST", "LABEL_EMPTY", "LABEL_TOO_LONG", "DELEGATION_NOT_BOOL"):
        expected[name] = 400
    assert {name: CATALOGUE[name].status for name in expected} == expected

    # 5. exactly the six refused invariants, two sharing ENTRY_UNKNOWN_FIELDS, a repeated slice member among them
    assert dict(INVARIANT_RULES) == {
        "id_never_reused": "ENTRY_UNKNOWN_FIELDS",
        "amendment_append_only": "IDEMPOTENCY_CONFLICT",
        "slice_split_never_merge": "SLICE_EXISTS",
        "no_cross_slice_write": "SPLIT_NOT_MEMBERS",
        "slice_dependency_projected": "ENTRY_UNKNOWN_FIELDS",
        "membership_is_set": "TWO_OWNERS",
    }
    assert {k: tuple(v) for k, v in INVARIANT_ALSO.items()} == {
        "amendment_append_only": ("AMENDMENT_BROKEN_EDGE",),
        "no_cross_slice_write": ("TWO_OWNERS",),
        "membership_is_set": ("SCORE_TWO_SLICES",),
    }
    assert all(v in CATALOGUE for v in INVARIANT_RULES.values())
    assert all(m in CATALOGUE for members in INVARIANT_ALSO.values() for m in members)
    assert set(UNREFUSED_INVARIANTS) == {"no_renumbering", "no_amendment_removal", "no_metric_gates"}
    assert not [m for m in UNREFUSED_INVARIANTS if m in INVARIANT_RULES]

    # 6. the R members
    assert set(REASON_KEYS) == {"SHIP_BUILD_MISMATCH", "SHIP_DEAD_END", "SHIP_UNIT_CYCLE", "DELEGATED_REFUSED",
                                "DELEGATED_CUT_REFUSED", "CUT_UNSOUND", "CUT_NO_MODULES", "PLAN_UNSOUND",
                                "AMENDMENT_BROKEN_EDGE", "AMENDMENT_BREAKS_SLICES", "SPLIT_BREAKS_SLICES"}
    assert len(REASON_KEYS) == 11
