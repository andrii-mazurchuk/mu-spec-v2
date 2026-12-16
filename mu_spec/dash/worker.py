"""Worker, the projector's own process (S-331).

The one place the package starts a process: one child, spawned at lower scheduling priority,
running this module's serve. The Worker sends it one snapshot at a time over one pipe and receives
one projection or one failure back. The child is given the serving process's one clock as a spawn
argument, so it holds an unpickled copy and constructs none. A child that dies (a failed send
included) or stays silent past STALL_S is WorkerLost; only the Worker's owner restarts it.
"""

from __future__ import annotations

import dataclasses
import multiprocessing
import os
import types

from mu_spec.dash.projection import Projection
from mu_spec.dash.projector import build
from mu_spec.dash.snapshot import Snapshot
from mu_spec.outside import Clock, Config

__all__ = ["BuildFailed", "Worker", "WorkerLost", "serve"]

START_METHOD = "spawn"   # documents the start method; never passed as the argument, which is the literal below
NICE_INCREMENT = 10      # os.nice(NICE_INCREMENT) in the child where os has nice; elsewhere the priority is left as it is
STALL_S = 60.0           # no answer within this of a send: the worker is lost


class WorkerLost(Exception):
    """The child died (the send to it failing, or its pipe closing) or gave no answer within STALL_S."""


class BuildFailed(Exception):
    """The projector raised in the child; reason is the repr of its exception, as the child sent it."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class Worker:
    """One child running serve; build is called only from the dispatcher's one thread."""

    def __init__(self, config: Config, clock: Clock) -> None:
        self._config = config
        self._clock = clock
        self._start()

    def _start(self) -> None:
        context = multiprocessing.get_context('spawn')
        self._conn, child_end = context.Pipe()
        # Config.raw is a mappingproxy, which does not pickle: it crosses as a dict and serve wraps it again
        sent = dataclasses.replace(self._config, raw=dict(self._config.raw))
        self._process = context.Process(target=serve, args=(child_end, sent, self._clock), daemon=True)
        self._process.start()
        child_end.close()

    def build(self, snap: Snapshot) -> Projection:
        try:
            self._conn.send(snap)
        except (OSError, EOFError) as error:
            raise WorkerLost(repr(error)) from None
        try:
            if not self._conn.poll(STALL_S):
                raise WorkerLost(f"no answer within {STALL_S} s")
            answer = self._conn.recv()
        except (OSError, EOFError) as error:
            raise WorkerLost(repr(error)) from None
        kind, value = answer
        if kind == "ok":
            return value
        raise BuildFailed(value)

    def _stop(self) -> None:
        self._process.terminate()
        self._process.join()
        self._conn.close()

    def restart(self) -> None:
        self._stop()
        self._start()

    def close(self) -> None:
        self._stop()


def serve(conn, config: Config, clock: Clock) -> None:
    """The child's whole life: lower its priority, then answer each snapshot with one build."""
    if hasattr(os, "nice"):
        os.nice(NICE_INCREMENT)
    config = dataclasses.replace(config, raw=types.MappingProxyType(dict(config.raw)))
    while True:
        try:
            snap = conn.recv()
        except (OSError, EOFError):
            return
        answer: tuple[str, object]
        try:
            answer = ("ok", build(snap, config, clock))
        except Exception as error:  # noqa: BLE001 - any projector failure is reported, and the loop goes on
            answer = ("failed", repr(error))
        conn.send(answer)
