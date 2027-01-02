"""S-1127's catalogue, coverage lists, invariant names and run_checks, as plain unit tests.

No unit is launched. Each expectation is written from S-1127's listing, not from the module. Modules under
test are imported inside each test, so a module not yet written fails only the tests that need it.
"""

import ast
import string
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
TABLE_FILE = ROOT / "tests" / "acceptance" / "refusal_table.py"
ATTEMPTS_FILE = ROOT / "tests" / "acceptance" / "refusal_attempts.py"

STORED = (
    "STORE_LINE_NOT_JSON", "STORE_LINE_NOT_OBJECT", "STORE_LINE_NO_ID", "STORE_LINE_ID_BAD", "STORE_FIELD_NOT_LIST",
    "STORE_FIELD_ID_BAD", "STORE_ID_TWICE", "CUT_LOG_NOT_JSON", "CUT_LOG_UNSEEN_UNITS", "UNIT_NO_WRITE_SET",
    "EMISSION_LOG_BAD", "ROLLBACK_LOG_BAD",
)
UNREACHED = ("ISSUE_TARGET_NOT_ID", "AUDIT_NOT_RECORDED", "DELEGATED_CUT_REFUSED")

# every key S-1127 lists, with its status (400 where none is marked)
_400 = """
ID_MALFORMED ID_UNKNOWN_LAYER ID_NUMBER_ZERO ENTRY_ABSENT UNKNOWN_SLICE SINCE_NOT_NUMBER MAX_CHARS_NOT_NUMBER LAYER_BAD
STORE_LINE_NOT_JSON STORE_LINE_NOT_OBJECT STORE_LINE_NO_ID STORE_LINE_ID_BAD STORE_FIELD_NOT_LIST STORE_FIELD_ID_BAD
STORE_ID_TWICE CUT_LOG_NOT_JSON CUT_LOG_UNSEEN_UNITS UNIT_NO_WRITE_SET EMISSION_LOG_BAD ROLLBACK_LOG_BAD
INVALID_JSON BODY_NOT_OBJECT
REQUEST_TYPE_BAD REQUEST_TITLE_REQUIRED REQUEST_PROJECT_NOT_STRING REQUEST_PROJECT_REQUIRED REQUEST_TARGETS_BAD
UNKNOWN_MESSAGE RESOLUTION_STATUS_BAD MESSAGE_CLOSED
PROJECT_REQUIRED CITATION_REQUIRED MESSAGE_NOT_INITIATE FORK_NAME_BAD
KEY_NOT_STRING UNKNOWN_ISSUE ISSUE_OTHER_PROJECT ISSUE_NOT_LIVE ISSUE_TARGET_NOT_ID CLOSES_NON_ISSUE ENTRIES_REQUIRED
AMENDMENT_UNKNOWN_SLICE ENTRY_NOT_OBJECT ENTRY_UNKNOWN_FIELDS ENTRY_LAYER_BAD ENTRY_TITLE_REQUIRED EMITS_INTO_REMOVED
DERIVES_PLACEHOLDER DERIVES_ID_BAD PLACEHOLDER_NOT_POSITION PLACEHOLDER_OUT_OF_RANGE PLACEHOLDER_SELF DEPENDS_ID_BAD
SUPERSEDES_ID_BAD PRESERVES_WITHOUT_SUPERSEDES MIXED_LAYERS REPLACEMENT_UNASSIGNED TEST_TAKES_NO_SLICE FIX_ABOVE_TARGET
FIX_ORIGIN_LAYER MESSAGE_CREATES_NOTHING MESSAGE_ORIGIN_DEPTH SLICE_REQUIRED
SPLIT_INTO_REQUIRED SPLIT_MEMBERS_REQUIRED MEMBERS_ID_BAD SPLIT_UNKNOWN_SLICE SLICE_EXISTS SPLIT_NOT_MEMBERS
ISSUE_TARGET_ID_BAD ISSUE_TARGET_REQUIRED ISSUE_KIND_BAD ISSUE_CLAIM_REQUIRED ROUND_NOT_INT
REJECT_NEEDS_NOTE ISSUE_MOVE_BAD
PROPOSAL_NOT_OBJECT SCORE_MEMBERS_NOT_LIST SCORE_ID_BAD SCORE_ID_ABSENT SCORE_TWO_SLICES
SLICE_ARG_REQUIRED CONTEXT_LAYER_BAD
UNIT_ROUTE_ID_BAD ENTRY_IN_NO_UNIT
MODULE_PATH_REQUIRED MODULE_IMPLEMENTS_BAD MODULE_LAYER_BAD MODULE_MIXED
TOUCHED_NOT_LIST EDITABLE_NOT_LIST
SCOPE_NOT_LIST SCOPE_REQUIRED SCOPE_NO_SLICE SCOPE_ID_BAD SCOPE_ID_ABSENT AUDIT_LAYER_BAD AUDIT_QUESTIONS_BAD
AUDIT_OUTCOME_BAD AUDIT_ISSUES_BAD AUDIT_NOTE_NOT_STRING AUDIT_ISSUES_REQUIRED AUDIT_NOTE_REQUIRED AUDIT_ISSUES_ON_PASS
AUDIT_ISSUE_ABSENT AUDIT_AUDITOR_BAD AUDIT_RUN_ID_BAD AUDIT_NOT_RECORDED
LAYER_REQUIRED AFTER_ID_BAD ENTRY_ID_BAD
PROPOSAL_NOT_MAP MEMBERS_NOT_LIST UNREADABLE_ID NOT_AN_ENTRY TWO_OWNERS
SHIP_DEAD_END SHIP_UNIT_CYCLE
NO_PROPOSAL_WAITING BREAKS_STRUCTURE REPO_REQUIRED REPO_NOT_STRING NOT_A_REPOSITORY LABELS_REQUIRED LABELS_NOT_LIST
LABEL_EMPTY LABEL_TOO_LONG DELEGATION_NOT_BOOL
"""
_409 = """
PROJECT_EXISTS IDEMPOTENCY_CONFLICT AMENDMENT_BROKEN_EDGE AMENDMENT_BREAKS_SLICES SPLIT_BREAKS_SLICES CUT_UNSOUND
PLAN_UNSOUND DELEGATED_REFUSED DELEGATED_CUT_REFUSED EMISSION_RUNNING SHIP_BUILD_MISMATCH CUT_NO_MODULES
"""
_404 = "UNKNOWN_PROJECT UNKNOWN_TOOL NO_DOCUMENT NO_PROMPT NO_DASHBOARD"
_405 = "METHOD_NOT_ALLOWED"
EXPECTED = {
    **{k: 400 for k in _400.split()},
    **{k: 409 for k in _409.split()},
    **{k: 404 for k in _404.split()},
    **{k: 405 for k in _405.split()},
}

