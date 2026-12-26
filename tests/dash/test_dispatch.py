"""mu_spec.dash.dispatch: Dispatcher, the one writer of Published (S-814).

T-678 pins that a project created empty is published, then listed, before its creation answers and
is never built, that an inbox append racing the creation leaves it marked, and that a fork is listed
and marked, each judged on the appearing project's own entries, since the creation's own inbox line
marks every held project and their rebuilds may publish in between. T-300 pins that the worker is started once with the given config and clock, the list is
published before any build, marks build in first-marked order, coalesce, and survive their own
build, the inbox and a None marker mark every project, a lost worker is restarted and the identity
and progress view are handed on. T-679 pins that learn is called once per snapshot with no identity,
after it and outside the dispatcher's lock, never with a cached identity, that a raising learn is
kept in failures, and that the learned login rebuilds every project; the creation's calls are judged
on its own thread, apart from the build thread's rebuilds. T-881 pins the two build tiers: a
one-project mark jumps the start-up backlog, builds alternate urgent first, and a store-wide mark
leaves an urgent project in place. Modules under test are imported
inside the test, so a module not yet written fails only the tests that need it.
"""

import datetime
import itertools
import queue
import threading
import time
from collections.abc import Mapping

import pytest

from mu_spec.outside import FixedClock

START = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)
DOC = {"name": "p", "entries": {}, "slices": {}, "cuts": []}
ACTOR = "a"
CALL_INPUTS = ("actor", "in_response_to")
CONFIG = object()  # what a fake worker factory is handed; the dispatcher only passes it on
GATE_S = 10.0  # the longest a gated fake build waits for the test
WITHIN_S = 5.0
QUIET_S = 0.5  # no build entered for this long: the dispatcher is idle
IDLE_S = 0.3
POLL_S = 0.02


class FakeWorker:
    """A Worker stand-in: build records the snapshot, optionally waits on a per-call gate, then
    raises the error set for its project or answers a Projection at snap.record.generation. With a
    log, each build appends ("build " + project, the building thread's id) to it."""

    def __init__(self, gated: bool = False, log: list | None = None) -> None:
        self.gated = gated
        self.log = log
        self.built: list[str] = []
        self.snaps: list = []
        self.entered: queue.Queue = queue.Queue()
        self.holds: dict[str, threading.Event] = {}
        self.fail: dict[str, Exception] = {}
        self.restarts = 0
        self.busy = False
        self.last = time.monotonic()

    def build(self, snap):
        self.busy = True
        try:
            if self.log is not None:
                self.log.append(("build " + snap.project, threading.get_ident()))
            self.built.append(snap.project)
            self.snaps.append(snap)
            if self.gated:
                gate = threading.Event()
                self.entered.put((snap.project, gate))
                gate.wait(timeout=GATE_S)
            hold = self.holds.get(snap.project)
            if hold is not None:
                hold.wait(timeout=GATE_S)
            error = self.fail.pop(snap.project, None)
            if error is not None:
                raise error
            return projection_of(snap)
        finally:
            self.last = time.monotonic()
            self.busy = False

    def restart(self) -> None:
        self.restarts += 1


class Factory:
    """A WorkerFactory recording each (config, clock) it is called with; answers its one worker."""

    def __init__(self, worker: FakeWorker) -> None:
        self.worker = worker
        self.calls: list[tuple] = []

    def __call__(self, config, clock):
        self.calls.append((config, clock))
        return self.worker


class FakeMarker:
    """A RunMarker stand-in whose observe keeps the callback."""

    def __init__(self) -> None:
        self.callback = None

    def observe(self, callback) -> None:
        self.callback = callback


def projection_of(snap):
    from mu_spec.dash.projection import VIEWS, Part, Projection, ViewProjection

    views = {v: ViewProjection("t", Part(b"{}", ()), None, frozenset(), {}) for v in VIEWS}
    return Projection(snap.project, snap.record.generation, snap.marker, views)


