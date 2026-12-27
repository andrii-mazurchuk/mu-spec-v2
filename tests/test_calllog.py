"""tool_args sets no route or path; server_records follows the writer's dry-run rule; record_call logs
actor and status, never raising (T-904).

A plain unit test: no acceptance input, no unit started, no running-unit bytes. The store is the
store boundary's Store over a scratch root, built as its own tests build it; the runtime is a bare
namespace holding it, since record_call reads only runtime.store. No runtime, Ship part or server is
imported. Modules under test are imported inside the test, so a module not yet written fails only
the tests that need it.
"""

import datetime
import inspect
import json
from types import SimpleNamespace

import pytest

AT = datetime.datetime(2026, 12, 25, 12, 0, tzinfo=datetime.UTC)


def _vals(node, key):
    """Every value under a key named key anywhere in node, depth first."""
    out = []
    if isinstance(node, dict):
        for k, v in node.items():
            if k == key:
                out.append(v)
            out.extend(_vals(v, key))
    elif isinstance(node, list):
        for v in node:
            out.extend(_vals(v, key))
    return out


@pytest.fixture
def nd():
    """A write tool that takes no dry_run input; the fixture fails when none exists."""
    from mu_spec.writes import WRITE_TOOLS

    tools = [t for t, spec in WRITE_TOOLS.items() if not spec[3]]
    assert tools, "no write tool without a dry_run input"
    return tools[0]


def test_tool_args_and_record_call(tmp_path, monkeypatch, nd):
    from mu_spec.calllog import (
        ROUTER_LOGGED_TOOLS,
        UNROUTED_STATUSES,
        dry_run_call,
        record_call,
        server_records,
        tool_args,
    )

    from mu_spec import calllog
    from mu_spec.codec import MUTATION_KIND, encode_log_line
    from mu_spec.keys import digest
    from mu_spec.outside import ENV_NAMES, load_config
    from mu_spec.store import Store
    from mu_spec.writes import WRITE_TOOLS

    cwd = tmp_path / "cwd"
    cwd.mkdir()
    config = load_config({ENV_NAMES["port"]: "9100", ENV_NAMES["state_dir"]: str(tmp_path / "state")}, cwd)[0]
    store = Store(config)
    rt = SimpleNamespace(store=store)

    def last():
        return store.read_log()[-1]

    def vals(rec, k):
        return _vals(json.loads(encode_log_line(rec)), k)

    def actor_of(rec):
        # the mutation record's own actor, never an 'actor' key inside the clipped body it keeps
        return json.loads(encode_log_line(rec))["facts"]["actor"]

    def D(x):
        return digest("submit_amendment", x)

    # 1. body and path parameters only; sent is the body alone and no route or path travels with it
    assert list(inspect.signature(tool_args).parameters) == ["body", "params"]
    a = tool_args({"actor": "a"}, {"project": "p"})
    assert a["project"] == "p"
    assert a.sent == {"actor": "a"}
    assert not hasattr(a, "route")
    assert not hasattr(a, "path")
    b = {"actor": "a", "entries": []}
    assert D(tool_args(b, {"project": "p"})) == D(tool_args(b, {"project": "q"}))
    assert b == {"actor": "a", "entries": []}
    assert not hasattr(calllog, "CALL_ROUTE_ATTRS")

    # 2. a dry run by the writer's rule; the router logs dry runs and the POST read tools
    assert dry_run_call("submit_amendment", {"dry_run": True}) is True
    assert dry_run_call("submit_amendment", {}) is False
    assert dry_run_call("submit_amendment", {"dry_run": False}) is False
    assert server_records("submit_amendment", {"dry_run": True}) is True
    assert server_records("score_slicing", {}) is True
    assert server_records("audit_diff", {}) is True
    assert server_records("submit_amendment", {}) is False
    assert server_records(nd, {"dry_run": True}) is False
    assert server_records("get_spine", {"dry_run": True}) is False
    assert dry_run_call(nd, {"dry_run": True}) is False

    # 3. one mutation line, the body's actor stripped, 'at' as epoch seconds
    n = len(store.read_log())
    assert record_call(rt, "score_slicing", "POST", "/x", {"actor": " alice "}, None, 200, {"ok": True}, AT) is None
    assert len(store.read_log()) == n + 1
    assert last().kind == MUTATION_KIND
    assert actor_of(last()) == "alice"
    stored_at = json.loads(encode_log_line(last()))["at"]
    assert isinstance(stored_at, (int, float)) and not isinstance(stored_at, bool)
    assert stored_at == AT.timestamp()

    # 4. X-Actor as sent when the body names none, else 'unknown'
    record_call(rt, "score_slicing", "POST", "/x", {}, " bob ", 200, {"ok": True}, AT)
    assert actor_of(last()) == " bob "
    record_call(rt, "score_slicing", "POST", "/x", {}, None, 200, {"ok": True}, AT)
    assert actor_of(last()) == "unknown"

    # 5. a refused status is recorded as sent
    record_call(rt, "audit_diff", "POST", "/x", {"actor": "a"}, None, 400, {"error": "e"}, AT)
    assert 400 in vals(last(), "status")

    # 6. an unrouted POST is recorded too
    n = len(store.read_log())
    record_call(rt, None, "POST", "/nowhere", {}, None, 405, {"error": "e"}, AT)
    assert len(store.read_log()) == n + 1
    assert last().kind == MUTATION_KIND

    # 7. an OSError from the append is swallowed
    before = store.read_log()

    def failing(record):
        raise OSError("disk full")

    monkeypatch.setattr(store, "append_log", failing)
    assert record_call(rt, "score_slicing", "POST", "/x", {"actor": "a"}, None, 200, {"ok": True}, AT) is None
    assert store.read_log() == before

    # 8. the two cases the router alone logs, apart from the write tools
    assert ROUTER_LOGGED_TOOLS == ("score_slicing", "audit_diff")
    assert not set(ROUTER_LOGGED_TOOLS) & set(WRITE_TOOLS)
    assert UNROUTED_STATUSES == (404, 405)
