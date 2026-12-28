"""S-867: the free-port start in startcheck.runner, free_port and start_on.

Modules under test are imported inside each test, so a module not yet written fails only the
tests that use it.
"""

import json
import os
import socket
import sys
import textwrap
import urllib.request

import pytest

_FAKE_PREAMBLE = """\
import json, os, sys, time
with open({dump!r}, 'w') as f:
    f.write(json.dumps({{'env': dict(os.environ)}}))
"""

_SERVE = """\
from http.server import BaseHTTPRequestHandler, HTTPServer

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200 if self.path == '/health' else 404)
        self.send_header('Content-Length', '0')
        self.end_headers()

    def log_message(self, *args):
        pass

HTTPServer(('127.0.0.1', int(os.environ['MU_SPEC_PORT'])), Handler).serve_forever()
"""


def _fake_install(root, program):
    """A fake install root: mu_spec/__init__.py (empty), and mu_spec/main.py running program
    under `if __name__ == '__main__':`."""
    (root / "mu_spec").mkdir(parents=True)
    (root / "mu_spec" / "__init__.py").write_text("")
    main = "if __name__ == '__main__':\n" + textwrap.indent(program, "    ")
    (root / "mu_spec" / "main.py").write_text(main)
    return root


def _serve_install(tmp_path, dump):
    return _fake_install(tmp_path / "serve", _FAKE_PREAMBLE.format(dump=str(dump)) + _SERVE)


def _pristine(tmp_path):
    """Small pristine store and prompts folders, and an empty check root."""
    ps = tmp_path / "ps"
    (ps / "projects" / "a").mkdir(parents=True)
    (ps / "projects" / "a" / "x.json").write_bytes(b"{}")
    pp = tmp_path / "pp"
    pp.mkdir()
    (pp / "default.md").write_bytes(b"d")
    root = tmp_path / "check"
    root.mkdir()
    return str(root), str(ps), str(pp)


# The LC_CTYPE values PEP 538 locale coercion adds under the C or POSIX locale (as on Linux).
_COERCED_LC_CTYPE = ("C.UTF-8", "C.utf8", "UTF-8")


def _env_of(env, expected):
    """A started program's environment less Windows' per-drive '=' names and, when expected holds
    no LC_CTYPE, a coerced LC_CTYPE (the host-added names the runner's own tests excuse)."""
    return {
        k: v
        for k, v in env.items()
        if not k.startswith("=")
        and not (k == "LC_CTYPE" and "LC_CTYPE" not in expected and v in _COERCED_LC_CTYPE)
    }


@pytest.fixture
def launched():
    """go(cmd, variant, root, own, port) starts a unit through start_on and records it; teardown
    stops every recorded unit still alive."""
    from startcheck.runner import alive, start_on, stop

    started = []

    def go(cmd, variant, root, own, port, launcher=None):
        s = start_on(cmd, variant, root, own, port, launcher)
        started.append(s)
        return s

    yield go
    for s in started:
        if s.outcome == "listening" and alive(s):
            stop(s)


def test_free_port_is_free():
    """S-867#1: free_port returns an int in FREE_PORT_RANGE that the test can bind at once."""
    from startcheck.runner import FREE_PORT_RANGE, REACH_HOST, free_port

    assert FREE_PORT_RANGE == (1, 65535)
    for _ in range(3):
        p = free_port()
        assert type(p) is int, p
        assert FREE_PORT_RANGE[0] <= p <= FREE_PORT_RANGE[1], p
        # A port still held by free_port's socket refuses this bind (no SO_REUSEADDR is set).
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.bind((REACH_HOST, p))
            listener.listen()


