"""S-955 (unit S-869): the chosen-port start in startcheck.runner, reach_port_at and start_at.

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

# Dumps the environment, then serves GET /health 200 on int(MU_SPEC_PORT); exits 3 when
# MU_SPEC_PORT is absent or not a number.
_PROGRAM = """\
import json, os, sys
with open({dump!r}, 'w') as f:
    f.write(json.dumps({{'env': dict(os.environ)}}))
try:
    port = int(os.environ['MU_SPEC_PORT'])
except (KeyError, ValueError):
    sys.exit(3)
from http.server import BaseHTTPRequestHandler, HTTPServer

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200 if self.path == '/health' else 404)
        self.send_header('Content-Length', '0')
        self.end_headers()

    def log_message(self, *args):
        pass

HTTPServer(('127.0.0.1', port), Handler).serve_forever()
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
    return _fake_install(tmp_path / "serve", _PROGRAM.format(dump=str(dump)))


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


def _chosen_port():
    """free_port(), but never HEALTHY_PORT or FALLBACK_PORT, so a start polling those is caught."""
    from startcheck.runner import FALLBACK_PORT, HEALTHY_PORT, free_port

    for _ in range(20):
        p = free_port()
        if p not in (HEALTHY_PORT, FALLBACK_PORT):
            return p
    raise AssertionError("free_port kept giving a fixed port")


@pytest.fixture
def launched():
    """go(cmd, variant, root, own, port) starts a unit through start_at and records it; teardown
    stops every recorded unit still alive."""
    from startcheck.runner import alive, start_at, stop

    started = []

    def go(cmd, variant, root, own, port, launcher=None):
        s = start_at(cmd, variant, root, own, port, launcher)
        started.append(s)
        return s

    yield go
    for s in started:
        if s.outcome == "listening" and alive(s):
            stop(s)


def test_reach_port_at():
    """S-955#1: reach_port_at gives p for h, FALLBACK_PORT for m, None for e and x at index 2."""
    from startcheck.runner import FALLBACK_PORT, reach_port_at

    assert FALLBACK_PORT == 9006
    for p in (23456, 1, 65535):
        assert reach_port_at("hhhhhh", p) == p
        assert reach_port_at("hhhhhhh", p) == p
        assert reach_port_at("hhmhhh", p) == FALLBACK_PORT
        assert reach_port_at("hhehhh", p) is None
        assert reach_port_at("hhxhhh", p) is None
    # Only index 2 decides: other values' codes do not move the port.
    assert reach_port_at("xmhemx", 23456) == 23456
    assert reach_port_at("hhhhhhx", 23456) == 23456


def test_start_at_listens_at_chosen_port(tmp_path, launched):
    """S-955#2: a fake serving on int(MU_SPEC_PORT), started under 'hhhhhh' at p, is listening at p."""
    from startcheck.runner import UnitCommand, alive, restore, stop

    dump = tmp_path / "dump.json"
    serve = _serve_install(tmp_path, dump)
    root, ps, pp = _pristine(tmp_path)
    restore(root, ps, pp)
    p = _chosen_port()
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


def test_start_at_environment(tmp_path, monkeypatch, launched):
    """S-955#3: under 'hhhhhh' the env is start_env with MU_SPEC_PORT str(p); under 'hhxhhh' unchanged."""
    from startcheck.runner import UnitCommand, restore, start_env, stop

    dump = tmp_path / "dump.json"
    serve = _serve_install(tmp_path, dump)
    root, ps, pp = _pristine(tmp_path)
    monkeypatch.setenv("X_STRAY", "1")
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    own = os.environ

    for seed in (None, 7):
        cmd = UnitCommand("rebuilt", str(serve), seed)

        # Healthy port: MU_SPEC_PORT replaced by str(p), nothing else.
        restore(root, ps, pp)
        if dump.exists():
            dump.unlink()
        p = _chosen_port()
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

        # Malformed port: start_env unchanged; p is written nowhere.
        restore(root, ps, pp)
        dump.unlink()
        p = _chosen_port()
        s = launched(cmd, "hhxhhh", root, own, p)
        assert s.outcome == "exited", (s.outcome, s.stderr)
        assert s.exit_code == 3
        assert s.port is None
        expected = start_env(cmd, "hhxhhh", root, own)
        assert expected["MU_SPEC_PORT"] == "abc"
        d = json.loads(dump.read_text())
        assert _env_of(d["env"], expected) == expected
        assert d["env"]["MU_SPEC_PORT"] == "abc"


def test_start_at_guards_chosen_port(tmp_path, launched):
    """S-955#4: a listener held on p makes start_at raise RunnerError naming p and start nothing."""
    from startcheck.runner import RunnerError, UnitCommand, restore

    dump = tmp_path / "dump.json"
    serve = _serve_install(tmp_path, dump)
    root, ps, pp = _pristine(tmp_path)
    p = _chosen_port()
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


def test_start_at_refuses_bad_port(tmp_path, launched):
    """S-955#5: healthy_port 0, 65536 or True raises ValueError and starts no process."""
    from startcheck.runner import RunnerError, UnitCommand, restore

    dump = tmp_path / "dump.json"
    serve = _serve_install(tmp_path, dump)
    root, ps, pp = _pristine(tmp_path)
    cmd = UnitCommand("rebuilt", str(serve))

    for variant in ("hhhhhh", "hhmhhh"):
        for bad in (0, 65536, True):
            restore(root, ps, pp)
            with pytest.raises(ValueError) as caught:
                launched(cmd, variant, root, os.environ, bad)
            assert not isinstance(caught.value, RunnerError), (variant, bad)
            assert not dump.exists(), (variant, bad)


def test_start_at_restarts_on_same_port(tmp_path, launched):
    """S-955#6: a port left in TIME_WAIT by an earlier start refuses a connect, so it passes the
    guard: a second start_at at the same p right after a stop is listening, not a RunnerError."""
    from startcheck.runner import UnitCommand, alive, restore, stop

    dump = tmp_path / "dump.json"
    serve = _serve_install(tmp_path, dump)
    root, ps, pp = _pristine(tmp_path)
    cmd = UnitCommand("rebuilt", str(serve))
    p = _chosen_port()
    for _ in range(2):
        restore(root, ps, pp)
        s = launched(cmd, "hhhhhh", root, os.environ, p)
        assert s.outcome == "listening", (s.outcome, s.stderr)
        assert s.port == p
        with urllib.request.urlopen(f"http://127.0.0.1:{p}/health", timeout=5) as r:
            assert r.status == 200
        stop(s)
        assert not alive(s)

