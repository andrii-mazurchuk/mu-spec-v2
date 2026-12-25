"""A submit_proposal on a fresh project changes the same files alike on both units (T-839).

A differential test: neither unit is imported by this process. The inputs come from S-519's
acceptance_inputs fixture; each unit is started alone by S-491's start through the shared launch, on
a copy restored from the staged store, and reached only through S-519's call at the tool routes
GET /tools lists: '{x}' filled, the rest sent as the JSON body for POST and the query string for GET.
Every file under the project is set to mtime T0 before the step, so a file the step rewrote with the
same bytes still counts as changed. Stored files and answers agree under the clock rule of
test_replay_identical. Modules under test are imported inside the test, so a module not yet written
fails only the tests that need it.
"""

import json
import os
import re
import sys
import time
from pathlib import Path
from urllib.parse import urlencode

START_VARIANT = "hhhhhh"  # every value healthy, reached on HEALTHY_PORT
ACTOR = "proposal-check"
P = "pp-g"
T0 = 10**18


def decode(raw: bytes) -> object:
    try:
        return json.loads(raw)
    except ValueError:
        return None


def listing(raw: bytes) -> list:
    doc = decode(raw)
    lists = [v for v in doc.values() if isinstance(v, list)] if isinstance(doc, dict) else [doc]
    assert len(lists) == 1 and isinstance(lists[0], list), f"the answer holds no single listing: {raw!r}"
    return lists[0]


# --- the clock rule ---------------------------------------------------------------------------

def tree(text: bytes) -> object:
    """text decoded keeping key order and number texts; raises ValueError when it does not decode."""
    return json.loads(text, object_pairs_hook=lambda pairs: ("obj", pairs),
                      parse_int=lambda s: ("num", s), parse_float=lambda s: ("num", s))


def inside(node: object, window: tuple[float, float]) -> bool:
    return window[0] - 1 <= float(node[1]) <= window[1] + 1


def walk(a: object, b: object, wa, wb, at: str) -> str | None:
    """The first position where a and b disagree under the clock rule; None when they agree."""
    if isinstance(a, tuple) and isinstance(b, tuple) and a[0] == b[0] == "num":
        if a[1] == b[1] or (inside(a, wa) and inside(b, wb)):
            return None
        return f"{at}: {a[1]} vs {b[1]}"
    if isinstance(a, tuple) and isinstance(b, tuple) and a[0] == b[0] == "obj":
        ka, kb = [k for k, _ in a[1]], [k for k, _ in b[1]]
        if ka != kb:
            return f"{at}: keys {ka!r} vs {kb!r}"
        for (k, va), (_, vb) in zip(a[1], b[1]):
            found = walk(va, vb, wa, wb, f"{at}.{k}")
            if found is not None:
                return found
        return None
    if isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            return f"{at}: {len(a)} items vs {len(b)}"
        for i, (va, vb) in enumerate(zip(a, b)):
            found = walk(va, vb, wa, wb, f"{at}[{i}]")
            if found is not None:
                return found
        return None
    if type(a) is type(b) and a == b:
        return None
    return f"{at}: {a!r} vs {b!r}"


def text_differs(ta: bytes, tb: bytes, wa, wb, at: str = "$") -> str | None:
    if ta == tb:
        return None
    try:
        a, b = tree(ta), tree(tb)
    except ValueError:
        return f"{at}: bytes differ and do not decode"
    return walk(a, b, wa, wb, at)


def file_differs(fa: bytes, fb: bytes, wa, wb) -> str | None:
    """A stored file: one text when both decode as one JSON value, else line by line."""
    try:
        tree(fa), tree(fb)
    except ValueError:
        la, lb = fa.split(b"\n"), fb.split(b"\n")
        if len(la) != len(lb):
            return f"{len(la)} lines vs {len(lb)}"
        for i, (x, y) in enumerate(zip(la, lb), 1):
            found = text_differs(x, y, wa, wb, f"line {i}")
            if found is not None:
                return found
        return None
    return text_differs(fa, fb, wa, wb)


# --- the units --------------------------------------------------------------------------------

class Tools:
    """The started unit's tools, as its GET /tools lists them: JSON body for POST, query string for GET."""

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
        if method == "GET":
            return self.call(self.port, method, path + ("?" + urlencode(rest) if rest else ""), None)
        return self.call(self.port, method, path, rest)

    def ok(self, name: str, **args: object) -> bytes:
        status, raw = self(name, **args)
        assert 200 <= status < 300, f"{name} {args!r} answered {status}: {raw!r}"
        return raw

    def created(self, **args: object) -> list[str]:
        doc = decode(self.ok("submit_amendment", **args))
        assert isinstance(doc, dict) and isinstance(doc.get("created"), list), doc
        return doc["created"]


