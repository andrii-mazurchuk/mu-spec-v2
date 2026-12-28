"""S-883: tests.acceptance.shipworld, the ship_check harness (S-925).

Modules under test are imported inside each test, so a module not yet written fails only the
tests that use it.
"""

import dataclasses
import http.server
import inspect
import os
import socket
import textwrap
import threading
import urllib.error
import urllib.request

import pytest

REACH_HOST = "127.0.0.1"
PROBE_TIMEOUT_S = 2.0
OTHER_FIELDS = ("answers_match", "reads_match", "run_ids_well_formed")


def _raw_ship_world():
    """The generator function under the ship_world fixture, to drive set-up and teardown by hand."""
    from tests.acceptance import shipworld

    fixture = shipworld.ship_world
    raw = getattr(fixture, "__wrapped__", None)
    if raw is None:
        raw = fixture._get_wrapped_function()
    return raw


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


def _refuses(port: int) -> bool:
    try:
        with socket.create_connection((REACH_HOST, port), timeout=10):
            return False
    except ConnectionRefusedError:
        return True


def _patch_run_scenario(monkeypatch, fake) -> None:
    from shipcheck import judge
    from tests.acceptance import shipworld

    monkeypatch.setattr(shipworld, "run_scenario", fake)
    monkeypatch.setattr(judge, "run_scenario", fake)


def _verdict(**overrides):
    from shipcheck.judge import ScenarioVerdict

    fields = dict(name="empty_repo", requests_match=True, answers_match=True, reads_match=True,
                  run_ids_well_formed=True, foreign=(), passed=True)
    fields.update(overrides)
    return ScenarioVerdict(**fields)


# ---- S-925#1 -------------------------------------------------------------------------------------


def test_world_holds_two_units_from_different_installs(acceptance_inputs, tmp_path_factory):
    """S-925#1: running and rebuilt from the inputs' two installs, each holding a unit; the rest as declared."""
    from shipcheck.standin import StandIn
    from startcheck.inputs import holds_unit
    from startcheck.ownenv import own_env
    from tests.acceptance.shipworld import ShipWorld

    gen = _raw_ship_world()(acceptance_inputs, tmp_path_factory)
    world = next(gen)
    try:
        assert isinstance(world, ShipWorld)
        assert world.running.label == "running"
        assert world.rebuilt.label == "rebuilt"
        assert world.running.install_root == acceptance_inputs.running_install
        assert world.rebuilt.install_root == acceptance_inputs.rebuilt_install
        assert os.path.normcase(world.running.install_root) != os.path.normcase(world.rebuilt.install_root)
        assert holds_unit(world.running.install_root)
        assert holds_unit(world.rebuilt.install_root)
        assert os.path.isdir(world.check_root)
        assert os.listdir(world.check_root) == []
        assert world.pristine_store == acceptance_inputs.staged_store
        assert world.pristine_prompts == acceptance_inputs.pristine_prompts
        assert world.own_env == own_env()
        assert isinstance(world.standin, StandIn)
    finally:
        gen.close()


def test_session_fixture_gives_the_two_units(ship_world, acceptance_inputs):
    """S-925#1: the ship_world session fixture yields running first and rebuilt, from different installs."""
    from startcheck.inputs import holds_unit

    assert ship_world.running.install_root == acceptance_inputs.running_install
    assert ship_world.rebuilt.install_root == acceptance_inputs.rebuilt_install
    assert ship_world.running.install_root != ship_world.rebuilt.install_root
    assert holds_unit(ship_world.running.install_root) and holds_unit(ship_world.rebuilt.install_root)


def test_reference_naming_the_rebuilt_install_fails_through_not_a_unit(acceptance_inputs, tmp_path_factory):
    """S-925#1: a world whose reference install is the rebuilt one fails through NotAUnit, never a skip."""
    from startcheck.inputs import NotAUnit
    from tests.acceptance.conftest import REFERENCE_INSTALL_VAR

    bad = dataclasses.replace(acceptance_inputs, running_install=acceptance_inputs.rebuilt_install)
    gen = _raw_ship_world()(bad, tmp_path_factory)
    try:
        with pytest.raises(NotAUnit) as excinfo:
            next(gen)
    except pytest.skip.Exception as e:
        pytest.fail(f"NotAUnit must fail the test, never skip it: {e}")
    finally:
        gen.close()
    assert REFERENCE_INSTALL_VAR in excinfo.value.message
    assert not _health_answers()


# ---- S-925#2 -------------------------------------------------------------------------------------


def test_empty_repo_passes_over_the_two_real_units(ship_world):
    """S-925#2: ship_verdict(world, 'empty_repo') over the two real units passes."""
    from shipcheck.judge import ScenarioVerdict
    from tests.acceptance.shipworld import ship_verdict, verdict_text

    verdict = ship_verdict(ship_world, "empty_repo")
    assert isinstance(verdict, ScenarioVerdict)
    assert verdict.name == "empty_repo"
    assert verdict.passed is True, verdict_text(verdict)
    assert not _health_answers()


