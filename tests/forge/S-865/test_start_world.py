"""S-871: the start_check harness, tests/acceptance/start_world.py.

Plain tests: fake installs, SimpleNamespace inputs and launcher None, as the runner allows for fake
installs only. Modules under test are imported inside each test, so a module not yet written fails
only the tests that use it.
"""

import ast
import socket
import textwrap
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
WORLD_MODULE = "tests.acceptance.start_world"
WORLD_FILE = REPO_ROOT / "tests" / "acceptance" / "start_world.py"

# Writes MU_SPEC_PORT (or '<absent>') to the dump file, then serves GET /health 200 on
# int(MU_SPEC_PORT); exits 3 when MU_SPEC_PORT is absent or not a number.
_PROGRAM = """\
import os, sys
with open({dump!r}, 'w') as f:
    f.write(os.environ.get('MU_SPEC_PORT', '<absent>'))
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


def _fake_install(root, dump):
    """A fake install root: mu_spec/__init__.py (empty) and mu_spec/main.py running the program
    under `if __name__ == '__main__':`."""
    (root / "mu_spec").mkdir(parents=True)
    (root / "mu_spec" / "__init__.py").write_text("")
    main = "if __name__ == '__main__':\n" + textwrap.indent(_PROGRAM.format(dump=str(dump)), "    ")
    (root / "mu_spec" / "main.py").write_text(main)
    return root


def _inputs(tmp_path):
    """SimpleNamespace acceptance inputs over two distinct fake installs, with their dump files."""
    running_dump = tmp_path / "running.port"
    rebuilt_dump = tmp_path / "rebuilt.port"
    running = _fake_install(tmp_path / "running-install", running_dump)
    rebuilt = _fake_install(tmp_path / "rebuilt-install", rebuilt_dump)
    staged = tmp_path / "staged"
    (staged / "projects" / "a").mkdir(parents=True)
    (staged / "projects" / "a" / "x.json").write_bytes(b"{}")
    prompts = running / "prompts"
    prompts.mkdir()
    (prompts / "default.md").write_bytes(b"d")
    inputs = SimpleNamespace(
        running_install=str(running),
        rebuilt_install=str(rebuilt),
        pristine_projects=str(staged / "projects"),
        staged_store=str(staged),
        pristine_prompts=str(prompts),
    )
    return inputs, running_dump, rebuilt_dump


def _check_root(tmp_path):
    root = tmp_path / "check"
    root.mkdir()
    return str(root)


def _refused(port):
    with socket.socket() as s:
        s.settimeout(5.0)
        try:
            s.connect(("127.0.0.1", port))
        except ConnectionRefusedError:
            return True
        except OSError:
            return False
        return False


def _world(tmp_path):
    import importlib

    mod = importlib.import_module(WORLD_MODULE)
    inputs, running_dump, rebuilt_dump = _inputs(tmp_path)
    world = mod.start_world(inputs, _check_root(tmp_path))
    return mod, world, running_dump, rebuilt_dump


# ---- S-871#1 -------------------------------------------------------------------------------------


def test_start_world_fields(tmp_path, monkeypatch):
    """S-871#1: start_world gives each install its own command, own_env(), and one free_port() value."""
    import importlib

    import startcheck.runner as runner
    from startcheck.ownenv import own_env

    mod = importlib.import_module(WORLD_MODULE)
    real = runner.free_port
    calls = []

    def wrapped():
        p = real()
        calls.append(p)
        return p

    monkeypatch.setattr(runner, "free_port", wrapped)
    if hasattr(mod, "free_port"):
        monkeypatch.setattr(mod, "free_port", wrapped)

    inputs, _, _ = _inputs(tmp_path)
    root = _check_root(tmp_path)
    world = mod.start_world(inputs, root)

    assert world.running.install_root == inputs.running_install
    assert world.rebuilt.install_root == inputs.rebuilt_install
    assert world.running.label == "running"
    assert world.rebuilt.label == "rebuilt"
    assert world.check_root == root
    assert world.pristine_store == inputs.staged_store
    assert world.pristine_prompts == inputs.pristine_prompts
    assert isinstance(world.own_env, dict)
    assert world.own_env == own_env()
    assert len(calls) == 1, calls
    assert world.port == calls[0]
    assert type(world.port) is int


# ---- S-871#2 -------------------------------------------------------------------------------------


