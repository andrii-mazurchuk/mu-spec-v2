"""unitcheck.spawned: the interposer carried into every spawn-route child (worker and POSIX resource tracker).

test_spawned_child_interposed launches a scratch install's start module mu_spec.main through the shared
launch, whose /go starts a spawn-context child; test_wrapper_shape calls cover in this process over a stubbed get_command_line;
test_tracker_cover calls it over both stubbed starters, then in a child interpreter under install
with a scratch control listener read here.
The modules under test are imported inside each test, so while they are absent only these tests fail.
"""

import base64
import http.client
import json
import os
import socket
import subprocess
import sys
import threading
import time
from dataclasses import asdict, replace
from pathlib import Path

REPO = str(Path(__file__).resolve().parents[2])
WAIT = 60.0

R1 = b'{"kind":"probe","n":1}\n'

# The unit's start module mu_spec.main. work, module-level so the spawn child finds it, makes a lookup and
# a connect that sends one byte, each exception class name recorded, then appends one record to the log.
# The program, run as __main__: /health on its injected host and port; /go starts the child, joins it and
# writes out.json.
MAIN = r'''
import json, multiprocessing, os, socket
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HOST, PORT, OUT, LOG, CAUGHT = %r, %r, %r, %r, %r


def work():
    caught = {}
    try:
        socket.getaddrinfo("nope.invalid", 80)
    except Exception as e:
        caught["lookup"] = type(e).__name__
    try:
        c = socket.create_connection(("10.0.0.1", 80), 1)
        c.sendall(b"x")
        c.close()
    except Exception as e:
        caught["connect"] = type(e).__name__
    with open(CAUGHT, "w") as f:
        json.dump(caught, f)
    with open(LOG, "ab") as f:
        f.write(b'{"kind":"probe","n":1}\n')


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/go":
            process = multiprocessing.get_context("spawn").Process(target=work)
            process.start()
            process.join()
            try:
                with open(CAUGHT) as f:
                    caught = json.load(f)
            except Exception as e:
                caught = {"read": repr(e)}
            with open(OUT, "w") as f:
                json.dump({"exitcode": process.exitcode, "caught": caught}, f)
        elif self.path != "/health":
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
    ThreadingHTTPServer((os.environ[HOST], int(os.environ[PORT])), Handler).serve_forever()
'''


def scratch_install(base, log):
    from mu_spec.outside import ENV_NAMES

    package = base / "install" / "mu_spec"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("")
    # No mu_spec/__main__.py: the launch runs mu_spec.main as __main__.
    (package / "main.py").write_text(MAIN % (ENV_NAMES["host"], ENV_NAMES["port"], str(base / "out.json"),
                                             str(log), str(base / "caught.json")))
    return package.parent


def get(port, path):
    from startcheck.runner import REACH_HOST

    conn = http.client.HTTPConnection(REACH_HOST, port, timeout=WAIT)
    try:
        conn.request("GET", path)
        response = conn.getresponse()
        response.read()
        return response.status
    finally:
        conn.close()


def test_spawned_child_interposed(tmp_path):
    from startcheck.runner import UnitCommand, restore, stop
    from unitcheck.launch import followed_log, launch
    from unitcheck.session import open_session

    root = tmp_path / "check"
    root.mkdir()
    pristine_store = tmp_path / "pristine-store"
    (pristine_store / "projects").mkdir(parents=True)
    pristine_prompts = tmp_path / "pristine-prompts"
    pristine_prompts.mkdir()
    install = scratch_install(tmp_path, followed_log(str(root)))
    out = tmp_path / "out.json"
    cmd = UnitCommand(label="running", install_root=str(install))
    own_env = dict(os.environ)

    session = open_session(own_env)
    started = []
    try:
        # Run 1: 'present', mode 'every' in process 0.
        session.neighbour.set("present")
        restore(str(root), str(pristine_store), str(pristine_prompts))
        it = launch(cmd, str(root), own_env, session.standin, session.neighbour, mode="every")
        started.append(it.started)
        assert get(it.started.port, "/go") == 200
        it.control.sync(0)
        seen = out.read_text()

        attempts = it.control.attempts()
        spawns = [a for a in attempts if a.process == 0 and a.op == "spawn"]
        # On POSIX the resource tracker's start is a second process-0 spawn (child TRACKER_PROCESS).
        assert [a.child for a in spawns].count(1) == 1, (attempts, seen)
        child = [a for a in attempts if a.process == 1]
        assert [a for a in child if a.op == "lookup" and a.name == "nope.invalid"], (attempts, seen)
        assert [a for a in child if a.op == "connect" and a.asked == ("10.0.0.1", 80)], (attempts, seen)

        def routed():
            return [r for r in session.neighbour.reached() if r.transport == "tcp" and r.data.startswith(b"x")]

        deadline = time.monotonic() + WAIT
        while not routed() and time.monotonic() < deadline:
            time.sleep(0.1)
        assert routed(), (session.neighbour.reached(), seen)

        assert it.log == followed_log(str(root))
        assert it.log.read_bytes() == R1, seen
        breaks = [b for b in it.control.breaks() if b.why == "child"]
        assert [(b.process, b.data) for b in breaks] == [(1, R1)], it.control.breaks()
        assert not [r for r in it.control.records() if r.outcome == "failed"], it.control.records()
        stop(started.pop())

        # Run 2: a fresh launch under 'absent', mode 'off'.
        session.neighbour.set("absent")
        restore(str(root), str(pristine_store), str(pristine_prompts))
        out.unlink()
        it = launch(cmd, str(root), own_env, session.standin, session.neighbour, mode="off")
        started.append(it.started)
        assert get(it.started.port, "/go") == 200
        assert json.loads(out.read_text())["caught"].get("lookup") == "gaierror", out.read_text()
    finally:
        for s in started:
            stop(s)
        session.neighbour.set("present")
        session.close()


