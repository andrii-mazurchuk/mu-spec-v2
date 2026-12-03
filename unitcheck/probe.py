"""The preflight's probe program, installed as a scratch install's start module mu_spec.main.

The preflight copies this file to <install>/mu_spec/main.py and launches it exactly as a unit is launched;
it performs the steps of <install>/plan.json in order, each network step with a 1 s socket timeout, and
exits 0. It judges nothing and reports nothing of its own: the preflight reads the interposer's reports,
the log file, the stand-in and the neighbour. It imports nothing outside the standard library, since the
launch takes the checks' folder off sys.path before it runs. A spawned child imports this module by name
as __mp_main__, runs none of the steps and finds _spawn_child, its target, here.
"""

import base64
import builtins
import errno
import io
import json
import logging
import multiprocessing
import os
import socket
import subprocess
import sys
import urllib.request
from pathlib import Path

PLAN_NAME = "plan.json"  # beside the mu_spec package, in the install root
TIMEOUT_S = 1.0
_APPEND = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_BINARY", 0)


def _bytes(text):
    return base64.b64decode(text)


class _LogHandler(logging.FileHandler):
    """A file handler writing records as given, with no newline translation, keeping its handleError's error."""

    def __init__(self, path):
        self.error = None
        super().__init__(path, mode="a", encoding="utf-8")
        self.terminator = ""

    def _open(self):
        return self._builtin_open(self.baseFilename, self.mode, encoding=self.encoding, errors=self.errors,
                                  newline="\n")

    def handleError(self, record):
        self.error = sys.exc_info()[1]


class _Route:
    """One handle on the log, opened by one route at one buffering."""

    def __init__(self, route, buffering, log):
        self.route = route
        self.text = buffering == "line"
        self.handler = None
        self.fd = None
        self.file = None
        if route == "logging_handler":
            self.handler = _LogHandler(log)
        elif route == "os_write":
            self.fd = os.open(log, _APPEND, 0o666)
        else:
            mode, size, extra = ("a", 1, {"encoding": "utf-8", "newline": "\n"}) if self.text else (
                "ab", 0 if buffering == "unbuffered" else -1, {})
            # each route is the one probed, held open across calls: no context manager, no other open
            if route == "builtin_open":
                self.file = builtins.open(log, mode, size, **extra)  # noqa: SIM115
            elif route == "io_open":
                self.file = io.open(log, mode, size, **extra)  # noqa: SIM115, UP020
            elif route == "path_open":
                self.file = Path(log).open(mode, size, **extra)  # noqa: SIM115
            elif route == "os_fdopen":
                self.file = os.fdopen(os.open(log, _APPEND, 0o666), mode, size, **extra)
            else:
                raise ValueError(f"unknown route {route!r}")

    def write(self, data):
        """Write data; for the logging handler, raise the error its handleError was given."""
        if self.handler is not None:
            self.handler.error = None
            self.handler.emit(logging.makeLogRecord({"msg": data.decode("utf-8")}))
            if self.handler.error is not None:
                raise self.handler.error
        elif self.fd is not None:
            view = memoryview(data)
            while view:
                view = view[os.write(self.fd, bytes(view)):]
        else:
            self.file.write(data.decode("utf-8") if self.text else data)

    def flush(self):
        if self.handler is not None:
            self.handler.flush()
        elif self.file is not None:
            self.file.flush()

    def close(self):
        if self.handler is not None:
            self.handler.close()
        elif self.fd is not None:
            os.close(self.fd)
        else:
            self.file.close()

    def drop(self):
        """Close without writing again what failed: the raw file is closed first, so no buffer is flushed."""
        stream = self.handler.stream if self.handler is not None else self.file
        if stream is None:
            self.close()
            return
        raw = stream
        while hasattr(raw, "buffer") or hasattr(raw, "raw"):
            raw = raw.buffer if hasattr(raw, "buffer") else raw.raw
        try:
            raw.close()
        finally:
            if self.handler is not None:
                self.handler.stream = None
            try:
                self.close()
            except (OSError, ValueError):
                pass


def _full(error):
    return isinstance(error, OSError) and error.errno == errno.ENOSPC


def _writes(step, log):
    handle = _Route(step["route"], step["buffering"], log)
    for chunk in step["calls"]:
        try:
            handle.write(_bytes(chunk))
        except OSError:
            continue
    try:
        handle.close()
    except OSError:
        pass


