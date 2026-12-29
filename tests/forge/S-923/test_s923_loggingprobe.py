"""S-923: tests.acceptance.loggingprobe, the probe history of Harness recording.

Tests 1 to 3 settle the probe's wire facts on the running unit through logging_world (S-919);
tests 4 and 5 are pure. Every import of the unit under test sits inside the test.
"""

import json

import pytest


@pytest.fixture(scope="module")
def healthy_run(logging_world):
    """run(world, PROBE_HISTORY, 'running'), shared by the tests that read the healthy run."""
    from tests.acceptance.loggingprobe import PROBE_HISTORY
    from tests.acceptance.loggingworld import run

    return run(logging_world, PROBE_HISTORY, "running")


def _driven(r):
    assert r.not_driven == (), f"PROBE_HISTORY cannot be driven: {r.not_driven}"
    assert r.digest_ok, "the stand-in reset did not match; nothing was launched"


def _call_of(r, role):
    from tests.acceptance.loggingprobe import index_of

    return r.calls[index_of(role)]


# ---- S-923#1 --------------------------------------------------------------------------------------


def test_seed_gives_seed_i(healthy_run):
    """S-923#1: the seed call's created ids on the running unit are exactly (SEED_I,), SEED_I == 'I-01'."""
    from tests.acceptance.loggingprobe import PROBE_ROLES, SEED_I, created_ids, index_of

    _driven(healthy_run)
    assert SEED_I == "I-01"
    assert len(healthy_run.calls) == len(PROBE_ROLES)
    seed = healthy_run.calls[index_of("seed")]
    assert created_ids(seed) == (SEED_I,), (
        f"wire fact: the seed's one I entry id; status {seed.status}, body {seed.body[:300]!r}")
    assert created_ids(seed) != ("I-1",)


# ---- S-923#2 --------------------------------------------------------------------------------------


def test_admitted_and_refused_calls(healthy_run):
    """S-923#2: derived_b is 2xx, orphan_b is 4xx, issue is 201 with a str 'id'."""
    _driven(healthy_run)
    derived = _call_of(healthy_run, "derived_b")
    orphan = _call_of(healthy_run, "orphan_b")
    issue = _call_of(healthy_run, "issue")
    assert derived.status is not None and 200 <= derived.status < 300, (
        f"wire fact: a B deriving from SEED_I is admitted; got {derived.status} {derived.body[:300]!r}")
    assert orphan.status is not None and 400 <= orphan.status < 500, (
        f"wire fact: a B deriving from nothing is refused; got {orphan.status} {orphan.body[:300]!r}")
    assert issue.status == 201, (
        f"wire fact: raise_issue's input names; got {issue.status} {issue.body[:300]!r}")
    doc = json.loads(issue.body)
    assert isinstance(doc, dict) and isinstance(doc.get("id"), str), f"raise_issue body {issue.body[:300]!r}"


# ---- S-923#3 --------------------------------------------------------------------------------------


def test_kth_setting_is_declared():
    """S-923#3: KTH_SETTING sets 'kth' 1 before call KTH_AT and 'off' before KTH_AT + 1, from a quiet start."""
    from tests.acceptance.loggingprobe import KTH_AT, KTH_SETTING
    from unitcheck.runs import RunSetting

    assert isinstance(KTH_SETTING, RunSetting)
    assert KTH_SETTING.label == "kth_probe"
    assert KTH_SETTING.faults == ((KTH_AT, "kth", 1), (KTH_AT + 1, "off", None))
    assert KTH_SETTING.initial == ("off", None)
    assert KTH_SETTING.condition == "present"
    assert KTH_SETTING.skip == frozenset()
    assert KTH_SETTING.restart_at_end is False


def test_kth_drops_exactly_one_record_of_kth_at(logging_world, healthy_run):
    """S-923#3: under KTH_SETTING exactly one record is dropped, of call KTH_AT; every status as healthy."""
    from tests.acceptance.loggingprobe import KTH_AT, KTH_SETTING, PROBE_HISTORY
    from tests.acceptance.loggingworld import dropped, run

    _driven(healthy_run)
    r = run(logging_world, PROBE_HISTORY, "running", KTH_SETTING)
    _driven(r)
    d = dropped(r)
    assert len(d) == 1, f"dropped records: {d}"
    assert d[0].call == KTH_AT, f"the dropped record belongs to call {d[0].call}, not {KTH_AT}"
    assert len(r.calls) == len(healthy_run.calls)
    assert [c.status for c in r.calls] == [c.status for c in healthy_run.calls]


# ---- S-923#4 --------------------------------------------------------------------------------------


