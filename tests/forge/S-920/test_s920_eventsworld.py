"""S-920: tests.acceptance.eventsworld, Harness events (S-921).

The history and the pure helpers (EVENTS_HISTORY, CALL_ROLES, index_of, new_events, new_wide, new_log,
standin_requests) are judged directly; pair, outbound and events_verdict are judged through the logging_world
session fixture, which starts the running and rebuilt units through one check session. Modules are imported
inside each test, so a missing one fails the tests that use it, never skips them.
"""

import json
import os

import pytest

ROLES = ("post", "create", "amend", "dry_run", "keyed", "keyed_repeat", "refused", "ship_access", "ship", "rollback")


def _call_result(index=0, log_lines=(), events=(None, b""), wide=(None, b"")):
    from unitcheck.runs import CallResult

    return CallResult(index=index, status=200, body=b"{}", elapsed_s=0.01, ended=True, window=None, events=events,
                      wide=wide, read_s=(0.0, 0.0), log_lines=tuple(log_lines), state=())


def _unit_run(requests=()):
    from unitcheck.runs import RunSetting, UnitRun

    return UnitRun(history="events-world", unit="running", setting=RunSetting("healthy"), not_driven=(),
                   digest_ok=True, calls=(), final=None, attempts=(), records=(), breaks=(),
                   requests=tuple(requests), reached=(), login_lookups=0)


def _body(call):
    assert call.body is not None, call
    return json.loads(call.body.decode("utf-8"))


def _call(role):
    from tests.acceptance.eventsworld import EVENTS_HISTORY, index_of

    return EVENTS_HISTORY.calls[index_of(role)]


@pytest.fixture(scope="module")
def running_twice(logging_world):
    """Two runs of EVENTS_HISTORY on the running unit, healthy, one after the other."""
    from tests.acceptance.eventsworld import EVENTS_HISTORY
    from tests.acceptance.loggingworld import run

    return run(logging_world, EVENTS_HISTORY, "running"), run(logging_world, EVENTS_HISTORY, "running")


# --- EVENTS_HISTORY, CALL_ROLES, index_of ------------------------------------------------------------------


def test_events_history_shape_and_confirm():
    """S-921#1: EVENTS_HISTORY is 'events-world', 10 calls over WORLD_SCRIPT, passes confirm; CALL_ROLES has 10."""
    from tests.acceptance.eventsworld import CALL_ROLES, EVENTS_HISTORY
    from tests.acceptance.loggingworld import WORLD_SCRIPT
    from unitcheck.runs import ReplayHistory, confirm

    assert isinstance(EVENTS_HISTORY, ReplayHistory)
    assert EVENTS_HISTORY.name == "events-world"
    assert EVENTS_HISTORY.script == WORLD_SCRIPT
    assert isinstance(EVENTS_HISTORY.calls, tuple)
    assert len(EVENTS_HISTORY.calls) == 10
    assert confirm(EVENTS_HISTORY) == ()
    assert len(CALL_ROLES) == 10
    assert tuple(CALL_ROLES) == ROLES


def test_index_of_is_call_roles_index():
    """S-921#1: index_of(role) is CALL_ROLES.index(role) for every role; an unknown role raises ValueError."""
    from tests.acceptance.eventsworld import CALL_ROLES, index_of

    for i, role in enumerate(ROLES):
        assert index_of(role) == i == CALL_ROLES.index(role)
    with pytest.raises(ValueError):
        index_of("no_such_role")


def test_events_history_seed_calls_first():
    """S-921#1: post, create and amend are seed_calls(), in that order."""
    from tests.acceptance.eventsworld import EVENTS_HISTORY
    from tests.acceptance.loggingworld import seed_calls

    assert EVENTS_HISTORY.calls[:3] == seed_calls()


def test_events_history_dry_run_call():
    """S-921#1: the dry_run call is submit_amendment of one 'ev-dry' I entry with dry_run true."""
    from tests.acceptance.loggingworld import FIRST_MESSAGE, WORLD_ACTOR, WORLD_PROJECT, world_call

    c = _call("dry_run")
    assert c.name == "submit_amendment"
    assert c.project == WORLD_PROJECT
    body = _body(c)
    assert body.get("dry_run") is True, body
    assert body == {"in_response_to": FIRST_MESSAGE, "actor": WORLD_ACTOR,
                    "entries": [{"layer": "I", "title": "ev-dry"}], "dry_run": True}
    assert c.path == world_call("submit_amendment", project=WORLD_PROJECT).path
    assert "idempotency_key" not in body


