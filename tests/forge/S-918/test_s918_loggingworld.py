"""S-918: tests.acceptance.loggingworld, Harness recording (S-919).

The pure helpers (world_call, seed_calls, history, dropped, events_of, log_docs, small_store) are judged
directly; run and recording_verdicts are judged through the logging_world session fixture, which starts the
running and rebuilt units through one check session. Modules are imported inside each test, so a missing one
fails the tests that use it, never skips them.
"""

import json
import os

import pytest


def _record_line(seq, kind, at="2026-01-01T00:00:00Z", project="logging-world"):
    doc = {"seq": seq, "at": at, "project": project, "kind": kind, "refs": {"entry": f"I-{seq}"}, "facts": {}}
    return json.dumps(doc).encode("utf-8")


def _unit_run(records):
    from unitcheck.runs import RunSetting, UnitRun

    return UnitRun(history="h", unit="rebuilt", setting=RunSetting("healthy"), not_driven=(), digest_ok=True,
                   calls=(), final=None, attempts=(), records=tuple(records), breaks=(), requests=(),
                   reached=(), login_lookups=0)


def _call_result(log_lines=(), events=(None, b""), wide=(None, b"")):
    from unitcheck.runs import CallResult

    return CallResult(index=0, status=200, body=b"{}", elapsed_s=0.01, ended=True, window=None, events=events,
                      wide=wide, read_s=(0.0, 0.0), log_lines=tuple(log_lines), state=())


# --- world_call --------------------------------------------------------------------------------------------


def test_world_call_fills_path_and_drops_path_inputs():
    """S-919#1: submit_amendment with project 'p q': kind tool, TOOLS method, 'p%20q' path, body {'actor': 'a'}."""
    from mu_spec.declarations import TOOLS
    from tests.acceptance.loggingworld import world_call
    from unitcheck.runs import Call

    spec = next(t for t in TOOLS if t.name == "submit_amendment")
    c = world_call("submit_amendment", project="p q", actor="a")
    assert isinstance(c, Call)
    assert c.kind == "tool"
    assert c.name == "submit_amendment"
    assert c.method == spec.method
    # The path is the tool's own pattern with '{project}' quoted with safe=''; an unfilled builder keeps '{'.
    assert "p%20q" in c.path, c.path
    assert "{" not in c.path and "}" not in c.path, c.path
    assert c.path == spec.path.replace("{project}", "p%20q"), c.path
    # 'project' went into the path and was dropped from the body; a builder leaving it there fails here.
    assert c.body is not None
    assert json.loads(c.body.decode("utf-8")) == {"actor": "a"}
    assert c.project == "p q"


def test_world_call_quotes_slash_in_path_input():
    """S-919#1: each '{x}' is filled by quote(str(x), safe=''), so a '/' in the project becomes '%2F'."""
    from tests.acceptance.loggingworld import world_call

    c = world_call("submit_amendment", project="a/b", actor="z")
    assert "a%2Fb" in c.path, c.path
    assert c.project == "a/b"


def test_world_call_keeps_project_in_body_when_path_has_none():
    """S-919#1: create_project's path has no '{project}', so 'project' stays in the body and is the call's project."""
    from tests.acceptance.loggingworld import world_call

    c = world_call("create_project", project="p", in_response_to="msg-0001", actor="x")
    assert c.kind == "tool" and c.method == "POST"
    assert c.path == "/projects"
    assert json.loads(c.body.decode("utf-8")) == {"project": "p", "in_response_to": "msg-0001", "actor": "x"}
    assert c.project == "p"


def test_world_call_body_is_utf8_json():
    """S-919#1: the body is json.dumps of the remaining inputs, encoded UTF-8."""
    from tests.acceptance.loggingworld import world_call

    c = world_call("post_request", type="initiate", title="tést")
    assert isinstance(c.body, bytes)
    assert json.loads(c.body.decode("utf-8")) == {"type": "initiate", "title": "tést"}
    assert c.project is None


def test_world_call_unknown_name_raises():
    """S-919#2: world_call('no_such') raises ValueError."""
    from tests.acceptance.loggingworld import world_call

    with pytest.raises(ValueError):
        world_call("no_such")


def test_world_call_action_passes_confirm():
    """S-919#2: emit_tickets with project 'x' is kind 'action', the ACTIONS method, and passes confirm."""
    from mu_spec.declarations import ACTIONS
    from tests.acceptance.loggingworld import WORLD_SCRIPT, world_call
    from unitcheck.runs import ReplayHistory, confirm

    spec = next(a for a in ACTIONS if a.name == "emit_tickets")
    c = world_call("emit_tickets", project="x")
    assert c.kind == "action"
    assert c.name == "emit_tickets"
    assert c.method == spec.method
    assert "{" not in c.path, c.path
    assert c.project == "x"
    assert json.loads(c.body.decode("utf-8")) == {}
    assert confirm(ReplayHistory("one", WORLD_SCRIPT, (c,))) == ()


