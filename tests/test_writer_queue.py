"""One project's writer: the FIFO queue, the lifecycle-log swallow and the keyed turn (T-894).

A plain in-process unit test over six canonical, empty manifests. Two
threads submitting to one project: the second's checks run at its turn and see the first's commit. A
failing lifecycle-log append changes neither the answer, the record nor the key log; a failing commit
reaches the caller, records nothing and leaves the idempotency key free. A keyed turn runs
write_record, its events, the key line and the mutation line in that order; a failed key line reaches
the caller with the change and its events standing; a dry run never looks its key up. Modules under
test are imported inside the test, so a module not yet written fails only the tests that need it.
"""

import datetime
import os
import string
import threading
import time

import pytest

from mu_spec.outside import FixedClock

AT = datetime.datetime(2026, 11, 25, 12, 0, tzinfo=datetime.UTC)
PROJECTS = ("p", "q", "r", "s", "t", "u")
ARGS0 = {"claim": "c"}
JOIN_S = 10.0
SLOW_S = 0.2
LAG_S = 0.05


def catalogue_refusal():
    """A catalogue refusal and the values it is raised with: the member with the fewest fields."""
    from mu_spec.refusals import CATALOGUE, Refused, refuse

    def fields(name):
        return {f for _, f, _, _ in string.Formatter().parse(CATALOGUE[name].template) if f is not None}

    name = min(CATALOGUE, key=lambda n: len(fields(n)))
    values = {f: f"<{f}>" for f in fields(name)}
    try:
        refuse(name, **values)
    except Refused as probe:
        return name, values, probe
    pytest.fail(f"refuse({name!r}) raised nothing")


def event_kind():
    """k2: a member of EVENT_KINDS other than MUTATION_KIND."""
    from mu_spec.codec import EVENT_KINDS, MUTATION_KIND

    others = sorted(k for k in EVENT_KINDS if k != MUTATION_KIND)
    assert others, "EVENT_KINDS holds no kind other than MUTATION_KIND"
    return others[0]


class Fixture:
    """The fixture handlers' shared parts: no replay records, the dry-run recast."""

    def __init__(self, project) -> None:
        self.project = project

    def replay_log_records(self, call, body, at):
        return ()

    def recast_dry(self, result):
        from mu_spec.writer import Built, Outcome

        return Outcome(200, {"admitted": isinstance(result, Built)})


class H(Fixture):
    """Refuses once the committed doc's labels are not empty; build sets them to the actor, the first call slowly."""

    def __init__(self, project, refusal, slow_first=False) -> None:
        super().__init__(project)
        from mu_spec.refusals import refuse

        name, values = refusal

        def check(ctx):
            if ctx.state.doc["labels"]:
                refuse(name, **values)

        self.check_order = (("labels", check),)
        self.slow = slow_first

    def build(self, state, call, doc, ids, at):
        from mu_spec.writer import Built

        if self.slow:
            self.slow = False
            time.sleep(SLOW_S)
        doc["labels"] = [call.actor]
        return Built({"ok": True}, 200)

    def log_records(self, call, built, at):
        from mu_spec.codec import MUTATION_KIND, new_log_record

        return (new_log_record(MUTATION_KIND, self.project, [], {"n": 1}, at),)


class H2(Fixture):
    """No check; build adds 'x' to the labels; log_records gives one event, then one mutation record."""

    check_order = ()

    def __init__(self, project, k2) -> None:
        super().__init__(project)
        self.k2 = k2

    def build(self, state, call, doc, ids, at):
        from mu_spec.writer import Built

        doc["labels"] = doc["labels"] + ["x"]
        return Built({"ok": True, "n": len(doc["labels"])}, 200)

    def log_records(self, call, built, at):
        from mu_spec.codec import MUTATION_KIND, new_log_record

        return (
            new_log_record(self.k2, self.project, [], {"e": 1}, at),
            new_log_record(MUTATION_KIND, self.project, [], {"m": 1}, at),
        )


def in_thread(fn, *args):
    """Start fn(*args) on its own thread; the returned join gives its value or raises its exception."""
    box = {}

    def target():
        try:
            box["value"] = fn(*args)
        except BaseException as exc:  # noqa: BLE001 - handed back to the caller unchanged
            box["error"] = exc

    t = threading.Thread(target=target, daemon=True)
    t.start()

    def join():
        t.join(JOIN_S)
        if t.is_alive():
            pytest.fail(f"submit did not return within {JOIN_S} s")
        if "error" in box:
            raise box["error"]
        return box["value"]

    return join


class Setup:
    """The arrangement both functions share: six empty projects under c.root, one Store, one Registry."""

    def __init__(self, tmp_path) -> None:
        from mu_spec.codec import (
            KEY_LOG_NAME,
            ProjectRecord,
            encode_record,
            record_path,
        )
        from mu_spec.keys import KEYED_TOOLS
        from mu_spec.manifest import canonical_manifest
        from mu_spec.outside import load_config
        from mu_spec.registry import Registry
        from mu_spec.store import Store

        assert "raise_issue" in KEYED_TOOLS
        D = tmp_path / "state"
        c = load_config({"HOLONIC_STATE_DIR": str(D), "MU_SPEC_PORT": "9100"}, tmp_path)[0]
        self.R = c.root
        self.R.mkdir(parents=True)
        for n in PROJECTS:
            path = record_path(self.R, n)
            path.parent.mkdir(parents=True, exist_ok=True)
            doc = canonical_manifest({"project": n, "slices": {}, "modules": {}})
            path.write_bytes(encode_record(ProjectRecord(n, doc)))
        self.store = Store(c)
        self.registry = Registry(self.store, FixedClock(AT))
        self.record_path = record_path
        self.key_log_name = KEY_LOG_NAME

    def ML(self, n):
        return self.record_path(self.R, n)

    def KL(self, n):
        return self.ML(n).parent / self.key_log_name

    def klines(self, n):
        path = self.KL(n)
        if not path.exists():
            return []
        return [line for line in path.read_bytes().split(b"\n") if line]