def test_name_outside_scenarios_fails_naming_it_without_a_start(ship_world, monkeypatch):
    """S-925#2: a name outside SCENARIOS fails the test naming it, and no unit is started."""
    from shipcheck import judge, launch
    from startcheck import runner
    from tests.acceptance import shipworld

    name = "s883_no_such_scenario"
    assert name not in judge.SCENARIOS
    calls = []

    def recorder(*args, **kwargs):
        calls.append(args)
        raise RuntimeError("a unit start or a scenario run for an unknown name")

    _patch_run_scenario(monkeypatch, recorder)
    for module in (shipworld, launch):
        if hasattr(module, "launch"):
            monkeypatch.setattr(module, "launch", recorder)
    for module in (shipworld, runner):
        if hasattr(module, "start"):
            monkeypatch.setattr(module, "start", recorder)

    text = _failure_text(lambda: shipworld.ship_verdict(ship_world, name))
    assert name in text
    assert calls == []
    assert not _health_answers()


# ---- S-925#3 -------------------------------------------------------------------------------------


def test_a_listener_left_on_the_healthy_port_fails_the_test(ship_world, monkeypatch):
    """S-925#3: run_scenario leaving a listener on HEALTHY_PORT fails with 'a unit outlived scenario <name>'."""
    from tests.acceptance import shipworld

    assert not _health_answers()
    left = []

    def leaves_listener(*args, **kwargs):
        left.append(_Listener())
        return _verdict()

    _patch_run_scenario(monkeypatch, leaves_listener)
    try:
        text = _failure_text(lambda: shipworld.ship_verdict(ship_world, "empty_repo"))
    finally:
        for listener in left:
            listener.close()
    assert "a unit outlived scenario empty_repo" in text
    assert left and "/health" in left[0].paths


def test_a_raise_still_runs_the_probe(ship_world, monkeypatch):
    """S-925#3: with run_scenario raising, the GET /health probe on HEALTHY_PORT still runs."""
    from tests.acceptance import shipworld

    assert not _health_answers()
    left = []

    def leaves_listener_and_raises(*args, **kwargs):
        left.append(_Listener())
        raise RuntimeError("s883 scenario broke")

    _patch_run_scenario(monkeypatch, leaves_listener_and_raises)
    try:
        with pytest.raises((RuntimeError, pytest.fail.Exception, AssertionError)):
            shipworld.ship_verdict(ship_world, "busy_second_press")
    finally:
        for listener in left:
            listener.close()
    assert left and "/health" in left[0].paths


def test_a_raise_with_a_free_port_passes_through_unchanged(ship_world, monkeypatch):
    """S-925#3: with run_scenario raising and the port free, the very same exception reaches the caller."""
    from tests.acceptance import shipworld

    assert not _health_answers()
    error = RuntimeError("s883 scenario broke")

    def raises(*args, **kwargs):
        raise error

    _patch_run_scenario(monkeypatch, raises)
    with pytest.raises(RuntimeError) as excinfo:
        shipworld.ship_verdict(ship_world, "empty_repo")
    assert excinfo.value is error


def test_a_return_with_a_free_port_is_the_verdict_unchanged(ship_world, monkeypatch):
    """S-925#3: run_scenario called with the world's parts and no launcher; its verdict returned unchanged."""
    from shipcheck import judge
    from tests.acceptance import shipworld

    real = judge.run_scenario
    verdict = _verdict(name="no_repo", reads_match=False, passed=False)
    seen = []

    def returns(*args, **kwargs):
        seen.append(inspect.signature(real).bind(*args, **kwargs))
        return verdict

    _patch_run_scenario(monkeypatch, returns)
    assert shipworld.ship_verdict(ship_world, "no_repo") is verdict
    assert len(seen) == 1
    bound = seen[0]
    bound.apply_defaults()
    a = bound.arguments
    assert a["sc"].name == "no_repo"
    assert a["sc"] == judge.scenario("no_repo")
    assert a["running"] is ship_world.running
    assert a["rebuilt"] is ship_world.rebuilt
    assert a["check_root"] == ship_world.check_root
    assert a["pristine_store"] == ship_world.pristine_store
    assert a["pristine_prompts"] == ship_world.pristine_prompts
    assert a["own_env"] == ship_world.own_env
    assert a["standin"] is ship_world.standin
    assert a["launcher"] is None
    assert a["foreign"] is None


# ---- S-925#4 -------------------------------------------------------------------------------------


@pytest.mark.parametrize("label", ["running", "rebuilt"])
def test_config_pair_equal_for_each_real_unit(ship_world, label):
    """S-925#4: config_pair gives equal configuration bytes with and without the stand-in, for each unit."""
    from tests.acceptance.shipworld import config_pair

    cmd = getattr(ship_world, label)
    with_standin, without = config_pair(ship_world, cmd)
    assert isinstance(with_standin, bytes) and isinstance(without, bytes)
    assert with_standin, "the configuration answer is not empty"
    assert with_standin == without
    assert not _health_answers()