def test_world_call_missing_path_input_raises():
    """S-919#2: a path input left out (submit_amendment without project) raises ValueError."""
    from tests.acceptance.loggingworld import world_call

    with pytest.raises(ValueError):
        world_call("submit_amendment", actor="a")


def test_world_call_get_with_extra_inputs_raises():
    """S-919#2: inputs left over on a GET raise ValueError; a GET with only path inputs has body None."""
    from tests.acceptance.loggingworld import world_call

    with pytest.raises(ValueError):
        world_call("list_events", project="x", kind="mutation")
    c = world_call("list_events", project="x")
    assert c.method == "GET"
    assert c.body is None
    assert c.project == "x"


# --- seed_calls, history -----------------------------------------------------------------------------------


def test_seed_calls_shape_and_confirm():
    """S-919#3: the seed is post_request, create_project, submit_amendment with the declared inputs; it passes confirm."""
    from tests.acceptance.loggingworld import (
        FIRST_MESSAGE,
        WORLD_ACTOR,
        WORLD_PROJECT,
        WORLD_SCRIPT,
        history,
        seed_calls,
    )
    from unitcheck.runs import ReplayHistory, confirm

    assert FIRST_MESSAGE == "msg-0001"
    calls = seed_calls()
    assert isinstance(calls, tuple)
    assert [c.name for c in calls] == ["post_request", "create_project", "submit_amendment"]
    assert json.loads(calls[0].body) == {"type": "initiate", "title": WORLD_PROJECT}
    assert json.loads(calls[1].body) == {"project": WORLD_PROJECT, "in_response_to": FIRST_MESSAGE,
                                         "actor": WORLD_ACTOR}
    assert calls[1].project == WORLD_PROJECT
    assert json.loads(calls[2].body) == {"in_response_to": FIRST_MESSAGE, "actor": WORLD_ACTOR,
                                         "entries": [{"layer": "I", "title": "lw-i"}]}
    assert calls[2].project == WORLD_PROJECT
    other = seed_calls("other")
    assert json.loads(other[0].body)["title"] == "other"
    assert other[2].project == "other"

    h = history("seed", calls)
    assert h == ReplayHistory("seed", WORLD_SCRIPT, calls)
    assert history("seed", list(calls)).calls == calls  # any sequence, held as a tuple
    assert confirm(h) == ()


def test_small_store_makes_empty_projects(tmp_path):
    """S-919#3: small_store makes folder/PROJECTS_SUBDIR, empty, and returns folder."""
    from mu_spec.outside import PROJECTS_SUBDIR
    from tests.acceptance.loggingworld import small_store

    folder = str(tmp_path / "s")
    assert small_store(folder) == folder
    assert os.listdir(folder) == [PROJECTS_SUBDIR]
    assert os.listdir(os.path.join(folder, PROJECTS_SUBDIR)) == []


def test_seed_on_running_unit_answers_2xx(logging_world):
    """S-919#3: on the running unit every seed call answers 2xx; the first body's message_id is FIRST_MESSAGE."""
    from mu_spec.outside import PROJECTS_SUBDIR
    from tests.acceptance.loggingworld import FIRST_MESSAGE, history, run, seed_calls

    # The start store holds only an empty projects folder.
    assert os.listdir(logging_world.start_store) == [PROJECTS_SUBDIR]
    assert os.listdir(os.path.join(logging_world.start_store, PROJECTS_SUBDIR)) == []

    r = run(logging_world, history("seed", seed_calls()), "running")
    assert r.unit == "running"
    assert r.not_driven == ()
    assert r.digest_ok
    assert len(r.calls) == 3
    for c in r.calls:
        assert c.status is not None and 200 <= c.status < 300, (c.index, c.status, c.body[:300])
    assert json.loads(r.calls[0].body)["message_id"] == FIRST_MESSAGE
    # The start store is never written.
    assert os.listdir(os.path.join(logging_world.start_store, PROJECTS_SUBDIR)) == []


def test_two_seed_runs_both_admit_create_project(logging_world):
    """S-919#4: two seed runs on one unit each start fresh, so both admit create_project."""
    from tests.acceptance.loggingworld import history, run, seed_calls

    h = history("seed-twice", seed_calls())
    first = run(logging_world, h, "running")
    second = run(logging_world, h, "running")
    for r in (first, second):
        assert r.not_driven == ()
        create = r.calls[1]
        assert create.status is not None and 200 <= create.status < 300, (create.status, create.body[:300])
    # Each run took the fresh store: a second run over the first's store would give a later message id.
    assert json.loads(first.calls[0].body)["message_id"] == json.loads(second.calls[0].body)["message_id"]