def test_events_history_keyed_pair_equal():
    """S-921#1: keyed and keyed_repeat are byte-for-byte equal submit_amendment calls holding KEY, not dry runs."""
    from tests.acceptance.eventsworld import KEY
    from tests.acceptance.loggingworld import FIRST_MESSAGE, WORLD_ACTOR, WORLD_PROJECT

    assert KEY == "events-world-1"
    keyed, repeat = _call("keyed"), _call("keyed_repeat")
    assert keyed.name == repeat.name == "submit_amendment"
    assert keyed.body == repeat.body  # bytes, not only equal JSON
    assert keyed == repeat
    assert KEY.encode("utf-8") in keyed.body
    body = _body(keyed)
    assert body["idempotency_key"] == KEY
    assert body["entries"] == [{"layer": "I", "title": "ev-keyed"}]
    assert body["in_response_to"] == FIRST_MESSAGE and body["actor"] == WORLD_ACTOR
    assert keyed.project == WORLD_PROJECT


def test_events_history_refused_call_carries_id():
    """S-921#1: the refused call is submit_amendment whose one entry carries an 'id' input."""
    from tests.acceptance.loggingworld import WORLD_PROJECT

    c = _call("refused")
    assert c.name == "submit_amendment"
    assert c.project == WORLD_PROJECT
    entries = _body(c)["entries"]
    assert len(entries) == 1
    assert "id" in entries[0], entries


def test_events_history_ship_calls():
    """S-921#1: ship_access, ship and rollback are world_call of check_ship_access, emit_tickets, rollback_tickets."""
    from tests.acceptance.loggingworld import WORLD_PROJECT, world_call

    assert _call("ship_access") == world_call("check_ship_access", project=WORLD_PROJECT)
    ship, rollback = _call("ship"), _call("rollback")
    assert ship == world_call("emit_tickets", project=WORLD_PROJECT)
    assert rollback == world_call("rollback_tickets", project=WORLD_PROJECT)
    assert ship.kind == "action"
    assert rollback.kind == "action"


# --- running unit: keyed repeat and refused call ----------------------------------------------------------


def test_running_keyed_repeat_replayed_and_refused_4xx(running_twice):
    """S-921#2: on the running unit the keyed_repeat answer holds 'replayed': true and the refused call is a 4xx."""
    from tests.acceptance.eventsworld import index_of

    r = running_twice[0]
    assert r.not_driven == () and r.digest_ok
    assert len(r.calls) == 10
    repeat = r.calls[index_of("keyed_repeat")]
    assert repeat.status is not None and 200 <= repeat.status < 300, (repeat.status, repeat.body[:300])
    assert json.loads(repeat.body).get("replayed") is True, repeat.body[:300]
    keyed = r.calls[index_of("keyed")]
    assert json.loads(keyed.body).get("replayed") is not True, keyed.body[:300]
    refused = r.calls[index_of("refused")]
    assert refused.status is not None and 400 <= refused.status < 500, (refused.status, refused.body[:300])


# --- pair ----------------------------------------------------------------------------------------------------


def test_pair_running_first_fresh_roots(logging_world):
    """S-921#3: pair gives (running, rebuilt), both digest_ok and every call ended, each in its own check_root."""
    from tests.acceptance.eventsworld import EVENTS_HISTORY, pair
    from tests.acceptance.loggingworld import FIRST_MESSAGE
    from unitcheck.runs import UnitRun

    def roots():
        return {e for e in os.listdir(logging_world.scratch) if e.startswith("run-")}

    before = roots()
    got = pair(logging_world)
    after = roots()
    assert isinstance(got, tuple) and len(got) == 2
    running, rebuilt = got
    assert isinstance(running, UnitRun) and isinstance(rebuilt, UnitRun)
    assert running.unit == "running"
    assert rebuilt.unit == "rebuilt"
    for r in got:
        assert r.history == EVENTS_HISTORY.name
        assert r.setting.label == "healthy"
        assert r.not_driven == ()
        assert r.digest_ok, r.unit
        assert len(r.calls) == len(EVENTS_HISTORY.calls), r.unit
        assert all(c.ended for c in r.calls), (r.unit, [c.index for c in r.calls if not c.ended])
    # Two runs, two new check roots: a pair sharing one root would add one.
    assert len(after - before) == 2, sorted(after - before)
    # The running unit started from a fresh empty store: its first request is the store's first message.
    assert json.loads(running.calls[0].body)["message_id"] == FIRST_MESSAGE


# --- new_log, new_events, new_wide ---------------------------------------------------------------------------


