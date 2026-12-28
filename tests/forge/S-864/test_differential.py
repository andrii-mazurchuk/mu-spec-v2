"""S-868: tests.acceptance.differential, the harness that starts both units in turn and compares them.

Both installs are fake install roots whose mu_spec/main.py serves /health, a GET /tools discovery
read from a file beside it, a clock route and an echo of every other request, on MU_SPEC_PORT.
Modules under test are imported inside each test, so a module not yet written fails only the tests
that use it.
"""

import inspect
import json
import os
import shutil
import socket
import textwrap
import time

import pytest

_MAIN = """\
import json, os, sys, time
from http.server import BaseHTTPRequestHandler, HTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
PORT = int(os.environ['MU_SPEC_PORT'])

class Handler(BaseHTTPRequestHandler):
    def _answer(self, status, payload):
        data = payload if isinstance(payload, bytes) else json.dumps(payload).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _handle(self):
        length = int(self.headers.get('Content-Length') or 0)
        raw = self.rfile.read(length) if length else b''
        if self.path == '/health':
            return self._answer(200, {'ok': True})
        if self.path == '/tools' and self.command == 'GET':
            with open(os.path.join(HERE, 'tools.json'), 'rb') as f:
                return self._answer(200, f.read())
        if self.path == '/clock':
            now = time.time()
            return self._answer(200, {'at': now, 'nested': [{'computed_at': now}], 'stored': {'at': 1000.5}})
        if self.path == '/plain':
            return self._answer(200, b'not json at all')
        body = json.loads(raw.decode('utf-8')) if raw else None
        return self._answer(200, {
            'method': self.command,
            'path': self.path,
            'body': body,
            'port': PORT,
            'seed': os.environ.get('PYTHONHASHSEED'),
        })

    do_GET = _handle
    do_POST = _handle
    do_PUT = _handle
    do_DELETE = _handle

    def log_message(self, *args):
        pass

HTTPServer(('127.0.0.1', PORT), Handler).serve_forever()
"""

_TOOLS = {
    "tools": [
        {"name": "list_projects", "method": "GET", "path": "/projects"},
        {"name": "create_project", "method": "POST", "path": "/projects"},
        {"name": "add_entry", "method": "POST", "path": "/projects/{project}/entries"},
        {"name": "get_entry", "method": "GET", "path": "/projects/{project}/entries/{id}"},
    ]
}


def _install(root, tools=_TOOLS, program=_MAIN):
    (root / "mu_spec").mkdir(parents=True)
    (root / "mu_spec" / "__init__.py").write_text("")
    main = "if __name__ == '__main__':\n" + textwrap.indent(program, "    ")
    (root / "mu_spec" / "main.py").write_text(main)
    (root / "mu_spec" / "tools.json").write_bytes(json.dumps(tools).encode("utf-8"))
    return str(root)


def _inputs(tmp_path, running=None, rebuilt=None):
    from tests.acceptance.conftest import AcceptanceInputs

    pristine = tmp_path / "pristine" / "projects"
    (pristine / "alpha").mkdir(parents=True)
    (pristine / "alpha" / "project.json").write_bytes(b'{"name": "alpha"}')
    staged = tmp_path / "staged"
    shutil.copytree(pristine, staged / "projects")
    prompts = tmp_path / "prompts"
    prompts.mkdir()
    (prompts / "default.md").write_bytes(b"prompt")
    running = running or _install(tmp_path / "running_install")
    rebuilt = rebuilt or _install(tmp_path / "rebuilt_install")
    return AcceptanceInputs(
        running_install=running,
        rebuilt_install=rebuilt,
        pristine_projects=str(pristine),
        staged_store=str(staged),
        pristine_prompts=str(prompts),
    )


def _check_root(tmp_path):
    root = tmp_path / "check"
    root.mkdir()
    return str(root)


def _refuses(port):
    try:
        socket.create_connection(("127.0.0.1", port), timeout=5.0).close()
    except ConnectionRefusedError:
        return True
    except OSError:
        return False
    return False


def _record_starts(monkeypatch):
    """Wrap start_on, in the runner and in the module under test, to record every Started."""
    import startcheck.runner as runner
    from tests.acceptance import differential

    real = runner.start_on
    starts = []

    def recording(*args, **kwargs):
        for earlier in starts:
            assert not runner.alive(earlier), "a unit was still alive when the next one started"
        started = real(*args, **kwargs)
        starts.append(started)
        return started

    monkeypatch.setattr(runner, "start_on", recording)
    if hasattr(differential, "start_on"):
        monkeypatch.setattr(differential, "start_on", recording)
    return starts


