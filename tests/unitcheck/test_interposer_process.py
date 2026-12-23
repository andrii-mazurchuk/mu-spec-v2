"""unitcheck.interposer's process routes: one library route call is one 'process' attempt.

Each case is a fresh child interpreter running a script file under install, with a scratch control
listener read here; its plain twin runs the same script without install, and both write the call's
outcome to their own out.json. The modules under test are imported inside each test (and inside
each script's main steps), so while they are absent only these tests fail.
"""

import json
import os
import socket
import subprocess
import sys
import threading
from pathlib import Path

REPO = str(Path(__file__).resolve().parents[2])
WAIT = 60.0

# One route call per case; the outcome is the return value, or the exception's class name and errno.
ROUTES = r'''
import json, os, subprocess, sys
sys.path.insert(0, %r)
NOPE = %r


def outcome(call):
    try:
        value = call()
    except Exception as e:
        return {"raised": [type(e).__name__, getattr(e, "errno", None)]}
    return {"returned": value}


def fork():
    pid = os.fork()
    if pid == 0:
        os._exit(0)
    return os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])


def inside():
    from unitcheck.interposer import wrapping

    with wrapping():
        return subprocess.Popen([NOPE])


CASES = {
    "popen": lambda: subprocess.Popen([NOPE]),
    "spawnv": lambda: os.spawnv(os.P_WAIT, NOPE, [NOPE]),
    "spawnl": lambda: os.spawnl(os.P_WAIT, NOPE, NOPE),
    "system": lambda: os.system("exit 0"),
    "fork": fork,
    "inside": inside,
}

if __name__ == "__main__":
    case, out, doc = sys.argv[1], sys.argv[2], sys.argv[3]
    if doc:
        from unitcheck.interposer import install, launch_args

        install(launch_args(json.loads(doc)))
    result = outcome(CASES[case])
    with open(out, "w") as f:
        json.dump(result, f, default=repr)
    sys.exit(0)
'''

# Install and cover as process 0, then one spawn-context worker whose target makes one Popen.
SPAWNED = r'''
import json, multiprocessing, subprocess, sys
sys.path.insert(0, %r)
CHECK, NOPE, OUT = %r, %r, %r


def work():
    try:
        subprocess.Popen([NOPE])
    except Exception as e:
        caught = type(e).__name__
    else:
        caught = None
    with open(OUT, "w") as f:
        json.dump({"caught": caught}, f)


if __name__ == "__main__":
    from unitcheck.interposer import install, launch_args
    from unitcheck.spawned import cover

    ARGS = launch_args(json.loads(sys.argv[1]))
    install(ARGS)
    cover(ARGS, CHECK)
    process = multiprocessing.get_context("spawn").Process(target=work)
    process.start()
    process.join()
    try:
        with open(OUT) as f:
            out = json.load(f)
    except Exception as e:
        out = {"read": repr(e)}
    out["exitcode"] = process.exitcode
    with open(OUT, "w") as f:
        json.dump(out, f)
    sys.exit(0)
'''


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

    def drained(self, processes):
        """Every message once each of processes has said hello and every connection made has closed."""
        def done():
            hellos = {m.get("process") for m in self.messages if m.get("t") == "hello"}
            return processes <= hellos and self.open == 0

        with self.cond:
            assert self.cond.wait_for(done, WAIT), ("a control stream never closed", self.messages)
            return list(self.messages)

    def close(self):
        self.listener.close()


def document(control, log):
    from unitcheck.interposer import calibrate

    return {
        "control": list(control.address),
        "standin": ["127.0.0.1", 9],
        "github_host": "api.github.com",
        "neighbour_tcp": ["127.0.0.1", 9],
        "neighbour_udp": ["127.0.0.1", 9],
        "condition": "present",
        "log_path": os.path.normcase(os.path.realpath(log)),
        "mode": "off",
        "k": None,
        "numeric_errors": [list(e) for e in calibrate()],
        "process": 0,
    }