def spy_published(monkeypatch, spy: list, log: list | None = None) -> None:
    """mu_spec.dash.dispatch.Published replaced by a subclass listing each publish before making it;
    with a log, each publish also appends ("publish " + project, the publishing thread's id)."""
    from mu_spec.dash import dispatch
    from mu_spec.dash.projection import Published

    class SpyPublished(Published):
        def publish(self, p):
            spy.append(("publish", p.project))
            if log is not None:
                log.append(("publish " + p.project, threading.get_ident()))
            return super().publish(p)

        def publish_list(self, listed):
            spy.append(("publish_list", tuple(listed.names)))
            return super().publish_list(listed)

    monkeypatch.setattr(dispatch, "Published", SpyPublished)


def stamps_of(*names: str):
    from mu_spec.dash.stamps import Stamps

    stamps = Stamps()
    for name in names:
        stamps.installed(name, ('{"name":"' + name + '"}').encode(), notify=False)
    return stamps


def release_next(worker: FakeWorker, timeout: float = WITHIN_S) -> str | None:
    """Opens the gate of the next build entered within timeout; its project, or None."""
    try:
        project, gate = worker.entered.get(timeout=timeout)
    except queue.Empty:
        return None
    gate.set()
    return project


def drain(worker: FakeWorker) -> list[str]:
    """Opens every gate until no build is entered for QUIET_S; the projects released, in order."""
    released = []
    while (project := release_next(worker, QUIET_S)) is not None:
        released.append(project)
    return released


def settle(worker: FakeWorker) -> None:
    """Waits until the worker has been idle IDLE_S, at most WITHIN_S."""
    t0 = time.monotonic()
    while time.monotonic() - t0 < WITHIN_S:
        if not worker.busy and time.monotonic() - max(worker.last, t0) >= IDLE_S:
            return
        time.sleep(POLL_S)


def within(condition, seconds: float = WITHIN_S) -> bool:
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > deadline:
            return False
        time.sleep(POLL_S)
    return True


def ship_failed(project: str):
    from mu_spec.codec import new_log_record, with_seq

    return with_seq(new_log_record("ship_failed", project, None, {"reason": "boom"}, START), 1)


def plain(value: object) -> object:
    """A frozen doc as plain dicts and lists."""
    if isinstance(value, Mapping):
        return {k: plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(v) for v in value]
    return value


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


def set_environment(monkeypatch, **texts: str) -> None:
    """Every configuration variable absent but those given, by field name."""
    from mu_spec.outside import ENV_NAMES

    for name in ENV_NAMES.values():
        monkeypatch.delenv(name, raising=False)
    for field, text in texts.items():
        monkeypatch.setenv(ENV_NAMES[field], text)


def runtime_over_p(tmp_path, monkeypatch):
    """A runtime over a temporary store holding "p", whose observer is a real Stamps."""
    from mu_spec.codec import ProjectRecord
    from mu_spec.dash.stamps import Stamps
    from mu_spec.outside import ENV_NAMES, load_config
    from mu_spec.registry import build_runtime
    from mu_spec.store import Store

    D = tmp_path / "state"
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    config = load_config({ENV_NAMES["port"]: "9100", ENV_NAMES["state_dir"]: str(D)}, cwd)[0]
    Store(config).create_project(ProjectRecord.from_doc("p", DOC))
    monkeypatch.chdir(cwd)
    set_environment(monkeypatch, port="9100", state_dir=str(D))
    stamps = Stamps()
    runtime = build_runtime(ship_builder=lambda client: object(), observer=stamps, github=FakeGitHub())
    return runtime, stamps


class ReadInbox:
    """Wraps the store's read_inbox; armed with a write, runs it once in another thread first."""

    def __init__(self, store) -> None:
        self.store = store
        self.armed = None
        self.calls = 0

    def __call__(self):
        self.calls += 1
        write, self.armed = self.armed, None
        if write is not None:
            thread = threading.Thread(target=write)
            thread.start()
            thread.join(timeout=GATE_S)
        return self.store.read_inbox()


def dispatched(rt, tool: str, args: dict):
    """The tool's answer body as plain values; anything but 2xx fails naming the tool and its answer."""
    from mu_spec.tools.catalogue import dispatch

    outcome = dispatch(rt, tool, args)
    if not 200 <= outcome.status < 300:
        pytest.fail(f"{tool} answered {outcome!r}")
    return plain(outcome.body)


