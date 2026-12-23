"""unitcheck.launch: the shared interposed launch, its InterposedLauncher and Control.

test_launch_start_module_env_and_tags launches a scratch install whose start module (S-692 ENTRY_FILE)
reports what it was given and makes one lookup and one GitHub request; test_restart_children_and_refusals
covers restart, a spawned child, a __main__-only install, the loopback refusal and the launcher's own
starts through S-692; test_seeded_launch_form covers the one seeded launch form. All use a session's
StandIn and Neighbour. The modules under test are imported inside each test, so while they are absent
only these tests fail.
"""

import http.client
import json
import os
import socket
import sys
import threading
import time
from pathlib import Path

WAIT = 60.0


def R(n):
    return b'{"kind":"probe","n":%d}\n' % n


# The start module of the launch and restart units. Under __main__ it notes its name, environment, flags
# and the interposer's LaunchArgs in <install>/seen.json, appends R(1) when "startup" is set, and serves
# /health. /w makes one lookup and one GitHub request when "reach" is set, then appends the next R(n);
# /c runs work(500) in a spawn-context child and answers its exit code. The log is LOG_REL under the
# state dir's projects folder, or under the state dir itself when "projects" is None.
UNIT_MAIN = r'''
import http.client, itertools, json, multiprocessing, os, socket, sys, traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

CONFIG = %r
LOG_REL, PROJECTS = CONFIG["log_rel"], CONFIG["projects"]
COUNT = itertools.count(1)


def work(n):
    for i in range(n):
        try:
            socket.getaddrinfo("n" + str(i) + ".invalid", 80)
        except socket.gaierror:
            pass


def note(what):
    with open(os.path.join(CONFIG["install"], "errors.txt"), "a") as f:
        f.write(what + "\n")


def append():
    base = Path(os.environ[CONFIG["state"]])
    path = base / LOG_REL if PROJECTS is None else base / PROJECTS / LOG_REL
    data = b'{"kind":"probe","n":' + str(next(COUNT)).encode() + b'}\n'
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "ab") as f:
            f.write(data)
    except OSError:
        pass


def reach():
    try:
        socket.getaddrinfo("nope.invalid", 80)
    except OSError:
        pass
    try:
        conn = http.client.HTTPSConnection(CONFIG["github"], 443, timeout=10)
        conn.request("GET", "/user")
        conn.getresponse().read()
        conn.close()
    except Exception:
        note(traceback.format_exc())


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = b"{}"
        if self.path == "/w":
            if CONFIG["reach"]:
                reach()
            append()
        elif self.path == "/c":
            child = multiprocessing.get_context("spawn").Process(target=work, args=(500,))
            child.start()
            child.join()
            body = str(child.exitcode).encode()
        elif self.path != "/health":
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    interposer = sys.modules.get("unitcheck.interposer")
    seen = {"name": __name__, "env": dict(os.environ), "flags": sys.orig_argv[1:3],
            "args": repr(getattr(interposer, "_ARGS", None))}
    with open(os.path.join(CONFIG["install"], "seen.json"), "w") as f:
        json.dump(seen, f)
    if CONFIG["startup"]:
        append()
    ThreadingHTTPServer((os.environ[CONFIG["host"]], int(os.environ[CONFIG["port"]])), Handler).serve_forever()
'''

# A package __main__ that would serve /health, noting each request line it answers; never a unit's start.
PACKAGE_MAIN = r'''
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CONFIG = %r


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        with open(CONFIG["heard"], "a") as f:
            f.write(self.requestline + "\n")
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"{}")

    def log_message(self, *args):
        pass


ThreadingHTTPServer((os.environ[CONFIG["host"]], int(os.environ[CONFIG["port"]])), Handler).serve_forever()
'''

# A start module that exits 1 at once.
EXIT_MAIN = r'''
import sys

CONFIG = %r

if __name__ == "__main__":
    sys.exit(1)
'''