def _result(status, body):
    from unitcheck.runs import CallResult

    return CallResult(index=0, status=status, body=body, elapsed_s=0.0, ended=True, window=None,
                      events=(None, b""), wide=(None, b""), read_s=(0.0, 0.0), log_lines=(), state=())


def test_created_ids_2xx_list():
    """S-923#4: status 200 with created ["I-01"] gives ('I-01',)."""
    from tests.acceptance.loggingprobe import created_ids

    assert created_ids(_result(200, b'{"created":["I-01"]}')) == ("I-01",)


def test_created_ids_other_2xx_keeps_order():
    """S-923#4: any 2xx status reads the list, in order, as a tuple."""
    from tests.acceptance.loggingprobe import created_ids

    got = created_ids(_result(201, b'{"created":["B-02","B-01"],"other":1}'))
    assert got == ("B-02", "B-01") and isinstance(got, tuple)


def test_created_ids_4xx_is_empty():
    """S-923#4: status 400 with the same body gives ()."""
    from tests.acceptance.loggingprobe import created_ids

    assert created_ids(_result(400, b'{"created":["I-01"]}')) == ()


def test_created_ids_undecodable_is_empty():
    """S-923#4: body b'x' gives ()."""
    from tests.acceptance.loggingprobe import created_ids

    assert created_ids(_result(200, b"x")) == ()


@pytest.mark.parametrize("status,body", [
    (None, b'{"created":["I-01"]}'),
    (200, b'["I-01"]'),
    (200, b'{"created":"I-01"}'),
    (200, b'{"created":["I-01",1]}'),
    (200, b'{"id":"I-01"}'),
    (300, b'{"created":["I-01"]}'),
])
def test_created_ids_otherwise_empty(status, body):
    """S-923#4: no 2xx status, no object, or 'created' not a list of str: ()."""
    from tests.acceptance.loggingprobe import created_ids

    assert created_ids(_result(status, body)) == ()


# ---- S-923#5 --------------------------------------------------------------------------------------


def test_probe_history_shape():
    """S-923#5: PROBE_HISTORY passes confirm, holds len(PROBE_ROLES) calls, starts with seed_calls()."""
    from tests.acceptance.loggingprobe import PROBE_HISTORY, PROBE_ROLES, index_of
    from tests.acceptance.loggingworld import seed_calls
    from unitcheck.runs import ReplayHistory, confirm

    assert PROBE_ROLES == ("post", "create", "seed", "derived_b", "orphan_b", "issue")
    assert isinstance(PROBE_HISTORY, ReplayHistory)
    assert PROBE_HISTORY.name == "logging-probe"
    assert confirm(PROBE_HISTORY) == ()
    assert len(PROBE_HISTORY.calls) == len(PROBE_ROLES) == 6
    assert PROBE_HISTORY.calls[:3] == seed_calls()
    issue = PROBE_HISTORY.calls[index_of("issue")]
    assert issue.kind == "tool" and issue.name == "raise_issue"


def test_index_of_and_kth_at():
    """S-923#5: index_of is PROBE_ROLES.index; KTH_AT == index_of('derived_b') == 3."""
    from tests.acceptance.loggingprobe import KTH_AT, PROBE_ROLES, index_of

    assert [index_of(r) for r in PROBE_ROLES] == list(range(len(PROBE_ROLES)))
    assert KTH_AT == index_of("derived_b") == 3


def test_probe_calls_carry_declared_inputs():
    """S-923#5: the three calls after the seed are world_call's, on WORLD_PROJECT, with the declared inputs."""
    from tests.acceptance.loggingprobe import PROBE_HISTORY, SEED_I, index_of
    from tests.acceptance.loggingworld import FIRST_MESSAGE, WORLD_ACTOR, WORLD_PROJECT, world_call

    want = {
        "derived_b": world_call("submit_amendment", project=WORLD_PROJECT, in_response_to=FIRST_MESSAGE,
                                actor=WORLD_ACTOR,
                                entries=[{"layer": "B", "title": "lw-b", "derives_from": [SEED_I]}]),
        "orphan_b": world_call("submit_amendment", project=WORLD_PROJECT, in_response_to=FIRST_MESSAGE,
                               actor=WORLD_ACTOR, entries=[{"layer": "B", "title": "lw-orphan"}]),
        "issue": world_call("raise_issue", project=WORLD_PROJECT, target=SEED_I, kind="additive",
                            claim="lw-claim", raised_by=WORLD_ACTOR, actor=WORLD_ACTOR),
    }
    for role, w in want.items():
        got = PROBE_HISTORY.calls[index_of(role)]
        assert (got.kind, got.name, got.method, got.path, got.project) == (
            w.kind, w.name, w.method, w.path, w.project), role
        assert json.loads(got.body) == json.loads(w.body), role
