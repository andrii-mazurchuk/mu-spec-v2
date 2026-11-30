"""The shared interposed launch, unitcheck.launch: InterposedLauncher, Control, launch and restart.

Acceptance and test only; never imported by mu_spec. Every check starts either unit through
InterposedLauncher, an S-491 Launcher: the start keeps the runner's one launch form (its interpreter
flags, its seeded environment built from scratch), adds only SSL_CERT_FILE, and runs a bootstrap that
installs the interposer from CHECK_PATH, covers spawned children, takes CHECK_PATH off sys.path, puts
the install root first and runs the install's ENTRY_MODULE as __main__. GitHub goes to the stand-in,
every other destination to the neighbour simulator, and the followed log is the projects location
under the injected state dir.

Control is the check's end of every process's interposer stream: one reader thread per connection
appends each message in its order of reading; sync tags every report read so far with the call it
closes, START_SPAN for start-up and FINAL_SPAN for the end.
"""

from __future__ import annotations

import base64
import ipaddress
import itertools
import json
import os.path
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mu_spec.codec import log_path
from mu_spec.outside import ENV_NAMES, PROJECTS_SUBDIR
from shipcheck.standin import CERT_FIXTURE, GITHUB_HOST, StandIn
from startcheck.runner import (
    ENTRY_MODULE,
    POLL_S,
    REACH_HOST,
    START_ALLOWANCE_S,
    Prepared,
    Started,
    UnitCommand,
    alive,
    interpreter_flags,
    start,
    stop,
)
from startcheck.variants import HEALTHY_PORT, STORE, environment
from unitcheck.interposer import MODES, calibrate
from unitcheck.neighbour import Neighbour

CONTROL_ALLOWANCE_S = 5.0
START_VARIANT = "hhhhhh"  # every value healthy, host 127.0.0.1, reached on HEALTHY_PORT, MU_SPEC_ROOT not set
START_SPAN = -1  # the tag of every report made from process start until /health first answers
FINAL_SPAN = -2  # the tag of every report made after the last call's sync, up to the sync made before stop
CHECK_PATH: str = str(Path(__file__).resolve().parent.parent)  # the folder holding the unitcheck package
EXTRA_ENV_NAMES = ("SSL_CERT_FILE",)  # the one name prepare adds; never PYTHON*, never an S-311 name
INTERPOSED_BOOTSTRAP = ("import sys, json, runpy; sys.path.insert(0, sys.argv.pop(1)); "
    "import unitcheck.interposer as i, unitcheck.spawned as s; a = i.launch_args(json.loads(sys.argv.pop(1))); "
    "i.install(a); s.cover(a, sys.path[0]); "
    "sys.path.pop(0); sys.path.insert(0, sys.argv.pop(1)); "
    "runpy.run_module(" + repr(ENTRY_MODULE) + ", run_name='__main__', alter_sys=True)")

_READ_CHUNK = 65536


class LaunchError(Exception):
    """A launch the check cannot judge: a host that is not numeric loopback, or a start that is not listening."""


class ControlError(Exception):
    """An interposer stream that did not answer in time, or process 0's that closed while it lives."""


def followed_log(check_root: str) -> Path:
    """The one lifecycle log at the store root a unit started under START_VARIANT keeps."""
    return log_path(Path(check_root) / STORE / PROJECTS_SUBDIR)


@dataclass(frozen=True)
class Attempt:
    op: str
    event: str
    name: str | None
    dest: tuple[str, int] | None
    asked: tuple[str, int] | None
    numeric: bool
    at: float
    process: int  # 0 for the launched interpreter, n for its n-th spawned child
    child: int | None  # for op 'spawn': the child's process number, None when it could not be covered
    call: int | None  # the tag of the sync that closed the span it arrived in


@dataclass(frozen=True)
class RecordReport:
    ordinal: int
    kind: str | None
    outcome: str
    data: bytes
    call: int | None