def test_start_on_listens_at_given_port(tmp_path, launched):
    """S-867#2: a serving fake started by start_on under 'hhhhhh' at free_port() is listening there."""
    from startcheck.runner import UnitCommand, alive, free_port, restore, stop

    dump = tmp_path / "dump.json"
    serve = _serve_install(tmp_path, dump)
    root, ps, pp = _pristine(tmp_path)
    restore(root, ps, pp)
    p = free_port()
    assert p != 19406
    s = launched(UnitCommand("rebuilt", str(serve)), "hhhhhh", root, os.environ, p)
    assert s.outcome == "listening", (s.outcome, s.stderr)
    assert s.port == p
    assert s.exit_code is None
    assert s.prepared is None
    assert alive(s)
    with urllib.request.urlopen(f"http://127.0.0.1:{p}/health", timeout=5) as r:
        assert r.status == 200
    stop(s)
    assert not alive(s)


def test_start_on_refuses_bad_variant_or_port(tmp_path, launched):
    """S-867#3: a non-'h' port code, or a port 0, 65536 or True, raises ValueError and starts nothing."""
    from startcheck.runner import RunnerError, UnitCommand, free_port, restore

    dump = tmp_path / "dump.json"
    serve = _serve_install(tmp_path, dump)
    root, ps, pp = _pristine(tmp_path)
    cmd = UnitCommand("rebuilt", str(serve))

    cases = [("hhmhhh", free_port()), ("hhxhhh", free_port())]
    cases += [("hhhhhh", bad) for bad in (0, 65536, True, "5")]
    for variant, port in cases:
        restore(root, ps, pp)
        with pytest.raises(ValueError) as caught:
            launched(cmd, variant, root, os.environ, port)
        assert not isinstance(caught.value, RunnerError), (variant, port)
        assert not dump.exists(), (variant, port)

    # Raised before anything else: even with the port taken, a bad variant is a ValueError.
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        taken = listener.getsockname()[1]
        restore(root, ps, pp)
        with pytest.raises(ValueError) as caught:
            launched(cmd, "hhmhhh", root, os.environ, taken)
        assert not isinstance(caught.value, RunnerError)
    assert not dump.exists()


def test_start_on_environment(tmp_path, monkeypatch, launched):
    """S-867#4: the unit's environment is start_env(...) with MU_SPEC_PORT str(p), nothing else."""
    from startcheck.runner import UnitCommand, free_port, restore, start_env, stop

    dump = tmp_path / "dump.json"
    serve = _serve_install(tmp_path, dump)
    root, ps, pp = _pristine(tmp_path)
    monkeypatch.setenv("X_STRAY", "1")
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    own = os.environ

    for seed in (None, 7):
        cmd = UnitCommand("rebuilt", str(serve), seed)
        restore(root, ps, pp)
        if dump.exists():
            dump.unlink()
        p = free_port()
        s = launched(cmd, "hhhhhh", root, own, p)
        assert s.outcome == "listening", (s.outcome, s.stderr)
        base = start_env(cmd, "hhhhhh", root, own)
        assert "MU_SPEC_PORT" in base
        expected = dict(base)
        expected["MU_SPEC_PORT"] = str(p)
        assert expected["PYTHONHASHSEED"] == ("0" if seed is None else "7")
        if sys.platform == "win32":
            assert expected["SYSTEMROOT"] == os.environ["SYSTEMROOT"]
        d = json.loads(dump.read_text())
        assert _env_of(d["env"], expected) == expected
        stop(s)


def test_start_on_guards_given_port(tmp_path, launched):
    """S-867#5: a listener held on p makes start_on raise RunnerError naming p and start nothing."""
    from startcheck.runner import RunnerError, UnitCommand, free_port, restore

    dump = tmp_path / "dump.json"
    serve = _serve_install(tmp_path, dump)
    root, ps, pp = _pristine(tmp_path)
    p = free_port()
    listener = socket.socket()
    try:
        listener.bind(("127.0.0.1", p))
        listener.listen()
        restore(root, ps, pp)
        with pytest.raises(RunnerError, match=str(p)):
            launched(UnitCommand("rebuilt", str(serve)), "hhhhhh", root, os.environ, p)
    finally:
        listener.close()
    assert not dump.exists()