REASON = ("SHIP_BUILD_MISMATCH", "SHIP_DEAD_END", "SHIP_UNIT_CYCLE", "DELEGATED_REFUSED", "DELEGATED_CUT_REFUSED",
          "CUT_UNSOUND", "CUT_NO_MODULES", "PLAN_UNSOUND", "AMENDMENT_BROKEN_EDGE", "AMENDMENT_BREAKS_SLICES",
          "SPLIT_BREAKS_SLICES")


def test_expected_listing_is_whole():
    """S-1127#1: the listing as written here has no key twice (a guard on this file's own table)."""
    words = " ".join((_400, _409, _404, _405)).split()
    assert len(words) == len(set(words)) == len(EXPECTED)


def test_catalogue_keys_and_statuses():
    """S-1127#1: set(CATALOGUE) is exactly the listed keys, each with its status; no INPUT_SHAPE."""
    from mu_spec.refusals import CATALOGUE, Refusal

    assert "INPUT_SHAPE" not in CATALOGUE
    missing = sorted(set(EXPECTED) - set(CATALOGUE))
    extra = sorted(set(CATALOGUE) - set(EXPECTED))
    assert not missing and not extra, (missing, extra)
    wrong = {k: (CATALOGUE[k].status, s) for k, s in EXPECTED.items() if CATALOGUE[k].status != s}
    assert not wrong, wrong
    for name, r in CATALOGUE.items():
        assert isinstance(r, Refusal) and r.name == name, (name, r)
        assert isinstance(r.status, int) and not isinstance(r.status, bool)
        assert isinstance(r.template, str)
    assert CATALOGUE["DELEGATED_CUT_REFUSED"].template == ""
    assert CATALOGUE["AUDIT_NOT_RECORDED"].template == "the audit could not be recorded"


