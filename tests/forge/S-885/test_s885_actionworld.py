"""S-885: tests.acceptance.actionworld, the action_check harness.

Modules under test are imported inside each test, so a module not yet written fails only the
tests that use it.
"""

import http.server
import os
import shutil
import threading
import urllib.error
import urllib.request

import pytest

REACH_HOST = "127.0.0.1"
PROBE_TIMEOUT_S = 2.0
OUTLIVED = "a unit outlived the action check"
VERDICT_FIELDS = ("status_match", "body_match", "record_match", "log_empty")


def _healthy_port() -> int:
    from startcheck.variants import HEALTHY_PORT

    return HEALTHY_PORT


def _health_answers() -> bool:
    """True when anything answers GET /health on (REACH_HOST, HEALTHY_PORT)."""
    try:
        with urllib.request.urlopen(f"http://{REACH_HOST}:{_healthy_port()}/health", timeout=PROBE_TIMEOUT_S):
            return True
    except urllib.error.HTTPError:
        return True
    except (urllib.error.URLError, OSError):
        return False


class _Listener:
    """A stand-in for a unit left running: answers every GET on HEALTHY_PORT and records its paths."""

    def __init__(self) -> None:
        paths = self.paths = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                paths.append(self.path)
                body = b'{"status": "ok"}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        class Server(http.server.ThreadingHTTPServer):
            allow_reuse_address = False
            daemon_threads = True

        self.server = Server((REACH_HOST, _healthy_port()), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def _failure_text(fn) -> str:
    """The message fn fails its test with; this test fails when fn skips or returns."""
    try:
        fn()
    except pytest.skip.Exception as e:
        pytest.fail(f"a skip, never a failure: {e}")
    except (pytest.fail.Exception, AssertionError) as e:
        return str(e)
    pytest.fail("expected the call to fail its test, it returned")


def _patch_run(monkeypatch, fake) -> None:
    import actioncheck
    from tests.acceptance import actionworld

    monkeypatch.setattr(actionworld, "run", fake)
    monkeypatch.setattr(actioncheck, "run", fake)


def _fresh_world(ship, tmp_path, name="s885-check"):
    """An ActionWorld of its own over ship, with an empty check_root, so no cached tuple answers."""
    from tests.acceptance.actionworld import ActionWorld

    root = tmp_path / name
    root.mkdir()
    return ActionWorld(ship=ship, check_root=str(root))


def _verdict(**overrides):
    from actioncheck import ActionVerdict

    fields = dict(action="set_repo", case="ok", status_match=True, body_match=True, record_match=True,
                  log_empty=True, passed=True, running_answer=(200, b"{}"), rebuilt_answer=(200, b"{}"))
    fields.update(overrides)
    return ActionVerdict(**fields)


# ---- S-885#1 -------------------------------------------------------------------------------------


def test_every_case_passes_over_the_two_real_units(action_world):
    """S-885#1: len(cases()) verdicts, pairs in cases() order, every one passed, no unit left running."""
    from actioncheck import ActionVerdict, cases
    from tests.acceptance.actionworld import action_text, action_verdicts

    verdicts = action_verdicts(action_world)
    expected = [(c.action, c.case) for c in cases()]
    assert isinstance(verdicts, tuple)
    assert len(verdicts) == len(expected)
    assert all(isinstance(v, ActionVerdict) for v in verdicts)
    assert [(v.action, v.case) for v in verdicts] == expected
    failed = [action_text(v) for v in verdicts if not v.passed]
    assert failed == [], "\n".join(failed)
    assert not _health_answers()


def test_action_verdict_gives_the_member_of_that_pair(action_world):
    """S-885#1: action_verdict(world, a, c) is the action_verdicts member with that action and case."""
    from actioncheck import cases
    from tests.acceptance.actionworld import action_verdict, action_verdicts

    verdicts = action_verdicts(action_world)
    for case, member in zip(cases(), verdicts):
        got = action_verdict(action_world, case.action, case.case)
        assert got is member
        assert (got.action, got.case) == (case.action, case.case)


DOUBLED_LABELS = '''

# S-885 test build: set_labels keeps every label twice in the stored manifest.
_s885_build = SetLabelsHandler.build


def _s885_doubled_build(self, state, call, doc, ids, at):
    global _save
    kept = _save

    def doubled(d):
        kept(d)
        d["labels"] = list(d.get("labels") or ()) * 2

    _save = doubled
    try:
        return _s885_build(self, state, call, doc, ids, at)
    finally:
        _save = kept


SetLabelsHandler.build = _s885_doubled_build
'''


def test_duplicate_labels_build_fails_set_labels_ok_on_its_record(ship_world, tmp_path, monkeypatch):
    """S-885#1: a build whose set_labels keeps duplicate labels fails set_labels/ok, record_match False named."""
    import actioncheck
    import dataclasses
    from startcheck.runner import UnitCommand
    from tests.acceptance.actionworld import action_text, action_verdicts

    install = tmp_path / "s885-dup-install"
    shutil.copytree(os.path.join(ship_world.rebuilt.install_root, "mu_spec"), install / "mu_spec",
                    ignore=shutil.ignore_patterns("__pycache__"))
    actions_py = install / "mu_spec" / "writes" / "actions.py"
    assert "class SetLabelsHandler" in actions_py.read_text(encoding="utf-8")
    with open(actions_py, "a", encoding="utf-8") as f:
        f.write(DOUBLED_LABELS)

    only = tuple(c for c in actioncheck.cases() if (c.action, c.case) == ("set_labels", "ok"))
    assert len(only) == 1
    monkeypatch.setattr(actioncheck, "cases", lambda: only)

    ship = dataclasses.replace(ship_world, rebuilt=UnitCommand("rebuilt", str(install)))
    world = _fresh_world(ship, tmp_path)
    verdicts = action_verdicts(world)
    found = [v for v in verdicts if (v.action, v.case) == ("set_labels", "ok")]
    assert len(found) == 1
    v = found[0]
    assert v.record_match is False
    assert v.passed is False
    text = action_text(v)
    assert text.startswith("set_labels/ok")
    assert "record_match" in text
    assert not _health_answers()


# ---- S-885#2 -------------------------------------------------------------------------------------


def test_second_call_returns_the_same_tuple_without_a_run(ship_world, tmp_path, monkeypatch):
    """S-885#2: a second action_verdicts call returns the identical tuple; run was called once."""
    from tests.acceptance.actionworld import action_verdicts

    world = _fresh_world(ship_world, tmp_path)
    calls = []
    out = (_verdict(),)

    def counting(*args, **kwargs):
        calls.append((args, kwargs))
        return out

    _patch_run(monkeypatch, counting)
    first = action_verdicts(world)
    second = action_verdicts(world)
    assert first is out
    assert second is first
    assert len(calls) == 1


def test_run_gets_the_ship_worlds_parts_and_the_own_check_root(ship_world, tmp_path, monkeypatch):
    """S-885#2: the one run call takes running, rebuilt, world.check_root, the pristine copies and own_env."""
    import inspect

    import actioncheck
    from tests.acceptance.actionworld import action_verdicts

    real = actioncheck.run
    world = _fresh_world(ship_world, tmp_path)
    seen = []

    def recording(*args, **kwargs):
        seen.append(inspect.signature(real).bind(*args, **kwargs).arguments)
        return ()

    _patch_run(monkeypatch, recording)
    action_verdicts(world)
    assert len(seen) == 1
    a = seen[0]
    assert a["running"] is ship_world.running
    assert a["rebuilt"] is ship_world.rebuilt
    assert a["check_root"] == world.check_root
    assert a["check_root"] != ship_world.check_root
    assert a["pristine_store"] == ship_world.pristine_store
    assert a["pristine_prompts"] == ship_world.pristine_prompts
    assert a["own_env"] == ship_world.own_env


# ---- S-885#3 -------------------------------------------------------------------------------------


def test_a_listener_left_on_the_healthy_port_fails_the_test(ship_world, tmp_path, monkeypatch):
    """S-885#3: run leaving a listener on HEALTHY_PORT fails with 'a unit outlived the action check'."""
    from tests.acceptance.actionworld import action_verdicts

    assert not _health_answers()
    world = _fresh_world(ship_world, tmp_path)
    left = []

    def leaves_listener(*args, **kwargs):
        left.append(_Listener())
        return (_verdict(),)

    _patch_run(monkeypatch, leaves_listener)
    try:
        text = _failure_text(lambda: action_verdicts(world))
    finally:
        for listener in left:
            listener.close()
    assert OUTLIVED in text
    assert left and "/health" in left[0].paths


def test_a_raise_still_runs_the_probe(ship_world, tmp_path, monkeypatch):
    """S-885#3: with run raising, the GET /health probe on HEALTHY_PORT still runs."""
    from tests.acceptance.actionworld import action_verdicts

    assert not _health_answers()
    world = _fresh_world(ship_world, tmp_path)
    left = []

    def leaves_listener_and_raises(*args, **kwargs):
        left.append(_Listener())
        raise RuntimeError("s885 run broke")

    _patch_run(monkeypatch, leaves_listener_and_raises)
    try:
        with pytest.raises((RuntimeError, pytest.fail.Exception, AssertionError)):
            action_verdicts(world)
    finally:
        for listener in left:
            listener.close()
    assert left and "/health" in left[0].paths


def test_a_raise_with_a_free_port_passes_through_unchanged(ship_world, tmp_path, monkeypatch):
    """S-885#3: with run raising and the port free, the very same exception reaches the caller."""
    from tests.acceptance.actionworld import action_verdicts

    assert not _health_answers()
    world = _fresh_world(ship_world, tmp_path)
    error = RuntimeError("s885 run broke")

    def raises(*args, **kwargs):
        raise error

    _patch_run(monkeypatch, raises)
    with pytest.raises(RuntimeError) as excinfo:
        action_verdicts(world)
    assert excinfo.value is error


# ---- S-885#4 -------------------------------------------------------------------------------------


def test_a_pair_outside_cases_fails_naming_it_without_a_run(ship_world, tmp_path, monkeypatch):
    """S-885#4: action_verdict(world, 'ratify', 'nope') fails naming 'ratify/nope'; run is never called."""
    from actioncheck import cases
    from tests.acceptance.actionworld import action_verdict

    assert ("ratify", "nope") not in [(c.action, c.case) for c in cases()]
    world = _fresh_world(ship_world, tmp_path)
    calls = []

    def recorder(*args, **kwargs):
        calls.append(args)
        raise RuntimeError("run called for a pair outside cases()")

    _patch_run(monkeypatch, recorder)
    text = _failure_text(lambda: action_verdict(world, "ratify", "nope"))
    assert "ratify/nope" in text
    assert calls == []
    assert not _health_answers()


# ---- S-885#5 -------------------------------------------------------------------------------------


def test_action_text_names_false_fields_and_both_answers():
    """S-885#5: body_match and log_empty False named in order, no True field, both answers shown."""
    from tests.acceptance.actionworld import action_text

    v = _verdict(action="reject", case="no_proposal", body_match=False, log_empty=False, passed=False,
                 running_answer=(409, b'{"a": 1}'), rebuilt_answer=(409, b'{"a":1}'))
    text = action_text(v)
    assert text.startswith("reject/no_proposal")
    assert "body_match" in text and "log_empty" in text
    assert text.index("body_match") < text.index("log_empty")
    assert "status_match" not in text
    assert "record_match" not in text
    assert 'running: 409 {"a": 1}' in text
    assert 'rebuilt: 409 {"a":1}' in text
    assert text.index("log_empty") < text.index("running: ") < text.index("rebuilt: ")


def test_action_text_decodes_bodies_with_replacement():
    """S-885#5: a body that is not UTF-8 is decoded with replacement, never raising."""
    from tests.acceptance.actionworld import action_text

    v = _verdict(status_match=False, passed=False, running_answer=(400, b"\xff"), rebuilt_answer=(500, b"ok"))
    text = action_text(v)
    assert "status_match" in text
    assert "running: 400 �" in text
    assert "rebuilt: 500 ok" in text
    for name in ("body_match", "record_match", "log_empty"):
        assert name not in text


# ---- S-885#6 -------------------------------------------------------------------------------------


def test_action_world_has_its_own_empty_check_root(ship_world, tmp_path_factory):
    """S-885#6: action_world's check_root differs from ship_world's and is empty at set-up."""
    import inspect

    from tests.acceptance import actionworld

    fixture = actionworld.action_world
    raw = getattr(fixture, "__wrapped__", None)
    if raw is None:
        raw = fixture._get_wrapped_function()
    made = raw(ship_world, tmp_path_factory)
    gen = made if inspect.isgenerator(made) else None
    world = next(gen) if gen is not None else made
    try:
        assert isinstance(world, actionworld.ActionWorld)
        assert world.ship is ship_world
        assert os.path.isdir(world.check_root)
        assert os.listdir(world.check_root) == []
        assert os.path.normcase(os.path.abspath(world.check_root)) != \
            os.path.normcase(os.path.abspath(ship_world.check_root))
    finally:
        if gen is not None:
            gen.close()


def test_session_fixture_check_root_is_apart_from_the_ship_worlds(action_world, ship_world):
    """S-885#6: the session action_world is over ship_world with a check_root of its own."""
    assert action_world.ship is ship_world
    assert os.path.isdir(action_world.check_root)
    assert os.path.normcase(os.path.abspath(action_world.check_root)) != \
        os.path.normcase(os.path.abspath(ship_world.check_root))
