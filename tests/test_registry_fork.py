"""A fork reads its source through the source's own writer, so it holds every write queued before it.

A write to the source is held inside its build when the fork arrives; it is released only once the
fork has reached the source's writer or returned, and the forked record holds that write; a fork of
a missing source gets the running unit's refusal (T-733). The running unit is the install at
MU_SPEC_REFERENCE_INSTALL, started once through the shared launch and stopped before build_runtime,
which binds no port; the fork's inputs come from the tool declarations copied from it, and its
refusal is captured from it. Modules under test are imported inside the test, so a module not yet
written fails only the tests that need it.
"""

import http.client
import json
import os
import pathlib
import re
import socket
import sys
import threading
import time
import urllib.parse

import pytest

REFERENCE_VAR = "MU_SPEC_REFERENCE_INSTALL"
HOST = "127.0.0.1"
CONNECT_TIMEOUT_S = 5.0
FREE_WINDOW_S = 10.0
CALL_TIMEOUT_S = 30.0
POLL_S = 0.1
HOLD_S = 10.0
REACH_S = 5.0
REACH_POLL_S = 0.01
# state directory, host and port healthy; prompts, commit and token missing, as the unit runs bare
VARIANT = "hhhmmm"
# inputs of fork_project other than its source
NOT_SOURCE = ("name", "in_response_to", "actor", "idempotency_key")
ACTOR = "a"


def reference_install() -> str:
    root = os.environ.get(REFERENCE_VAR)
    if not root:
        pytest.fail(f"{REFERENCE_VAR} is not set: it must name the running unit's install root")
    return root


def port_is_free(port: int) -> bool:
    """A connect is refused and a bind succeeds, SO_REUSEADDR set on POSIX as http.server sets it."""
    try:
        socket.create_connection((HOST, port), timeout=CONNECT_TIMEOUT_S).close()
    except ConnectionRefusedError:
        pass
    except OSError:
        return False
    else:
        return False
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        if sys.platform != "win32":
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((HOST, port))
        except OSError:
            return False
    return True


def wait_port_free(port: int, when: str) -> None:
    deadline = time.monotonic() + FREE_WINDOW_S
    while not port_is_free(port):
        if time.monotonic() > deadline:
            pytest.fail(f"port {port} is not free {when}")
        time.sleep(POLL_S)


def http_request(base: str, method: str, path: str, body: bytes | None = None) -> tuple[int, bytes]:
    host, port = base.rsplit(":", 1)
    conn = http.client.HTTPConnection(host, int(port), timeout=CALL_TIMEOUT_S)
    try:
        headers = {"Content-Type": "application/json"} if body is not None else {}
        conn.request(method, path, body=body, headers=headers)
        answer = conn.getresponse()
        return answer.status, answer.read()
    finally:
        conn.close()


def decode(raw: bytes) -> object:
    try:
        return json.loads(raw)
    except ValueError:
        return None


def call(base: str, tool: str, args: dict) -> tuple[int, bytes, object]:
    """Call one tool on a unit at its declared method and path, path parameters filled from args."""
    from mu_spec.tools.schemas import BY_NAME

    shape = BY_NAME[tool]
    path = re.sub(r"\{(\w+)\}", lambda m: urllib.parse.quote(str(args[m.group(1)]), safe=""), shape.path)
    status, raw = http_request(base, shape.method, path, json.dumps(args).encode("utf-8"))
    return status, raw, decode(raw)


def source_input() -> str:
    """SRC: fork_project's one path parameter, or else its one input property, other than NOT_SOURCE."""
    from mu_spec.tools.schemas import BY_NAME

    shape = BY_NAME["fork_project"]
    named = [p for p in re.findall(r"\{(\w+)\}", shape.path or "") if p not in NOT_SOURCE]
    if not named:
        named = [p for p in shape.input_schema.get("properties", {}) if p not in NOT_SOURCE]
    assert len(named) == 1, f"fork_project names no single source input: {shape!r}"
    return named[0]


def request_args(project: str) -> dict:
    return {"type": "initiate", "title": "fork", "project": project, "actor": ACTOR}


def fork_args(source: str, target: str, mid: object) -> dict:
    return {"name": target, "in_response_to": mid, "actor": ACTOR, source_input(): source}