def request_id(rt) -> object:
    """A new initiate request's id: post_request answers it under 'message_id' and no other key."""
    body = dispatched(rt, "post_request", {"type": "initiate", "title": "a new project", "body": "for the test"})
    if not isinstance(body, dict) or "message_id" not in body:
        pytest.fail(f"post_request answer names no 'message_id': {body!r}")
    return body["message_id"]


def with_call_inputs(tool: str, args: dict, rid: object) -> dict:
    """args with the request cited and the actor sent, under the names the tool's declared shape gives."""
    from mu_spec.tools.schemas import BY_NAME

    properties = BY_NAME[tool].input_schema.get("properties", {})
    out = dict(args)
    if "in_response_to" in properties:
        out["in_response_to"] = rid
    if "actor" in properties:
        out["actor"] = ACTOR
    return out


def create(rt, name: str) -> None:
    """create_project of name, citing a new initiate request, in its declared shape."""
    from mu_spec.tools.schemas import BY_NAME

    shape = BY_NAME["create_project"].input_schema
    named = [k for k in shape.get("required", ()) if k not in CALL_INPUTS]
    assert len(named) == 1, f"create_project's input shape names no single new-project input: {shape!r}"
    dispatched(rt, "create_project", with_call_inputs("create_project", {named[0]: name}, request_id(rt)))


def fork(rt, source: str, name: str) -> None:
    """fork_project of source as name, citing a new initiate request: the source under the route's
    one parameter, the new name under the one other required input of its declared shape."""
    import re

    from mu_spec.tools.schemas import BY_NAME

    decl = BY_NAME["fork_project"]
    params = re.findall(r"\{(\w+)\}", decl.path)
    assert len(params) == 1, f"fork_project's route names no single source: {decl.path!r}"
    shape = decl.input_schema
    named = [k for k in shape.get("required", ()) if k != params[0] and k not in CALL_INPUTS]
    assert len(named) == 1, f"fork_project's input shape names no single new-project input: {shape!r}"
    dispatched(rt, "fork_project", with_call_inputs("fork_project", {params[0]: source, named[0]: name},
                                                    request_id(rt)))


def concerning(spy: list, name: str) -> list:
    """The spy's entries about name: its publishes, and every publish_list naming it, in spy order."""
    return [e for e in spy if e == ("publish", name) or (e[0] == "publish_list" and name in e[1])]


def request_line(mid: str) -> dict:
    """One pending request line, as post_request forms it."""
    return {"id": mid, "type": "comment", "title": "racing", "body": "", "project": "p", "targets": [],
            "origin": "test", "status": "pending", "at": START.timestamp(), "resolution": None}


def dispatcher_over_runtime(runtime, stamps, worker, **kwargs):
    """A started Dispatcher over a runtime, as the dashboard's assembly builds it, with a fake worker."""
    from mu_spec.dash.dispatch import Dispatcher
    from mu_spec.ship.runs import RunRegistry

    runs = RunRegistry(runtime.clock)
    read_inbox = ReadInbox(runtime.store)
    d = Dispatcher(stamps, runs.marked_view, FakeMarker(), list(runtime.registry.names()), runtime.config,
                   runtime.clock, read_inbox, worker=Factory(worker), **kwargs)
    d.start(runtime.store.read_log())
    return d, read_inbox