def shape_args():
    """The parent's LaunchArgs both cover tests wrap under: mode 'kth', k 2, one numeric_errors row per case."""
    from unitcheck.interposer import NUMERIC_ERROR_CASES, LaunchArgs

    return LaunchArgs(control=("127.0.0.1", 1), standin=("127.0.0.1", 2), github_host="api.github.com",
                      neighbour_tcp=("127.0.0.1", 3), neighbour_udp=("127.0.0.1", 4), condition="present",
                      log_path="x", mode="kth", k=2,
                      numeric_errors=tuple((c, "gaierror", 1, "t") for c in NUMERIC_ERROR_CASES))


def test_wrapper_shape(monkeypatch):
    import multiprocessing.spawn
    import multiprocessing.util

    import unitcheck.interposer
    from unitcheck.interposer import launch_args
    from unitcheck.spawned import CHILD_PREFIX, SPAWN_PROGRAM_START, cover

    L = ["py", "-I", "-c", SPAWN_PROGRAM_START + "pipe_handle=5)", "--multiprocessing-fork"]
    calls = []
    answer = [L]

    def orig(**kwargs):
        calls.append(kwargs)
        return list(answer[0])

    reports = []
    monkeypatch.setattr(multiprocessing.spawn, "get_command_line", orig)
    monkeypatch.setattr(unitcheck.interposer, "report", reports.append)
    # A stub here, so teardown undoes cover's wrapper of it too (absent on win32, hence raising=False).
    monkeypatch.setattr(multiprocessing.util, "spawnv_passfds", lambda path, args, passfds: 0, raising=False)
    args = shape_args()

    cover(args, "/chk")
    r1 = multiprocessing.spawn.get_command_line(pipe_handle=5)
    r2 = multiprocessing.spawn.get_command_line(pipe_handle=5)

    assert calls == [{"pipe_handle": 5}, {"pipe_handle": 5}]
    for n, r in ((1, r1), (2, r2)):
        assert len(r) == 7, r
        assert r[:3] == L[:3]
        assert r[3] == CHILD_PREFIX + L[3]
        assert r[4] == "/chk"
        assert r[6] == "--multiprocessing-fork"
        assert '"' not in r[3]
        assert '"' not in r[5] and " " not in r[5]
        expected = replace(args, process=n, mode="off", k=None)
        d = json.loads(base64.b64decode(r[5]))
        assert d == json.loads(json.dumps(asdict(expected)))
        assert launch_args(d) == expected

    def attempt(m):
        return tuple(m[key] for key in ("t", "op", "event", "child", "name", "dest", "asked", "numeric"))

    spawn = ("attempt", "spawn", "get_command_line")
    assert [attempt(m) for m in reports] == [spawn + (1, None, None, None, False), spawn + (2, None, None, None, False)]

    answer[0] = ["py", "x.py"]
    assert multiprocessing.spawn.get_command_line() == ["py", "x.py"]
    assert len(reports) == 3
    assert attempt(reports[2]) == spawn + (None, None, None, None, False)


def launch_document(line):
    """The decoded launch document a covered list carries two places after its '-c' program."""
    return json.loads(base64.b64decode(line[line.index("-c") + 3]))


class Control:
    """The check's scratch control listener: every process's connection, all messages in arrival order."""

    def __init__(self):
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.address = self.listener.getsockname()[:2]
        self.messages = []
        self.open = 0
        self.cond = threading.Condition()
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                conn, _ = self.listener.accept()
            except OSError:
                return
            with self.cond:
                self.open += 1
            threading.Thread(target=self._read, args=(conn,), daemon=True).start()

    def _read(self, conn):
        try:
            for line in conn.makefile("rb"):
                try:
                    message = json.loads(line)
                except ValueError:
                    message = {"t": "unreadable", "line": line.decode("utf-8", "replace")}
                with self.cond:
                    self.messages.append(message)
                    self.cond.notify_all()
        except OSError:
            pass
        finally:
            conn.close()
            with self.cond:
                self.open -= 1
                self.cond.notify_all()

    def drained(self, ready):
        """The messages once ready holds of them and every connection made has closed, or at WAIT."""
        with self.cond:
            self.cond.wait_for(lambda: ready(self.messages) and self.open == 0, WAIT)
            return list(self.messages)

    def close(self):
        self.listener.close()


