"""The interposer carried into every spawn-route child (worker and POSIX resource tracker).

A spawned child is a fresh interpreter that never runs the launch's bootstrap, so cover wraps the
two starters the spawn route calls by module attribute: multiprocessing.spawn.get_command_line,
which both spawn starters take the worker's command line from, and, where it exists (POSIX),
multiprocessing.util.spawnv_passfds, which starts the resource tracker before the worker. A covered
child's -c program is prefixed with CHILD_PREFIX, which installs the interposer with the child's own
process number and then removes its two inserted arguments, so spawn_main or the tracker's main sees
the list multiprocessing built. Every other start is reported uncovered.

Neither CHILD_PREFIX nor base64 holds a double quote or a space, so the Windows starter's quoting of
each argument whole never breaks them.
"""

import base64
import itertools
import json
import multiprocessing.spawn
import multiprocessing.util
import sys
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import asdict, replace
from typing import Any

from unitcheck import interposer
from unitcheck.interposer import LaunchArgs, wrapping

SPAWN_PROGRAM_START = "from multiprocessing.spawn import spawn_main; spawn_main("  # how multiprocessing's own -c program begins
TRACKER_PROGRAM_START = "from multiprocessing.resource_tracker import main"  # how the resource tracker's -c program begins (POSIX)
TRACKER_PROCESS = 2147483647  # the tracker's process number; the spawn counter never gives it
CHILD_PREFIX = (
    "import sys, json, base64; sys.path.insert(0, sys.argv[1]); "
    "import unitcheck.interposer as i; i.install(i.launch_args(json.loads(base64.b64decode(sys.argv[2])))); "
    "sys.path.pop(0); del sys.argv[1:3]; "
)  # holds no '"' character
COVERED = (("get_command_line", SPAWN_PROGRAM_START), ("spawnv_passfds", TRACKER_PROGRAM_START))  # wrapped name -> the program it covers; 2

_PROGRAM = dict(COVERED)
_LOCAL = threading.local()  # .line: the list get_command_line last returned on this thread, its start not yet made


def _encoded(child: LaunchArgs) -> str:
    return base64.b64encode(json.dumps(asdict(child)).encode("utf-8")).decode("ascii")


def _report(event: str, child: int | None) -> None:
    interposer.report(
        {
            "t": "attempt",
            "op": "spawn",
            "event": event,
            "name": None,
            "dest": None,
            "asked": None,
            "numeric": False,
            "child": child,
            "at": time.time(),
        }
    )


def _covered(event: str, line: list, args: LaunchArgs, check_path: str, number: Callable[[], int]) -> list:
    """The one rule: line rewritten for a covered start, or unchanged; either reported."""
    c = line.index("-c") if "-c" in line else -1
    if c < 0 or c + 1 >= len(line) or not str(line[c + 1]).startswith(_PROGRAM[event]):
        _report(event, None)
        return line
    n = number()
    child = replace(args, process=n, mode="off", k=None)
    _report(event, n)
    return [*line[:c], "-c", CHILD_PREFIX + line[c + 1], check_path, _encoded(child), *line[c + 2 :]]


def _command_line(original: Callable[..., list[str]], args: LaunchArgs, check_path: str, numbers: Iterator[int]) -> Callable:
    def get_command_line(**kwargs: Any) -> list[str]:
        with wrapping():
            line = list(original(**kwargs))
        line = _covered("get_command_line", line, args, check_path, lambda: next(numbers))
        _LOCAL.line = line
        return line

    get_command_line.__doc__ = original.__doc__
    return get_command_line


def _spawnv(original: Callable, args: LaunchArgs, check_path: str) -> Callable:
    def spawnv_passfds(path: Any, argv: Any, passfds: Any) -> Any:
        if argv is not None and argv is getattr(_LOCAL, "line", None):
            # The worker's start with the list get_command_line built and already reported.
            _LOCAL.line = None
            with wrapping():
                return original(path, argv, passfds)
        line = _covered("spawnv_passfds", list(argv), args, check_path, lambda: TRACKER_PROCESS)
        with wrapping():
            return original(path, line, passfds)

    spawnv_passfds.__doc__ = original.__doc__
    return spawnv_passfds


def _started(real: Callable) -> Callable:
    """The start right after a wrapped command line runs inside wrapping(); any other passes as it is."""

    def start(*a: Any, **kw: Any) -> Any:
        if getattr(_LOCAL, "line", None) is None:
            return real(*a, **kw)
        _LOCAL.line = None
        with wrapping():
            return real(*a, **kw)

    start.__name__ = getattr(real, "__name__", "start")
    start.__doc__ = getattr(real, "__doc__", None)
    return start


def cover(args: LaunchArgs, check_path: str) -> None:
    """Once, in process 0, after install and before the unit's package is imported."""
    numbers = itertools.count(1)
    multiprocessing.spawn.get_command_line = _command_line(
        multiprocessing.spawn.get_command_line, args, check_path, numbers
    )
    if hasattr(multiprocessing.util, "spawnv_passfds"):
        multiprocessing.util.spawnv_passfds = _spawnv(multiprocessing.util.spawnv_passfds, args, check_path)
    # The win32 starter makes the worker's start by module attribute right after building its command line.
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateProcess = _started(_winapi.CreateProcess)