@dataclass(frozen=True)
class Break:
    why: str
    data: bytes
    process: int
    call: int | None


def _pair(value: Any) -> tuple[str, int] | None:
    return None if value is None else (value[0], value[1])


class _Stream:
    """One process's connection: its process number once hello has come, and what it has answered."""

    def __init__(self, conn: socket.socket) -> None:
        self.conn = conn
        self.process: int | None = None
        self.closed = False
        self.moded = 0
        self.synced: set[int] = set()
        self.thread: threading.Thread | None = None

    def send(self, message: Mapping[str, Any]) -> bool:
        try:
            self.conn.sendall((json.dumps(message) + "\n").encode("utf-8"))
        except OSError:
            return False
        return True


class Control:
    """The check's end of every interposer stream of one start."""

    def __init__(self) -> None:
        self._lock = threading.Condition()
        self._streams: list[_Stream] = []
        self._reports: list[list[Any]] = []  # [type, message, call] in order of reading
        self._untagged: list[list[Any]] = []
        self._hello = threading.Event()
        self._sequence = itertools.count(1)
        self._alive: Callable[[], bool] | None = None  # set by launch: whether process 0 still runs

    # --- the reader side ---

    def _add(self, stream: _Stream) -> None:
        with self._lock:
            self._streams.append(stream)

    def _read(self, stream: _Stream) -> None:
        buffer = b""
        try:
            while True:
                try:
                    chunk = stream.conn.recv(_READ_CHUNK)
                except OSError:
                    break
                if not chunk:
                    break
                buffer += chunk
                while b"\n" in buffer:
                    line, buffer = buffer.split(b"\n", 1)
                    self._message(stream, line)
        finally:
            with self._lock:
                stream.closed = True
                self._lock.notify_all()

    def _message(self, stream: _Stream, line: bytes) -> None:
        try:
            message = json.loads(line)
        except ValueError:
            return
        if not isinstance(message, dict):
            return
        t = message.get("t")
        with self._lock:
            if t == "hello":
                stream.process = message.get("process")
                if stream.process == 0:
                    self._hello.set()
            elif t == "moded":
                stream.moded += 1
            elif t == "synced":
                stream.synced.add(message["n"])
            elif t in ("attempt", "record", "break"):
                entry = [t, message, None]
                self._reports.append(entry)
                self._untagged.append(entry)
            self._lock.notify_all()

    # --- the check side ---

    def _process0(self) -> _Stream | None:
        return next((s for s in self._streams if s.process == 0), None)

    def _lives(self) -> bool:
        return self._alive is not None and self._alive()

    def set_mode(self, mode: str, k: int | None = None) -> None:
        """Send mode to process 0 and return once its 'moded' arrives."""
        if mode not in MODES:
            raise ValueError(f"unknown mode {mode!r}; expected one of {MODES}")
        with self._lock:
            stream = self._process0()
            if stream is None or stream.closed:
                raise ControlError(f"process 0's stream is not open; mode {mode!r} cannot be set")
            before = stream.moded
        if not stream.send({"t": "mode", "mode": mode, "k": k}):
            raise ControlError(f"process 0's stream refused mode {mode!r}")
        deadline = time.monotonic() + CONTROL_ALLOWANCE_S
        with self._lock:
            while stream.moded <= before:
                if stream.closed:
                    raise ControlError(f"process 0's stream closed before acknowledging mode {mode!r}")
                left = deadline - time.monotonic()
                if left <= 0:
                    raise ControlError(f"mode {mode!r} was not acknowledged within {CONTROL_ALLOWANCE_S} s")
                self._lock.wait(left)

    def sync(self, call: int) -> None:
        """Sync every open stream, then tag every report read so far and not yet tagged with call."""
        if call < 0 and call not in (START_SPAN, FINAL_SPAN):
            raise ValueError(f"call {call!r} is neither a call index nor START_SPAN or FINAL_SPAN")
        n = next(self._sequence)
        with self._lock:
            streams = [s for s in self._streams if not s.closed]
        for stream in streams:
            stream.send({"t": "sync", "n": n})
        deadline = time.monotonic() + CONTROL_ALLOWANCE_S
        with self._lock:
            while True:
                zero = self._process0()
                if zero is not None and zero.closed and self._lives():
                    raise ControlError("process 0's stream closed while the process lives")
                waiting = [s for s in streams if not s.closed and n not in s.synced]
                if not waiting:
                    break
                left = deadline - time.monotonic()
                if left <= 0:
                    raise ControlError(f"no sync answer within {CONTROL_ALLOWANCE_S} s from processes "
                                       f"{sorted(str(s.process) for s in waiting)}")
                self._lock.wait(left)
            for entry in self._untagged:
                entry[2] = call
            self._untagged = []

    def _entries(self, t: str) -> list[tuple[dict[str, Any], int | None]]:
        with self._lock:
            return [(m, c) for kind, m, c in self._reports if kind == t]

    def attempts(self) -> tuple[Attempt, ...]:
        return tuple(
            Attempt(op=m["op"], event=m["event"], name=m.get("name"), dest=_pair(m.get("dest")),
                    asked=_pair(m.get("asked")), numeric=bool(m.get("numeric")), at=float(m["at"]),
                    process=m["process"], child=m.get("child"), call=c)
            for m, c in self._entries("attempt"))

    def records(self) -> tuple[RecordReport, ...]:
        return tuple(
            RecordReport(ordinal=m["ordinal"], kind=m.get("kind"), outcome=m["outcome"],
                         data=base64.b64decode(m.get("b64", "")), call=c)
            for m, c in self._entries("record") if m.get("process") == 0)

    def breaks(self) -> tuple[Break, ...]:
        return tuple(
            Break(why=m["why"], data=base64.b64decode(m.get("b64", "")), process=m["process"], call=c)
            for m, c in self._entries("break"))