def message_id(body: object) -> object:
    assert isinstance(body, dict) and "message_id" in body, f"post_request answer names no message_id: {body!r}"
    return body["message_id"]


def admitted(status: int) -> bool:
    return 200 <= status < 300


def message_path(body: object, message: str) -> list | None:
    """Where in an answer body the message sits, as a list of keys."""
    if body == message:
        return []
    if isinstance(body, dict):
        for k, v in body.items():
            found = message_path(v, message)
            if found is not None:
                return [k, *found]
    return None


def message_location() -> list:
    """Where refusal_body puts a refusal's message."""
    from mu_spec.refusals import Refused, refusal_body, refuse

    try:
        refuse("UNKNOWN_PROJECT", project="<probe>")
    except Refused as probe:
        where = message_path(json.loads(json.dumps(refusal_body(probe))), probe.message)
    assert where is not None, "refusal_body does not carry the refusal's message"
    return where


def message_bytes(body: object, where: list) -> bytes:
    message = body
    for k in where:
        assert isinstance(message, dict) and k in message, body
        message = message[k]
    assert isinstance(message, str), body
    return message.encode("utf-8")


def running_missing_source(work: pathlib.Path, where: list) -> tuple[int, bytes]:
    """The running unit's status and message bytes for fork('missing', 'x'), through the shared launch."""
    from startcheck.ownenv import own_env
    from startcheck.runner import UnitCommand, reach_port, restore, start, stop

    pristine_store = work / "pristine-store"
    (pristine_store / "projects").mkdir(parents=True)
    pristine_prompts = work / "pristine-prompts"
    pristine_prompts.mkdir()
    check_root = work / "check"
    check_root.mkdir()
    restore(str(check_root), str(pristine_store), str(pristine_prompts))
    port = reach_port(VARIANT)
    wait_port_free(port, "before the running unit's start")
    started = start(UnitCommand("running", reference_install()), VARIANT, str(check_root), own_env())
    try:
        assert started.outcome == "listening", f"the running unit did not listen: {started!r}"
        base = f"{HOST}:{port}"
        status, raw, body = call(base, "post_request", request_args("x"))
        assert admitted(status), f"post_request refused by the running unit: {status} {raw!r}"
        status, raw, body = call(base, "fork_project", fork_args("missing", "x", message_id(body)))
        assert not admitted(status), f"the running unit admitted a fork of a missing source: {raw!r}"
        return status, message_bytes(body, where)
    finally:
        stop(started)
        wait_port_free(port, "after the running unit stopped")


def set_environment(monkeypatch, **texts: str) -> None:
    """Every configuration variable absent but those given, by field name."""
    from mu_spec.outside import ENV_NAMES

    for name in ENV_NAMES.values():
        monkeypatch.delenv(name, raising=False)
    for field, text in texts.items():
        monkeypatch.setenv(ENV_NAMES[field], text)


class FakeGitHub:
    """A GitHubClient stand-in: every method call on it is recorded as a request, none is sent."""

    def __init__(self) -> None:
        self.requests = []

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)

        def request(*args, **kwargs):
            self.requests.append((name, args, kwargs))

        return request


def plain(value: object) -> object:
    return json.loads(json.dumps(value))


def dispatched(rt, tool: str, args: dict):
    from mu_spec.tools.catalogue import dispatch

    outcome = dispatch(rt, tool, args)
    assert admitted(outcome.status), f"{tool} refused: {outcome!r}"
    return plain(outcome.body)


def fork(rt, src: str, dst: str):
    """post_request citing dst, then fork_project of src to dst citing that message, both through dispatch."""
    from mu_spec.tools.catalogue import dispatch

    mid = message_id(dispatched(rt, "post_request", request_args(dst)))
    return dispatch(rt, "fork_project", fork_args(src, dst, mid))


def entry_of(record, eid: str) -> object:
    """The stored entry line with id eid in any of the record's entry files; None when absent."""
    from mu_spec.codec import thaw_value

    for stored in record.files.values():
        for line in stored.lines:
            entry = plain(thaw_value(line.doc))
            if isinstance(entry, dict) and entry.get("id") == eid:
                return entry
    return None