def run(argv):
    """The script run to its end, every stream read; it must exit 0."""
    proc = subprocess.Popen(
        [sys.executable, *argv],
        cwd=REPO,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    output, _ = proc.communicate(timeout=WAIT)
    text = output.decode("utf-8", "replace")
    assert proc.returncode == 0, text
    return text


def attempts(messages):
    return [m for m in messages if m.get("t") == "attempt"]


def test_one_attempt_per_route_call(tmp_path):
    from unitcheck.interposer import ROUTE_WRAPPERS

    assert len(ROUTE_WRAPPERS) == 5 == len(set(ROUTE_WRAPPERS))

    nope = str(tmp_path / "nope" / "no-such-program")
    script = tmp_path / "routes.py"
    script.write_text(ROUTES % (REPO, nope))

    def case(name):
        """The case under install (its out.json and every message) and its plain twin's out.json."""
        twin = tmp_path / f"{name}-twin.json"
        run([str(script), name, str(twin), ""])
        out = tmp_path / f"{name}-out.json"
        control = Control()
        try:
            text = run([str(script), name, str(out), json.dumps(document(control, tmp_path / "lifecycle.log"))])
            messages = control.drained({0})
        finally:
            control.close()
        return json.loads(out.read_text()), json.loads(twin.read_text()), messages, text

    expected = {"popen": "subprocess.Popen", "spawnv": "os.spawnv", "spawnl": "os.spawnv", "system": "os.system"}
    if sys.platform != "win32":
        expected["fork"] = "os.fork"
    for name, event in expected.items():
        out, twin, messages, text = case(name)
        P = [m for m in attempts(messages) if m["op"] == "process"]
        assert len(P) == 1, (name, P, text)
        for a in P:
            assert a["process"] == 0, (name, a)
            assert a["event"] == event, (name, a)
            assert (a["name"], a["dest"], a["asked"], a["numeric"], a["child"]) == (None, None, None, False, None), a
        assert out == twin, (name, out, twin, text)
        if name == "popen":
            assert "raised" in out, out
        if name == "spawnv":
            if sys.platform == "win32":
                assert out["raised"][0] == "FileNotFoundError", out
            else:
                assert out == {"returned": 127}, out

    # A route called inside wrapping() reports nothing, of any op.
    out, twin, messages, text = case("inside")
    assert attempts(messages) == [], (messages, text)
    assert out == twin and "raised" in out, (out, twin)


def test_route_wrapped_in_spawned_child(tmp_path):
    from unitcheck.spawned import TRACKER_PROCESS

    nope = str(tmp_path / "nope" / "no-such-program")
    out = tmp_path / "out.json"
    script = tmp_path / "spawned.py"
    script.write_text(SPAWNED % (REPO, REPO, nope, str(out)))

    control = Control()
    try:
        text = run([str(script), json.dumps(document(control, tmp_path / "lifecycle.log"))])
        messages = control.drained({0, 1})
    finally:
        control.close()

    parent = [m for m in attempts(messages) if m["process"] == 0]
    spawns = [(m["event"], m["child"]) for m in parent if m["op"] == "spawn"]
    assert [s for s in spawns if s[1] == 1] == [("get_command_line", 1)], (messages, text)
    others = [s for s in spawns if s[1] != 1]
    if sys.platform == "win32":
        assert others == [], (messages, text)
    else:
        assert others in ([], [("spawnv_passfds", TRACKER_PROCESS)]), (messages, text)
    assert [m for m in parent if m["op"] == "process"] == [], (messages, text)

    child = [m for m in attempts(messages) if m["process"] == 1 and m["op"] == "process"]
    assert [m["event"] for m in child] == ["subprocess.Popen"], (messages, text)

    result = json.loads(out.read_text())
    assert result.get("caught") == "FileNotFoundError", (result, text)
    assert result.get("exitcode") == 0, (result, text)