def files_of(d: Path) -> list[Path]:
    return sorted(p for p in d.rglob("*") if p.is_file())


def settle(d: Path) -> None:
    for f in files_of(d):
        os.utime(f, ns=(T0, T0))


def snap(d: Path) -> dict[str, tuple[bytes, int]]:
    return {p.relative_to(d).as_posix(): (p.read_bytes(), os.stat(p).st_mtime_ns) for p in files_of(d)}


def changed(a: dict, b: dict) -> set[str]:
    """Paths in only one of a, b, or whose bytes differ, or whose mtime in b is not T0."""
    return ({k for k in a.keys() ^ b.keys()}
            | {k for k in a.keys() & b.keys() if a[k][0] != b[k][0] or b[k][1] != T0})


def test_proposal_matches_running_unit(request, tmp_path):
    # S-519's session fixture, looked up in the test; its helpers are taken from the conftest module
    # that defined it, whatever name pytest imported that module under
    inputs = request.getfixturevalue("acceptance_inputs")
    conftest = sys.modules[type(inputs).__module__]
    call, fill = conftest.call, conftest.fill

    from startcheck.ownenv import own_env
    from startcheck.runner import STORE, UnitCommand, restore, start, stop
    from unitcheck.session import open_session

    root = tmp_path / "check"
    root.mkdir()
    PL = root / STORE / "projects"
    dG = PL / P
    env = own_env()
    session = open_session(env)
    installs = {"running": inputs.running_install, "rebuilt": inputs.rebuilt_install}

    seen = {}
    try:
        for label in ("running", "rebuilt"):
            restore(str(root), inputs.staged_store, inputs.pristine_prompts)
            w0 = time.time()
            unit = start(UnitCommand(label, installs[label]), START_VARIANT, str(root), env, session.launcher())
            try:
                if unit.outcome != "listening" or unit.port is None:
                    raise AssertionError((label, unit.outcome, unit.stderr))
                tool = Tools(call, fill, unit.port)
                projects = [p if isinstance(p, str) else p["name"] for p in listing(tool.ok("list_projects"))]
                assert P not in projects, f"{label}: {P} is already in the acceptance store"
                raw = tool.ok("post_request", type="initiate", title="proposal check", project=P)
                doc = decode(raw)
                assert isinstance(doc, dict) and isinstance(doc.get("message_id"), str), \
                    f"post_request names no message_id: {raw!r}"
                mid = doc["message_id"]
                tool.ok("create_project", project=P, in_response_to=mid)
                I1, I2 = tool.created(project=P, in_response_to=mid,
                                      entries=[{"layer": "I", "title": "one"}, {"layer": "I", "title": "two"}])
                Ba, Bb = tool.created(project=P, in_response_to=mid,
                                      entries=[{"layer": "B", "title": "a", "derives_from": [I1]},
                                               {"layer": "B", "title": "b", "derives_from": [I2]}])
                settle(dG)
                S0 = snap(dG)
                g0 = tool("get_proposal", project=P)
                a1 = tool("submit_proposal", project=P, proposal={"one": [Ba], "two": [Bb]})
                g1 = tool("get_proposal", project=P)
                S1 = snap(dG)
            finally:
                stop(unit)
            w1 = time.time()
            seen[label] = {"g0": g0, "a1": a1, "g1": g1, "S1": S1, "C1": changed(S0, S1), "window": (w0, w1)}
    finally:
        session.close()

    run, reb = seen["running"], seen["rebuilt"]
    wr, wb = run["window"], reb["window"]
    # 1. the same answers on both units
    for k in ("g0", "a1", "g1"):
        assert reb[k][0] == run[k][0], (k, run[k], reb[k])
        found = text_differs(run[k][1], reb[k][1], wr, wb)
        assert found is None, (k, found, run[k], reb[k])
    # 2. preconditions from the running unit
    assert 200 <= run["a1"][0] < 300, run["a1"]
    assert run["C1"], "submit_proposal changed no file on the running unit"
    assert run["g1"] != run["g0"], "submit_proposal left get_proposal's answer as it was on the running unit"
    # 3. the same files changed by the step
    assert reb["C1"] == run["C1"], (sorted(run["C1"]), sorted(reb["C1"]))
    # 4. each changed file's bytes alike after the step, or removed on both
    for path in sorted(run["C1"]):
        x, y = run["S1"].get(path), reb["S1"].get(path)
        assert (x is None) == (y is None), (path, x is None, y is None)
        if x is not None:
            found = file_differs(x[0], y[0], wr, wb)
            assert found is None, (path, found)
