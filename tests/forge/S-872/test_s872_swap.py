"""S-872: the swap in tests.acceptance.differential, unit_session_over and crossed.

Both installs are fake install roots whose mu_spec/main.py serves /health, a GET /tools discovery
read from a file beside it and an echo of every other request, on MU_SPEC_PORT. Modules under test
are imported inside each test, so a module not yet written fails only the tests that use it.
"""

import json
import os
import shutil
import socket
import textwrap

import pytest

_MAIN = """\
import json, os, sys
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
        body = json.loads(raw.decode('utf-8')) if raw else None
        return self._answer(200, {'method': self.command, 'path': self.path, 'body': body, 'port': PORT})

    do_GET = _handle
    do_POST = _handle

    def log_message(self, *args):
        pass

HTTPServer(('127.0.0.1', PORT), Handler).serve_forever()
"""

_TOOLS = {"tools": [{"name": "list_projects", "method": "GET", "path": "/projects"}]}

_PAYLOAD = b"\x00\xffbytes\r\nkept \xe2\x86\x92 exactly\n"


def _install(root):
    (root / "mu_spec").mkdir(parents=True)
    (root / "mu_spec" / "__init__.py").write_text("")
    main = "if __name__ == '__main__':\n" + textwrap.indent(_MAIN, "    ")
    (root / "mu_spec" / "main.py").write_text(main)
    (root / "mu_spec" / "tools.json").write_bytes(json.dumps(_TOOLS).encode("utf-8"))
    return str(root)


def _inputs(tmp_path):
    from tests.acceptance.conftest import AcceptanceInputs

    pristine = tmp_path / "pristine" / "projects"
    (pristine / "alpha").mkdir(parents=True)
    (pristine / "alpha" / "project.json").write_bytes(b'{"name": "alpha"}')
    staged = tmp_path / "staged"
    shutil.copytree(pristine, staged / "projects")
    prompts = tmp_path / "prompts"
    prompts.mkdir()
    (prompts / "default.md").write_bytes(b"prompt")
    return AcceptanceInputs(
        running_install=_install(tmp_path / "running_install"),
        rebuilt_install=_install(tmp_path / "rebuilt_install"),
        pristine_projects=str(pristine),
        staged_store=str(staged),
        pristine_prompts=str(prompts),
    )


def _dir(path):
    os.makedirs(path, exist_ok=True)
    return str(path)


def _norm(path):
    return os.path.normcase(os.path.abspath(path))


def _snapshot(root):
    """Every file under root, by relative path, with its bytes."""
    found = {}
    for here, _dirs, files in os.walk(root):
        for name in files:
            full = os.path.join(here, name)
            with open(full, "rb") as f:
                found[os.path.relpath(full, root).replace(os.sep, "/")] = f.read()
    return found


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


def _write_then_store(tmp_path, inputs):
    """One unit_session that drops alpha and writes a payload file; returns its (kept) store_root."""
    from tests.acceptance import differential

    with differential.unit_session(inputs, "running", _dir(tmp_path / "writer")) as unit:
        store_root = unit.store_root
        shutil.rmtree(os.path.join(store_root, "alpha"))
        os.makedirs(os.path.join(store_root, "beta"))
        with open(os.path.join(store_root, "beta", "log.bin"), "wb") as f:
            f.write(_PAYLOAD)
    return store_root


def test_over_opens_the_written_store_as_it_lies(tmp_path, monkeypatch):
    """S-872#1: a file written under one session's store_root is in the next session's, byte for byte."""
    import startcheck.runner as runner
    from tests.acceptance import differential

    inputs = _inputs(tmp_path)
    source = _write_then_store(tmp_path, inputs)
    # stopping a session never deletes its store
    assert _snapshot(source) == {"beta/log.bin": _PAYLOAD}

    starts = _record_starts(monkeypatch)
    check_root = _dir(tmp_path / "reader")
    with differential.unit_session_over(inputs, "rebuilt", check_root, source) as unit:
        assert len(starts) == 1 and runner.alive(starts[0])
        assert _norm(unit.store_root) == _norm(os.path.join(check_root, "rebuilt", "store", "projects"))
        assert _norm(unit.store_root) != _norm(source)
        # the whole of store_from, and nothing of the pristine restore (alpha was removed by the writer)
        assert _snapshot(unit.store_root) == {"beta/log.bin": _PAYLOAD}
        assert unit.label == "rebuilt"
        assert _echo(unit.request("GET", "/echo"))["port"] == unit.port
    assert not runner.alive(starts[0])
    # store_from left untouched, and the reader's own copy still readable after its session
    assert _snapshot(source) == {"beta/log.bin": _PAYLOAD}
    assert _snapshot(os.path.join(check_root, "rebuilt", "store", "projects")) == {"beta/log.bin": _PAYLOAD}


