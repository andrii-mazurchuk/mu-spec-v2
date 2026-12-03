"""A submit_proposal on a fresh project, then a reject, change the same files alike on both units (T-578).

A differential test: neither unit is imported by this process. The inputs come from S-519's
acceptance_inputs fixture; each unit is started alone by S-491's start through the shared launch, on
a copy restored from the staged store, and reached only through S-519's call: tools at the routes
GET /tools lists, the reject at the route the dashboard's route table (ACTION_ROUTES in
dashboard/src/actions.ts, read by running bun) declares for it, with the body the running unit's page
sends. Every file under the project is set to mtime T0 before each step, so a file the step rewrote
with the same bytes still counts as changed. Stored files and answers agree under the clock rule of
test_replay_identical. Modules under test are imported inside the test, so a module not yet written
fails only the tests that need it.
"""

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

START_VARIANT = "hhhhhh"  # every value healthy, reached on HEALTHY_PORT
ACTOR = "proposal-check"
P = "pp-g"
T0 = 10**18
ROUTE_TABLE = Path("dashboard") / "src" / "actions.ts"
PLACEHOLDER = "zz9propzz9"  # a project name the route table's path function is given, then put back as {project}
REJECT_BODY = {"note": "not now"}  # what the running unit's page sends for its reject action, its note filled


def decode(raw: bytes) -> object:
    try:
        return json.loads(raw)
    except ValueError:
        return None


def strings(doc: object):
    if isinstance(doc, str):
        yield doc
    elif isinstance(doc, dict):
        for v in doc.values():
            yield from strings(v)
    elif isinstance(doc, list):
        for v in doc:
            yield from strings(v)


def listing(raw: bytes) -> list:
    doc = decode(raw)
    lists = [v for v in doc.values() if isinstance(v, list)] if isinstance(doc, dict) else [doc]
    assert len(lists) == 1 and isinstance(lists[0], list), f"the answer holds no single listing: {raw!r}"
    return lists[0]


def reject_route(rebuilt_install: str) -> tuple[str, str]:
    """The reject action's method and relative path pattern, as the dashboard's route table declares them."""
    table = Path(rebuilt_install) / ROUTE_TABLE
    assert table.is_file(), f"{ROUTE_TABLE} is absent"
    script = (
        f"const {{ ACTION_ROUTES }} = await import({json.dumps(table.as_uri())});"
        f"const r = ACTION_ROUTES.reject;"
        f"console.log(JSON.stringify({{ method: r.method, path: r.path({json.dumps(PLACEHOLDER)}) }}));"
    )
    done = subprocess.run(["bun", "-e", script], check=False, cwd=table.parent.parent, capture_output=True,
                          text=True, encoding="utf-8", timeout=120)
    assert done.returncode == 0, done.stderr
    route = json.loads(done.stdout.strip().splitlines()[-1])
    return str(route["method"]).upper(), str(route["path"]).replace(PLACEHOLDER, "{project}")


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
    """The started unit's tools, as its GET /tools lists them, each called with a JSON body."""

    def __init__(self, call, fill, port: int, reject: tuple[str, str]):
        self.call, self.fill, self.port, self.reject_route = call, fill, port, reject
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

    def ok(self, name: str, **args: object) -> bytes:
        status, raw = self(name, **args)
        assert 200 <= status < 300, f"{name} {args!r} answered {status}: {raw!r}"
        return raw

    def created(self, **args: object) -> list[str]:
        doc = decode(self.ok("submit_amendment", **args))
        assert isinstance(doc, dict) and isinstance(doc.get("created"), list), doc
        return doc["created"]

    def reject(self, project: str) -> tuple[int, bytes]:
        method, pattern = self.reject_route
        path = "/" + self.fill(pattern, {"project": project}).lstrip("/")
        return self.call(self.port, method, path, REJECT_BODY)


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


def test_proposal_and_reject_match_running_unit(request, tmp_path):
    # S-519's session fixture, looked up in the test; its helpers are taken from the conftest module
    # that defined it, whatever name pytest imported that module under
    inputs = request.getfixturevalue("acceptance_inputs")
    conftest = sys.modules[type(inputs).__module__]
    call, fill = conftest.call, conftest.fill

    from startcheck.ownenv import own_env
    from unitcheck.session import open_session

    from startcheck.runner import STORE, UnitCommand, restore, start, stop

    route = reject_route(inputs.rebuilt_install)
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
                tool = Tools(call, fill, unit.port, route)
                projects = [p if isinstance(p, str) else p["name"] for p in listing(tool.ok("list_projects"))]
                assert P not in projects, f"{label}: {P} is already in the acceptance store"
                raw = tool.ok("post_request", type="initiate", title="proposal check", project=P)
                mid = next((s for s in strings(decode(raw)) if s.startswith("msg-")), None)
                assert mid is not None, f"post_request names no request: {raw!r}"
                tool.ok("create_project", project=P, in_response_to=mid)
                I1, I2 = tool.created(project=P, in_response_to=mid,
                                      entries=[{"layer": "I", "title": "one"}, {"layer": "I", "title": "two"}])
                Ba, Bb = tool.created(project=P, in_response_to=mid,
                                      entries=[{"layer": "B", "title": "a", "derives_from": [I1]},
                                               {"layer": "B", "title": "b", "derives_from": [I2]}])
                settle(dG)
                S0 = snap(dG)
                a1 = tool("submit_proposal", project=P, proposal={"one": [Ba], "two": [Bb]})
                g1 = tool("get_proposal", project=P)
                S1 = snap(dG)
                settle(dG)
                S1r = snap(dG)
                a2 = tool.reject(P)
                g2 = tool("get_proposal", project=P)
                S2 = snap(dG)
            finally:
                stop(unit)
            w1 = time.time()
            seen[label] = {"a1": a1, "g1": g1, "a2": a2, "g2": g2, "S1": S1, "S2": S2,
                           "C1": changed(S0, S1), "C2": changed(S1r, S2), "window": (w0, w1)}
    finally:
        session.close()

    run, reb = seen["running"], seen["rebuilt"]
    wr, wb = run["window"], reb["window"]
    # 1. the same answers on both units
    for k in ("a1", "g1", "a2", "g2"):
        assert reb[k][0] == run[k][0], (k, run[k], reb[k])
        found = text_differs(run[k][1], reb[k][1], wr, wb)
        assert found is None, (k, found, run[k], reb[k])
    # 2. preconditions from the running unit
    assert 200 <= run["a1"][0] < 300, run["a1"]
    assert 200 <= run["a2"][0] < 300, run["a2"]
    assert run["C1"], "submit_proposal changed no file on the running unit"
    assert run["C2"], "the reject changed no file on the running unit"
    assert run["g1"] != run["g2"], "the reject left get_proposal's answer as it was on the running unit"
    # 3. the same files changed by each step
    assert reb["C1"] == run["C1"], (sorted(run["C1"]), sorted(reb["C1"]))
    assert reb["C2"] == run["C2"], (sorted(run["C2"]), sorted(reb["C2"]))
    # 4. each changed file's bytes alike after the step, or removed on both
    for step, after in (("C1", "S1"), ("C2", "S2")):
        for path in sorted(run[step]):
            x, y = run[after].get(path), reb[after].get(path)
            assert (x is None) == (y is None), (step, path, x is None, y is None)
            if x is not None:
                found = file_differs(x[0], y[0], wr, wb)
                assert found is None, (step, path, found)
