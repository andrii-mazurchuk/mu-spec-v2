"""tool_args keeps the sent body apart from path parameters; record_call appends one mutation line (T-892).

A plain unit test: no acceptance input, no unit started, no running-unit bytes. The store is the
store boundary's Store over a scratch root, built as its own tests build it; the runtime is a bare
namespace holding it, since record_call reads only runtime.store. No runtime, Ship part or server is
imported. Modules under test are imported inside the test, so a module not yet written fails only
the tests that need it.
"""

import datetime
import json
from types import SimpleNamespace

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


def test_tool_args_and_record_call(tmp_path, monkeypatch):
    from mu_spec.calllog import ROUTER_LOGGED_TOOLS, UNROUTED_STATUSES, record_call, tool_args
    from mu_spec.codec import MUTATION_KIND, encode_log_line
    from mu_spec.keys import digest
    from mu_spec.outside import ENV_NAMES, load_config
    from mu_spec.store import Store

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

    # 1. merged carries the path parameter; sent is the body alone, so the digest ignores the project
    a = tool_args({"actor": "a"}, {"project": "p"})
    assert a["project"] == "p"
    assert a["actor"] == "a"
    assert a.sent == {"actor": "a"}
    b = {"actor": "a", "entries": []}
    assert digest("submit_amendment", tool_args(b, {"project": "p"})) == digest(
        "submit_amendment", tool_args(b, {"project": "q"})
    )
    assert b == {"actor": "a", "entries": []}

    # 2. one mutation line, the body's actor stripped, 'at' as epoch seconds
    n = len(store.read_log())
    assert record_call(rt, "score_slicing", "POST", "/x", {"actor": " alice "}, None, 200, {"ok": True}, AT) is None
    assert len(store.read_log()) == n + 1
    assert last().kind == MUTATION_KIND
    assert actor_of(last()) == "alice"
    stored_at = json.loads(encode_log_line(last()))["at"]
    assert isinstance(stored_at, (int, float)) and not isinstance(stored_at, bool)
    assert stored_at == AT.timestamp()

    # 3. X-Actor as sent when the body names none, else 'unknown'
    record_call(rt, "score_slicing", "POST", "/x", {}, " bob ", 200, {"ok": True}, AT)
    assert actor_of(last()) == " bob "
    record_call(rt, "score_slicing", "POST", "/x", {}, None, 200, {"ok": True}, AT)
    assert actor_of(last()) == "unknown"

    # 4. a refused status is recorded as sent
    record_call(rt, "audit_diff", "POST", "/x", {"actor": "a"}, None, 400, {"error": "e"}, AT)
    assert 400 in vals(last(), "status")

    # 5. an unrouted POST is recorded too
    n = len(store.read_log())
    record_call(rt, None, "POST", "/nowhere", {}, None, 405, {"error": "e"}, AT)
    assert len(store.read_log()) == n + 1
    assert last().kind == MUTATION_KIND

    # 6. an OSError from the append is swallowed
    before = store.read_log()

    def failing(record):
        raise OSError("disk full")

    monkeypatch.setattr(store, "append_log", failing)
    assert record_call(rt, "score_slicing", "POST", "/x", {"actor": "a"}, None, 200, {"ok": True}, AT) is None
    assert store.read_log() == before

    # 7. the two cases record_call alone logs
    assert ROUTER_LOGGED_TOOLS == ("score_slicing", "audit_diff")
    assert UNROUTED_STATUSES == (404, 405)