def test_over_refuses_a_missing_store_from(tmp_path, monkeypatch):
    """S-872#2: store_from naming a missing folder raises ValueError and starts nothing."""
    from tests.acceptance import differential

    inputs = _inputs(tmp_path)
    starts = _record_starts(monkeypatch)
    ports = _record_ports(monkeypatch)
    check_root = _dir(tmp_path / "check")
    missing = str(tmp_path / "nowhere" / "projects")
    with pytest.raises(ValueError):
        with differential.unit_session_over(inputs, "running", check_root, missing):
            pytest.fail("the session body ran for a missing store_from")
    assert starts == [] and ports == []
    # nothing restored either
    assert not os.path.exists(os.path.join(check_root, "running", "store"))


def test_over_refuses_a_file_store_from(tmp_path, monkeypatch):
    """S-872#2: store_from that is a file, not a directory, raises ValueError and starts nothing."""
    from tests.acceptance import differential

    inputs = _inputs(tmp_path)
    starts = _record_starts(monkeypatch)
    check_root = _dir(tmp_path / "check")
    a_file = tmp_path / "a_file"
    a_file.write_bytes(b"x")
    with pytest.raises(ValueError):
        with differential.unit_session_over(inputs, "running", check_root, str(a_file)):
            pytest.fail("the session body ran for a file store_from")
    assert starts == []
    assert not os.path.exists(os.path.join(check_root, "running", "store"))


def test_over_refuses_a_store_from_under_its_own_label(tmp_path, monkeypatch):
    """S-872#2: store_from under the session's own <check_root>/<label> raises ValueError, starts nothing."""
    from tests.acceptance import differential

    inputs = _inputs(tmp_path)
    starts = _record_starts(monkeypatch)
    ports = _record_ports(monkeypatch)
    check_root = _dir(tmp_path / "check")
    inside = os.path.join(check_root, "rebuilt", "elsewhere", "projects")
    os.makedirs(os.path.join(inside, "gamma"))
    with open(os.path.join(inside, "gamma", "f.bin"), "wb") as f:
        f.write(_PAYLOAD)
    with pytest.raises(ValueError):
        with differential.unit_session_over(inputs, "rebuilt", check_root, inside):
            pytest.fail("the session body ran for a store_from under its own label")
    assert starts == [] and ports == []
    # refused before anything was restored: the folder is as it was
    assert _snapshot(inside) == {"gamma/f.bin": _PAYLOAD}


def test_over_accepts_a_store_from_under_the_other_label(tmp_path, monkeypatch):
    """S-872#2: only the session's own <check_root>/<label> is refused; the other label's folder is a valid source."""
    from tests.acceptance import differential

    inputs = _inputs(tmp_path)
    check_root = _dir(tmp_path / "check")
    other = os.path.join(check_root, "running", "elsewhere", "projects")
    os.makedirs(os.path.join(other, "gamma"))
    with open(os.path.join(other, "gamma", "f.bin"), "wb") as f:
        f.write(_PAYLOAD)
    with differential.unit_session_over(inputs, "rebuilt", check_root, other) as unit:
        assert _snapshot(unit.store_root) == {"gamma/f.bin": _PAYLOAD}


_ORDER = [("running", "running"), ("running", "rebuilt"), ("rebuilt", "running"), ("rebuilt", "rebuilt")]