def test_coverage_lists():
    """S-1127#2: the four lists are disjoint, cover CATALOGUE, have their counts and orders."""
    from mu_spec.refusals import CALL_KEYS, CATALOGUE, INSTALL_KEYS, STORED_KEYS, UNREACHED_KEYS

    lists = {"call": tuple(CALL_KEYS), "stored": tuple(STORED_KEYS), "install": tuple(INSTALL_KEYS),
             "unreached": tuple(UNREACHED_KEYS)}
    names = list(lists)
    for i, a in enumerate(names):
        assert len(set(lists[a])) == len(lists[a]), a
        for b in names[i + 1:]:
            assert not set(lists[a]) & set(lists[b]), (a, b, set(lists[a]) & set(lists[b]))
    assert set().union(*map(set, lists.values())) == set(CATALOGUE)
    assert len(STORED_KEYS) == 12
    assert tuple(STORED_KEYS) == STORED
    assert tuple(INSTALL_KEYS) == ("NO_DASHBOARD",)
    assert tuple(UNREACHED_KEYS) == UNREACHED
    assert len(CALL_KEYS) == len(CATALOGUE) - 16
    order = list(CATALOGUE)
    assert list(CALL_KEYS) == [k for k in order if k in set(CALL_KEYS)]
    assert list(UNREACHED_KEYS) == [k for k in order if k in set(UNREACHED_KEYS)]
    assert "SHIP_DEAD_END" in CALL_KEYS