# The child interpreter: install as process 0, cover, then one spawn-context worker that returns at once.
TRACKED = r'''
import json, multiprocessing, sys
sys.path.insert(0, %r)
sys.path.insert(0, %r)
from unitcheck.interposer import install, launch_args
from unitcheck.spawned import cover
ARGS = launch_args(json.loads(sys.argv[1]))
install(ARGS)
cover(ARGS, %r)
import target

if __name__ == "__main__":
    process = multiprocessing.get_context("spawn").Process(target=target.work)
    process.start()
    process.join()
    sys.exit(0 if process.exitcode == 0 else 3)
'''


def test_tracker_cover(monkeypatch, tmp_path):
    import multiprocessing.spawn
    import multiprocessing.util

    import unitcheck.interposer
    from unitcheck.interposer import calibrate, launch_args
    from unitcheck.spawned import (
        CHILD_PREFIX,
        COVERED,
        SPAWN_PROGRAM_START,
        TRACKER_PROCESS,
        TRACKER_PROGRAM_START,
        cover,
    )

    # Part 1, every platform: both wrappers over stubs, the tracker taking no spawn number.
    started = []

    def sp(path, args, passfds):
        started.append((path, list(args), passfds))
        return 4242

    reports = []
    monkeypatch.setattr(multiprocessing.spawn, "get_command_line",
                        lambda **kwargs: ["py", "-c", SPAWN_PROGRAM_START + "pipe_handle=5)", "--multiprocessing-fork"])
    monkeypatch.setattr(multiprocessing.util, "spawnv_passfds", sp, raising=False)
    monkeypatch.setattr(unitcheck.interposer, "report", reports.append)
    args = shape_args()

    cover(args, "/chk")
    g1 = multiprocessing.spawn.get_command_line(pipe_handle=5)
    t = multiprocessing.util.spawnv_passfds("py", ["py", "-c", TRACKER_PROGRAM_START + ";main(7)"], (7,))
    g2 = multiprocessing.spawn.get_command_line(pipe_handle=5)
    o = multiprocessing.util.spawnv_passfds("py", ["py", "-c", "print(1)"], ())

    assert t == o == 4242
    assert len(started) == 2, started
    path, tracker, passfds = started[0]
    assert (path, passfds) == ("py", (7,))
    assert tracker[:4] == ["py", "-c", CHILD_PREFIX + TRACKER_PROGRAM_START + ";main(7)", "/chk"], tracker
    assert len(tracker) == 5, tracker
    assert launch_args(json.loads(base64.b64decode(tracker[4]))) == replace(
        args, process=TRACKER_PROCESS, mode="off", k=None
    )
    assert launch_document(g1)["process"] == 1
    assert launch_document(g2)["process"] == 2
    assert started[1] == ("py", ["py", "-c", "print(1)"], ())
    assert [(m["t"], m["op"]) for m in reports] == [("attempt", "spawn")] * 4, reports
    assert [(m["event"], m["child"]) for m in reports] == [
        ("get_command_line", 1),
        ("spawnv_passfds", TRACKER_PROCESS),
        ("get_command_line", 2),
        ("spawnv_passfds", None),
    ]
    assert len(COVERED) == 2
    assert TRACKER_PROCESS == 2147483647

    # Part 2: a real spawn in a child interpreter under install, every stream read to its end.
    (tmp_path / "target.py").write_text("def work():\n    return None\n")
    control = Control()
    doc = {
        "control": list(control.address),
        "standin": ["127.0.0.1", 9],
        "github_host": "api.github.com",
        "neighbour_tcp": ["127.0.0.1", 9],
        "neighbour_udp": ["127.0.0.1", 9],
        "condition": "present",
        "log_path": os.path.normcase(os.path.realpath(tmp_path / "lifecycle.log")),
        "mode": "off",
        "k": None,
        "numeric_errors": [list(e) for e in calibrate()],
        "process": 0,
    }
    try:
        proc = subprocess.Popen(
            [sys.executable, "-c", TRACKED % (REPO, str(tmp_path), REPO), json.dumps(doc)],
            cwd=REPO,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        output, _ = proc.communicate(timeout=WAIT)
        text = output.decode("utf-8", "replace")
        assert proc.returncode == 0, text

        def hellos(ms):
            return {m.get("process") for m in ms if m.get("t") == "hello"}

        expected = {0, TRACKER_PROCESS, 1} if sys.platform != "win32" else {0, 1}
        messages = control.drained(lambda ms: expected <= hellos(ms))
    finally:
        control.close()

    parent = [m for m in messages if m.get("process") == 0 and m.get("t") == "attempt"]
    spawns = [(m["event"], m["child"]) for m in parent if m["op"] == "spawn"]
    if sys.platform == "win32":
        assert [child for _, child in spawns] == [1], (messages, text)
        assert not [m for m in messages if m.get("process") == TRACKER_PROCESS], messages
    else:
        assert spawns == [("spawnv_passfds", TRACKER_PROCESS), ("get_command_line", 1)], (messages, text)
        assert not [m for m in parent if m["op"] == "process"], messages
        assert hellos(messages) - {0} == {TRACKER_PROCESS, 1}, messages
