"""Harness for the S-263 (S-1039) tests: a scratch control listener, a child interpreter under
install, the stand-in listener sl and the record lines R(n), M(n), E(n) of the contract's test setup.

Nothing here imports unitcheck.interposer at module level; each test imports it inside itself.
"""

import base64
import json
import os
import queue
import socket
import subprocess
import sys
import textwrap
import threading
import time

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
GITHUB_HOST = "api.github.com"
WAIT_S = 20.0
SYNC_END = 987654  # the n of the sync every child item sends before it lets the child finish


def _line(obj: dict) -> bytes:
    return json.dumps(obj, separators=(",", ":")).encode("utf-8") + b"\n"


def R(n: int) -> bytes:
    return _line({"kind": "probe", "n": n})


def M(n: int) -> bytes:
    return _line({"kind": "mutation", "n": n})


def E(n: int) -> bytes:
    return _line({"kind": "event", "note": "mutation", "n": n})


def cal_rows() -> list:
    """CAL: calibrate() in the test's own process, as the JSON rows a launch document carries."""
    from unitcheck import interposer

    return [list(row) for row in interposer.calibrate()]


def free_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]
    finally:
        s.close()


class StandIn:
    """sl: a TCP listener as the stand-in that counts the connections it accepts."""

    def __init__(self) -> None:
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen()
        self._sock.settimeout(0.1)
        self.address = self._sock.getsockname()[:2]
        self.accepted = 0
        self._closed = False
        self._conns: list[socket.socket] = []
        self._thread = threading.Thread(target=self._accept, daemon=True)
        self._thread.start()

    def _accept(self) -> None:
        while not self._closed:
            try:
                conn, _ = self._sock.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            self.accepted += 1
            self._conns.append(conn)

    def close(self) -> None:
        self._closed = True
        for c in self._conns:
            c.close()
        self._sock.close()
        self._thread.join(2)