def test_new_log_masks_each_line():
    """S-921#4: two log lines differing only in 'at' give two equal values, mask(line) per line in order."""
    from tests.acceptance.eventsworld import new_log
    from unitcheck.masks import mask

    a = b'{"seq":1,"at":"2026-01-01T00:00:00Z","project":"logging-world","kind":"mutation","facts":{}}'
    b = b'{"seq":1,"at":"2026-12-31T23:59:59Z","project":"logging-world","kind":"mutation","facts":{}}'
    got = new_log(_call_result(log_lines=(a, b)))
    assert got == (mask(a), mask(b))
    assert got[0] == got[1]  # unmasked lines differ in 'at'
    assert a != b
    assert new_log(_call_result()) == ()
    c = b'{"seq":2,"at":"2026-01-01T00:00:00Z","project":"logging-world","kind":"event","facts":{}}'
    assert new_log(_call_result(log_lines=(c, a))) == (mask(c), mask(a))  # order kept


def test_new_events_and_wide_mask_compact_json():
    """S-921#5: new_events and new_wide give mask(compact, non-ASCII-kept JSON) per element of events_of."""
    from tests.acceptance.eventsworld import new_events, new_wide
    from unitcheck.masks import mask

    def enc(e):
        return mask(json.dumps(e, ensure_ascii=False, separators=(",", ":")).encode())

    evs = [{"seq": 1, "at": "2026-01-01T00:00:00Z", "kind": "créé", "refs": {"entry": "I-1"}},
           {"seq": 2, "at": "2026-02-02T00:00:00Z", "kind": "cut", "refs": {}}]
    read = (200, json.dumps({"events": evs}).encode("utf-8"))
    expected = tuple(enc(e) for e in evs)
    assert expected[0] != expected[1]
    assert "créé".encode() in expected[0]  # ensure_ascii False
    assert b", " not in expected[0] and b": " not in expected[0]

    assert new_events(_call_result(events=read)) == expected
    assert new_wide(_call_result(events=read)) == ()  # reads result.wide, not result.events
    assert new_wide(_call_result(wide=read)) == expected
    assert new_events(_call_result(wide=read)) == ()
    assert new_events(_call_result(events=(404, read[1]))) == ()


def test_running_twice_equal_per_call(running_twice):
    """S-921#5: two runs of EVENTS_HISTORY on the running unit give equal new_events, new_wide, new_log per call."""
    from tests.acceptance.eventsworld import new_events, new_log, new_wide

    first, second = running_twice
    assert len(first.calls) == len(second.calls) == 10
    for a, b in zip(first.calls, second.calls):
        assert a.index == b.index
        assert new_events(a) == new_events(b), a.index
        assert new_wide(a) == new_wide(b), a.index
        assert new_log(a) == new_log(b), a.index
    # The history writes: some call appended log lines, so the equality judges something.
    assert any(new_log(c) for c in first.calls)


# --- outbound, standin_requests ------------------------------------------------------------------------------


def test_outbound_is_outbound_faults(running_twice):
    """S-921#6: outbound(r) equals outbound_faults(r) on a run of the running unit."""
    from tests.acceptance.eventsworld import outbound
    from unitcheck.runs import outbound_faults

    for r in running_twice:
        got = outbound(r)
        assert isinstance(got, tuple)
        assert got == outbound_faults(r)


def test_standin_requests_in_order():
    """S-921#6: standin_requests gives (method, path) of each r.requests entry, in arrival order."""
    from shipcheck.standin import Recorded
    from tests.acceptance.eventsworld import standin_requests

    reqs = (
        Recorded(method="GET", path="/user", query="", headers=(), body=b""),
        Recorded(method="POST", path="/repos/o/r/issues", query="a=1", headers=(("x", "y"),), body=b"{}"),
        Recorded(method="PATCH", path="/repos/o/r/issues/1", query="", headers=(), body=b"{}"),
        Recorded(method="GET", path="/user", query="", headers=(), body=b""),
    )
    assert standin_requests(_unit_run(reqs)) == (
        ("GET", "/user"), ("POST", "/repos/o/r/issues"), ("PATCH", "/repos/o/r/issues/1"), ("GET", "/user"))
    assert standin_requests(_unit_run()) == ()


def test_standin_requests_on_a_run(running_twice):
    """S-921#6: on a real run, standin_requests mirrors r.requests' methods and paths."""
    from tests.acceptance.eventsworld import standin_requests

    r = running_twice[0]
    assert standin_requests(r) == tuple((x.method, x.path) for x in r.requests)


# --- events_verdict ------------------------------------------------------------------------------------------


def test_events_verdict_history(logging_world):
    """S-921#7: events_verdict gives an EventsVerdict whose history is 'events-world', the history driven."""
    from tests.acceptance.eventsworld import events_verdict
    from unitcheck.events import EventsVerdict

    v = events_verdict(logging_world)
    assert isinstance(v, EventsVerdict)
    assert v.history == "events-world"
    assert v.not_driven == ()
    assert v.digests_ok