def test_appearances(tmp_path, monkeypatch):
    from mu_spec.dash import readsource

    spy: list = []
    spy_published(monkeypatch, spy)
    runtime, stamps = runtime_over_p(tmp_path, monkeypatch)
    worker = FakeWorker()
    _, read_inbox = dispatcher_over_runtime(runtime, stamps, worker)
    assert within(lambda: ("publish", "p") in spy), "p's start-up build was never published"
    settle(worker)

    # 1. created empty: published, then listed, before the creation returns; never built.
    # p's rebuilds, marked by the creation's own inbox lines, may interleave and are not judged.
    def refuse(*args, **kwargs):
        raise AssertionError("a creation decoded through the read source")

    k = len(spy)
    with monkeypatch.context() as patched:
        for name in ("decode_record", "decode_inbox", "decode_log_line"):
            patched.setattr(readsource, name, refuse)
        create(runtime, "n")
    c = concerning(spy[k:], "n")
    assert len(c) >= 2, spy[k:]
    assert c[0] == ("publish", "n"), c
    assert c[1][0] == "publish_list" and "n" in c[1][1], c
    assert "n" not in worker.built
    time.sleep(1.0)
    assert "n" not in worker.built

    # 2. an inbox append racing the creation of "m" leaves "m" marked: the worker builds it once
    read_inbox.armed = lambda: runtime.store.append_inbox([request_line("msg-9001")])
    create(runtime, "m")
    assert read_inbox.armed is None, "the creation of m never read the inbox"
    assert within(lambda: "m" in worker.built), "m was never built after the racing inbox append"
    settle(worker)
    assert worker.built.count("m") == 1

    # 3. a fork is listed, not published, before its answer; then built and published
    worker.holds["f"] = threading.Event()
    k = len(spy)
    try:
        fork(runtime, "p", "f")
        at_answer = concerning(spy[k:], "f")
    finally:
        worker.holds["f"].set()
    assert any(e[0] == "publish_list" for e in at_answer), spy[k:]
    assert ("publish", "f") not in at_answer
    assert within(lambda: "f" in worker.built and ("publish", "f") in spy[k:]), "f was never built and published"
    assert concerning(spy[k:], "f")[len(at_answer):].count(("publish", "f")) >= 1

    # 4. the published list only moves forward
    names = [set(call[1]) for call in spy if call[0] == "publish_list"]
    for before, after in itertools.pairwise(names):
        assert before <= after, (before, after)


def test_marks_order_and_recovery(monkeypatch):
    from mu_spec.codec import encode_log_line
    from mu_spec.dash.dispatch import Dispatcher
    from mu_spec.dash.snapshot import strip_progress
    from mu_spec.dash.stamps import INBOX_KEY, project_key
    from mu_spec.dash.worker import BuildFailed, WorkerLost
    from mu_spec.ship.access import Identity
    from mu_spec.ship.runs import RunRegistry

    clock = FixedClock(START)
    spy: list = []
    spy_published(monkeypatch, spy)
    worker = FakeWorker(gated=True, log=spy)  # each build entered is listed in spy too
    factory = Factory(worker)
    marker = FakeMarker()
    runs = RunRegistry(clock)
    d = Dispatcher(stamps_of("p", "q", "r"), runs.marked_view, marker, ["p", "q", "r", "u"], CONFIG, clock,
                   lambda: None, worker=factory)

    # 1. one worker with config and the very clock; the list first; start-up builds in order; u never
    d.start([])
    assert len(factory.calls) == 1
    assert factory.calls[0][0] is CONFIG
    assert factory.calls[0][1] is clock
    assert spy[0] == ("publish_list", ("p", "q", "r", "u"))
    assert [release_next(worker) for _ in range(3)] == ["p", "q", "r"]
    assert drain(worker) == []
    assert "u" not in worker.built
    with pytest.raises(RuntimeError):
        d.start([])

    # 2. first-marked order, coalesced marks, and a mark during the project's own build
    d.changed(project_key("r"))
    project, gate = worker.entered.get(timeout=WITHIN_S)
    assert project == "r"
    d.changed(project_key("q"))
    for _ in range(10):
        d.changed(project_key("p"))
    d.changed(project_key("q"))
    d.changed(project_key("r"))
    gate.set()
    drain(worker)
    assert worker.built[-4:] == ["r", "q", "p", "r"]

    # 3. the inbox and a None marker call each mark every project; u stays unbuilt
    count = len(worker.built)
    d.changed(INBOX_KEY)
    assert sorted(drain(worker)) == ["p", "q", "r"]
    assert len(worker.built) == count + 3
    marker.callback(None)
    assert sorted(drain(worker)) == ["p", "q", "r"]
    assert len(worker.built) == count + 6
    assert "u" not in worker.built

    # 4. a lost worker: restarted once, p rebuilt behind every project already waiting
    d.changed(project_key("p"))
    project, gate = worker.entered.get(timeout=WITHIN_S)
    assert project == "p"
    d.changed(project_key("q"))
    d.changed(project_key("r"))
    worker.fail["p"] = WorkerLost()
    gate.set()
    assert drain(worker) == ["q", "r", "p"]
    assert worker.built[-4:] == ["p", "q", "r", "p"]
    assert worker.restarts == 1
    assert len(factory.calls) == 1

    # 5. a failed build: its reason kept, not rebuilt, the earlier projection still published
    earlier = d.published.projection("q")
    assert earlier is not None
    worker.fail["q"] = BuildFailed("boom")
    count = len(worker.built)
    d.changed(project_key("q"))
    assert drain(worker) == ["q"]
    assert len(worker.built) == count + 1
    assert d.failures()["q"] == "boom"
    assert d.published.projection("q") is earlier

    # 6. an appended Ship event: one line in p's next snapshot, and no build
    record = ship_failed("p")
    count = len(worker.built)
    d.appended(record)
    assert drain(worker) == []
    assert len(worker.built) == count
    d.changed(project_key("p"))
    assert drain(worker) == ["p"]
    assert worker.snaps[-1].project == "p"
    assert worker.snaps[-1].events == (encode_log_line(record),)

    # 7. the cached identity and the progress view reach the snapshots
    octo = Identity("octo", "User")
    w7 = FakeWorker()
    d7 = Dispatcher(stamps_of("p", "q"), RunRegistry(clock).marked_view, FakeMarker(), ["p", "q"], CONFIG,
                    clock, lambda: None, worker=Factory(w7), identity=lambda: octo)
    d7.start([])
    assert within(lambda: {"p", "q"} <= set(w7.built))
    settle(w7)
    assert w7.snaps
    assert all(s.identity == octo for s in w7.snaps)

    running = RunRegistry(clock)
    running.admit("p", "person_ship", None, running.generation("p"))
    pv = running.progress_view("p")[0]
    assert pv is not None and pv["running"] is True
    assert running.marked_view("p")[1] == strip_progress(pv)
    w8 = FakeWorker()
    d8 = Dispatcher(stamps_of("p"), running.marked_view, FakeMarker(), ["p"], CONFIG, clock, lambda: None,
                    worker=Factory(w8), progress_view=running.progress_view)
    d8.start([])
    assert within(lambda: "p" in w8.built)
    settle(w8)
    assert [s.progress for s in w8.snaps if s.project == "p"] == [pv] * w8.built.count("p")


