"""mu_spec.server: the request server and its one fixed route order (S-850).

T-905 pins route's order: both dashboard reads take the raw bytes before today's body parse, the
contract sees the stripped path, actions are tried before tools, a close is the Reply of nothing, an
unrouted POST is logged even when the log cannot be written, and counts_for hands the contract the read
for the route asked. T-906 pins serve: two requests on one kept-alive connection, a screen read answered
while an action on another connection still waits, a close that reaches the client with no status
line, and the request's X-Actor handed to route_action in any header case. T-907 pins, over a real
listener, the split of the two count routes, a raw Outcome sent as its own bytes and content type, and
an exception escaping an action or a tool sent as a closed connection. T-908 pins that the path is
percent-decoded exactly once and stripped of every trailing '/', that the catalogue gets a CallArgs with
no route or path, and that every POST leaves exactly one mutation line: the router's own for the two
POST read tools, a write's dry run (admitted or refused) and an unrouted POST, none for a write tool.
Modules under test are imported inside the test, so a module not yet written fails only the tests that
need it. Nothing is imported from mu_spec.main, mu_spec.counts or mu_spec.slicing: the two count reads
and the slicing facts are this file's own fakes.
"""

import http.client
import inspect
import json
import select
import socket
import threading
import time

import pytest

DOC = {"entries": {}, "slices": {}, "cuts": []}

# the exceptions with which http.client reports a connection that ended before any status line
NO_STATUS = (http.client.RemoteDisconnected, ConnectionResetError, ConnectionAbortedError)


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


class CountsRecorder:
    """A fake counts read: answers its metrics and counts its calls; raises error when one is set."""

    def __init__(self, metrics) -> None:
        self.metrics = metrics
        self.calls = 0
        self.error = None

    def __call__(self):
        self.calls += 1
        if self.error is not None:
            raise self.error
        return dict(self.metrics)


class Slicing:
    """The five SlicingFacts methods, none of which a test here may reach."""

    def proposal_state(self, state):
        raise AssertionError("proposal_state")

    def entry_ids(self, state):
        raise AssertionError("entry_ids")

    def slice_findings(self, state, slices):
        raise AssertionError("slice_findings")

    def held_behaviour(self, state):
        raise AssertionError("held_behaviour")

    def slice_behaviour(self, state, name):
        raise AssertionError("slice_behaviour")


class Fixture:
    def __init__(self, served, counts, structure, root) -> None:
        self.served = served
        self.counts = counts
        self.structure = structure
        self.root = root


def set_environment(monkeypatch, **texts: str) -> None:
    """Every configuration variable absent but those given, by field name."""
    from mu_spec.outside import ENV_NAMES

    for name in ENV_NAMES.values():
        monkeypatch.delenv(name, raising=False)
    for field, text in texts.items():
        monkeypatch.setenv(ENV_NAMES[field], text)


def make_served(tmp_path, monkeypatch, holding_p=True) -> Fixture:
    """A temporary state directory, holding project "p" unless told not to, the runtime built over it,
    and its Served."""
    from mu_spec.actions import action_handlers, bind_actions
    from mu_spec.codec import ProjectRecord
    from mu_spec.dash.assemble import build_dash_parts
    from mu_spec.dash.stamps import Stamps
    from mu_spec.outside import ENV_NAMES, load_config
    from mu_spec.registry import build_runtime
    from mu_spec.server import Served
    from mu_spec.ship.part import build_ship
    from mu_spec.store import Store

    D = tmp_path / "state"
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    config = load_config({ENV_NAMES["port"]: "9100", ENV_NAMES["state_dir"]: str(D)}, cwd)[0]
    store = Store(config)
    if holding_p:
        store.create_project(ProjectRecord.from_doc("p", dict(DOC, name="p")))
    monkeypatch.chdir(cwd)
    set_environment(monkeypatch, port="9100", state_dir=str(D))
    stamps = Stamps()
    runtime = build_runtime(ship_builder=build_ship, observer=stamps, github=FakeGitHub())
    counts = CountsRecorder({"a": 1})
    structure = CountsRecorder({"b": 2})
    served = Served(
        runtime,
        bind_actions(action_handlers(runtime, Slicing())),
        counts,
        build_dash_parts(runtime, stamps),
        structure,
    )
    return Fixture(served, counts, structure, config.root)