def _direct_config(world, cmd) -> tuple[int, bytes]:
    """Restore, start cmd directly on the healthy variant, GET /config ourselves: (status, body)."""
    from startcheck.runner import restore, start, stop

    restore(world.check_root, world.pristine_store, world.pristine_prompts)
    started = start(cmd, "hhhhhh", world.check_root, world.own_env)
    try:
        assert started.outcome == "listening", (started.outcome, started.stderr[-2000:])
        try:
            with urllib.request.urlopen(f"http://{REACH_HOST}:{_healthy_port()}/config", timeout=10) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()
    finally:
        stop(started)


@pytest.mark.parametrize("label", ["running", "rebuilt"])
def test_config_pair_bytes_are_a_200_configuration_answer(ship_world, label):
    """S-925#4: each GET config_pair makes is answered 200: its bytes are the unit's 200 answer on /config."""
    from tests.acceptance.shipworld import config_pair

    cmd = getattr(ship_world, label)
    with_standin, without = config_pair(ship_world, cmd)
    status, body = _direct_config(ship_world, cmd)
    assert status == 200, body
    assert without == body
    assert with_standin == body
    assert b'"not found"' not in with_standin
    assert not _health_answers()


def test_config_route_and_variant_are_the_declared_literals():
    """S-925#4: config_pair GETs CONFIG_ROUTE '/config' with CONFIG_VARIANT 'hhhhhh' for its direct start."""
    from tests.acceptance import shipworld

    assert shipworld.CONFIG_ROUTE == "/config"
    assert shipworld.CONFIG_VARIANT == "hhhhhh"


FAKE_MAIN = '''
import http.server
import json
import socket


def _github_address():
    try:
        found = socket.getaddrinfo("api.github.com", 443, type=socket.SOCK_STREAM)
    except OSError:
        return "unresolved"
    return sorted({{"%s:%s" % (a[4][0], a[4][1]) for a in found}})


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/health":
            status, body = 200, b'{{"status": "ok"}}'
        elif self.path == "/config":
            status, body = 200, json.dumps({{"github_address": _github_address()}}).encode()
        else:
            status, body = 404, b'{{"error": "not found"}}'
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    http.server.ThreadingHTTPServer(("127.0.0.1", {port}), Handler).serve_forever()
'''


def test_config_pair_unequal_for_a_unit_reporting_its_github_address(ship_world, tmp_path):
    """S-925#4: a build reporting the GitHub address it reaches in /config gives unequal bytes."""
    from startcheck.runner import UnitCommand
    from tests.acceptance.shipworld import config_pair

    install = tmp_path / "s883-fake-install"
    package = install / "mu_spec"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("")
    (package / "main.py").write_text(textwrap.dedent(FAKE_MAIN.format(port=_healthy_port())))
    cmd = UnitCommand("rebuilt", str(install))

    with_standin, without = config_pair(ship_world, cmd)
    assert f"127.0.0.1:{ship_world.standin.port}".encode() in with_standin
    assert with_standin != without
    assert not _health_answers()


# ---- S-925#5 -------------------------------------------------------------------------------------


def test_verdict_text_names_false_fields_and_foreign_only():
    """S-925#5: requests_match False with foreign ('example.com',) is named; True fields are not."""
    from tests.acceptance.shipworld import verdict_text

    v = _verdict(name="adopt_open", requests_match=False, foreign=("example.com",), passed=False)
    text = verdict_text(v)
    assert text.startswith("adopt_open")
    assert "requests_match" in text
    assert "foreign: example.com" in text
    for field in OTHER_FIELDS:
        assert field not in text


def test_verdict_text_keeps_declared_order_and_leaves_empty_parts_out():
    """S-925#5: false fields in declared order, then foreign; a passing verdict is its name alone."""
    from tests.acceptance.shipworld import verdict_text

    v = _verdict(name="no_repo", requests_match=False, run_ids_well_formed=False,
                 foreign=("example.com",), passed=False)
    text = verdict_text(v)
    assert text.index("no_repo") < text.index("requests_match") < text.index("run_ids_well_formed") \
        < text.index("foreign: example.com")
    assert "answers_match" not in text and "reads_match" not in text

    clean = verdict_text(_verdict(name="empty_repo"))
    assert clean.strip() == "empty_repo"
    assert "foreign" not in clean


# ---- S-925#6 -------------------------------------------------------------------------------------


def test_standin_port_refuses_after_teardown(acceptance_inputs, tmp_path_factory):
    """S-925#6: after ship_world's teardown the stand-in's port refuses a connection."""
    gen = _raw_ship_world()(acceptance_inputs, tmp_path_factory)
    world = next(gen)
    port = world.standin.port
    try:
        assert not _refuses(port), "the stand-in listens while the world is up"
    finally:
        with pytest.raises(StopIteration):
            next(gen)
    assert _refuses(port)


def test_standin_closed_when_the_session_ends_in_error(acceptance_inputs, tmp_path_factory):
    """S-925#6: teardown after a raise into the fixture still closes the stand-in."""
    gen = _raw_ship_world()(acceptance_inputs, tmp_path_factory)
    world = next(gen)
    port = world.standin.port
    assert not _refuses(port)
    with pytest.raises(RuntimeError):
        gen.throw(RuntimeError("s883 session broke"))
    assert _refuses(port)
