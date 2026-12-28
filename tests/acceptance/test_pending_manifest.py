"""A pending manifest left by the running unit killed mid-save is settled as the running unit settles it (T-926).

A differential test: neither unit is imported by this process. The inputs come from S-782's
acceptance_inputs fixture; each unit is started alone by S-692's start, on a copy restored before
every start, and reached only through S-782's call at the routes GET /tools lists. The running unit
writes the journal 'manifest.pending.json', then the entry files, then 'manifest.json', then removes
the journal; it never renames the journal. The pending manifest is made by this test's own launcher,
which, once armed, ends the running unit the moment it would write a manifest beside a journal.
Modules under test are imported inside the test, so a module not yet written fails only the tests
that need it.
"""

import json
import os
import re
import shutil
import sys
import time
from pathlib import Path

START_VARIANT = "hhhhhh"  # every value healthy, reached on HEALTHY_PORT
MANIFEST = "manifest.json"
PENDING = "manifest.pending.json"
PROJECT = "pending-check"
ACTOR = "pending-check"
KILL_STATUS = 9
END_WAIT_S = 15.0
T0 = 10**18
# argv: KILL, install root, M (made first), ARM (the kill fires only while it exists). Before anything
# else it wraps every route that writes a file; a write of a 'manifest.json' beside a journal, once
# ARM exists, ends the process at once. Then it runs the install's mu_spec.main as __main__, as the
# runner's bootstrap starts a unit.
KILL = (
    "import builtins, io, os, runpy, sys\n"
    "root, made, arm = sys.argv[1], sys.argv[2], sys.argv[3]\n"
    "del sys.argv[1:4]\n"
    "def fire(p):\n"
    "    if not isinstance(p, (str, bytes, os.PathLike)):\n"
    "        return False\n"
    "    p = os.fsdecode(os.fspath(p))\n"
    f"    return (os.path.basename(p) == {MANIFEST!r} and os.path.exists(arm)\n"
    f"            and os.path.exists(os.path.join(os.path.dirname(p), {PENDING!r})))\n"
    "def end(p):\n"
    "    if fire(p):\n"
    f"        os._exit({KILL_STATUS})\n"
    "real_open = io.open\n"
    "def opened(file, mode='r', *args, **kwargs):\n"
    "    if any(c in mode for c in 'wax+'):\n"
    "        end(file)\n"
    "    return real_open(file, mode, *args, **kwargs)\n"
    "builtins.open = opened\n"
    "io.open = opened\n"
    "real_os_open = os.open\n"
    "def os_opened(path, flags, *args, **kwargs):\n"
    "    if flags & (os.O_WRONLY | os.O_RDWR):\n"
    "        end(path)\n"
    "    return real_os_open(path, flags, *args, **kwargs)\n"
    "os.open = os_opened\n"
    "def moved(real):\n"
    "    def wrapped(src, dst, *args, **kwargs):\n"
    "        end(dst)\n"
    "        return real(src, dst, *args, **kwargs)\n"
    "    return wrapped\n"
    "os.replace = moved(os.replace)\n"
    "os.rename = moved(os.rename)\n"
    "real_open(made, 'wb').close()\n"
    "sys.path.insert(0, root)\n"
    "runpy.run_module('mu_spec.main', run_name='__main__', alter_sys=True)\n"
)


def snap(d: Path) -> dict[str, bytes]:
    return {p.relative_to(d).as_posix(): p.read_bytes() for p in sorted(d.rglob("*")) if p.is_file()}


def snapm(d: Path) -> dict[str, tuple[bytes, int]]:
    return {p.relative_to(d).as_posix(): (p.read_bytes(), os.stat(p).st_mtime_ns)
            for p in sorted(d.rglob("*")) if p.is_file()}


def decode(raw: bytes) -> object:
    try:
        return json.loads(raw)
    except ValueError:
        return None