def argument(fn, name, args, kwargs):
    """The value a call of fn with these arguments gives its parameter name."""
    return inspect.signature(fn).bind(*args, **kwargs).arguments[name]


def discovery_path(name, **params):
    """The discovery path (S-396 TOOLS) of the named tool, each given path parameter set."""
    from mu_spec.declarations import TOOLS

    (spec,) = [t for t in TOOLS if t.name == name]
    path = "/" + spec.path.lstrip("/")
    for key, value in params.items():
        path = path.replace("{" + key + "}", value)
    return path


def J(r):
    return json.loads(r.body)


def last_log_line(root) -> dict:
    """The last change-log line as it is stored, parsed as JSON."""
    from mu_spec.codec import log_path

    lines = [line for line in log_path(root).read_bytes().split(b"\n") if line.strip()]
    return json.loads(lines[-1].decode("utf-8"))


def test_route_order(tmp_path, monkeypatch):
    from mu_spec import server
    from mu_spec.codec import MUTATION_KIND
    from mu_spec.contract import INVALID_JSON, METHOD_NOT_ALLOWED, NOT_AN_OBJECT
    from mu_spec.dash.actionroute import CLOSE
    from mu_spec.dash.progress import PROGRESS_BAD_INPUT
    from mu_spec.dash.read import REASONS
    from mu_spec.server import (
        CLOSED,
        JSON_TYPE,
        PAGE_ASSET,
        PAGE_METHOD,
        PAGE_ROUTE,
        PAGE_TYPE,
        STRUCTURE_PATH,
        Reply,
        counts_for,
        route,
    )

    fx = make_served(tmp_path, monkeypatch)
    served = fx.served
    runtime = served.runtime
    calls: list[str] = []
    answered_paths: list[str] = []
    real_answer = server.answer
    real_route_action = server.route_action
    real_find_tool = server.find_tool

    def answer(*args, **kwargs):
        calls.append("answer")
        answered_paths.append(argument(real_answer, "path", args, kwargs))
        return real_answer(*args, **kwargs)

    def route_action(*args, **kwargs):
        calls.append("route_action")
        return real_route_action(*args, **kwargs)

    def find_tool(*args, **kwargs):
        calls.append("find_tool")
        return real_find_tool(*args, **kwargs)

    monkeypatch.setattr(server, "answer", answer)
    monkeypatch.setattr(server, "route_action", route_action)
    monkeypatch.setattr(server, "find_tool", find_tool)
    tool = discovery_path("list_projects")

    def clear():
        calls.clear()
        answered_paths.clear()

    # 1. the screen read takes the raw bytes: its own bad_input refusal, no other step runs
    clear()
    r = route(served, "POST", "/dash/screen", b"not json", 0.0)
    assert r.status == 400
    assert J(r)["status"] == "refused"
    assert J(r)["reason"] == REASONS["bad_input"]
    assert "list_token" in J(r)
    assert calls == []

    # 2. the progress read takes the raw bytes: its own bad-input refusal, no other step runs
    clear()
    r = route(served, "POST", "/dash/progress", b"{}", 0.0)
    assert r.status == 400
    assert J(r) == {"state": "refused", "reason": PROGRESS_BAD_INPUT}
    assert calls == []

    # 3. the contract sees the path less its query string and every trailing '/', '/' itself kept
    clear()
    r = route(served, "GET", "/health/?x=1", b"", 0.0)
    assert r.status == 200
    assert answered_paths == ["/health"]
    clear()
    route(served, "GET", "/", b"", 0.0)
    assert answered_paths == ["/"]

    # 4. an unrouted POST is logged once as a mutation, its 'at' a JSON number, and still answered
    #    when the log fails
    clear()
    n = len(list(runtime.store.read_log()))
    r = route(served, "POST", "/health", b"{}", 0.0)
    assert r.status == 405
    assert J(r) == METHOD_NOT_ALLOWED
    log = list(runtime.store.read_log())
    assert len(log) == n + 1
    assert log[-1].kind == MUTATION_KIND
    at = last_log_line(fx.root)["at"]
    assert isinstance(at, (int, float)) and not isinstance(at, bool)

    def unwritable(*args, **kwargs):
        raise OSError("log cannot be written")

    with monkeypatch.context() as m:
        m.setattr(runtime.store, "append_log", unwritable)
        clear()
        r = route(served, "POST", "/health", b"{}", 0.0)
        assert r.status == 405
        assert J(r) == METHOD_NOT_ALLOWED

    # 5. actions are tried before tools
    clear()
    r = route(served, "GET", tool, b"", 0.0)
    assert r.status == 200
    assert calls == ["answer", "route_action", "find_tool"]

    # 6. a CLOSE from the action route is CLOSED, the one Reply of nothing
    with monkeypatch.context() as m:
        m.setattr(server, "route_action", lambda *args, **kwargs: CLOSE)
        clear()
        r = route(served, "POST", "/project/p/anything", b"{}", 0.0)
        assert r == CLOSED
        assert CLOSED == Reply(None, JSON_TYPE, b"")

    # 7. today's body parse for every other request
    clear()
    r = route(served, "POST", tool, b"[1]", 0.0)
    assert r.status == 400
    assert J(r) == NOT_AN_OBJECT
    clear()
    r = route(served, "POST", tool, b"{x", 0.0)
    assert r.status == 400
    assert J(r) == INVALID_JSON

    # 8. the page file, the committed bytes as they lie
    clear()
    r = route(served, PAGE_METHOD, PAGE_ROUTE, b"", 0.0)
    assert r.status == 200
    assert r.content_type == PAGE_TYPE
    assert r.body == runtime.assets.read(PAGE_ASSET)

    # 9. the contract is handed the structure read for /stats/structure and the counts read otherwise
    assert counts_for(served, STRUCTURE_PATH) is fx.structure
    assert counts_for(served, "/stats") is fx.counts
    assert counts_for(served, "/health") is fx.counts