def _record_ports(monkeypatch):
    import startcheck.runner as runner
    from tests.acceptance import differential

    real = runner.free_port
    ports = []

    def recording():
        port = real()
        ports.append(port)
        return port

    monkeypatch.setattr(runner, "free_port", recording)
    if hasattr(differential, "free_port"):
        monkeypatch.setattr(differential, "free_port", recording)
    return ports


def _echo(answer):
    assert answer.status == 200, answer
    return json.loads(answer.body.decode("utf-8"))


def test_constants():
    """S-868#5: the differential order is running then rebuilt, on an all-healthy variant."""
    from tests.acceptance import differential

    assert differential.LABELS == ("running", "rebuilt")
    assert differential.START_VARIANT == "hhhhhh"
    assert differential.CLOCK_KEYS == ("at", "computed_at")


def test_failing_sequence_leaves_no_unit_alive(tmp_path, monkeypatch):
    """S-868#1: an AssertionError inside unit_session still stops the unit; its port refuses."""
    import startcheck.runner as runner
    from tests.acceptance import differential

    starts = _record_starts(monkeypatch)
    inputs = _inputs(tmp_path)
    seen = []
    with pytest.raises(AssertionError, match="planted failure"):
        with differential.unit_session(inputs, "running", _check_root(tmp_path)) as unit:
            seen.append(unit.port)
            assert _echo(unit.request("GET", "/echo"))["port"] == unit.port
            assert False, "planted failure"
    assert len(starts) == 1
    assert not runner.alive(starts[0])
    assert seen and _refuses(seen[0])


def test_failing_sequence_in_differential_stops_unit(tmp_path, monkeypatch):
    """S-868#1: a sequence failing inside differential leaves no unit alive and its port refusing."""
    import startcheck.runner as runner
    from tests.acceptance import differential

    starts = _record_starts(monkeypatch)
    inputs = _inputs(tmp_path)
    ports = []

    def sequence(unit):
        ports.append(unit.port)
        assert False, "planted failure"

    with pytest.raises(AssertionError, match="planted failure"):
        differential.differential(inputs, _check_root(tmp_path), sequence)
    assert starts and all(not runner.alive(s) for s in starts)
    assert ports and all(_refuses(p) for p in ports)


def test_successful_session_also_stops(tmp_path, monkeypatch):
    """S-868#1: after a session that succeeds, the unit is stopped too."""
    import startcheck.runner as runner
    from tests.acceptance import differential

    starts = _record_starts(monkeypatch)
    inputs = _inputs(tmp_path)
    with differential.unit_session(inputs, "rebuilt", _check_root(tmp_path)) as unit:
        port = unit.port
        assert runner.alive(starts[0])
    assert not runner.alive(starts[0])
    assert _refuses(port)


def test_start_not_listening_fails_naming_label_and_outcome(tmp_path):
    """S-868#1: a start whose outcome is not 'listening' fails the test (pytest.fail, never a skip)."""
    from tests.acceptance import differential

    broken = _install(tmp_path / "broken", program="import sys\nsys.exit(3)\n")
    inputs = _inputs(tmp_path, running=broken)
    with pytest.raises(pytest.fail.Exception) as info:
        with differential.unit_session(inputs, "running", _check_root(tmp_path)):
            pass
    text = str(info.value)
    assert "running" in text
    assert "exited" in text


def test_tool_name_is_positional_only():
    """S-868#2: Unit.tool takes name positional-only, so an input called name passes through."""
    from tests.acceptance import differential

    params = list(inspect.signature(differential.Unit.tool).parameters.values())
    named = [p for p in params if p.name != "self"]
    assert named[0].kind is inspect.Parameter.POSITIONAL_ONLY
    assert any(p.kind is inspect.Parameter.VAR_KEYWORD for p in named)


def test_tool_fills_path_and_sends_body(tmp_path):
    """S-868#2: Unit.tool places project as discovery gives it and sends name in the body."""
    from tests.acceptance import differential

    inputs = _inputs(tmp_path)
    with differential.unit_session(inputs, "running", _check_root(tmp_path)) as unit:
        # create_project's route holds no {project}: every input travels in the body
        created = _echo(unit.tool("create_project", project="p", name="n", in_response_to="m-1"))
        # add_entry's route holds {project}: it goes in the path, the rest in the body
        added = _echo(unit.tool("add_entry", project="p q", name="n", in_response_to="m-2"))
        # get_entry's route holds every input: no body is sent
        got = _echo(unit.tool("get_entry", project="p", id="e/1"))
    assert created["method"] == "POST"
    assert created["path"] == "/projects"
    assert created["body"] == {"project": "p", "name": "n", "in_response_to": "m-1"}
    assert added["method"] == "POST"
    assert added["path"] == "/projects/p%20q/entries"
    assert added["body"] == {"name": "n", "in_response_to": "m-2"}
    assert got["method"] == "GET"
    assert got["path"] == "/projects/p/entries/e%2F1"
    assert got["body"] is None


