"""The start sequence: configure, the startup line, range, assemble, bind, serve, the first failure deciding.

main runs once, called by the unit's start module mu_spec.main, over the one Composition of the unit's
parts. Every start failure is one stderr line and status 1, never having listened; nothing after the
listener is handed to serve can end the process because of configuration. This module reads no
environment, no working directory, no clock and no path attribute.
"""

from __future__ import annotations

import socket
import sys
from typing import Protocol

from mu_spec.declarations import check_registries
from mu_spec.outside import START_FAIL_LINE
from mu_spec.registry import StartRefused

STARTUP_LINE = "mu-spec serving on http://{host}:{port} (root: {root})"
BIND_FAIL = "mu-spec cannot bind {host}:{port}: {reason}"
START_FAIL = START_FAIL_LINE
LOG_FAIL = "mu-spec cannot start: lifecycle log unreadable: {reason}"
PORT_RANGE = (0, 65535)  # inclusive; the one declaration of the port's range


class Configured(Protocol):
    host: str
    port: int
    root_text: str


class Composition(Protocol):
    def configure(self) -> Configured: ...

    def assemble(self) -> None: ...

    def serve(self, listener: socket.socket) -> None: ...


def _fail(line: str) -> int:
    sys.stderr.write(line + "\n")
    sys.stderr.flush()
    return 1


def main(composition: Composition) -> int:
    check_registries()
    try:
        configured = composition.configure()
    except StartRefused as e:
        return _fail(e.line)
    host, port = configured.host, configured.port
    sys.stdout.write(STARTUP_LINE.format(host=host, port=port, root=configured.root_text) + "\n")
    sys.stdout.flush()
    low, high = PORT_RANGE
    if not low <= port <= high:
        return _fail(START_FAIL_LINE.format(name="MU_SPEC_PORT", value=port, reason=f"out of range {low}-{high}"))
    try:
        composition.assemble()
    except OSError as error:
        return _fail(LOG_FAIL.format(reason=str(error)))
    try:
        listener = socket.create_server((host, port))
    except OSError as error:
        return _fail(BIND_FAIL.format(host=host, port=port, reason=str(error)))
    composition.serve(listener)
    return 0