def readable(sock) -> bool:
    """Whether anything, data or a close, has arrived on sock."""
    ready, _, _ = select.select([sock], [], [], 0)
    return bool(ready)


def start_serving(served):
    """A listener on 127.0.0.1 port 0, served on a daemon thread; its port."""
    from mu_spec.server import serve

    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    threading.Thread(target=serve, args=(listener, served), daemon=True).start()
    return listener.getsockname()[1]


def test_serve_threads_and_close(tmp_path, monkeypatch):
    from mu_spec import server
    from mu_spec.dash.actionroute import CLOSE, NO_MATCH
    from mu_spec.dash.stamps import canonical
    from mu_spec.writer import Outcome

    served = make_served(tmp_path, monkeypatch).served
    release = threading.Event()
    actors = []

    def route_action(runtime, bound, stamps, published, marker, method, path, body, received_at, monotonic,
                     x_actor=None):
        if path == "/project/p/hold":
            release.wait(10)
            return Outcome(200, {"ok": True})
        if path == "/project/p/close":
            return CLOSE
        if path == "/project/p/who":
            actors.append(x_actor)
            return Outcome(200, {})
        return NO_MATCH

    monkeypatch.setattr(server, "route_action", route_action)
    port = start_serving(served)
    open_input = canonical(
        {
            "project": None,
            "fallback": True,
            "view": "spine",
            "filter": None,
            "part": "whole",
            "held": None,
            "list_token": None,
        }
    )
    connections = []

    def connect():
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
        connections.append(conn)
        return conn

    try:
        # 1. two requests on one kept-alive HTTP/1.1 connection, each with a Content-Length
        c = connect()
        sockets = []
        for _ in range(2):
            c.request("GET", "/health")
            r = c.getresponse()
            assert r.status == 200
            assert r.getheader("Content-Length") is not None
            assert r.version == 11
            r.read()
            sockets.append(c.sock)
        assert sockets[0] is not None
        assert sockets[1] is sockets[0]

        # 2. a screen read answers while an action on another connection still waits
        a = connect()
        a.request("POST", "/project/p/hold", body=b"{}")
        time.sleep(0.2)
        b = connect()
        sent = time.monotonic()
        b.request("POST", "/dash/screen", body=open_input)
        rb = b.getresponse()
        body = rb.read()
        assert time.monotonic() - sent < 2.0
        assert rb.status == 200
        assert json.loads(body)["names"] == ["p"]
        assert not readable(a.sock)
        release.set()
        ra = a.getresponse()
        assert ra.status == 200
        assert json.loads(ra.read()) == {"ok": True}

        # 3. a CLOSE reaches the client as a closed connection with no status line
        d = connect()
        d.request("POST", "/project/p/close", body=b"{}")
        with pytest.raises(NO_STATUS):
            d.getresponse()

        # 4. the request's X-Actor reaches route_action in any header case, and None when absent
        for headers in ({"x-actor": "bob"}, {"X-ACTOR": "bob"}, {}):
            e = connect()
            e.request("POST", "/project/p/who", body=b"{}", headers=headers)
            re = e.getresponse()
            assert re.status == 200
            re.read()
        assert actors == ["bob", "bob", None]
    finally:
        release.set()
        for conn in connections:
            conn.close()