def test_request_is_one_raw_call(tmp_path):
    """S-868#2: Unit.request sends method, path and JSON body as given."""
    from tests.acceptance import differential

    inputs = _inputs(tmp_path)
    with differential.unit_session(inputs, "running", _check_root(tmp_path)) as unit:
        sent = _echo(unit.request("POST", "/actions/ratify", {"name": "x", "n": 2}))
        bare = _echo(unit.request("GET", "/projects/alpha"))
    assert sent["method"] == "POST" and sent["path"] == "/actions/ratify"
    assert sent["body"] == {"name": "x", "n": 2}
    assert bare["method"] == "GET" and bare["path"] == "/projects/alpha" and bare["body"] is None


def _json(payload):
    from tests.acceptance.differential import Answer

    return Answer(200, json.dumps(payload).encode("utf-8"))


def test_masked_clock_rule():
    """S-868#3: stamps at or after since mask to equal markers; earlier stamps are kept."""
    from tests.acceptance.differential import masked

    since_a, since_b = 1_700_000_000.25, 1_700_000_500.75
    assert masked(_json({"at": since_a + 1}), since_a) == masked(_json({"at": since_b + 1}), since_b)
    assert masked(_json({"at": since_a + 1}), since_a) == masked(_json({"at": since_b + 7.5}), since_b)
    assert masked(_json({"computed_at": since_a + 1}), since_a) == masked(
        _json({"computed_at": since_b + 3}), since_b
    )
    assert masked(_json({"at": since_a}), since_a) == masked(_json({"at": since_b}), since_b)
    # a stamp from before the start is a stored value: kept as it lies
    kept = masked(_json({"at": since_a - 1}), since_a)
    assert kept == {"at": since_a - 1}
    assert masked(_json({"at": since_a - 1}), since_a) != masked(_json({"at": since_a - 2}), since_a)
    # a number under another key is never masked
    assert masked(_json({"count": since_a + 1}), since_a) == {"count": since_a + 1}
    # nested members are masked too
    assert masked(_json({"x": [{"at": since_a + 1}]}), since_a) == masked(
        _json({"x": [{"at": since_b + 2}]}), since_b
    )


def test_same_applies_clock_rule_and_compares_bytes():
    """S-868#3: same agrees on fresh stamps but reports a changed stored stamp, status or bytes."""
    from tests.acceptance.differential import Answer, same

    since_a, since_b = 1_700_000_000.0, 1_700_000_900.0
    fresh = ([_json({"at": since_a + 1, "computed_at": since_a + 2})],
             [_json({"at": since_b + 4, "computed_at": since_b + 9})])
    assert same(fresh[0], fresh[1], since_a, since_b) == []
    stored = ([_json({"at": since_a - 10})], [_json({"at": since_a - 11})])
    assert len(same(stored[0], stored[1], since_a, since_b)) == 1
    status = ([Answer(200, b"{}")], [Answer(404, b"{}")])
    assert len(same(status[0], status[1], since_a, since_b)) == 1
    raw = ([Answer(200, b"abc"), Answer(200, b"same")], [Answer(200, b"abd"), Answer(200, b"same")])
    assert len(same(raw[0], raw[1], since_a, since_b)) == 1
    assert same([Answer(200, b"abc")], [Answer(200, b"abc")], since_a, since_b) == []
    assert same([Answer(0, b"")], [Answer(0, b"")], since_a, since_b) == []


def test_differential_clock_answers_agree(tmp_path):
    """S-868#3: live clock stamps from both units compare equal under each unit's own since."""
    from tests.acceptance import differential

    inputs = _inputs(tmp_path)
    sinces = {}

    def sequence(unit):
        sinces[unit.label] = unit.since
        return [unit.request("GET", "/clock")]

    before = time.time()
    running, rebuilt = differential.differential(inputs, _check_root(tmp_path), sequence)
    assert before <= sinces["running"] <= sinces["rebuilt"]
    assert running[0].body != rebuilt[0].body
    assert differential.same(running, rebuilt, sinces["running"], sinces["rebuilt"]) == []
    stored = differential.masked(running[0], sinces["running"])
    assert stored["stored"] == {"at": 1000.5}