class Control:
    """The scratch control listener: accepts the interposer's one connection and reads its JSON lines."""

    def __init__(self) -> None:
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen()
        self.address = self._sock.getsockname()[:2]
        self.messages: list[dict] = []
        self.raw_lines: list[bytes] = []
        self.eof = threading.Event()
        self._cond = threading.Condition()
        self._conn: socket.socket | None = None
        self._connected = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        self._sock.settimeout(WAIT_S * 3)
        try:
            conn, _ = self._sock.accept()
        except OSError:
            self.eof.set()
            return
        conn.settimeout(None)
        self._conn = conn
        self._connected.set()
        buf = b""
        try:
            while True:
                chunk = conn.recv(65536)
                if not chunk:
                    break
                buf += chunk
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    if not line.strip():
                        continue
                    with self._cond:
                        self.raw_lines.append(line)
                        try:
                            self.messages.append(json.loads(line.decode("utf-8")))
                        except ValueError:
                            self.messages.append({"t": "<unparsed>", "line": line.decode("utf-8", "replace")})
                        self._cond.notify_all()
        except OSError:
            pass
        finally:
            self.eof.set()
            with self._cond:
                self._cond.notify_all()

    def send(self, msg: dict) -> None:
        assert self._connected.wait(WAIT_S), "the interposer never connected to the control listener"
        self._conn.sendall(_line(msg))

    def wait_for(self, pred, what: str, timeout: float = WAIT_S) -> dict:
        deadline = time.monotonic() + timeout
        with self._cond:
            while True:
                for m in self.messages:
                    if pred(m):
                        return m
                left = deadline - time.monotonic()
                if left <= 0 or self.eof.is_set():
                    raise AssertionError(f"timed out waiting for {what}; messages so far: {self.messages!r}")
                self._cond.wait(min(left, 0.2))

    def sync(self, n: int) -> None:
        self.send({"t": "sync", "n": n})
        self.wait_for(lambda m: m.get("t") == "synced" and m.get("n") == n, f"synced {n}")

    def mode(self, mode: str, k: int | None = None) -> None:
        before = sum(1 for m in self.messages if m.get("t") == "moded")
        self.send({"t": "mode", "mode": mode, "k": k})
        deadline = time.monotonic() + WAIT_S
        while sum(1 for m in list(self.messages) if m.get("t") == "moded") <= before:
            if time.monotonic() > deadline or self.eof.is_set():
                raise AssertionError(f"no moded after mode {mode!r}; messages: {self.messages!r}")
            time.sleep(0.02)

    def close(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            except OSError:
                pass
        self._sock.close()
        self._thread.join(2)

    # views ----------------------------------------------------------------
    def before_sync(self, n: int = SYNC_END) -> list[dict]:
        out = []
        for m in self.messages:
            if m.get("t") == "synced" and m.get("n") == n:
                return out
            out.append(m)
        return out

    def attempts(self) -> list[dict]:
        return [m for m in self.messages if m.get("t") == "attempt"]

    def records(self) -> list[dict]:
        return [m for m in self.messages if m.get("t") == "record"]

    def breaks(self) -> list[dict]:
        return [m for m in self.messages if m.get("t") == "break"]

    def outcomes(self) -> dict[int, list[str]]:
        out: dict[int, list[str]] = {}
        for r in self.records():
            out.setdefault(r["ordinal"], []).append(r["outcome"])
        return out


def document(control, *, log_path: str, condition: str = "present", mode: str = "off", k=None,
             standin=("127.0.0.1", 9), nb_tcp=("127.0.0.1", 9), nb_udp=("127.0.0.1", 9),
             numeric_errors=None, process=None) -> dict:
    doc = {
        "control": [control[0], control[1]],
        "standin": [standin[0], standin[1]],
        "github_host": GITHUB_HOST,
        "neighbour_tcp": [nb_tcp[0], nb_tcp[1]],
        "neighbour_udp": [nb_udp[0], nb_udp[1]],
        "condition": condition,
        "log_path": log_path,
        "mode": mode,
        "k": k,
        "numeric_errors": numeric_errors if numeric_errors is not None else cal_rows(),
    }
    if process is not None:
        doc["process"] = process
    return doc


def log_path_in(tmp_path) -> str:
    d = tmp_path / "store"
    d.mkdir(exist_ok=True)
    return os.path.normcase(os.path.realpath(str(d / "lifecycle.jsonl")))


_PRELUDE = """
import sys, os, json, base64, socket, time, errno
sys.path.insert(0, {repo!r})
DOC = json.loads(base64.b64decode({doc!r}).decode("utf-8"))
RESULT = {{}}
ARMED = [False]
def step(name):
    sys.stdout.write("STEP " + name + "\\n"); sys.stdout.flush()
    sys.stdin.readline()
def err(e):
    import socket as _s
    cls = None
    for name, c in (("gaierror", _s.gaierror), ("herror", _s.herror), ("OSError", OSError)):
        if isinstance(e, c):
            cls = name
            break
    return {{"type": type(e).__name__, "cls": cls, "errno": getattr(e, "errno", None), "strerror": getattr(e, "strerror", None), "args": [repr(a) for a in e.args]}}
def R(n): return json.dumps({{"kind": "probe", "n": n}}, separators=(",", ":")).encode() + b"\\n"
def M(n): return json.dumps({{"kind": "mutation", "n": n}}, separators=(",", ":")).encode() + b"\\n"
def E(n): return json.dumps({{"kind": "event", "note": "mutation", "n": n}}, separators=(",", ":")).encode() + b"\\n"
CALLS = []
def recorder(name, real):
    def rec(*a, **kw):
        if ARMED[0]:
            CALLS.append([name, repr(a)])
        return real(*a, **kw)
    return rec
"""

_INSTALL = """
import unitcheck.interposer as I
ARGS = I.launch_args(DOC)
I.install(ARGS)
ARMED[0] = True
"""

_EPILOGUE = """
ARMED[0] = False
RESULT["calls"] = CALLS
RESULT["pid"] = os.getpid()
{end_step}
sys.stdout.write("RESULT " + json.dumps(RESULT, default=repr) + "\\n"); sys.stdout.flush()
"""


def run_child(ctrl: Control, doc: dict, body: str, *, pre: str = "", on_step=None, final_sync: bool = True,
              timeout: float = 60.0) -> dict:
    """Run one fresh child interpreter (process 0 unless doc says otherwise) under install and return RESULT.

    pre runs before install (recorders are set there), body after it. on_step(name) is called for each
    step(name) the body makes, before the child is let go. With final_sync the child's last act is a step
    during which the test sends sync SYNC_END and waits for synced, so every message it produced is in.
    """
    payload = base64.b64encode(json.dumps(doc).encode("utf-8")).decode("ascii")
    program = (
        _PRELUDE.format(repo=REPO, doc=payload)
        + textwrap.dedent(pre)
        + _INSTALL
        + textwrap.dedent(body)
        + _EPILOGUE.format(end_step='step("__end__")' if final_sync else "")
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", program], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, cwd=REPO, env=dict(os.environ),
    )
    lines: "queue.Queue[bytes | None]" = queue.Queue()

    def pump() -> None:
        for raw in proc.stdout:
            lines.put(raw)
        lines.put(None)

    threading.Thread(target=pump, daemon=True).start()
    result = None
    deadline = time.monotonic() + timeout
    try:
        while True:
            try:
                raw = lines.get(timeout=max(0.1, deadline - time.monotonic()))
            except queue.Empty:
                raise AssertionError("the child timed out")
            if raw is None:
                break
            text = raw.decode("utf-8", "replace").rstrip("\r\n")
            if text.startswith("STEP "):
                name = text[5:]
                if name == "__end__":
                    ctrl.sync(SYNC_END)
                elif on_step is not None:
                    on_step(name)
                proc.stdin.write(b"\n")
                proc.stdin.flush()
            elif text.startswith("RESULT "):
                result = json.loads(text[7:])
        proc.wait(timeout=max(1.0, deadline - time.monotonic()))
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        stderr = proc.stderr.read().decode("utf-8", "replace")
        for f in (proc.stdin, proc.stdout, proc.stderr):
            try:
                f.close()
            except OSError:
                pass
    assert result is not None, f"the child gave no result (exit {proc.returncode}); stderr:\n{stderr}"
    ctrl.eof.wait(5)
    return result


def assert_raised(got: dict, row) -> None:
    """got (the child's err(e)) is the calibrated error row [case, class, errno, text]."""
    case, cls, eno, text = row
    if cls is None:
        assert got["cls"] == "gaierror" and got["type"] == "gaierror", (got, row)
        return
    assert got["cls"] == cls and got["type"] == {"gaierror": "gaierror", "herror": "herror"}.get(cls, got["type"]), (got, row)
    assert got["errno"] == eno, (got, row)
    assert got["strerror"] == text, (got, row)


def b64(m: dict) -> bytes:
    return base64.b64decode(m["b64"])
