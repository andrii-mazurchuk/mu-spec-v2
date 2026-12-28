"""S-09 (S-870): the differential start check, startcheck.judge.

Modules under test are imported inside each test, so a module not yet written fails only the
tests that use it.
"""

import ast
import io
import os
import socket
import textwrap
import tokenize
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[3]

# Writes MU_SPEC_PORT (or '<absent>') to a file, then serves GET /health 200 on int(MU_SPEC_PORT);
# every other path 404. Exits 3 when MU_SPEC_PORT is absent or not a number.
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
    def _answer(self):
        body = b'{{"status": "ok"}}' if self.path == '/health' else b'{{"error": "not found"}}'
        self.send_response(200 if self.path == '/health' else 404)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        n = int(self.headers.get('Content-Length') or 0)
        if n:
            self.rfile.read(n)
        self._answer()

    def do_POST(self):
        self.do_GET()

    def log_message(self, *args):
        pass

HTTPServer(('127.0.0.1', port), Handler).serve_forever()
"""


def _fake_install(root, dump):
    """A fake install root: mu_spec/__init__.py (empty), and mu_spec/main.py running the program
    under `if __name__ == '__main__':`."""
    (root / "mu_spec").mkdir(parents=True)
    (root / "mu_spec" / "__init__.py").write_text("")
    program = _PROGRAM.format(dump=str(dump))
    main = "if __name__ == '__main__':\n" + textwrap.indent(program, "    ")
    (root / "mu_spec" / "main.py").write_text(main)
    return root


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


def _chosen_port():
    """A free port that is neither HEALTHY_PORT (19406) nor FALLBACK_PORT (9006)."""
    for _ in range(50):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            p = s.getsockname()[1]
        if p not in (19406, 9006):
            return p
    raise AssertionError("no free port found")


class _RecordingLauncher:
    """A launcher that records every prepare call; any call means a start was attempted."""

    def __init__(self):
        self.calls = []

    def prepare(self, cmd, check_root):
        self.calls.append((cmd, check_root))
        raise AssertionError("a start was attempted")


def _two_fakes(tmp_path):
    from startcheck.runner import UnitCommand

    run_dump = tmp_path / "running_port.txt"
    reb_dump = tmp_path / "rebuilt_port.txt"
    running = UnitCommand("running", str(_fake_install(tmp_path / "running_install", run_dump)))
    rebuilt = UnitCommand("rebuilt", str(_fake_install(tmp_path / "rebuilt_install", reb_dump)))
    return running, rebuilt, run_dump, reb_dump


def test_run_refuses_no_launcher_or_no_healthy(tmp_path):
    """S-870#1: run(QUICK, ...) with launcher None, or variants without 'hhhhhh', raises
    ValueError before any start (no fake writes its file, the launcher is never asked)."""
    from startcheck.judge import run
    from startcheck.variants import QUICK

    running, rebuilt, run_dump, reb_dump = _two_fakes(tmp_path)
    root, ps, pp = _pristine(tmp_path)
    assert "hhhhhh" in QUICK

    # No launcher, with and without a chosen healthy port.
    with pytest.raises(ValueError):
        run(QUICK, running, rebuilt, root, ps, pp, os.environ)
    with pytest.raises(ValueError):
        run(QUICK, running, rebuilt, root, ps, pp, os.environ, launcher=None)
    with pytest.raises(ValueError):
        run(QUICK, running, rebuilt, root, ps, pp, os.environ, None, _chosen_port())
    assert not run_dump.exists() and not reb_dump.exists()

    # A launcher, but no 'hhhhhh' among the variants.
    without = tuple(v for v in QUICK if v != "hhhhhh")
    assert len(without) == 21
    for variants in (without, ("mhhhhh",), ()):
        launcher = _RecordingLauncher()
        with pytest.raises(ValueError):
            run(variants, running, rebuilt, root, ps, pp, os.environ, launcher=launcher)
        assert launcher.calls == [], variants
        launcher = _RecordingLauncher()
        with pytest.raises(ValueError):
            run(variants, running, rebuilt, root, ps, pp, os.environ, launcher, _chosen_port())
        assert launcher.calls == [], variants
    assert not run_dump.exists() and not reb_dump.exists()


def test_malformed_host_has_no_colon_space(tmp_path):
    """S-870#2: ': ' not in malformed('MU_SPEC_HOST', check_root) for any check_root."""
    from startcheck.variants import malformed

    roots = [
        str(tmp_path),
        str(tmp_path / "a: b"),
        "C:\\check: root",
        "/tmp/x: y",
        "/",
        "C:\\",
        str(tmp_path / "deep" / "er" / "root"),
    ]
    for root in roots:
        value = malformed("MU_SPEC_HOST", root)
        assert isinstance(value, str)
        assert ": " not in value, (root, value)


def _judge_source():
    path = _REPO / "startcheck" / "judge.py"
    assert path.is_file(), f"{path} does not exist"
    return path.read_text(encoding="utf-8")


def test_judge_imports_nothing_from_tests():
    """S-870#3: a source check of startcheck/judge.py finds no import from `tests`, none of
    startcheck.inputs, and no `os.environ`, `os.getenv` or `environ` name."""
    src = _judge_source()
    tree = ast.parse(src)

    def bad_module(name):
        return (
            name == "tests"
            or name.startswith("tests.")
            or name == "startcheck.inputs"
            or name.startswith("startcheck.inputs.")
        )

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not bad_module(alias.name), ast.dump(node)
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if node.level == 0:
                assert not bad_module(mod), ast.dump(node)
                if mod == "startcheck":
                    assert all(a.name != "inputs" for a in node.names), ast.dump(node)
            else:
                # Relative import inside the startcheck package.
                assert mod != "inputs" and not mod.startswith("inputs."), ast.dump(node)
                if mod == "":
                    assert all(a.name != "inputs" for a in node.names), ast.dump(node)
        elif isinstance(node, ast.Call):
            f = node.func
            if isinstance(f, ast.Name) and f.id in ("__import__", "import_module"):
                for arg in node.args:
                    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                        assert not bad_module(arg.value), ast.dump(node)
            if isinstance(f, ast.Attribute) and f.attr == "import_module":
                for arg in node.args:
                    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                        assert not bad_module(arg.value), ast.dump(node)

    names = set()
    for tok in tokenize.generate_tokens(io.StringIO(src).readline):
        if tok.type == tokenize.NAME:
            names.add(tok.string)
    assert "environ" not in names
    assert "getenv" not in names
    assert "os.environ" not in src
    assert "os.getenv" not in src


def test_judge_variant_starts_both_at_chosen_port(tmp_path):
    """S-870#4: judge_variant('hhhhhh', a, b, ..., healthy_port=p) over two fake installs that
    write their MU_SPEC_PORT to a file and serve health there records both listening and both
    files holding str(p); an implementation that ignores healthy_port holds '19406' and fails."""
    from startcheck.judge import judge_variant

    running, rebuilt, run_dump, reb_dump = _two_fakes(tmp_path)
    root, ps, pp = _pristine(tmp_path)
    p = _chosen_port()
    assert p != 19406

    v = judge_variant("hhhhhh", running, rebuilt, root, ps, pp, os.environ, healthy_port=p)

    assert v.variant == "hhhhhh"
    assert v.running_outcome == "listening", v
    assert v.rebuilt_outcome == "listening", v
    assert run_dump.read_text() == str(p)
    assert reb_dump.read_text() == str(p)
    assert v.outcome_match is True
    assert v.health_answered is True
    assert len(v.calls) > 0
    assert v.calls[0].call == 0
    assert v.calls[0].status_match is True
    assert v.both_alive is True