def test_started_stops_on_exception(tmp_path):
    """S-871#2: an exception inside `started` still ends the process; world.port then refuses."""
    from startcheck.runner import alive

    mod, world, _, rebuilt_dump = _world(tmp_path)

    class Boom(Exception):
        pass

    seen = []
    with pytest.raises(Boom):
        with mod.started(world, world.rebuilt, "hhhhhh", None) as s:
            seen.append(s)
            assert s.outcome == "listening", (s.outcome, s.stderr)
            assert s.port == world.port
            assert alive(s)
            assert not _refused(world.port)
            raise Boom()
    assert len(seen) == 1
    assert not alive(seen[0])
    assert _refused(world.port)
    assert rebuilt_dump.read_text() == str(world.port)


# ---- S-871#3 -------------------------------------------------------------------------------------


def test_started_shares_world_port(tmp_path):
    """S-871#3: running then rebuilt under 'hhhhhh' in one world both get MU_SPEC_PORT str(world.port)."""
    from startcheck.runner import alive

    mod, world, running_dump, rebuilt_dump = _world(tmp_path)

    with mod.started(world, world.running, "hhhhhh", None) as s:
        assert s.outcome == "listening", (s.outcome, s.stderr)
        assert s.port == world.port
    assert not alive(s)
    assert not rebuilt_dump.exists()
    with mod.started(world, world.rebuilt, "hhhhhh", None) as t:
        assert t.outcome == "listening", (t.outcome, t.stderr)
        assert t.port == world.port
    assert not alive(t)

    assert running_dump.read_text() == str(world.port)
    assert rebuilt_dump.read_text() == str(world.port)


# ---- S-871#4 -------------------------------------------------------------------------------------


def test_run_variants_without_launcher_raises(tmp_path):
    """S-871#4: run_variants(world, None) raises ValueError and starts no process."""
    from startcheck.runner import RunnerError

    mod, world, running_dump, rebuilt_dump = _world(tmp_path)
    with pytest.raises(ValueError) as caught:
        mod.run_variants(world, None)
    assert not isinstance(caught.value, RunnerError)
    assert not running_dump.exists()
    assert not rebuilt_dump.exists()


# ---- S-871#5 -------------------------------------------------------------------------------------


def test_judge_uses_world_port(tmp_path):
    """S-871#5: judge(world, 'hhhhhh', None) starts both units at str(world.port), never '19406'."""
    from startcheck.verdicts import VariantVerdict

    mod, world, running_dump, rebuilt_dump = _world(tmp_path)
    verdict = mod.judge(world, "hhhhhh", None)
    assert isinstance(verdict, VariantVerdict)
    assert verdict.variant == "hhhhhh"
    assert running_dump.read_text() == str(world.port)
    assert rebuilt_dump.read_text() == str(world.port)
    assert verdict.running_outcome == "listening"
    assert verdict.rebuilt_outcome == "listening"
    assert verdict.health_answered is True
    assert _refused(world.port)


# ---- S-871#6 -------------------------------------------------------------------------------------


def test_source_has_no_mu_spec_environ_or_port_literal():
    """S-871#6: start_world.py imports no mu_spec, names no os.environ and writes no literal port."""
    source = WORLD_FILE.read_text(encoding="utf-8")
    tree = ast.parse(source)

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name.split(".")[0] != "mu_spec", alias.name
        elif isinstance(node, ast.ImportFrom):
            assert (node.module or "").split(".")[0] != "mu_spec", node.module
        elif isinstance(node, ast.Call):
            # importlib.import_module('mu_spec...') / __import__('mu_spec...')
            for arg in node.args:
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                    assert not arg.value.startswith("mu_spec"), arg.value
        elif isinstance(node, ast.Attribute):
            assert node.attr != "environ", ast.unparse(node)
        elif isinstance(node, ast.Name):
            assert node.id != "environ", node.id
        elif isinstance(node, ast.alias):
            assert node.name != "environ", node.name
        elif isinstance(node, ast.Constant):
            v = node.value
            if isinstance(v, int) and not isinstance(v, bool):
                assert not (1024 <= v <= 65535), v
            if isinstance(v, str):
                for port in ("19406", "9006"):
                    assert port not in v, v
    assert "import mu_spec" not in source
    assert "os.environ" not in source
    for port in ("19406", "9006"):
        assert port not in source


def test_source_world_fields_match_contract():
    """S-871#6: the checked file is the harness itself: it defines the contract's names."""
    import importlib

    mod = importlib.import_module(WORLD_MODULE)
    assert Path(mod.__file__).resolve() == WORLD_FILE.resolve()
    for name in ("StartWorld", "start_world", "judge", "run_variants", "started", "report_text"):
        assert hasattr(mod, name), name
    fields = set(mod.StartWorld.__dataclass_fields__)
    assert fields == {"running", "rebuilt", "check_root", "pristine_store", "pristine_prompts",
                      "own_env", "port"}
