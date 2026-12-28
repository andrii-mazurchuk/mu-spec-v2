"""mu_spec.codec on fixed fixtures: record, temp-copy, inbox and lifecycle-log paths (S-924).

A plain unit test: it reads no environment variable, starts no unit and uses no acceptance copy.
That project_name_of inverts record_path for every stored project is held on the acceptance copy by
the store's listing tests; here the names are literals chosen to cover the forms that matter. The
module under test is imported inside the test, so its absence fails only the test that needs it.
"""

NAMES = ["plain", ".odd.tmp", "with space", "S-41", "é-proj", ".hidden", "manifest"]
PENDING_MANIFEST = "manifest.pending.json"


def test_paths_and_temp_names(tmp_path):
    from mu_spec.codec import (
        INBOX_NAME,
        TEMP_PREFIX,
        TEMP_SUFFIX,
        inbox_path,
        log_path,
        project_name_of,
        record_path,
        temp_path,
    )

    d = tmp_path / "store"
    assert TEMP_PREFIX == "."
    assert TEMP_SUFFIX == ".tmp"
    for p in NAMES:
        rp = record_path(d, p)
        # 1. the inverse, a project named like a temp copy included
        assert project_name_of(rp) == p, p
        # 2. the temp copy sits beside the record, under a fixed pattern
        t = temp_path(rp)
        assert t.parent == rp.parent, p
        assert t.name == TEMP_PREFIX + rp.name + TEMP_SUFFIX, p
        # 3. a temp copy is never a project record
        assert project_name_of(t) is None, p
        # 4. one fixed name per final path
        assert temp_path(record_path(d, p)) == temp_path(record_path(d, p)), p
        # 5. never the record itself nor the running unit's pending manifest
        assert t.name != rp.name, p
        assert t.name != PENDING_MANIFEST, p
        # 6. the record lies in the project's own directory directly under the store root
        assert rp.parent.parent == d, p
        assert rp.parent.name == p, p

    assert INBOX_NAME == "inbox.jsonl"
    assert inbox_path(d) == d / INBOX_NAME
    assert log_path(d).parent == d
    ti = temp_path(inbox_path(d))
    assert ti.parent == d
    assert project_name_of(inbox_path(d)) is None
    assert project_name_of(ti) is None
    assert project_name_of(log_path(d)) is None