def _imports(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            out.append(node.module or "")
        elif isinstance(node, ast.Call) and getattr(node.func, "id", None) == "__import__":
            out.append("__import__")
    return out


def _data(path: Path):
    import importlib.util

    spec = importlib.util.spec_from_file_location(f"_s26_{path.stem}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_differential_data_mirrors_lists():
    """S-1127#3: the differential's data imports no mu_spec module, mirrors the four lists in order with
    each key's status and template verbatim, and holds an attempt for exactly the CALL_KEYS members."""
    from mu_spec.refusals import CALL_KEYS, CATALOGUE, INSTALL_KEYS, STORED_KEYS, UNREACHED_KEYS

    for path in (TABLE_FILE, ATTEMPTS_FILE):
        assert path.is_file(), path
        bad = [m for m in _imports(path) if m == "__import__" or m.split(".")[0] == "mu_spec"]
        assert not bad, (path.name, bad)
    table, attempts = _data(TABLE_FILE), _data(ATTEMPTS_FILE)
    assert list(table.CALL_TABLE) == list(CALL_KEYS)
    assert list(table.STORED_TABLE) == list(STORED_KEYS)
    assert list(table.INSTALL_TABLE) == list(INSTALL_KEYS)
    assert tuple(table.UNREACHED) == tuple(UNREACHED_KEYS)
    for t in (table.CALL_TABLE, table.STORED_TABLE, table.INSTALL_TABLE):
        for k, row in t.items():
            assert tuple(row) == (CATALOGUE[k].status, CATALOGUE[k].template), (k, row, CATALOGUE[k])
    assert set(attempts.ATTEMPTS) == set(CALL_KEYS)
    assert not set(attempts.ATTEMPTS) & (set(STORED_KEYS) | set(INSTALL_KEYS) | set(UNREACHED_KEYS))


def test_templates_format_with_their_fields():
    """S-1127#10: every template formats with exactly the fields string.Formatter().parse names, each an
    identifier; leaving any one of them out fails."""
    from mu_spec.refusals import CATALOGUE

    for name, r in CATALOGUE.items():
        fields = [f for _, f, _, _ in string.Formatter().parse(r.template) if f is not None]
        assert all(f.isidentifier() for f in fields), (name, r.template, fields)
        values = {f: "v" for f in fields}
        r.template.format(**values)
        for f in set(fields):
            with pytest.raises(KeyError):
                r.template.format(**{k: v for k, v in values.items() if k != f})


def test_invariant_names_and_reason_keys():
    """S-1127#12: INVARIANT_RULES, INVARIANT_ALSO and UNREFUSED_INVARIANTS as declared, their values CATALOGUE
    keys; REASON_KEYS the 11-name sequence under Rules, SHIP_BUILD_MISMATCH first."""
    from mu_spec.refusals import (
        CATALOGUE,
        INVARIANT_ALSO,
        INVARIANT_RULES,
        REASON_KEYS,
        UNREFUSED_INVARIANTS,
    )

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
    assert tuple(UNREFUSED_INVARIANTS) == ("no_renumbering", "no_amendment_removal", "no_metric_gates")
    assert not set(UNREFUSED_INVARIANTS) & set(INVARIANT_RULES)
    assert all(v in CATALOGUE for v in INVARIANT_RULES.values())
    assert all(m in CATALOGUE for ms in INVARIANT_ALSO.values() for m in ms)
    assert tuple(REASON_KEYS) == REASON
    assert REASON_KEYS[0] == "SHIP_BUILD_MISMATCH"


def test_run_checks_first_failure_decides():
    """S-1127#15: run_checks raises the first failing check's refusal and never runs the third; swapped, the
    other; refusal_body gives {'error': message}."""
    from mu_spec.refusals import CheckContext, Refused, refusal_body, refuse, run_checks

    calls = []

    def passing(ctx):
        calls.append("pass")

    def no_project(ctx):
        calls.append("project")
        refuse("UNKNOWN_PROJECT", project="p")

    def absent(ctx):
        calls.append("absent")
        refuse("ENTRY_ABSENT", id="S-1")

    ctx = CheckContext(project="p", state=None, args={})
    with pytest.raises(Refused) as first:
        run_checks((("a", passing), ("b", no_project), ("c", absent)), ctx)
    assert calls == ["pass", "project"]
    assert first.value.refusal.name == "UNKNOWN_PROJECT"
    assert first.value.status == 404
    assert first.value.message == "unknown project 'p'"
    assert dict(first.value.extra or {}) == {}
    assert refusal_body(first.value) == {"error": "unknown project 'p'"}

    calls.clear()
    with pytest.raises(Refused) as second:
        run_checks((("a", passing), ("c", absent), ("b", no_project)), ctx)
    assert calls == ["pass", "absent"]
    assert second.value.refusal.name == "ENTRY_ABSENT"
    assert second.value.status == 400
    assert second.value.message == "S-1 does not exist"
    assert refusal_body(second.value) == {"error": "S-1 does not exist"}

    calls.clear()
    assert run_checks((("a", passing), ("a2", passing)), ctx) is None
    assert calls == ["pass", "pass"]


def test_refusal_body_keeps_message_unaltered():
    """S-1127#15: refusal_body carries the message exactly as formatted, quotes and newline included."""
    from mu_spec.refusals import Refused, refusal_body, refuse

    q = "a'b\"c\\d\ne"
    with pytest.raises(Refused) as got:
        refuse("UNKNOWN_PROJECT", project=q)
    assert got.value.message == "unknown project " + repr(q)
    assert refusal_body(got.value) == {"error": "unknown project " + repr(q)}