def kc(key, args, dry=False):
    from mu_spec.writer import WriteCall

    return WriteCall("raise_issue", args, "a", key, dry)


def test_fifo_and_log_failure(tmp_path, monkeypatch):
    from mu_spec.refusals import refusal_body
    from mu_spec.store import Store
    from mu_spec.writer import WriteCall

    s = Setup(tmp_path)
    store, registry = s.store, s.registry
    name, values, refusal = catalogue_refusal()

    # 1. B arrives while A is being built; B's checks run at its turn and see A's commit
    w = registry.writer("p")
    h = H("p", (name, values), slow_first=True)
    join_a = in_thread(w.submit, WriteCall("take", {"what": "it"}, "a", None, False), h)
    time.sleep(LAG_S)
    join_b = in_thread(w.submit, WriteCall("take", {"what": "it"}, "b", None, False), h)
    a, b = join_a(), join_b()
    assert a.status == 200 and dict(a.body) == {"ok": True}, a
    assert b.status == refusal.status, b
    assert dict(b.body) == refusal_body(refusal), b
    assert list(store.read("p").doc["labels"]) == ["a"]

    # 2. a failing lifecycle-log append: the same answer, record and key log as with logging working
    def failing_log(self, record):
        raise OSError("log failed")

    with monkeypatch.context() as patched:
        patched.setattr(Store, "append_log", failing_log)
        q = registry.writer("q").submit(kc("k", ARGS0), H("q", (name, values)))
    r = registry.writer("r").submit(kc("k", ARGS0), H("r", (name, values)))
    assert q == r
    assert s.ML("q").read_bytes().replace(b'"q"', b'"r"') == s.ML("r").read_bytes()
    kq, kr = s.klines("q"), s.klines("r")
    assert len(kq) == 1 and len(kr) == 1, (kq, kr)
    assert kq[0].replace(b'"q"', b'"r"') == kr[0]

    # 3. a failing commit reaches the caller, records nothing and leaves the key free
    def failing_replace(src, dst, *args, **kwargs):
        raise OSError("replace failed")

    ws = registry.writer("s")
    with monkeypatch.context() as patched:
        patched.setattr(os, "replace", failing_replace)
        with pytest.raises(OSError):
            ws.submit(kc("k2", ARGS0), H("s", (name, values)))
    assert store.read_log(project="s") == []
    assert not s.KL("s").exists()
    fresh = ws.submit(kc("k2", ARGS0), H("s", (name, values)))
    assert fresh.status == 200 and dict(fresh.body) == {"ok": True}, fresh
    assert "replayed" not in fresh.body
    assert len(s.klines("s")) == 1


def test_keyed_turn(tmp_path, monkeypatch):
    from mu_spec.codec import MUTATION_KIND
    from mu_spec.writer import Outcome

    s = Setup(tmp_path)
    store, registry = s.store, s.registry
    k2 = event_kind()

    # 4. a keyed turn: write_record, its events, the key line, then the mutation line
    calls = []
    original_write, original_log, original_key = store.write_record, store.append_log, store.append_key_line

    def write_record(record):
        calls.append(("write_record",))
        return original_write(record)

    def append_log(record):
        calls.append(("append_log", record.kind))
        return original_log(record)

    def append_key_line(project, doc):
        calls.append(("append_key_line",))
        return original_key(project, doc)

    with monkeypatch.context() as patched:
        patched.setattr(store, "write_record", write_record)
        patched.setattr(store, "append_log", append_log)
        patched.setattr(store, "append_key_line", append_key_line)
        t = registry.writer("t").submit(kc("kt", ARGS0), H2("t", k2))
    assert t.status == 200 and dict(t.body) == {"ok": True, "n": 1}, t
    assert calls == [("write_record",), ("append_log", k2), ("append_key_line",), ("append_log", MUTATION_KIND)]
    assert len(s.klines("t")) == 1
    assert b"kt" not in s.ML("t").read_bytes()

    # 5. a failed key line reaches the caller as the same object; the change and its events stand
    e = OSError("key")

    def failing_key(project, doc):
        raise e

    wu = registry.writer("u")
    with monkeypatch.context() as patched:
        patched.setattr(store, "append_key_line", failing_key)
        with pytest.raises(OSError) as raised:
            wu.submit(kc("ku", ARGS0), H2("u", k2))
        assert raised.value is e
    assert len(store.read("u").doc["labels"]) == 1
    assert [rec.kind for rec in store.read_log(project="u")] == [k2]
    assert not s.KL("u").exists()
    again = wu.submit(kc("ku", ARGS0), H2("u", k2))
    assert again.status == 200, again
    assert "replayed" not in again.body
    assert again.body["n"] == 2
    assert len(s.klines("u")) == 1

    # 6. a dry run carrying a recorded key answers the fresh preview and changes nothing
    ub, kb = s.ML("u").read_bytes(), s.KL("u").read_bytes()
    assert wu.submit(kc("ku", ARGS0, dry=True), H2("u", k2)) == Outcome(200, {"admitted": True})
    assert wu.submit(kc("ku", {"claim": "other"}, dry=True), H2("u", k2)) == Outcome(200, {"admitted": True})
    assert s.ML("u").read_bytes() == ub
    assert s.KL("u").read_bytes() == kb
