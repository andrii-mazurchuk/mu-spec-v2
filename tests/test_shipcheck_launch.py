"""shipcheck.launch's entry point: the Ship check starts each unit by running its install's
mu_spec.main as __main__, the runner's ENTRY_MODULE, never the package's __main__ module.

Modules under test are imported inside each test, so a module not yet written fails only the tests
that need it.
"""

import json
import os

import pytest

# The start module of a scratch install: nothing at import; under its __main__ block it reports its
# name and argv on stdout, then serves GET /health on the port its injected MU_SPEC_PORT names.
_START_MODULE = """\
import json, os, sys

if __name__ == '__main__':
    sys.stdout.write(json.dumps({'name': __name__, 'argv': sys.argv[1:]}) + '\\n')
    sys.stdout.flush()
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


def _check_root(tmp_path):
    """A check root restored from scratch pristine store and prompts, as the Ship check restores it."""
    from startcheck.runner import restore

    store = tmp_path / "pristine_store"
    (store / "projects").mkdir(parents=True)
    prompts = tmp_path / "pristine_prompts"
    prompts.mkdir()
    (prompts / "default.md").write_bytes(b"d")
    root = tmp_path / "check"
    root.mkdir()
    restore(str(root), str(store), str(prompts))
    return str(root)


def test_launch_runs_start_module_as_main(tmp_path, monkeypatch):
    import shipcheck.launch
    import startcheck.runner
    from shipcheck.launch import SHIP_BOOTSTRAP, LaunchError, launch
    from shipcheck.standin import Script, StandIn
    from startcheck.runner import ENTRY_FILE, ENTRY_MODULE, UnitCommand, stop

    # 1. The bootstrap text is formed from the runner's ENTRY_MODULE and never runs the package.
    assert "run_module('mu_spec.main', run_name='__main__', alter_sys=True)" in SHIP_BOOTSTRAP
    assert "run_module('mu_spec'," not in SHIP_BOOTSTRAP
    assert ENTRY_MODULE == "mu_spec.main"

    install = tmp_path / "install"
    (install / "mu_spec").mkdir(parents=True)
    (install / "mu_spec" / "__init__.py").write_text("")
    start_file = os.path.join(install, *ENTRY_FILE)
    assert start_file == os.path.join(install, "mu_spec", "main.py")
    with open(start_file, "w", encoding="utf-8") as f:
        f.write(_START_MODULE)
    package_main = os.path.join(install, "mu_spec", "__main__.py")
    assert not os.path.exists(package_main)

    check_root = _check_root(tmp_path)
    own_env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT") if k in os.environ}
    cmd = UnitCommand("rebuilt", str(install))
    standin = StandIn()
    started = None
    try:
        standin.reset(Script(issues=(), links=(), next_number=1, next_id=1,
                             user={"login": "octo", "type": "User"}, push=True, refuse={},
                             unanswered=frozenset(), hold=None))

        # 2. launch returns once the start module's __main__ block answers /health.
        started = launch(cmd, check_root, own_env, standin)

        # 3. It ran as __main__ with both bootstrap values popped from argv.
        stop(started)
        first = started.stdout.splitlines()[0]
        started = None
        assert json.loads(first.decode()) == {"name": "__main__", "argv": []}, first

        # 4. The same body as a package __main__ module, with no start module, never starts.
        os.remove(start_file)
        with open(package_main, "w", encoding="utf-8") as f:
            f.write(_START_MODULE)
        monkeypatch.setattr(shipcheck.launch, "START_ALLOWANCE_S", 3.0, raising=False)
        monkeypatch.setattr(startcheck.runner, "START_ALLOWANCE_S", 3.0)
        with pytest.raises(LaunchError):
            started = launch(cmd, check_root, own_env, standin)
    finally:
        if started is not None:
            stop(started)
        standin.close()