# The start module of the seeded launch form: notes its seed, hash randomisation and hash('x') in
# <install>/seen-<pid>.json, has a spawn-context child note its own in <install>/child-<pid>.json, then
# serves /health.
SEED_MAIN = r'''
import json, multiprocessing, os, sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CONFIG = %r


def child(path):
    with open(path, "w") as f:
        json.dump({"seed": os.environ.get("PYTHONHASHSEED"), "hash": hash("x")}, f)


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != "/health":
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"{}")

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    pid = str(os.getpid())
    with open(os.path.join(CONFIG["install"], "seen-" + pid + ".json"), "w") as f:
        json.dump({"seed": os.environ.get("PYTHONHASHSEED"), "rand": sys.flags.hash_randomization,
                   "hash": hash("x")}, f)
    process = multiprocessing.get_context("spawn").Process(
        target=child, args=(os.path.join(CONFIG["install"], "child-" + pid + ".json"),))
    process.start()
    process.join()
    ThreadingHTTPServer((os.environ[CONFIG["host"]], int(os.environ[CONFIG["port"]])), Handler).serve_forever()
'''


def start_install(install, template, **config):
    """A scratch install: mu_spec/__init__.py empty and the start module at ENTRY_FILE, no __main__."""
    from mu_spec.outside import ENV_NAMES
    from startcheck.runner import ENTRY_FILE

    config = {"install": str(install), "host": ENV_NAMES["host"], "port": ENV_NAMES["port"], **config}
    entry = Path(os.path.join(str(install), *ENTRY_FILE))
    entry.parent.mkdir(parents=True)
    (entry.parent / "__init__.py").write_text("")
    entry.write_text(template % (config,))
    return install


def unit_config(log_rel, under_projects=True, startup=True, reach=True):
    from mu_spec.outside import ENV_NAMES, PROJECTS_SUBDIR
    from shipcheck.standin import GITHUB_HOST

    return {"log_rel": log_rel, "projects": PROJECTS_SUBDIR if under_projects else None,
            "state": ENV_NAMES["state_dir"], "github": GITHUB_HOST, "startup": startup, "reach": reach}


def log_rel(root):
    """LOG_REL: the followed log relative to the projects folder, computed in the test process."""
    from mu_spec.codec import log_path
    from mu_spec.outside import PROJECTS_SUBDIR
    from startcheck.variants import STORE

    projects = Path(root) / STORE / PROJECTS_SUBDIR
    return os.path.relpath(log_path(projects), projects)


def check_root(tmp_path, name="check"):
    """A check root and its pristine copies, the store holding projects/."""
    root = tmp_path / name
    root.mkdir()
    pristine_store = tmp_path / f"{name}-store"
    (pristine_store / "projects").mkdir(parents=True)
    pristine_prompts = tmp_path / f"{name}-prompts"
    pristine_prompts.mkdir()
    return str(root), str(pristine_store), str(pristine_prompts)


def reset(session):
    from shipcheck.standin import Script

    session.standin.reset(Script(issues=(), links=(), next_number=1, next_id=1, user={"login": "x"}, push=True,
                                 refuse={}, unanswered=frozenset(), hold=None))
    session.neighbour.set("present")


def get(port, path):
    from startcheck.runner import REACH_HOST

    conn = http.client.HTTPConnection(REACH_HOST, port, timeout=WAIT)
    try:
        conn.request("GET", path)
        response = conn.getresponse()
        return response.status, response.read()
    finally:
        conn.close()


def read(path):
    return path.read_text() if path.exists() else ""


def s311_names():
    from mu_spec.config import ROOT_NAME, VALUE_NAMES
    from startcheck.variants import PASS_THROUGH

    return set(PASS_THROUGH) | set(VALUE_NAMES) | {ROOT_NAME}


