"""Tests for S-915: tests.conftest's shared_launch session fixture.

Each child run copies the repository's tests/conftest.py into a scratch root
beside stub unitcheck.session and startcheck.ownenv modules that record their
calls to a log file, then runs pytest there and reads the log and a junit report.
"""
import ast
import json
import os
import pathlib
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET

REPO = pathlib.Path(__file__).resolve().parents[3]
CONFTEST = REPO / "tests" / "conftest.py"

STUB_OWN_ENV = {"S890_MARK": "own-env-dict", "OTHER": "value 2"}

STUB_SESSION = r'''
import json, os

LOG = os.environ["S890_LOG"]
MODE = os.environ.get("S890_MODE", "ok")


def _rec(kind, **data):
    data["kind"] = kind
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps(data) + "\n")


class PreflightError(Exception):
    pass


class StubStandIn:
    pass


class StubLauncher:
    pass


class CheckSession:
    def __init__(self):
        self.standin = StubStandIn()
        _rec("standin", id=id(self.standin))

    def launcher(self, mode="off", k=None):
        made = StubLauncher()
        _rec("launcher", id=id(made), mode=mode, k=k)
        return made

    def close(self):
        _rec("close")


def open_session(own_env):
    _rec("open", arg=own_env if isinstance(own_env, dict) else repr(own_env),
         is_dict=isinstance(own_env, dict))
    if MODE == "preflight":
        raise PreflightError("stub preflight probe failed")
    s = CheckSession()
    _rec("session", id=id(s))
    return s
'''

STUB_OWNENV = r'''
import json, os

def own_env():
    d = %r
    with open(os.environ["S890_LOG"], "a", encoding="utf-8") as f:
        f.write(json.dumps({"kind": "own_env", "id": id(d)}) + "\n")
    return d
''' % (STUB_OWN_ENV,)

CHILD_TESTS = r'''
import json, os


def _rec(kind, **data):
    data["kind"] = kind
    with open(os.environ["S890_LOG"], "a", encoding="utf-8") as f:
        f.write(json.dumps(data) + "\n")


def _report(name, pair):
    _rec("test", name=name, type=type(pair).__name__,
         length=len(pair) if isinstance(pair, tuple) else None,
         first=id(pair[0]) if isinstance(pair, tuple) and len(pair) > 0 else None,
         second=id(pair[1]) if isinstance(pair, tuple) and len(pair) > 1 else None,
         whole=id(pair))


def test_a_requests(shared_launch):
    _report("a", shared_launch)
    if os.environ.get("S890_FAIL_FIRST") == "1":
        assert 1 == 2, "first requesting test fails on purpose"


def test_b_plain():
    _rec("test", name="plain")


def test_c_requests(shared_launch):
    _report("c", shared_launch)
'''


def _build(tmp_path):
    assert CONFTEST.is_file(), f"{CONFTEST} does not exist: the unit is not implemented"
    root = tmp_path / "scratch"
    (root / "tests" / "acceptance").mkdir(parents=True)
    shutil.copyfile(CONFTEST, root / "tests" / "conftest.py")
    (root / "tests" / "__init__.py").write_text("", encoding="utf-8")
    (root / "tests" / "acceptance" / "__init__.py").write_text("", encoding="utf-8")
    (root / "tests" / "acceptance" / "test_shared.py").write_text(CHILD_TESTS, encoding="utf-8")
    for pkg, mod, text in (("unitcheck", "session", STUB_SESSION),
                           ("startcheck", "ownenv", STUB_OWNENV)):
        (root / pkg).mkdir()
        (root / pkg / "__init__.py").write_text("", encoding="utf-8")
        (root / pkg / f"{mod}.py").write_text(text, encoding="utf-8")
    (root / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    return root


def _run(tmp_path, mode="ok", fail_first=False):
    root = _build(tmp_path)
    log = tmp_path / "calls.log"
    log.write_text("", encoding="utf-8")
    junit = tmp_path / "junit.xml"
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    env["S890_LOG"] = str(log)
    env["S890_MODE"] = mode
    env["S890_FAIL_FIRST"] = "1" if fail_first else "0"
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-rA",
         f"--junitxml={junit}", "tests"],
        cwd=str(root), env=env, capture_output=True, text=True, timeout=120)
    records = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()]
    output = proc.stdout + proc.stderr
    assert junit.is_file(), f"child pytest produced no report:\n{output}"
    return records, _outcomes(junit), output


def _outcomes(junit):
    result = {}
    for case in ET.parse(junit).getroot().iter("testcase"):
        name = case.get("name")
        kinds = [c.tag for c in case if c.tag in ("error", "failure", "skipped")]
        texts = " ".join((c.get("message") or "") + " " + (c.text or "")
                         for c in case if c.tag in ("error", "failure", "skipped"))
        result[name] = (kinds, texts)
    return result


def _kinds(records, kind):
    return [r for r in records if r["kind"] == kind]