# --- dropped, dropped_keys ---------------------------------------------------------------------------------


def test_dropped_keeps_failed_in_order():
    """S-919#5: reports passed, failed, lost, failed: dropped gives the two 'failed' in order; 'lost' is not dropped."""
    from mu_spec.codec import decode_log_line
    from tests.acceptance.loggingworld import dropped, dropped_keys
    from unitcheck.launch import RecordReport
    from unitcheck.masks import content_key

    reports = (
        RecordReport(ordinal=1, kind="mutation", outcome="passed", data=_record_line(1, "mutation"), call=0),
        RecordReport(ordinal=2, kind="mutation", outcome="failed", data=_record_line(2, "mutation"), call=0),
        RecordReport(ordinal=3, kind="event", outcome="lost", data=_record_line(3, "event"), call=1),
        RecordReport(ordinal=4, kind="event", outcome="failed", data=_record_line(4, "cut"), call=1),
    )
    r = _unit_run(reports)
    got = dropped(r)
    assert got == (reports[1], reports[3])
    assert len(got) == 2  # counting 'lost' would give 3
    keys = dropped_keys(r)
    assert keys == tuple(content_key(decode_log_line(x.data).doc) for x in (reports[1], reports[3]))
    assert all(isinstance(k, bytes) for k in keys)
    assert keys[0] != keys[1]
    assert b'"seq"' not in keys[0]  # the content key, not the raw line


def test_dropped_none_failed():
    """S-919#5: no 'failed' report gives ()."""
    from tests.acceptance.loggingworld import dropped, dropped_keys
    from unitcheck.launch import RecordReport

    r = _unit_run((RecordReport(1, "mutation", "lost", _record_line(1, "mutation"), 0),
                   RecordReport(2, "mutation", "passed", _record_line(2, "mutation"), 0)))
    assert dropped(r) == ()
    assert dropped_keys(r) == ()


# --- events_of, log_docs ---------------------------------------------------------------------------------


def test_events_of():
    """S-919#6: a 200 events read gives its 'events' list; a 404 or an undecodable body gives ()."""
    from tests.acceptance.loggingworld import events_of

    assert events_of((200, b'{"events":[{"seq":1}]}')) == ({"seq": 1},)
    assert events_of((404, b'{"events":[{"seq":1}]}')) == ()
    assert events_of((200, b"x")) == ()
    assert events_of((None, b"")) == ()
    assert events_of((200, b'{"events":[{"seq":1},{"seq":2}]}')) == ({"seq": 1}, {"seq": 2})


def test_log_docs_decodes_each_line():
    """S-919#6: log_docs gives decode_log_line(line).doc per appended line, in order."""
    from tests.acceptance.loggingworld import log_docs

    lines = (_record_line(1, "mutation"), _record_line(2, "event"))
    docs = log_docs(_call_result(log_lines=lines))
    assert len(docs) == 2
    assert [d["seq"] for d in docs] == [1, 2]
    assert [d["kind"] for d in docs] == ["mutation", "event"]
    assert log_docs(_call_result()) == ()


# --- runs under recording faults -----------------------------------------------------------------------------


def test_every_record_fault_drops_and_healthy_logs_mutation(logging_world):
    """S-919#7: on the running unit, initial ('every', None) drops records; a healthy run's log_docs hold a 'mutation'."""
    from tests.acceptance.loggingworld import dropped, history, log_docs, run, seed_calls
    from unitcheck.runs import RunSetting

    h = history("seed-faults", seed_calls())
    faulted = run(logging_world, h, "running", RunSetting("all_records", initial=("every", None)))
    assert faulted.not_driven == ()
    assert len(dropped(faulted)) > 0, faulted.records
    assert faulted.setting.initial == ("every", None)

    healthy = run(logging_world, h, "running")
    assert dropped(healthy) == ()
    kinds = [d.get("kind") for c in healthy.calls for d in log_docs(c)]
    assert "mutation" in kinds, kinds


def test_recording_verdicts_one_per_schedule(logging_world):
    """S-919#8: recording_verdicts gives 7 verdicts, one per SCHEDULES member, in order."""
    from tests.acceptance.loggingworld import history, recording_verdicts, seed_calls
    from unitcheck.recording import SCHEDULES, RecordingVerdict

    h = history("seed-recording", seed_calls())
    verdicts = recording_verdicts(logging_world, h)
    assert len(verdicts) == 7
    assert all(isinstance(v, RecordingVerdict) for v in verdicts)
    assert tuple(v.schedule for v in verdicts) == SCHEDULES
    assert all(v.history == "seed-recording" for v in verdicts)
    assert all(v.not_driven == () for v in verdicts)