class Heard:
    """A listener on one port that notes the first line of every request it is sent and answers none."""

    def __init__(self, host, port):
        self.lines = []
        self._sock = socket.create_server((host, port))
        self._sock.settimeout(0.1)
        self._closed = False
        self._thread = threading.Thread(target=self._accept, daemon=True)
        self._thread.start()

    def _accept(self):
        while not self._closed:
            try:
                conn, _ = self._sock.accept()
            except OSError:
                continue
            conn.settimeout(1.0)
            try:
                self.lines.append(conn.recv(1024).split(b"\r\n")[0].decode("latin-1"))
            except OSError:
                pass
            conn.close()

    def close(self):
        self._closed = True
        self._thread.join()
        self._sock.close()


def test_launch_start_module_env_and_tags(tmp_path, monkeypatch):
    from mu_spec.codec import log_path
    from mu_spec.outside import PROJECTS_SUBDIR
    from shipcheck.standin import CERT_FIXTURE
    from startcheck.ownenv import own_env as own_environment
    from startcheck.runner import ENTRY_MODULE, UnitCommand, restore, start_env, stop
    from startcheck.variants import STORE
    from unitcheck.interposer import LaunchArgs, calibrate
    from unitcheck.launch import EXTRA_ENV_NAMES, INTERPOSED_BOOTSTRAP, START_SPAN, followed_log, launch
    from unitcheck.session import open_session

    root, pristine_store, pristine_prompts = check_root(tmp_path)
    projects = Path(root) / STORE / PROJECTS_SUBDIR
    rel = log_rel(root)

    # The bootstrap runs the start module as __main__, the followed log is the projects location's.
    assert INTERPOSED_BOOTSTRAP.endswith("runpy.run_module('mu_spec.main', run_name='__main__', alter_sys=True)")
    assert "run_module('mu_spec'," not in INTERPOSED_BOOTSTRAP
    assert repr(ENTRY_MODULE) in INTERPOSED_BOOTSTRAP
    assert followed_log(root) == log_path(projects)
    assert EXTRA_ENV_NAMES == ("SSL_CERT_FILE",)
    assert not [n for n in EXTRA_ENV_NAMES if n.startswith("PYTHON")]
    assert not set(EXTRA_ENV_NAMES) & s311_names()

    install = start_install(tmp_path / "install", UNIT_MAIN, **unit_config(rel))
    cmd = UnitCommand("u", str(install))
    unfollowed = start_install(tmp_path / "unfollowed", UNIT_MAIN, **unit_config(rel, under_projects=False))
    cmd2 = UnitCommand("u", str(unfollowed))
    monkeypatch.setenv("UNITCHECK_SENTINEL", "1")
    own_env = own_environment()

    session = open_session(own_env)
    started = []
    try:
        reset(session)
        restore(root, pristine_store, pristine_prompts)

        # Action 1: one call, synced as call 3.
        it = launch(cmd, root, own_env, session.standin, session.neighbour)
        started.append(it.started)
        assert get(it.started.port, "/w")[0] == 200
        it.control.sync(3)
        problems = read(install / "errors.txt")

        # The start module ran as __main__ under ('-s',), with exactly the start's environment.
        seen = json.loads((install / "seen.json").read_text())
        assert seen["name"] == "__main__", seen["name"]
        assert seen["flags"] == ["-s", "-c"], seen["flags"]
        env = {k: v for k, v in seen["env"].items() if not k.startswith("=")}
        assert env == dict(start_env(cmd, "hhhhhh", root, own_env), SSL_CERT_FILE=CERT_FIXTURE)
        assert env["PYTHONHASHSEED"] == "0"
        if sys.platform == "win32":
            assert "SYSTEMROOT" in env
        assert "UNITCHECK_SENTINEL" not in env

        # The bootstrap gave the interposer tuple addresses and the check's calibrated numeric errors.
        args = eval(seen["args"], {"__builtins__": {}, "LaunchArgs": LaunchArgs})
        for field in ("control", "standin", "neighbour_tcp", "neighbour_udp"):
            assert isinstance(getattr(args, field), tuple), (field, seen["args"])
        assert args.numeric_errors == calibrate(), (args.numeric_errors, calibrate())

        # Start-up's record is tagged START_SPAN, the call's by its sync; the projects location is followed.
        records = it.control.records()
        assert [(r.ordinal, r.call, r.data, r.outcome) for r in records] == [
            (1, START_SPAN, R(1), "passed"), (2, 3, R(2), "passed")], records
        assert it.log == followed_log(root)
        assert it.log.read_bytes() == R(1) + R(2)

        attempts = it.control.attempts()
        lookups = [a for a in attempts if a.op == "lookup" and a.name == "nope.invalid"]
        assert [(a.process, a.call) for a in lookups] == [(0, 3)], attempts
        assert isinstance(lookups[0].at, float), lookups

        # The GitHub connect reached the stand-in, and not the neighbour.
        assert [(r.method, r.path) for r in session.standin.log()] == [("GET", "/user")], problems
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline:
            assert not [r for r in session.neighbour.reached() if r.transport == "tcp"], problems
            time.sleep(0.1)

        # Action 2: k-th counts from the mode's arrival, next == 3, so ordinal 4 fails.
        it.control.set_mode("kth", 2)
        assert get(it.started.port, "/w")[0] == 200
        assert get(it.started.port, "/w")[0] == 200
        it.control.sync(5)
        outcomes = {r.ordinal: r.outcome for r in it.control.records()}
        assert (outcomes.get(3), outcomes.get(4)) == ("passed", "failed"), it.control.records()
        assert it.log.read_bytes() == R(1) + R(2) + R(3)
        stop(it.started)
        started.remove(it.started)

        # Action 3: a unit writing to log_path(<state dir>) has nothing reported.
        root2, pristine_store2, pristine_prompts2 = check_root(tmp_path, "check2")
        restore(root2, pristine_store2, pristine_prompts2)
        it3 = launch(cmd2, root2, own_env, session.standin, session.neighbour)
        started.append(it3.started)
        assert get(it3.started.port, "/w")[0] == 200
        it3.control.sync(0)
        assert it3.control.records() == (), it3.control.records()
    finally:
        for s in started:
            stop(s)
        session.neighbour.set("present")
        session.close()