def test_learn_identity(tmp_path, monkeypatch):
    from mu_spec.dash.dispatch import LEARN_FAILURE, Dispatcher
    from mu_spec.dash.stamps import project_key
    from mu_spec.ship.access import Identity
    from mu_spec.ship.runs import RunRegistry

    clock = FixedClock(START)
    octo = Identity("octo", "User")
    log: list[tuple[str, int]] = []  # (text, the id of the thread appending it)
    holder = [None]
    spy: list = []
    spy_published(monkeypatch, spy, log)

    def note(text: str) -> None:
        log.append((text, threading.get_ident()))

    def texts(entries) -> list[str]:
        return [text for text, _ in entries]

    def identity():
        note("identity")
        return holder[0]

    def dispatcher(learn):
        worker = FakeWorker(log=log)
        marker = FakeMarker()
        d = Dispatcher(stamps_of("p", "q"), RunRegistry(clock).marked_view, marker, ["p", "q"], CONFIG, clock,
                       lambda: None, worker=Factory(worker), identity=identity, learn=learn)
        return d, worker, marker

    # 1. after each snapshot, before its build, with the dispatcher's lock free
    alive = []
    held = {}

    def learn():
        note("learn")
        helper = threading.Thread(target=held["d"].appended, args=(ship_failed("p"),))
        helper.start()
        helper.join(timeout=2.0)
        alive.append(helper.is_alive())

    d, worker, _ = dispatcher(learn)
    held["d"] = d
    d.start([])
    settle(worker)
    assert [t for t in texts(log) if t.startswith(("identity", "learn", "build"))] == [
        "identity", "learn", "build p", "identity", "learn", "build q"]
    assert alive and not any(alive)

    # 2. created empty: one learn on the creation's own thread, after its snapshot, before its
    # in-process publish; the build thread's rebuilds of p (B's entries) are left out
    calls: list[int] = []  # the id of the thread of each learn call

    def recording_learn():
        calls.append(threading.get_ident())
        note("learn")

    runtime, stamps = runtime_over_p(tmp_path, monkeypatch)
    w2 = FakeWorker(log=log)
    dispatcher_over_runtime(runtime, stamps, w2, identity=identity, learn=recording_learn)
    assert within(lambda: "p" in w2.built)
    settle(w2)
    builds = {tid for text, tid in log if text.startswith("build ")}
    assert builds, "start-up built nothing"
    k = len(log)
    before = len(calls)
    create(runtime, "n")
    returned = len(log)
    returned_calls = calls[before:]
    own = [e for e in log[k:returned]
           if e[1] not in builds and e[0] in ("identity", "learn", "publish n", "build n")]
    assert texts(own) == ["identity", "learn", "publish n"], log[k:returned]
    assert len([t for t in returned_calls if t not in builds]) == 1, returned_calls
    settle(w2)
    assert "build n" not in texts(log)

    # 3. a cached identity: learn never called, every snapshot holds it
    holder[0] = octo
    calls.clear()
    d, worker, _ = dispatcher(recording_learn)
    d.start([])
    settle(worker)
    d.changed(project_key("p"))
    settle(worker)
    assert calls == []
    assert worker.snaps
    assert all(s.identity == octo for s in worker.snaps)

    # 4. a raising learn: kept in failures under LEARN_FAILURE, and every build still published
    holder[0] = None
    e = RuntimeError("x")

    def raising_learn():
        raise e

    spy.clear()
    d, worker, _ = dispatcher(raising_learn)
    d.start([])
    settle(worker)
    assert ("publish", "p") in spy and ("publish", "q") in spy
    assert d.failures()[LEARN_FAILURE] == repr(e)
    count = spy.count(("publish", "p"))
    d.changed(project_key("p"))
    assert within(lambda: spy.count(("publish", "p")) > count), "p was not built and published again"

    # 5. converging: once the login is cached and marked, each project is rebuilt with it; learn stops
    calls.clear()
    d, worker, marker = dispatcher(recording_learn)
    d.start([])
    settle(worker)
    assert len(calls) == 2
    count = len(worker.snaps)
    holder[0] = octo
    marker.callback(None)
    settle(worker)
    after = worker.snaps[count:]
    assert sorted(s.project for s in after) == ["p", "q"]
    assert all(s.identity == octo for s in after)
    assert len(calls) == 2


