"""S-1127's STORED_KEYS and INSTALL_KEYS differentially.

Neither unit is imported by this process. The stored keys run through the merged harness's `stored` fixture
(tests/acceptance/test_refusal_catalogue.py): both units run the same calls on a fork of their own per key,
are stopped, the same edit is made to the same file in each copy, both are started again, and every read of
the read comparison for each fork is sent to both. NO_DASHBOARD runs through the merged install variant
(tests/acceptance/test_refusal_install_variant.py): each unit started from a copy of its own install
without the one file whose bytes equal its dashboard answer.
"""

import pytest

from tests.acceptance.test_refusal_catalogue import stored  # noqa: F401 -- the merged harness's fixture

STORED = (
    "STORE_LINE_NOT_JSON", "STORE_LINE_NOT_OBJECT", "STORE_LINE_NO_ID", "STORE_LINE_ID_BAD", "STORE_FIELD_NOT_LIST",
    "STORE_FIELD_ID_BAD", "STORE_ID_TWICE", "CUT_LOG_NOT_JSON", "CUT_LOG_UNSEEN_UNITS", "UNIT_NO_WRITE_SET",
    "EMISSION_LOG_BAD", "ROLLBACK_LOG_BAD",
)
# the fields S-1127's edits fix, beside those the harness locates ({id}, {key})
FIXED = {
    "STORE_LINE_ID_BAD": {"detail": "unknown layer 'Q', expected one of ('I', 'B', 'A', 'S', 'T')"},
    "STORE_FIELD_NOT_LIST": {"field": "derives_from"},
    "STORE_FIELD_ID_BAD": {"field": "derives_from", "detail": "unknown layer 'Q', expected one of ('I', 'B', 'A', 'S', 'T')"},
    "EMISSION_LOG_BAD": {"detail": "'seq'"},
    "ROLLBACK_LOG_BAD": {"detail": "'seq'"},
}


def _cat():
    import tests.acceptance.test_refusal_catalogue as cat

    return cat


@pytest.mark.parametrize("key", STORED)
def test_stored_key_meets_on_both_units(stored, key):  # noqa: F811
    """S-1127#4: after this key's edit some read of its fork meets the key on the running unit with the fixed
    fields, and answers the same status and bytes on the rebuilt unit; each key its own case."""
    cat = _cat()
    assert list(cat.STORED_TABLE) == list(STORED)
    fork = cat.FORK_OF[key]
    status, template = cat.STORED_TABLE[key]
    fixed = dict(stored["fixed"]["running"]["fixed"].get(fork, {}))
    for field, value in FIXED.get(key, {}).items():
        assert fixed.get(field) == value, (key, field, fixed)
    if key == "STORE_ID_TWICE":
        assert "id" in fixed, fixed
    if key == "UNIT_NO_WRITE_SET":
        assert "key" in fixed, fixed
    assert stored["fixed"]["running"]["fixed"].get(fork, {}) == stored["fixed"]["rebuilt"]["fixed"].get(fork, {}), \
        (key, stored["fixed"]["running"]["fixed"].get(fork), stored["fixed"]["rebuilt"]["fixed"].get(fork))
    run, reb = stored["reads"]["running"][fork], stored["reads"]["rebuilt"][fork]
    assert run and [c[0] for c in run] == [c[0] for c in reb], (key, fork)
    meeting = [(r, b) for r, b in zip(run, reb) if r[1] == status and cat.message(r[2]) is not None
               and cat.pattern(template, fixed).match(cat.message(r[2]))]
    assert meeting, f"{key}: no read of {fork} meets {template!r} with {fixed!r}: {[(c[0], c[1]) for c in run]}"
    assert any((r[1], r[2]) == (b[1], b[2]) for r, b in meeting), \
        f"{key}: no read of {fork} meeting it answers alike on both units"


@pytest.mark.parametrize("key", STORED)
def test_stored_reads_agree_and_store_untouched(stored, key):  # noqa: F811
    """S-1127#6: after this key's edit every read of its fork agrees on both units once the time of a call is
    set equal, and no store file is rewritten by either unit."""
    cat = _cat()
    fork = cat.FORK_OF[key]
    run, reb = stored["reads"]["running"][fork], stored["reads"]["rebuilt"][fork]
    wr, wb = stored["windows"]["running"], stored["windows"]["rebuilt"]
    assert run, f"{key}: no read of {fork} was sent"
    assert [c[0] for c in run] == [c[0] for c in reb], (key, fork)
    for r, b in zip(run, reb):
        assert r[1] == b[1] and cat.agree(r[2], b[2], wr, wb), \
            f"{key}: {r[0]}: running {r[1]} {r[2]!r} vs rebuilt {b[1]} {b[2]!r}"
    for label in ("running", "rebuilt"):
        edited, now = stored["edited"][label]
        changed = sorted(k for k in set(now) | set(edited) if now.get(k) != edited.get(k))
        assert not changed, f"{label}: the store changed after the edit: {changed}"


def test_no_dashboard_install_variant(request, tmp_path):
    """S-1127#4: NO_DASHBOARD by the install variant: each unit started from a copy of its own install without
    the one file equal to its dashboard answer answers NO_DASHBOARD, the same status and bytes on both."""
    import tests.acceptance.test_refusal_install_variant as iv

    assert list(_cat().TABLE.INSTALL_TABLE) == ["NO_DASHBOARD"]
    iv.test_no_dashboard_install_variant(request, tmp_path)