def test_differential_discovery_equal(tmp_path, monkeypatch):
    """S-868#4: GET /tools on two equal installs: same reports no difference; each unit owns its store."""
    from tests.acceptance import differential

    starts = _record_starts(monkeypatch)
    inputs = _inputs(tmp_path)
    check_root = _check_root(tmp_path)
    seen = []

    def sequence(unit):
        seen.append((unit.label, unit.store_root))
        assert os.path.isfile(os.path.join(unit.store_root, "alpha", "project.json"))
        return [unit.request("GET", "/echo"), unit.request("GET", "/tools")]

    running, rebuilt = differential.differential(inputs, check_root, sequence)
    assert len(starts) == 2
    assert [label for label, _ in seen] == ["running", "rebuilt"]
    for label, store_root in seen:
        assert os.path.normcase(os.path.abspath(store_root)) == os.path.normcase(
            os.path.abspath(os.path.join(check_root, label, "store", "projects"))
        )
    assert len(running) == 2 and len(rebuilt) == 2
    assert json.loads(running[1].body) == _TOOLS
    assert differential.same(running, rebuilt, 0.0, 0.0) == []


def test_differential_discovery_one_byte_differs(tmp_path):
    """S-868#4: a rebuilt install whose discovery differs in one byte is reported at that position only."""
    from tests.acceptance import differential

    running_install = _install(tmp_path / "running_install")
    rebuilt_install = str(tmp_path / "rebuilt_install")
    shutil.copytree(running_install, rebuilt_install)
    tools_file = os.path.join(rebuilt_install, "mu_spec", "tools.json")
    with open(tools_file, "rb") as f:
        data = f.read()
    changed = data.replace(b"list_projects", b"list_projectz", 1)
    assert len(changed) == len(data) and changed != data
    with open(tools_file, "wb") as f:
        f.write(changed)
    inputs = _inputs(tmp_path, running=running_install, rebuilt=rebuilt_install)

    def sequence(unit):
        return [unit.request("GET", "/plain"), unit.request("GET", "/tools"), unit.request("GET", "/plain")]

    running, rebuilt = differential.differential(inputs, _check_root(tmp_path), sequence)
    assert running[1].body != rebuilt[1].body
    lines = differential.same(running, rebuilt, 0.0, 0.0)
    assert len(lines) == 1


def test_never_two_alive(tmp_path, monkeypatch):
    """S-868#5: during differential, the running unit is gone before the rebuilt one starts."""
    import startcheck.runner as runner
    from tests.acceptance import differential

    starts = _record_starts(monkeypatch)
    inputs = _inputs(tmp_path)
    alive_counts = []

    def sequence(unit):
        alive_counts.append(sum(1 for s in starts if runner.alive(s)))
        return [unit.request("GET", "/tools")]

    differential.differential(inputs, _check_root(tmp_path), sequence)
    assert len(starts) == 2
    assert alive_counts == [1, 1]
    assert not any(runner.alive(s) for s in starts)


def test_ports_come_from_free_port(tmp_path, monkeypatch):
    """S-868#6: each session's Unit.port is the port free_port returned for it, and the unit answers there."""
    from startcheck.variants import HEALTHY_PORT
    from tests.acceptance import differential

    ports = _record_ports(monkeypatch)
    inputs = _inputs(tmp_path)
    seen = []

    def sequence(unit):
        seen.append(unit.port)
        return [unit.request("GET", "/echo")]

    running, rebuilt = differential.differential(inputs, _check_root(tmp_path), sequence)
    assert len(ports) == 2
    assert seen == ports
    assert HEALTHY_PORT not in seen
    assert _echo(running[0])["port"] == ports[0]
    assert _echo(rebuilt[0])["port"] == ports[1]


def test_hash_seed_is_a_launch_parameter(tmp_path):
    """S-868#6: unit_session's hash_seed reaches the unit through the launch; None gives the default 0."""
    from tests.acceptance import differential

    inputs = _inputs(tmp_path)
    (tmp_path / "check2").mkdir()
    with differential.unit_session(inputs, "running", _check_root(tmp_path), hash_seed=7) as unit:
        seeded = _echo(unit.request("GET", "/echo"))
    with differential.unit_session(inputs, "rebuilt", str(tmp_path / "check2")) as unit:
        default = _echo(unit.request("GET", "/echo"))
    assert seeded["seed"] == "7"
    assert default["seed"] == "0"