class HeldBehaviour:
    """A WriteHandler adding one behaviour entry to its entry file, then held until release is set."""

    relpath = "behaviour/_unassigned.jsonl"  # the entry file of a behaviour in no slice

    check_order = ()

    def __init__(self, intent: str) -> None:
        self.intent = intent
        self.started = threading.Event()
        self.release = threading.Event()
        self.eid = None

    def build(self, state, call, doc, ids, at):
        from mu_spec.codec import thaw_value
        from mu_spec.writer import Built, Rewrite

        self.eid = ids.next("B")
        held = state.files.get(self.relpath)
        entries = [plain(thaw_value(line.doc)) for line in held.lines] if held is not None else []
        entries.append({"id": self.eid, "derives_from": [self.intent], "title": "fork behaviour",
                        "body": "a behaviour the fork must hold"})
        self.started.set()
        self.release.wait(timeout=HOLD_S)
        return Built({"created": [self.eid]}, 200, rewrites=(Rewrite(self.relpath, entries),), manifest_at=1)

    def log_records(self, call, built, at):
        return ()

    def replay_log_records(self, call, body, at):
        return ()

    def recast_dry(self, result):
        from mu_spec.writer import Outcome

        return Outcome(200, {"admitted": True})


def test_fork_sees_queued_write(tmp_path, monkeypatch):
    from mu_spec.registry import build_runtime
    from mu_spec.writer import ProjectWriter, WriteCall

    where = message_location()
    running = tmp_path / "running"
    running.mkdir()
    missing_answer = running_missing_source(running, where)

    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    set_environment(monkeypatch, port="9100", state_dir=str(tmp_path / "state"))
    rt = build_runtime(ship_builder=lambda client: object(), github=FakeGitHub())
    mid = message_id(dispatched(rt, "post_request", request_args("src")))
    dispatched(rt, "create_project", {"project": "src", "in_response_to": mid, "actor": ACTOR})
    seeded = dispatched(rt, "submit_amendment", {
        "project": "src", "in_response_to": mid, "actor": ACTOR,
        "entries": [{"layer": "I", "title": "fork intent", "body": "the intent the behaviour serves"}],
    })
    intent = seeded["created"][0]

    snap_called = threading.Event()
    original_snapshot = ProjectWriter.snapshot

    def snapshot(self):
        snap_called.set()
        return original_snapshot(self)

    monkeypatch.setattr(ProjectWriter, "snapshot", snapshot)
    W = HeldBehaviour(intent)
    answers = {}

    def write():
        answers["write"] = rt.registry.writer("src").submit(WriteCall("fx", {}, ACTOR, None, False), W)

    def forking():
        answers["fork"] = fork(rt, "src", "dst")

    # 1. W is held inside its build; 2. the fork arrives; 3. W is released once the fork reached
    # the source's writer or returned
    thread_1 = threading.Thread(target=write)
    thread_2 = threading.Thread(target=forking)
    thread_1.start()
    try:
        assert W.started.wait(timeout=HOLD_S), "W never reached its build"
        thread_2.start()
        deadline = time.monotonic() + REACH_S
        while not snap_called.is_set() and thread_2.is_alive() and time.monotonic() < deadline:
            time.sleep(REACH_POLL_S)
    finally:
        W.release.set()
        thread_1.join(timeout=CALL_TIMEOUT_S)
        if thread_2.ident is not None:
            thread_2.join(timeout=CALL_TIMEOUT_S)

    # 1. the fork is admitted and holds W's entry, under the same id as in 'src'
    assert admitted(answers["write"].status), answers["write"]
    assert admitted(answers["fork"].status), answers["fork"]
    src_entry = entry_of(rt.store.read("src"), W.eid)
    dst_entry = entry_of(rt.store.read("dst"), W.eid)
    assert src_entry is not None
    assert dst_entry == src_entry

    # 2. the fork read its source through the source's writer
    assert snap_called.is_set()

    # 3. a fork of a missing source answers the running unit's refusal and creates nothing
    outcome = fork(rt, "missing", "x")
    assert (outcome.status, message_bytes(plain(outcome.body), where)) == missing_answer
    assert "x" not in rt.registry.names()
