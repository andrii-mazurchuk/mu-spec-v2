"""The capture of the written store: the running unit writes one project, on a POSIX host only (S-721).

A build script, run by hand from the repository root, never collected (its name does not start with
test_): python -m tests.acceptance.record_written_store <reference install root> [<target>]. It
starts the running unit directly through the shared launch on CAPTURE_VARIANT, over an empty store
root, makes the CAPTURE_CALLS over HTTP and copies the store root the unit wrote, byte for byte, into
the target (by default the folder WRITTEN_SUBDIR beside the inprocess conftest). It runs once by the
build, again only when the reference install's pinned commit changes, and its result is committed;
nothing at test time starts it. Every refusal ends the run before the target is touched. It reads no
environment variable itself, imports no mu_spec module and never touches the interpreter's path.
"""

import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path

from startcheck.ownenv import own_env
from startcheck.runner import (  # noqa: F401 -- the import list S-721 declares; a RunnerError propagates
    ENTRY_FILE,
    RunnerError,
    UnitCommand,
    reach_port,
    restore,
    start,
    stop,
)
from startcheck.variants import OVERRIDE_VARIANTS, ROOT_GIVEN  # noqa: F401 -- CAPTURE_VARIANT is an OVERRIDE_VARIANTS member
from tests.acceptance.conftest import PROMPTS_SUBDIR, call, fill
from tests.acceptance.inprocess.conftest import (
    WRITTEN_BODY,
    WRITTEN_PROJECT,
    WRITTEN_SUBDIR,
    WRITTEN_TITLE,
)

CAPTURE_MODULE = "tests.acceptance.record_written_store"  # python -m tests.acceptance.record_written_store <install> [<target>]
CAPTURE_VARIANT = "hhhhhhh"  # every value healthy and MU_SPEC_ROOT given (<check_root>/ROOT_GIVEN); reach_port gives HEALTHY_PORT
CAPTURE_CALLS = ("post_request", "create_project", "submit_amendment")  # in this order
WRITTEN_ATTRIBUTES_LINE = "tests/acceptance/inprocess/written/** binary"  # a line the repository's .gitattributes must hold
POSIX_ONLY_TEXT = "the written store is captured on a POSIX host only, not on {platform!r}"

_HERE = Path(__file__).resolve().parent
_REPOSITORY = _HERE.parents[1]
_DEFAULT_TARGET = _HERE / "inprocess" / WRITTEN_SUBDIR
_PARAM = re.compile(r"\{([^{}]*)\}")


class CaptureRefused(Exception):
    """A refusal main answers with one stderr line and exit status 2, the target untouched."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _attributes_hold(line: str) -> bool:
    attributes = _REPOSITORY / ".gitattributes"
    if not attributes.is_file():
        return False
    return line in attributes.read_bytes().decode("utf-8").splitlines()


def _send(port: int, tools: dict[str, dict[str, object]], name: str, args: dict[str, object]) -> dict[str, object]:
    """Call one discovered tool: '{x}' inputs filled into its path, the rest sent as the JSON body."""
    tool = tools.get(name)
    if tool is None:
        raise CaptureRefused(f"tool {name!r} is missing from discovery")
    path = str(tool["path"])
    placed = _PARAM.findall(path)
    status, body = call(port, str(tool["method"]), fill(path, {p: str(args[p]) for p in placed}),
                        {k: v for k, v in args.items() if k not in placed})
    if not 200 <= status < 300:
        raise CaptureRefused(f"tool {name!r} answered {status}: {body!r}")
    return json.loads(body)


def _first_with_cr(root: Path) -> str | None:
    names = sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())
    return next((name for name in names if b"\r" in (root / name).read_bytes()), None)


def _capture(install: Path, target: Path) -> None:
    if sys.platform == "win32" or os.name != "posix":
        raise CaptureRefused(POSIX_ONLY_TEXT.format(platform=sys.platform))
    entry = install.joinpath(*ENTRY_FILE)
    if not entry.is_file():
        raise CaptureRefused(f"{str(entry)!r} is not a regular file: no unit is installed at {str(install)!r}")
    prompts = install / PROMPTS_SUBDIR
    if not prompts.is_dir():
        raise CaptureRefused(f"{str(prompts)!r} is not a directory")
    if not _attributes_hold(WRITTEN_ATTRIBUTES_LINE):
        raise CaptureRefused(f"{str(_REPOSITORY / '.gitattributes')!r} holds no line {WRITTEN_ATTRIBUTES_LINE!r}")

    pristine = tempfile.mkdtemp()
    check_root = tempfile.mkdtemp()
    try:
        os.mkdir(os.path.join(pristine, "projects"))
        restore(check_root, pristine, str(prompts))
        store_root = Path(check_root, ROOT_GIVEN)
        started = start(UnitCommand("running", str(install)), CAPTURE_VARIANT, check_root, own_env())
        if started.outcome != "listening":
            raise CaptureRefused(f"the running unit's start was {started.outcome!r}: {started.stderr!r}")
        try:
            port = reach_port(CAPTURE_VARIANT)
            assert port is not None
            status, body = call(port, "GET", "/tools", None)
            if not 200 <= status < 300:
                raise CaptureRefused(f"discovery GET /tools answered {status}: {body!r}")
            tools = {str(t["name"]): t for t in json.loads(body)["tools"]}
            posted = _send(port, tools, "post_request",
                           {"type": "initiate", "title": WRITTEN_TITLE, "project": WRITTEN_PROJECT})
            message = posted["message_id"]
            _send(port, tools, "create_project", {"project": WRITTEN_PROJECT, "in_response_to": message})
            _send(port, tools, "submit_amendment",
                  {"project": WRITTEN_PROJECT, "in_response_to": message,
                   "entries": [{"layer": "I", "title": WRITTEN_TITLE, "body": WRITTEN_BODY}]})
        finally:
            stop(started)
        with_cr = _first_with_cr(store_root)
        if with_cr is not None:
            raise CaptureRefused(f"{with_cr!r} under {str(store_root)!r} holds a CR byte")
        if target.is_dir() and not target.is_symlink():
            shutil.rmtree(target)
        elif os.path.lexists(target):
            os.remove(target)
        shutil.copytree(store_root, target)
    finally:
        shutil.rmtree(pristine, ignore_errors=True)
        shutil.rmtree(check_root, ignore_errors=True)


def main(argv: list[str]) -> int:
    """0 when the store was captured into the target; 2, with one stderr line, when refused."""
    try:
        if len(argv) not in (1, 2):
            raise CaptureRefused(f"usage: python -m {CAPTURE_MODULE} <reference install root> [<target>]")
        target = Path(argv[1]) if len(argv) == 2 else _DEFAULT_TARGET
        _capture(Path(argv[0]).absolute(), target.absolute())
    except CaptureRefused as refused:
        print(refused.reason.replace("\n", " "), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