class _Listener:
    """The control listener of one start: accepts every process's connection for the life of the start."""

    def __init__(self, control: Control) -> None:
        self.control = control
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.bind((REACH_HOST, 0))
        self.sock.listen()
        self.sock.settimeout(POLL_S)
        self.port: int = self.sock.getsockname()[1]
        self._closed = False
        self._streams: list[_Stream] = []
        self._accepter = threading.Thread(target=self._accept, name="unitcheck-control", daemon=True)
        self._accepter.start()

    def _accept(self) -> None:
        while not self._closed:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                continue
            conn.settimeout(None)
            stream = _Stream(conn)
            self.control._add(stream)
            stream.thread = threading.Thread(target=self.control._read, args=(stream,),
                                             name="unitcheck-control-reader", daemon=True)
            self._streams.append(stream)
            stream.thread.start()

    def ready(self, seconds_left: float) -> bool:
        try:
            return self.control._hello.wait(max(seconds_left, 0.0))
        except Exception:  # noqa: BLE001 - ready never raises; the runner classes the start itself
            return False

    def done(self) -> None:
        try:
            self._closed = True
            self._accepter.join()
            self.sock.close()
            deadline = time.monotonic() + CONTROL_ALLOWANCE_S
            for stream in self._streams:
                if stream.thread is not None:
                    stream.thread.join(max(deadline - time.monotonic(), 0.0))
            for stream in self._streams:
                if stream.thread is not None and stream.thread.is_alive():
                    try:
                        stream.conn.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass
                    stream.thread.join(POLL_S)
                stream.conn.close()
        except Exception:  # noqa: BLE001, S110 - done never raises
            pass