def strings(doc: object):
    if isinstance(doc, str):
        yield doc
    elif isinstance(doc, dict):
        for k, v in doc.items():
            yield from strings(k)
            yield from strings(v)
    elif isinstance(doc, list):
        for v in doc:
            yield from strings(v)


class Tools:
    """The started unit's tools, as its GET /tools lists them, each called with a JSON body."""

    def __init__(self, call, fill, port: int):
        self.call, self.fill, self.port = call, fill, port
        status, raw = call(port, "GET", "/tools", None)
        assert status == 200, f"GET /tools answered {status}: {raw!r}"
        self.tools = {t["name"]: t for t in decode(raw)["tools"]}

    def __call__(self, name: str, **args: object) -> tuple[int, bytes]:
        spec = self.tools[name]
        if "actor" in spec.get("input_schema", {}).get("properties", {}):
            args.setdefault("actor", ACTOR)
        params = re.findall(r"\{(\w+)\}", spec["path"])
        path = self.fill(spec["path"], {p: str(args[p]) for p in params})
        rest = {k: v for k, v in args.items() if k not in params}
        method = spec["method"].upper()
        return self.call(self.port, method, path, rest if rest or method != "GET" else None)


class KillLauncher:
    """A Launcher whose unit, once ARM exists, dies as it writes a manifest beside its journal."""

    def __init__(self, made: Path, arm: Path):
        self.made, self.arm = made, arm

    def prepare(self, cmd, check_root):
        from startcheck.runner import POLL_S, Prepared

        made = self.made

        def ready(seconds: float) -> bool:
            deadline = time.monotonic() + seconds
            while time.monotonic() < deadline:
                if made.exists():
                    return True
                time.sleep(POLL_S)
            return made.exists()

        argv = (sys.executable, "-s", "-c", KILL, cmd.install_root, str(made), str(self.arm))
        return Prepared(argv, {}, ready, lambda: None)