def test_count_routes_raw_answers_and_escapes(tmp_path, monkeypatch):
    from mu_spec import server
    from mu_spec.contract import CountsUnavailable
    from mu_spec.server import JSON_TYPE, STRUCTURE_PATH, Reply, outcome_reply
    from mu_spec.writer import Outcome

    fx = make_served(tmp_path, monkeypatch)
    served = fx.served
    runtime = served.runtime
    port = start_serving(served)
    auto_path = discovery_path("auto_ship", project="p")
    docs_path = discovery_path("list_projects")

    def send(method, path, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
        try:
            conn.request(method, path, body=body)
            try:
                r = conn.getresponse()
            except Exception as exc:  # noqa: BLE001 -- the exception getresponse raised is the answer
                return exc
            return r.status, r, r.read()
        finally:
            conn.close()

    def top(b):
        return list(json.loads(b).values())

    def reset():
        fx.counts.calls = 0
        fx.structure.calls = 0
        fx.counts.error = None
        fx.structure.error = None

    # 1. /stats answers from the counts read alone
    reset()
    status, _, body = send("GET", "/stats")
    assert status == 200
    assert {"a": 1} in top(body)
    assert {"b": 2} not in top(body)
    assert fx.counts.calls == 1
    assert fx.structure.calls == 0

    # 2. /stats/structure, with or without a trailing '/', answers from the structure read alone
    for path in (STRUCTURE_PATH, STRUCTURE_PATH + "/"):
        reset()
        status, _, body = send("GET", path)
        assert status == 200
        assert {"b": 2} in top(body)
        assert {"a": 1} not in top(body)
        assert fx.structure.calls == 1
        assert fx.counts.calls == 0

    # 3. a structure read that cannot answer closes only its own request
    reset()
    fx.structure.error = CountsUnavailable()
    assert isinstance(send("GET", STRUCTURE_PATH), NO_STATUS)
    status, _, body = send("GET", "/stats")
    assert status == 200
    assert {"a": 1} in top(body)

    # 4. a raw Outcome goes out as its own bytes and content type
    reset()
    raw = Outcome(200, {}, b"# T\n", "text/markdown; charset=utf-8")
    assert outcome_reply(raw) == Reply(200, "text/markdown; charset=utf-8", b"# T\n")
    with monkeypatch.context() as m:
        m.setattr(server, "dispatch", lambda *args, **kwargs: raw)
        status, r, body = send("GET", docs_path)
        assert status == 200
        assert r.getheader("Content-Type") == "text/markdown; charset=utf-8"
        assert r.getheader("Content-Length") == str(len(b"# T\n"))
        assert body == b"# T\n"

    # 5. a JSON Outcome goes out as JSON
    reset()
    with monkeypatch.context() as m:
        m.setattr(server, "dispatch", lambda *args, **kwargs: Outcome(200, {"x": 1}))
        status, r, body = send("GET", docs_path)
        assert r.getheader("Content-Type") == JSON_TYPE
        assert json.loads(body) == {"x": 1}

    def disk(*args, **kwargs):
        raise OSError("disk")

    # 6. an exception escaping an action closes the connection and records nothing
    reset()
    n = len(list(runtime.store.read_log()))
    with monkeypatch.context() as m:
        m.setattr(server, "route_action", disk)
        assert isinstance(send("POST", "/project/p/set-labels", b"{}"), NO_STATUS)
    assert len(list(runtime.store.read_log())) == n

    # 7. an exception escaping a tool's dispatch closes the connection and records nothing
    reset()
    with monkeypatch.context() as m:
        m.setattr(server, "dispatch", disk)
        assert isinstance(send("POST", auto_path, b"{}"), NO_STATUS)
    assert len(list(runtime.store.read_log())) == n

    # 8. the server goes on serving
    reset()
    status, _, _ = send("GET", "/health")
    assert status == 200


def values_under(value, key):
    """Every value under a key named key anywhere in the JSON value."""
    found = []
    if isinstance(value, dict):
        for k, v in value.items():
            if k == key:
                found.append(v)
            found.extend(values_under(v, key))
    elif isinstance(value, list):
        for v in value:
            found.extend(values_under(v, key))
    return found


def string_values(value):
    """Every string value anywhere in the JSON value."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for v in value.values() for s in string_values(v)]
    if isinstance(value, list):
        return [s for v in value for s in string_values(v)]
    return []


def test_path_decoding_and_router_log(tmp_path, monkeypatch):
    import re

    from mu_spec import server
    from mu_spec.codec import MUTATION_KIND, encode_log_line
    from mu_spec.contract import NOT_FOUND
    from mu_spec.declarations import TOOLS
    from mu_spec.server import route

    fx = make_served(tmp_path, monkeypatch, holding_p=False)
    served = fx.served
    runtime = served.runtime

    # the initiate request, and "p" created citing it, both through route
    r = route(served, "POST", discovery_path("post_request"),
              json.dumps({"type": "initiate", "title": "start p", "actor": "a"}).encode("utf-8"), 0.0)
    assert "message_id" in J(r), f"fixture: post_request answered no 'message_id': {r.status} {r.body!r}"
    rid = J(r)["message_id"]
    r = route(served, "POST", discovery_path("create_project"),
              json.dumps({"project": "p", "in_response_to": rid, "actor": "a"}).encode("utf-8"), 0.0)
    assert r.status is not None and 200 <= r.status < 300, f"fixture: create_project: {r.status} {r.body!r}"

    dispatched: list[tuple[str, object]] = []
    answered_paths: list[str] = []
    real_dispatch = server.dispatch
    real_answer = server.answer

    def dispatch(*args, **kwargs):
        dispatched.append(
            (argument(real_dispatch, "name", args, kwargs), argument(real_dispatch, "args", args, kwargs))
        )
        return real_dispatch(*args, **kwargs)

    def answer(*args, **kwargs):
        answered_paths.append(argument(real_answer, "path", args, kwargs))
        return real_answer(*args, **kwargs)

    monkeypatch.setattr(server, "dispatch", dispatch)
    monkeypatch.setattr(server, "answer", answer)

    doc_path = discovery_path("get_doc")
    (P,) = re.findall(r"\{(\w+)\}", doc_path)

    def docs(name):
        # the name as written, never escaped here
        return doc_path.replace("{" + P + "}", name)

    def muts():
        return [rec for rec in runtime.store.read_log() if rec.kind == MUTATION_KIND]

    def line(rec):
        return json.loads(encode_log_line(rec))

    # 1. get_doc's name arrives percent-decoded exactly once; a decoded '/' is not found
    dispatched.clear()
    route(served, "GET", docs("a%20b"), b"", 0.0)
    assert [args[P] for tool, args in dispatched] == ["a b"]
    dispatched.clear()
    route(served, "GET", docs("a%2520b"), b"", 0.0)
    assert [args[P] for tool, args in dispatched] == ["a%20b"]
    dispatched.clear()
    r = route(served, "GET", docs("a%2Fb"), b"", 0.0)
    assert r.status == 404
    assert J(r) == NOT_FOUND
    assert dispatched == []

    # 2. the query is dropped and every trailing '/' stripped before the contract sees the path
    answered_paths.clear()
    r = route(served, "GET", "/stats//?q=1", b"", 0.0)
    assert r.status == 200
    assert answered_paths == ["/stats"]

    # 3. each POST read tool leaves exactly one mutation line, the router's, whatever its status
    from mu_spec.calllog import ROUTER_LOGGED_TOOLS

    for t in ROUTER_LOGGED_TOOLS:
        (spec,) = [s for s in TOOLS if s.name == t]
        assert spec.method == "POST"
        m = len(muts())
        r = route(served, "POST", discovery_path(t, project="p"), b'{"actor": "a"}', 0.0)
        after = muts()
        assert len(after) == m + 1, t
        new = line(after[-1])
        assert "a" in values_under(new, "actor")
        assert r.status in values_under(new, "status")
        assert t in string_values(new)

    # 4. a write tool's POST is logged by its writer alone; dispatch gets a CallArgs, the body apart
    #    from the path, with no route or path of its own
    from mu_spec.keys import CallArgs

    sa = discovery_path("submit_amendment", project="p")
    sent = {"actor": "a", "entries": []}
    m = len(muts())
    dispatched.clear()
    route(served, "POST", sa + "/", json.dumps(sent).encode("utf-8"), 0.0)
    assert len(muts()) == m + 1
    ((tool, args),) = dispatched
    assert tool == "submit_amendment"
    assert isinstance(args, CallArgs)
    assert args.sent == sent
    assert args["project"] == "p"
    assert not hasattr(args, "route")
    assert not hasattr(args, "path")

    # 5. a write's dry run, admitted or refused, leaves exactly one mutation line through the real router
    dry = {"actor": "a", "in_response_to": rid, "dry_run": True}
    for entries, admitted in (([{"layer": "I", "title": "x"}], True), ([], False)):
        m = len(muts())
        r = route(served, "POST", sa, json.dumps(dict(dry, entries=entries)).encode("utf-8"), 0.0)
        if admitted:
            assert r.status is not None and 200 <= r.status < 300, f"fixture: dry run: {r.status} {r.body!r}"
            assert J(r).get("admitted") is True, f"fixture: dry run not admitted: {r.body!r}"
        else:
            assert J(r).get("admitted") is not True
        after = muts()
        assert len(after) == m + 1, entries
        strings = string_values(line(after[-1]))
        assert "submit_amendment" in strings
        assert sa in strings

    # 6. an unrouted POST leaves one mutation line with its 404
    m = len(muts())
    r = route(served, "POST", "/nowhere", b"{}", 0.0)
    assert r.status == 404
    after = muts()
    assert len(after) == m + 1
    assert 404 in values_under(line(after[-1]), "status")