class InterposedLauncher:
    """The S-491 Launcher every check starts a unit through."""

    def __init__(self, standin: StandIn, neighbour: Neighbour, mode: str = "off", k: int | None = None) -> None:
        self._standin = standin
        self._neighbour = neighbour
        self._mode = mode
        self._k = k
        self._controls: dict[int, tuple[Prepared, Control]] = {}

    def prepare(self, cmd: UnitCommand, check_root: str) -> Prepared:
        """One start's launch: its control listener, launch document and Control."""
        control = Control()
        listener = _Listener(control)
        document = {
            "control": [REACH_HOST, listener.port],
            "standin": [REACH_HOST, self._standin.port],
            "github_host": GITHUB_HOST,
            "neighbour_tcp": list(self._neighbour.tcp),
            "neighbour_udp": list(self._neighbour.udp),
            "condition": self._neighbour.condition,
            "log_path": os.path.normcase(os.path.realpath(followed_log(check_root))),
            "mode": self._mode,
            "k": self._k,
            "numeric_errors": [list(e) for e in calibrate()],
        }
        prepared = Prepared(
            argv=(sys.executable, *interpreter_flags(cmd), "-c", INTERPOSED_BOOTSTRAP, CHECK_PATH,
                  json.dumps(document), cmd.install_root),
            extra_env={"SSL_CERT_FILE": CERT_FIXTURE},
            ready=listener.ready,
            done=listener.done,
        )
        self._controls[id(prepared)] = (prepared, control)
        return prepared

    def control(self, prepared: Prepared) -> Control:
        """The Control of the start prepare built; KeyError for a Prepared it did not build."""
        held = self._controls.get(id(prepared))
        if held is None or held[0] is not prepared:
            raise KeyError(prepared)
        return held[1]


@dataclass(frozen=True)
class Interposed:
    started: Started  # S-491's, for stop and alive
    control: Control
    log: Path  # followed_log(check_root)


def _healthy(timeout: float) -> bool:
    url = f"http://{REACH_HOST}:{HEALTHY_PORT}/health"
    try:
        with urllib.request.urlopen(url, timeout=max(timeout, POLL_S)) as resp:
            return resp.status == 200
    except (urllib.error.URLError, OSError, ValueError):
        return False


def launch(cmd: UnitCommand, check_root: str, own_env: Mapping[str, str], standin: StandIn, neighbour: Neighbour,
           mode: str = "off", k: int | None = None) -> Interposed:
    """Start one unit under START_VARIANT through InterposedLauncher; return once /health answers."""
    host = environment(START_VARIANT, check_root, own_env).get(ENV_NAMES["host"])
    try:
        loopback = ipaddress.ip_address(host).is_loopback  # type: ignore[arg-type]
    except ValueError:
        loopback = False
    if not loopback:
        raise LaunchError(f"the injected host {host!r} is not a numeric loopback address")
    launcher = InterposedLauncher(standin, neighbour, mode, k)
    started = start(cmd, START_VARIANT, check_root, own_env, launcher)
    if started.outcome != "listening":
        raise LaunchError(f"{cmd.label} started {started.outcome!r}, not 'listening' "
                          f"(exit {started.exit_code}): {started.stderr.decode(errors='replace')[-2000:]}")
    assert started.prepared is not None
    control = launcher.control(started.prepared)
    control._alive = lambda: alive(started)
    deadline = time.monotonic() + START_ALLOWANCE_S
    while not _healthy(deadline - time.monotonic()):
        if time.monotonic() >= deadline:
            stop(started)
            raise LaunchError(f"{cmd.label} did not answer /health within {START_ALLOWANCE_S} s")
        time.sleep(POLL_S)
    control.sync(START_SPAN)
    return Interposed(started, control, followed_log(check_root))


def restart(prev: Interposed, cmd: UnitCommand, check_root: str, own_env: Mapping[str, str], standin: StandIn,
            neighbour: Neighbour) -> Interposed:
    """Close prev's last span, stop it, and launch the same command again with mode 'off', no restore."""
    prev.control.sync(FINAL_SPAN)
    stop(prev.started)
    return launch(cmd, check_root, own_env, standin, neighbour, "off")