def test_pending_settled_as_running_unit(request, tmp_path, record_property):
    # S-782's session fixture, looked up in the test; its helpers are taken from the conftest module
    # that defined it, whatever name pytest imported that module under
    inputs = request.getfixturevalue("acceptance_inputs")
    conftest = sys.modules[type(inputs).__module__]
    call, fill = conftest.call, conftest.fill

    from startcheck.ownenv import own_env
    from startcheck.runner import STORE, UnitCommand, alive, restore, start, stop
    from unitcheck.session import open_session

    root = tmp_path / "check"
    root.mkdir()
    PL = root / STORE / "projects"
    env = own_env()
    session = open_session(env)
    units = {"running": UnitCommand("running", inputs.running_install),
             "rebuilt": UnitCommand("rebuilt", inputs.rebuilt_install)}

    def settled(label: str, store: str) -> tuple[bytes, bytes, dict[str, bytes]]:
        restore(str(root), store, inputs.pristine_prompts)
        unit = start(units[label], START_VARIANT, str(root), env, session.launcher())
        try:
            assert unit.outcome == "listening" and unit.port is not None, (label, unit.outcome, unit.stderr)
            tool = Tools(call, fill, unit.port)
            status, listed = tool("list_projects")
            assert status == 200, f"list_projects on {label} answered {status}: {listed!r}"
            status, spine = tool("get_spine", project=PROJECT)
            assert status == 200, f"get_spine on {label} answered {status}: {spine!r}"
        finally:
            stop(unit)
        return listed, spine, snap(PL)

    try:
        # Arrange 1: the running unit killed at its manifest write, after the journal and entry files
        restore(str(root), inputs.staged_store, inputs.pristine_prompts)
        B = snap(PL)
        arm = tmp_path / "kill.arm"
        killer = KillLauncher(tmp_path / "kill.made", arm)
        unit = start(units["running"], START_VARIANT, str(root), env, killer)
        unanswered, status, raw = False, None, b""
        try:
            assert unit.outcome == "listening" and unit.port is not None, (unit.outcome, unit.stderr)
            tool = Tools(call, fill, unit.port)
            status, raw = tool("post_request", type="initiate", title="pending check", project=PROJECT)
            assert 200 <= status < 300, f"post_request answered {status}: {raw!r}"
            rid = next((t for t in strings(decode(raw)) if t.startswith("msg-")), None)
            assert rid is not None, f"post_request answered no request id: {raw!r}"
            status, raw = tool("create_project", project=PROJECT, in_response_to=rid)
            assert 200 <= status < 300, f"create_project answered {status}: {raw!r}"
            arm.touch()
            # call reports a closed connection as status 0; a ConnectionError it lets out is the same
            try:
                status, raw = tool("submit_amendment", project=PROJECT, in_response_to=rid,
                                   entries=[{"layer": "I", "title": "pending"}])
                unanswered = status == 0
            except ConnectionError:
                unanswered = True
            deadline = time.monotonic() + END_WAIT_S
            while alive(unit) and time.monotonic() < deadline:
                time.sleep(0.1)
        finally:
            stop(unit)
        assert unanswered, f"the amendment was answered {status}: {raw!r}"
        assert unit._proc.returncode == KILL_STATUS, unit._proc.returncode
        Dp = PL / PROJECT
        assert (Dp / PENDING).is_file(), f"{Dp} holds no {PENDING}"
        others = sorted(p for p in PL.rglob(PENDING) if p.parent != Dp)
        assert others == [], f"other pending manifests: {others!r}"
        killed_manifest = (Dp / MANIFEST).read_bytes() if (Dp / MANIFEST).is_file() else None

        # Arrange 2: the three stores
        T1 = tmp_path / "T1"
        shutil.copytree(PL, T1 / "projects")
        new_files = sorted(
            p.relative_to(Dp).as_posix() for p in Dp.rglob("*")
            if p.is_file() and p.name not in (MANIFEST, PENDING) and not p.name.startswith(".")
            and B.get(p.relative_to(PL).as_posix()) != p.read_bytes()
        )
        assert new_files, f"the killed save left no new or changed file in {Dp.name}"
        T2 = tmp_path / "T2"
        shutil.copytree(T1, T2)
        (T2 / "projects" / PROJECT / new_files[0]).unlink()
        T3 = Path(inputs.staged_store)
        assert not any(p.name == PENDING for p in (T3 / "projects").rglob("*")), "the staged store holds a pending manifest"

        # Act 1: each settled by both units' own start
        for T in (T1, T2):
            listed_running, spine_running, S_running = settled("running", str(T))
            listed_rebuilt, spine_rebuilt, S_rebuilt = settled("rebuilt", str(T))
            assert not any(Path(k).name == PENDING for k in S_running), T.name
            assert not any(Path(k).name == PENDING for k in S_rebuilt), T.name
            assert sorted(S_rebuilt) == sorted(S_running), T.name
            differ = sorted(k for k in S_running if S_running[k] != S_rebuilt[k])
            assert differ == [], f"{T.name}: files settled otherwise: {differ!r}"
            assert listed_rebuilt == listed_running, T.name
            assert spine_rebuilt == spine_running, T.name
            kept = S_running.get(f"{PROJECT}/{MANIFEST}")
            report = "discarded" if kept == killed_manifest else "rolled forward"
            record_property(f"{T.name} running unit", report)
            print(f"{T.name}: the running unit {report} the pending manifest")

        # Act 2: a store holding no pending manifest is untouched by start-up
        restore(str(root), str(T3), inputs.pristine_prompts)
        for f in PL.rglob("*"):
            if f.is_file():
                os.utime(f, ns=(T0, T0))
        before = snapm(PL)
        unit = start(units["rebuilt"], START_VARIANT, str(root), env, session.launcher())
        try:
            assert unit.outcome == "listening", (unit.outcome, unit.stderr)
        finally:
            stop(unit)
        after = snapm(PL)
        assert sorted(after) == sorted(before)
        changed = sorted(k for k in before if after[k] != before[k])
        assert changed == [], f"start-up changed {changed!r}"
    finally:
        session.close()