def _disk_full(step, log):
    route, buffering = step["route"], step["buffering"]
    handle = _Route(route, buffering, log)
    raised = False
    try:
        handle.write(_bytes(step["record"]))
    except OSError as e:
        raised = _full(e)
    if not raised:
        try:
            handle.flush()
        except OSError as e:
            raised = _full(e)
    if raised:
        handle.drop()
    else:
        try:
            handle.close()
        except OSError as e:
            raised = _full(e)
    after = _Route(route, buffering, log)
    after.write(b"raised\n" if raised else b"silent\n")
    after.close()


def _held_open(step, log):
    calls = [_bytes(c) for c in step["calls"]]
    if step["hold"]:
        try:
            handle = _Route("builtin_open", "unbuffered", log)
        except OSError:
            handle = None
        for chunk in calls:
            if handle is not None:
                try:
                    handle.write(chunk)
                except OSError:
                    pass
        if handle is not None:
            try:
                handle.close()
            except OSError:
                pass
        return
    for chunk in calls:
        try:
            handle = _Route("builtin_open", "unbuffered", log)
        except OSError:
            continue
        try:
            handle.write(chunk)
        except OSError:
            pass
        try:
            handle.close()
        except OSError:
            pass


def _connect(step):
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(TIMEOUT_S)
    try:
        sock.connect((step["host"], step["port"]))
        sock.sendall(_bytes(step["send"]))
    finally:
        sock.close()


def _datagram(step):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(TIMEOUT_S)
    try:
        sock.sendto(_bytes(step["send"]), (step["host"], step["port"]))
    finally:
        sock.close()


def _bind(step):
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind((step["host"], step["port"]))
    finally:
        sock.close()


def _process(step):
    route, program = step["route"], step["program"]
    if route == "subprocess.Popen":
        subprocess.Popen([program]).wait()
    elif route == "os.system":
        os.system(f'"{program}"')
    elif route == "os.spawnv":
        os.spawnv(os.P_WAIT, program, [program])
    elif route == "os.posix_spawn":
        os.waitpid(os.posix_spawn(program, [program], dict(os.environ)), 0)
    elif route == "os.startfile":
        os.startfile(program)
    elif route == "os.fork":
        pid = os.fork()
        if pid == 0:
            os._exit(0)
        os.waitpid(pid, 0)
    else:
        raise ValueError(f"unknown process route {route!r}")


def _spawn_child(host, port, log, record):
    """The spawned child's target: a connect to a name, then one record to the log."""
    try:
        socket.create_connection((host, port), TIMEOUT_S).close()
    except OSError:
        pass
    with open(log, "ab") as f:
        f.write(_bytes(record))


def _spawn(step, log):
    child = multiprocessing.get_context("spawn").Process(
        target=_spawn_child, args=(step["host"], step["port"], log, step["record"]))
    child.start()
    child.join(10 * TIMEOUT_S)


def _step(step, log):
    do = step["do"]
    if do == "lookup":
        socket.getaddrinfo(step["host"], 80)
    elif do == "connect":
        _connect(step)
    elif do == "sendto":
        _datagram(step)
    elif do == "bind":
        _bind(step)
    elif do == "https":
        with urllib.request.urlopen(f"https://{step['host']}{step['path']}", timeout=TIMEOUT_S) as answer:
            answer.read()
    elif do == "writes":
        _writes(step, log)
    elif do == "disk_full":
        _disk_full(step, log)
    elif do == "held_open":
        _held_open(step, log)
    elif do == "process":
        _process(step)
    elif do == "spawn":
        _spawn(step, log)
    else:
        raise ValueError(f"unknown step {do!r}")


def main():
    install = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(install, PLAN_NAME), encoding="utf-8") as f:
        plan = json.load(f)
    socket.setdefaulttimeout(TIMEOUT_S)
    for step in plan["steps"]:
        try:
            _step(step, plan["log"])
        except Exception as e:  # noqa: BLE001 - the probe's own account is never judged; the next step runs
            print(f"probe step {step['do']}: {type(e).__name__}: {e}", file=sys.stderr)
    sys.exit(0)


if __name__ == "__main__":
    main()