def test_restart_children_and_refusals(tmp_path, monkeypatch):
    import unitcheck.launch
    from mu_spec.outside import ENV_NAMES
    from startcheck.ownenv import own_env as own_environment
    from startcheck.runner import HEALTHY_PORT, REACH_HOST, Prepared, UnitCommand, restore, start, stop
    from startcheck.variants import environment
    from unitcheck.launch import (
        FINAL_SPAN,
        START_VARIANT,
        InterposedLauncher,
        LaunchError,
        launch,
        restart,
    )
    from unitcheck.session import open_session

    root, pristine_store, pristine_prompts = check_root(tmp_path)
    rel = log_rel(root)
    install = start_install(tmp_path / "install", UNIT_MAIN, **unit_config(rel, startup=False, reach=False))
    cmd = UnitCommand("u", str(install))
    exit_cmd = UnitCommand("u", str(start_install(tmp_path / "exits", EXIT_MAIN)))

    # An install whose package holds only a __main__ module, and no ENTRY_FILE.
    heard_path = tmp_path / "package-heard.txt"
    package = tmp_path / "package" / "mu_spec"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("")
    (package / "__main__.py").write_text(PACKAGE_MAIN % (
        {"heard": str(heard_path), "host": ENV_NAMES["host"], "port": ENV_NAMES["port"]},))
    package_cmd = UnitCommand("pkg", str(package.parent))

    own_env = own_environment()
    session = open_session(own_env)
    started = []
    try:
        reset(session)

        # Refusal: a host that is a name, not a numeric loopback address, starts nothing.
        calls = []
        with monkeypatch.context() as m:
            m.setattr(unitcheck.launch, "environment",
                      lambda v, r, e: {**environment(v, r, e), ENV_NAMES["host"]: "localhost"})
            m.setattr(unitcheck.launch, "start", lambda *a, **kw: calls.append((a, kw)))
            try:
                launch(cmd, root, own_env, session.standin, session.neighbour)
            except LaunchError:
                pass
            else:
                raise AssertionError("launch under a 'localhost' host did not raise LaunchError")
        assert calls == []

        # Never hello: ready gives False within its time and raises nothing.
        launcher = InterposedLauncher(session.standin, session.neighbour)
        lone = launcher.prepare(cmd, root)
        began = time.monotonic()
        assert lone.ready(1.0) is False
        assert time.monotonic() - began < 1.5
        lone.done()

        # prepare twice: two documents, two control ports, two Controls; another launcher's is unknown.
        other = InterposedLauncher(session.standin, session.neighbour)
        p1, p2 = launcher.prepare(cmd, root), launcher.prepare(cmd, root)
        p3 = other.prepare(cmd, root)
        try:
            port1 = json.loads(p1.argv[5])["control"][1]
            port2 = json.loads(p2.argv[5])["control"][1]
            assert port1 != port2
            assert launcher.control(p1) is not launcher.control(p2)
            try:
                launcher.control(p3)
            except KeyError:
                pass
            else:
                raise AssertionError("control() of another launcher's Prepared did not raise KeyError")
        finally:
            for p in (p1, p2, p3):
                p.done()

        # __main__ only: the package's __main__ is never a unit's start, so the start ends 'exited'.
        restore(root, pristine_store, pristine_prompts)
        bare = start(package_cmd, START_VARIANT, root, own_env, InterposedLauncher(session.standin, session.neighbour))
        if bare.outcome == "listening":
            started.append(bare)
        assert bare.outcome == "exited", (bare.outcome, bare.stdout, bare.stderr)
        assert bare.exit_code not in (None, 0), bare.exit_code
        assert read(heard_path) == "", read(heard_path)

        # Exits: S-692 classes the start; ready said True once the hello came, and no /health was asked.
        # 'hhxhhh' has no reach port, so the listener sits on the healthy port a /health poll would ask;
        # it opens inside ready, after the runner's check that the port refuses.
        answers = []
        heard = []

        class Watched:
            def __init__(self):
                self.inner = InterposedLauncher(session.standin, session.neighbour)

            def prepare(self, c, r):
                p = self.inner.prepare(c, r)

                def ready(seconds_left):
                    if not heard:
                        heard.append(Heard(REACH_HOST, HEALTHY_PORT))
                    answers.append(p.ready(seconds_left))
                    return answers[-1]

                return Prepared(p.argv, p.extra_env, ready, p.done)

        restore(root, pristine_store, pristine_prompts)
        try:
            exited = start(exit_cmd, "hhxhhh", root, own_env, Watched())
            time.sleep(0.5)
        finally:
            for h in heard:
                h.close()
        assert exited.outcome == "exited", (exited.stdout, exited.stderr)
        assert exited.exit_code == 1
        assert answers == [True], answers
        assert [line for h in heard for line in h.lines if "/health" in line] == [], heard[0].lines

        # Restart: the last report of the stopped process is FINAL_SPAN; the new one counts from 1.
        restore(root, pristine_store, pristine_prompts)
        it = launch(cmd, root, own_env, session.standin, session.neighbour)
        started.append(it.started)
        assert get(it.started.port, "/w")[0] == 200
        it.control.sync(0)
        assert get(it.started.port, "/w")[0] == 200
        it2 = restart(it, cmd, root, own_env, session.standin, session.neighbour)
        started.append(it2.started)
        last = it.control.records()[-1]
        assert (last.ordinal, last.call) == (2, FINAL_SPAN), it.control.records()
        assert it2.control is not it.control

        # Child: a spawn child whose target is the start module's work runs as process 1, and sync holds it.
        assert get(it2.started.port, "/w")[0] == 200
        status, body = get(it2.started.port, "/c")
        assert (status, body) == (200, b"0"), (status, body)
        it2.control.sync(0)
        assert it2.control.records()[0].ordinal == 1, it2.control.records()
        attempts = it2.control.attempts()
        spawns = [a for a in attempts if a.op == "spawn"]
        # On POSIX the first spawn also starts the resource tracker, covered as S-705's TRACKER_PROCESS.
        expected = [(0, 1)]
        if sys.platform != "win32":
            from unitcheck.spawned import TRACKER_PROCESS

            expected = sorted([(0, 1), (0, TRACKER_PROCESS)])
        assert sorted((a.process, a.child) for a in spawns) == expected, spawns
        child = [a for a in attempts if a.op == "lookup" and a.process == 1]
        assert sorted(a.name for a in child) == sorted(f"n{i}.invalid" for i in range(500)), len(child)
        assert {a.call for a in child} == {0}, {a.call for a in child}
    finally:
        for s in started:
            stop(s)
        session.neighbour.set("present")
        session.close()


