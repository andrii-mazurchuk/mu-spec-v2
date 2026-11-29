"""The differential's refusal table mirrors S-523's four coverage lists (T-511).

An in-process check under tests/acceptance/inprocess: the autouse rebuilt_package fixture checks
mu_spec comes from the rebuilt install, and acceptance_inputs fails the test (never skips it) when an
input is unset. It imports mu_spec.refusals and the two data modules the differential reads, launches
no unit and reads no environment variable. Modules under test are imported inside the test.
"""

import string


def test_refusal_table_partitions_catalogue():
    from mu_spec.refusals import (
        CALL_KEYS,
        CATALOGUE,
        INSTALL_KEYS,
        STORED_KEYS,
        UNREACHED_KEYS,
    )

    from tests.acceptance.refusal_attempts import ATTEMPTS, QUOTED
    from tests.acceptance.refusal_table import (
        CALL_TABLE,
        INSTALL_TABLE,
        STORED_TABLE,
        UNREACHED,
    )

    # 1. the tables mirror the product's lists one for one, in order
    assert list(CALL_TABLE) == list(CALL_KEYS)
    assert list(STORED_TABLE) == list(STORED_KEYS)
    assert list(INSTALL_TABLE) == list(INSTALL_KEYS)
    assert tuple(UNREACHED) == tuple(UNREACHED_KEYS)

    # 2. disjoint, covering CATALOGUE, with their counts and CATALOGUE's order
    lists = [set(CALL_KEYS), set(STORED_KEYS), set(INSTALL_KEYS), set(UNREACHED_KEYS)]
    for i, a in enumerate(lists):
        for b in lists[i + 1:]:
            assert not a & b, a & b
    assert set().union(*lists) == set(CATALOGUE)
    assert len(STORED_KEYS) == 12
    assert len(INSTALL_KEYS) == 1
    assert len(UNREACHED_KEYS) == 3
    assert len(CALL_KEYS) == len(CATALOGUE) - 16
    assert len(set(CALL_KEYS)) == len(CALL_KEYS)
    assert list(CALL_KEYS) == [k for k in CATALOGUE if k in set(CALL_KEYS)]
    assert list(UNREACHED_KEYS) == [k for k in CATALOGUE if k in set(UNREACHED_KEYS)]

    # 3. the stated lists
    assert tuple(STORED_KEYS) == (
        "STORE_LINE_NOT_JSON", "STORE_LINE_NOT_OBJECT", "STORE_LINE_NO_ID", "STORE_LINE_ID_BAD",
        "STORE_FIELD_NOT_LIST", "STORE_FIELD_ID_BAD", "STORE_ID_TWICE", "CUT_LOG_NOT_JSON", "CUT_LOG_UNSEEN_UNITS",
        "UNIT_NO_WRITE_SET", "EMISSION_LOG_BAD", "ROLLBACK_LOG_BAD",
    )
    assert tuple(INSTALL_KEYS) == ("NO_DASHBOARD",)
    assert tuple(UNREACHED_KEYS) == ("ISSUE_TARGET_NOT_ID", "AUDIT_NOT_RECORDED", "DELEGATED_CUT_REFUSED")
    assert "SHIP_DEAD_END" in CALL_KEYS
    assert not [k for k in ("ISSUE_TARGET_NOT_ID", "AUDIT_NOT_RECORDED", "DELEGATED_CUT_REFUSED") if k in CALL_KEYS]

    # 4. every table key carries the catalogue's status and template
    for table in (CALL_TABLE, STORED_TABLE, INSTALL_TABLE):
        for k, row in table.items():
            assert tuple(row) == (CATALOGUE[k].status, CATALOGUE[k].template), k

    # 5. only call keys have an attempt; every quoted pair names a field of its key's template
    assert set(ATTEMPTS) == set(CALL_KEYS)
    for pair in QUOTED:
        assert isinstance(pair, tuple) and len(pair) == 2, pair
        k, field = pair
        assert k in CALL_KEYS, pair
        fields = {f for _, f, _, _ in string.Formatter().parse(CATALOGUE[k].template) if f}
        assert field in fields, pair