def test_crossed_calls_and_keys(tmp_path, monkeypatch):
    """S-872#3: crossed writes twice, reads four times in order, each reader over its writer's store."""
    from tests.acceptance import differential

    starts = _record_starts(monkeypatch)
    inputs = _inputs(tmp_path)
    check_root = _dir(tmp_path / "check")
    writes = []
    reads = []

    def write(unit):
        marker = ("written by " + unit.label).encode("utf-8") + _PAYLOAD
        with open(os.path.join(unit.store_root, "alpha", "marker.bin"), "wb") as f:
            f.write(marker)
        writes.append({"label": unit.label, "store_root": unit.store_root, "since": unit.since,
                       "files": _snapshot(unit.store_root)})
        return "ignored"

    def read(unit):
        answers = [unit.request("GET", "/tools")]
        reads.append({"label": unit.label, "store_root": unit.store_root, "since": unit.since,
                      "files": _snapshot(unit.store_root), "answers": answers})
        return answers

    result = differential.crossed(inputs, check_root, write, read)

    assert [w["label"] for w in writes] == ["running", "rebuilt"]
    assert [r["label"] for r in reads] == ["running", "rebuilt", "running", "rebuilt"]
    assert list(result.keys()) == _ORDER
    assert len(starts) == 6
    for w in writes:
        assert _norm(w["store_root"]) == _norm(
            os.path.join(check_root, "w-" + w["label"], w["label"], "store", "projects"))
        assert w["files"]["alpha/marker.bin"] == ("written by " + w["label"]).encode("utf-8") + _PAYLOAD
    for index, (writer, reader) in enumerate(_ORDER):
        r = reads[index]
        w = writes[0 if writer == "running" else 1]
        assert _norm(r["store_root"]) == _norm(
            os.path.join(check_root, writer + "-to-" + reader, reader, "store", "projects"))
        # the reader's projects folder is its writer's, not a pristine restore
        assert r["files"] == w["files"]
        got = result[(writer, reader)]
        assert isinstance(got, differential.Read)
        assert got.since == r["since"]
        assert got.answers == r["answers"]
        # stamps written in the writer session are earlier than the reader's since
        assert w["since"] < got.since
    # writer stores outlive their sessions
    for w in writes:
        assert _snapshot(w["store_root"]) == w["files"]
    for writer in ("running", "rebuilt"):
        other = "rebuilt" if writer == "running" else "running"
        a, b = result[(writer, writer)], result[(writer, other)]
        assert differential.same(a.answers, b.answers, a.since, b.since) == []


def test_crossed_failing_read_leaves_no_unit_alive(tmp_path, monkeypatch):
    """S-872#4: a read raising AssertionError inside crossed leaves no unit alive and its port refusing."""
    import startcheck.runner as runner
    from tests.acceptance import differential

    starts = _record_starts(monkeypatch)
    inputs = _inputs(tmp_path)
    ports = []

    def write(unit):
        ports.append(unit.port)

    def read(unit):
        ports.append(unit.port)
        assert False, "planted failure"

    with pytest.raises(AssertionError, match="planted failure"):
        differential.crossed(inputs, _dir(tmp_path / "check"), write, read)
    assert len(starts) == 2
    assert not any(runner.alive(s) for s in starts)
    assert len(ports) == 2 and all(_refuses(p) for p in ports)


def test_crossed_never_two_alive(tmp_path, monkeypatch):
    """S-872#4: during crossed exactly one Started process is alive in each call, none after."""
    import startcheck.runner as runner
    from tests.acceptance import differential

    starts = _record_starts(monkeypatch)
    inputs = _inputs(tmp_path)
    counts = []

    def write(unit):
        counts.append(sum(1 for s in starts if runner.alive(s)))

    def read(unit):
        counts.append(sum(1 for s in starts if runner.alive(s)))
        return [unit.request("GET", "/tools")]

    differential.crossed(inputs, _dir(tmp_path / "check"), write, read)
    assert len(starts) == 6
    assert counts == [1, 1, 1, 1, 1, 1]
    assert not any(runner.alive(s) for s in starts)


def test_over_port_comes_from_free_port(tmp_path, monkeypatch):
    """S-872#5: each unit_session_over Unit.port equals the port free_port returned for it."""
    from startcheck.variants import HEALTHY_PORT
    from tests.acceptance import differential

    inputs = _inputs(tmp_path)
    source = _write_then_store(tmp_path, inputs)
    ports = _record_ports(monkeypatch)
    seen = []
    for label in ("running", "rebuilt"):
        with differential.unit_session_over(inputs, label, _dir(tmp_path / ("over-" + label)), source) as unit:
            seen.append(unit.port)
            assert _echo(unit.request("GET", "/echo"))["port"] == unit.port
    assert len(ports) == 2
    assert seen == ports
    assert HEALTHY_PORT not in seen


def test_crossed_reader_ports_come_from_free_port(tmp_path, monkeypatch):
    """S-872#5: inside crossed, each reader's Unit.port is the port free_port returned for its session."""
    from tests.acceptance import differential

    ports = _record_ports(monkeypatch)
    inputs = _inputs(tmp_path)
    write_ports = []
    read_ports = []

    def write(unit):
        write_ports.append(unit.port)

    def read(unit):
        read_ports.append(unit.port)
        assert _echo(unit.request("GET", "/echo"))["port"] == unit.port
        return []

    differential.crossed(inputs, _dir(tmp_path / "check"), write, read)
    assert len(ports) == 6
    assert write_ports == [ports[0], ports[3]]
    assert read_ports == [ports[1], ports[2], ports[4], ports[5]]