def test_open_once_with_own_env_dict_and_close_once_after_last_test(tmp_path):
    """S-915#1: open_session once with own_env's dict; close once, after the last test."""
    records, outcomes, output = _run(tmp_path)
    opens = _kinds(records, "open")
    assert len(opens) == 1, f"open_session called {len(opens)} times (function scope?):\n{output}"
    assert opens[0]["is_dict"] and opens[0]["arg"] == STUB_OWN_ENV, opens[0]
    assert len(_kinds(records, "own_env")) == 1
    closes = [i for i, r in enumerate(records) if r["kind"] == "close"]
    assert len(closes) == 1, f"close recorded {len(closes)} times:\n{output}"
    tests = [i for i, r in enumerate(records) if r["kind"] == "test"]
    assert len(tests) == 3, output
    assert closes[0] > max(tests), "close ran before the last test"
    assert all(kinds == [] for kinds, _ in outcomes.values()), outcomes


def test_both_requesting_tests_get_launcher_and_identical_standin(tmp_path):
    """S-915#2: (session.launcher() answer, the stub standin itself), same for both tests."""
    records, outcomes, output = _run(tmp_path)
    standins = _kinds(records, "standin")
    launchers = _kinds(records, "launcher")
    sessions = _kinds(records, "session")
    assert len(standins) == 1 and len(sessions) == 1, records
    assert len(launchers) >= 1, f"session.launcher() never called:\n{output}"
    assert all(l["mode"] == "off" for l in launchers), launchers
    launcher_ids = {l["id"] for l in launchers}
    got = {r["name"]: r for r in _kinds(records, "test") if r["name"] in ("a", "c")}
    assert set(got) == {"a", "c"}, output
    for name, r in got.items():
        assert r["type"] == "tuple" and r["length"] == 2, r
        assert r["second"] == standins[0]["id"], f"test {name} got a standin other than the stub's"
        assert r["first"] in launcher_ids, f"test {name}'s first element is not a launcher() answer"
        assert r["first"] != sessions[0]["id"] and r["whole"] != sessions[0]["id"]
    assert got["a"]["first"] == got["c"]["first"], "the two tests got different launchers"


def test_close_recorded_once_when_first_requesting_test_fails(tmp_path):
    """S-915#3: a failing requesting test still leaves close recorded exactly once."""
    records, outcomes, output = _run(tmp_path, fail_first=True)
    assert outcomes["test_a_requests"][0] == ["failure"], outcomes
    assert len(_kinds(records, "close")) == 1, f"close not recorded once:\n{output}"
    assert len(_kinds(records, "open")) == 1


def test_preflight_error_errors_requesting_tests_never_skips(tmp_path):
    """S-915#4: PreflightError errors both requesting tests, no skip, no close; plain test passes."""
    records, outcomes, output = _run(tmp_path, mode="preflight")
    for name in ("test_a_requests", "test_c_requests"):
        kinds, text = outcomes[name]
        assert kinds == ["error"], f"{name}: {kinds}\n{output}"
        assert "PreflightError" in text, f"{name}'s error does not name PreflightError: {text}"
    assert outcomes["test_b_plain"][0] == [], outcomes["test_b_plain"]
    assert not any("skipped" in k for k, _ in outcomes.values())
    assert _kinds(records, "close") == []
    assert len(_kinds(records, "open")) >= 1


def _tree():
    assert CONFTEST.is_file(), f"{CONFTEST} does not exist: the unit is not implemented"
    return ast.parse(CONFTEST.read_text(encoding="utf-8"))


def _import_names(node):
    if isinstance(node, ast.Import):
        return [a.name for a in node.names]
    if isinstance(node, ast.ImportFrom):
        return [("." * node.level) + (node.module or "")]
    return []


def test_top_level_imports_pytest_and_typing_only_lazy_inside_fixture():
    """S-915#5: top-level imports are pytest and typing only; LAZY_MODULES only in the fixture body."""
    tree = _tree()
    lazy = ("unitcheck.session", "startcheck.ownenv")
    outside, fixture_fn = [], None
    funcs = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)

    def walk(node, in_func):
        for child in ast.iter_child_nodes(node):
            if not in_func:
                outside.extend(_import_names(child))
            walk(child, in_func or isinstance(child, funcs))

    walk(tree, False)
    for stmt in tree.body:
        if isinstance(stmt, ast.FunctionDef) and stmt.name == "shared_launch":
            fixture_fn = stmt
    allowed = {"pytest", "typing", "__future__"}
    bad = [n for n in outside if n.split(".")[0] not in allowed]
    assert not bad, f"top-level imports beyond pytest and typing: {bad}"
    assert "pytest" in outside
    assert fixture_fn is not None, "no top-level function shared_launch"
    inside = [n for node in ast.walk(fixture_fn) for n in _import_names(node)]
    every = [n for node in ast.walk(tree) for n in _import_names(node)]
    for mod in lazy:
        assert mod in inside, f"{mod} is not imported inside shared_launch"
        assert every.count(mod) == inside.count(mod), f"{mod} imported outside shared_launch"


def test_fixture_name_and_scope_constants():
    """S-915#6: FIXTURE_NAME == 'shared_launch', FIXTURE_SCOPE == 'session'."""
    import importlib
    mod = importlib.import_module("tests.conftest")
    assert mod.FIXTURE_NAME == "shared_launch"
    assert mod.FIXTURE_SCOPE == "session"
    assert tuple(mod.LAZY_MODULES) == ("unitcheck.session", "startcheck.ownenv")