def test_build_tiers():
    from mu_spec.dash.dispatch import Dispatcher
    from mu_spec.dash.stamps import INBOX_KEY, project_key
    from mu_spec.ship.runs import RunRegistry

    clock = FixedClock(START)
    names = ["a", "b", "c", "d", "e", "f"]

    def fresh():
        """A started dispatcher whose every build is held on one shared event until it is set."""
        go = threading.Event()
        worker = FakeWorker()
        worker.holds = dict.fromkeys(names, go)
        d = Dispatcher(stamps_of(*names), RunRegistry(clock).marked_view, FakeMarker(), list(names), CONFIG,
                       clock, lambda: None, worker=Factory(worker))
        d.start([])
        return d, worker, go

    def waits(worker: FakeWorker, n: int) -> None:
        assert within(lambda: len(worker.built) == n), worker.built

    # 1. one-project marks jump the start-up backlog; builds alternate, urgent first
    d, worker, go = fresh()
    waits(worker, 1)
    assert worker.built == ["a"]
    d.changed(project_key("e"))
    d.changed(project_key("f"))
    go.set()
    waits(worker, 6)
    assert worker.built == ["a", "e", "b", "f", "c", "d"]

    # 2. a store-wide mark leaves e urgent and puts a, held in build, at the backlog tail
    d, worker, go = fresh()
    waits(worker, 1)
    assert worker.built == ["a"]
    d.changed(project_key("e"))
    d.changed(INBOX_KEY)
    go.set()
    waits(worker, 7)
    assert worker.built == ["a", "e", "b", "c", "d", "f", "a"]
    time.sleep(1.0)
    assert worker.built == ["a", "e", "b", "c", "d", "f", "a"]