def test_seeded_launch_form(tmp_path):
    from startcheck.ownenv import own_env as own_environment
    from startcheck.runner import RunnerError, UnitCommand, interpreter_flags, restore, start, stop
    from unitcheck.launch import START_VARIANT, InterposedLauncher
    from unitcheck.session import open_session

    install = start_install(tmp_path / "install", SEED_MAIN)
    c0 = UnitCommand("u", str(install))
    c7 = UnitCommand("u", str(install), hash_seed=7)
    pythonpath = tmp_path / "pythonpath"
    pythonpath.mkdir()
    own_env = dict(own_environment(), PYTHONHASHSEED="123", PYTHONPATH=str(pythonpath))
    roots = {name: check_root(tmp_path, name) for name in ("a", "b", "c")}

    session = open_session(own_environment())
    started = []
    try:
        reset(session)
        L = InterposedLauncher(session.standin, session.neighbour)

        # Static: the argv flags are interpreter_flags(c), ('-s',), and extra_env adds SSL_CERT_FILE only.
        for c in (c0, c7):
            p = L.prepare(c, roots["a"][0])
            try:
                i = p.argv.index("-c")
                assert p.argv[0] == sys.executable, p.argv
                assert tuple(p.argv[1:i]) == interpreter_flags(c) == ("-s",), p.argv
                assert "-I" not in p.argv[1:i] and "-E" not in p.argv[1:i], p.argv
                assert set(p.extra_env) == {"SSL_CERT_FILE"}, p.extra_env
                assert not [k for k in p.extra_env if k.startswith("PYTHON")], p.extra_env
            finally:
                p.done()

        # Three starts: c0 twice, then c7; each reports itself and its spawn child.
        reports = []
        for c, name in ((c0, "a"), (c0, "b"), (c7, "c")):
            root, pristine_store, pristine_prompts = roots[name]
            restore(root, pristine_store, pristine_prompts)
            before = set(install.glob("seen-*.json"))
            try:
                it = start(c, START_VARIANT, root, own_env, L)
            except RunnerError as e:
                raise AssertionError(f"S-692 start of {c} through InterposedLauncher raised {e!r}") from e
            started.append(it)
            assert it.outcome == "listening", (it.outcome, it.stdout, it.stderr)
            stop(it)
            started.remove(it)
            new = sorted(set(install.glob("seen-*.json")) - before)
            assert len(new) == 1, new
            pid = new[0].name[len("seen-"):-len(".json")]
            reports.append((json.loads(new[0].read_text()),
                            json.loads((install / f"child-{pid}.json").read_text())))

        # CPython reports hash_randomization 0 only for PYTHONHASHSEED '0'; the fixed seed 7 reports 1,
        # its reproducibility shown by the child's hash equalling the parent's, both under seed 7.
        (a, _), (b, _), (c, _) = reports
        assert (a["seed"], a["rand"]) == ("0", 0), a
        assert (b["seed"], b["rand"]) == ("0", 0), b
        assert a["hash"] == b["hash"], (a, b)
        assert (c["seed"], c["rand"]) == ("7", 1), c
        assert c["hash"] != a["hash"], (a, c)
        for parent, child in reports:
            assert child["seed"] == parent["seed"], (parent, child)
            assert child["hash"] == parent["hash"], (parent, child)
    finally:
        for s in started:
            stop(s)
        session.neighbour.set("present")
        session.close()
