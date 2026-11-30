"""The Ship check's launcher, shipcheck.launch: start an unmodified unit against the stand-in.

Acceptance and test only; never imported by mu_spec. A unit is started the way the runner starts
every unit: its own install's mu_spec.main run as __main__ under the check's interpreter with the
runner's flags (always -s), the environment built from scratch with the hash seed, in a scratch
folder under check_root. GitHub is redirected from outside the unit only: SHIP_BOOTSTRAP wraps
socket.getaddrinfo so GITHUB_HOST resolves to the stand-in, and SSL_CERT_FILE makes the process trust
the stand-in's test certificate. This launch loads no interposer; what leaves the unit is judged by
the stand-in log and foreign_names.
"""

from __future__ import annotations

import os.path
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Mapping
from typing import IO

from mu_spec.outside import ENV_NAMES
from shipcheck.standin import CERT_FIXTURE, GITHUB_HOST, StandIn
from startcheck.runner import (
    ENTRY_FILE,
    ENTRY_MODULE,
    POLL_S,
    REACH_HOST,
    START_ALLOWANCE_S,
    Started,
    UnitCommand,
    interpreter_flags,
    start_env,
)
from startcheck.variants import HEALTHY_PORT, WORK

TOKEN_VARIABLE = ENV_NAMES["github_token"]  # the one variable launch removes when token is False
LAUNCH_VARIANT = "hhhhhh"  # the variant launch builds the environment from: every value healthy
CERT_VARIABLE = "SSL_CERT_FILE"
FOREIGN_MARK = "foreign-name "  # the stderr line the wrapped getaddrinfo writes for any other name
LOOPBACK = ("localhost", "127.0.0.1", "::1")

# python -c text: pop the stand-in port and the install root from argv, put the install root first on
# sys.path, wrap socket.getaddrinfo, then run the runner's ENTRY_MODULE as __main__.
SHIP_BOOTSTRAP = (
    "import runpy, socket, sys\n"
    "_port = int(sys.argv.pop(1))\n"
    "sys.path.insert(0, sys.argv.pop(1))\n"
    "_real = socket.getaddrinfo\n"
    "def _resolve(host, port, *args, **kwargs):\n"
    "    name = host.decode('idna') if isinstance(host, bytes) else host\n"
    f"    if name == {GITHUB_HOST!r}:\n"
    f"        return _real({REACH_HOST!r}, _port, *args, **kwargs)\n"
    f"    if name is None or name in {LOOPBACK!r}:\n"
    "        return _real(host, port, *args, **kwargs)\n"
    f"    sys.stderr.write({FOREIGN_MARK!r} + str(name) + chr(10))\n"
    "    sys.stderr.flush()\n"
    "    raise socket.gaierror(socket.EAI_NONAME, 'foreign name ' + str(name))\n"
    "socket.getaddrinfo = _resolve\n"
    f"runpy.run_module({ENTRY_MODULE!r}, run_name='__main__', alter_sys=True)\n"
)


class LaunchError(Exception):
    """The unit did not answer /health within START_ALLOWANCE_S."""


class _Drain:
    """A process's stdout and stderr, each read whole by its own thread, readable so far."""

    def __init__(self, proc: subprocess.Popen[bytes]) -> None:
        self._parts: dict[str, list[bytes]] = {"out": [], "err": []}
        self._threads = [
            threading.Thread(target=self._read, args=(proc.stdout, self._parts["out"]), daemon=True),
            threading.Thread(target=self._read, args=(proc.stderr, self._parts["err"]), daemon=True),
        ]
        for t in self._threads:
            t.start()

    @staticmethod
    def _read(stream: IO[bytes] | None, into: list[bytes]) -> None:
        if stream is None:
            return
        with stream:
            into.extend(iter(lambda: stream.read1(65536), b""))  # type: ignore[attr-defined]

    def stderr_so_far(self) -> bytes:
        return b"".join(self._parts["err"])

    def join(self) -> tuple[bytes, bytes]:
        for t in self._threads:
            t.join()
        return b"".join(self._parts["out"]), b"".join(self._parts["err"])


def _healthy(timeout: float) -> bool:
    url = f"http://{REACH_HOST}:{HEALTHY_PORT}/health"
    try:
        with urllib.request.urlopen(url, timeout=max(timeout, POLL_S)) as resp:
            return resp.status == 200
    except (urllib.error.URLError, OSError, ValueError):
        return False


def _ended(started: Started, proc: subprocess.Popen[bytes]) -> None:
    if proc.poll() is None:
        proc.kill()
    proc.wait()
    if started._drain is not None:
        started.stdout, started.stderr = started._drain.join()
        started._drain = None
    started.exit_code = proc.returncode


def launch(cmd: UnitCommand, check_root: str, own_env: Mapping[str, str], standin: StandIn,
           token: bool = True) -> Started:
    """Start one unit against the stand-in and return once it answers GET /health."""
    if not os.path.isfile(os.path.join(cmd.install_root, *ENTRY_FILE)):
        raise LaunchError(f"{cmd.install_root} holds no unit: {os.path.join(*ENTRY_FILE)} is not a file")
    argv = (sys.executable, *interpreter_flags(cmd), "-c", SHIP_BOOTSTRAP, str(standin.port),
            cmd.install_root)
    env = start_env(cmd, LAUNCH_VARIANT, check_root, own_env)
    env[CERT_VARIABLE] = CERT_FIXTURE
    if not token:
        env.pop(TOKEN_VARIABLE, None)
    if _healthy(POLL_S):
        raise LaunchError(f"port {HEALTHY_PORT} answers /health before starting {cmd.label}")
    began = time.monotonic()
    proc = subprocess.Popen(
        list(argv),
        cwd=os.path.join(check_root, WORK),
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    started = Started("hung", None, HEALTHY_PORT, b"", b"", None, cmd, proc, _Drain(proc))  # type: ignore[arg-type]
    deadline = began + START_ALLOWANCE_S
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            _ended(started, proc)
            started.outcome = "exited" if proc.returncode else "hung"
            raise LaunchError(f"{cmd.label} ended with {proc.returncode} before answering /health: "
                              f"{started.stderr.decode(errors='replace')[-2000:]}")
        if _healthy(deadline - time.monotonic()):
            started.outcome = "listening"
            return started
        time.sleep(POLL_S)
    _ended(started, proc)
    raise LaunchError(f"{cmd.label} did not answer /health within {START_ALLOWANCE_S} s: "
                      f"{started.stderr.decode(errors='replace')[-2000:]}")


def foreign_names(started: Started) -> tuple[str, ...]:
    """Names other than GITHUB_HOST and loopback the unit tried to resolve, in first-seen order."""
    drain = started._drain
    err = drain.stderr_so_far() if isinstance(drain, _Drain) else started.stderr
    names: list[str] = []
    for line in err.decode("utf-8", errors="replace").splitlines():
        if line.startswith(FOREIGN_MARK):
            name = line[len(FOREIGN_MARK):]
            if name not in names:
                names.append(name)
    return tuple(names)
