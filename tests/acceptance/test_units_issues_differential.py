"""get_units on a fork before and after a cut and an audit, and list_issues after a raise and a close, as on the running unit (T-622).

A differential test: neither unit is imported by this process. The inputs come from S-655's
acceptance_inputs fixture; each unit is started alone by S-692's start through the shared launch, on
its own copy restored from the staged store, and reached only through S-655's call: tools at the
method and path GET /tools lists (a POST tool's further arguments as the JSON body, a GET tool's as
the query string), the cut at the route the dashboard's route table (ACTION_ROUTES in
dashboard/src/actions.ts, read by running bun) declares for cut_units. The sequence runs on the
running unit, then, restored, the same on the rebuilt unit; values that are times of call agree when
each lies in its own run's clock window. Modules under test are imported inside the test, so a
module not yet written fails only the tests that need it.
"""

import json
import re
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlencode

START_VARIANT = "hhhhhh"  # every value healthy, reached on HEALTHY_PORT
ACTOR = "units-diff"
PROBE = "ud-probe"
F = "ud-f"
UNITS_KEYS = ["project", "cut", "drift", "live"]
SPEC_ID = re.compile(r"^S-\d+$")
ROUTE_TABLE = Path("dashboard") / "src" / "actions.ts"
PLACEHOLDER = "zz9cutzz9"  # a project name the route table's path function is given, then put back as {project}
CUT_BODY = {"note": ""}  # what the running unit's page sends for its cut action


def decode(raw: bytes) -> object:
    try:
        return json.loads(raw)
    except ValueError:
        return None


def strings(doc: object):
    """Every string at any depth of doc, keys included, in document order."""
    if isinstance(doc, str):
        yield doc
    elif isinstance(doc, dict):
        for k, v in doc.items():
            yield from strings(k)
            yield from strings(v)
    elif isinstance(doc, list):
        for v in doc:
            yield from strings(v)


def first(raw: bytes, pattern: re.Pattern) -> str | None:
    return next((s for s in strings(decode(raw)) if pattern.match(s)), None)


def holds(raw: bytes, value: str) -> bool:
    """Whether value is one of the strings of the decoded answer (so iss-1 is not found in iss-12)."""
    return value in set(strings(decode(raw)))


def listing(raw: bytes) -> list:
    doc = decode(raw)
    lists = [v for v in doc.values() if isinstance(v, list)] if isinstance(doc, dict) else [doc]
    assert len(lists) == 1 and isinstance(lists[0], list), f"the answer holds no single listing: {raw!r}"
    return lists[0]


def keys(raw: bytes) -> list[str] | None:
    """The top-level keys of an answer, in their order; None when it is no object."""
    try:
        doc = json.loads(raw, object_pairs_hook=lambda pairs: pairs)
    except ValueError:
        return None
    return [k for k, _ in doc] if isinstance(doc, list) and all(isinstance(p, tuple) for p in doc) else None


def cut_route(rebuilt_install: str) -> tuple[str, str]:
    """The cut action's method and relative path pattern, as the dashboard's route table declares them."""
    table = Path(rebuilt_install) / ROUTE_TABLE
    assert table.is_file(), f"{ROUTE_TABLE} is absent"
    script = (
        f"const {{ ACTION_ROUTES }} = await import({json.dumps(table.as_uri())});"
        f"const r = ACTION_ROUTES.cut_units;"
        f"console.log(JSON.stringify({{ method: r.method, path: r.path({json.dumps(PLACEHOLDER)}) }}));"
    )
    done = subprocess.run(["bun", "-e", script], check=False, cwd=table.parent.parent, capture_output=True,
                          text=True, encoding="utf-8", timeout=120)
    assert done.returncode == 0, done.stderr
    route = json.loads(done.stdout.strip().splitlines()[-1])
    return str(route["method"]).upper(), str(route["path"]).replace(PLACEHOLDER, "{project}")


# --- the clock rule of test_replayed_store_equals_running_unit ---------------------------------

def _load(text: bytes) -> object:
    return json.loads(text, object_pairs_hook=lambda pairs: ("obj", pairs),
                      parse_int=lambda t: ("num", t), parse_float=lambda t: ("num", t))


def _in(window: tuple[float, float], number: str) -> bool:
    return window[0] <= float(number) <= window[1]


def _walk(x: object, y: object, wx, wy) -> bool:
    if isinstance(x, tuple) and isinstance(y, tuple):
        if x[0] == "num" and y[0] == "num":
            return x[1] == y[1] or (_in(wx, x[1]) and _in(wy, y[1]))
        if x[0] == "obj" and y[0] == "obj":
            return ([k for k, _ in x[1]] == [k for k, _ in y[1]]
                    and all(_walk(a, b, wx, wy) for (_, a), (_, b) in zip(x[1], y[1])))
        return False
    if isinstance(x, list) and isinstance(y, list):
        return len(x) == len(y) and all(_walk(a, b, wx, wy) for a, b in zip(x, y))
    return type(x) is type(y) and x == y


def agree(a: bytes, b: bytes, wa, wb) -> bool:
    """Two JSON texts agree when equal, or equal but for numbers each in its own run's clock window."""
    if a == b:
        return True
    try:
        return _walk(_load(a), _load(b), wa, wb)
    except ValueError:
        return False


# --- the units --------------------------------------------------------------------------------

class Tools:
    """The started unit's tools as its GET /tools lists them: a POST tool's arguments as the JSON body,
    a GET tool's as the query string."""

    def __init__(self, call, fill, port: int, cut: tuple[str, str]):
        self.call, self.fill, self.port, self.cut_route = call, fill, port, cut
        status, raw = call(port, "GET", "/tools", None)
        assert status == 200, f"GET /tools answered {status}: {raw!r}"
        self.tools = {t["name"]: t for t in decode(raw)["tools"]}

    def __call__(self, tool: str, /, **args: object) -> tuple[int, bytes]:
        # tool is positional-only: fork_project takes an input called 'name'
        spec = self.tools[tool]
        if "actor" in spec.get("input_schema", {}).get("properties", {}):
            args.setdefault("actor", ACTOR)
        params = re.findall(r"\{(\w+)\}", spec["path"])
        path = self.fill(spec["path"], {p: str(args[p]) for p in params})
        rest = {k: v for k, v in args.items() if k not in params}
        method = spec["method"].upper()
        if method == "GET":
            return self.call(self.port, method, path + ("?" + urlencode(rest) if rest else ""), None)
        return self.call(self.port, method, path, rest)

    def cut(self, project: str) -> tuple[int, bytes]:
        method, pattern = self.cut_route
        return self.call(self.port, method, "/" + self.fill(pattern, {"project": project}).lstrip("/"), CUT_BODY)

    def fork(self, source: str, name: str, title: str) -> list[tuple[int, bytes]]:
        posted = self("post_request", type="initiate", title=title, project=name)
        rid = first(posted[1], re.compile(r"^msg-\d+$")) or ""
        return [posted, self("fork_project", project=source, name=name, in_response_to=rid)]


def sequence(tool: Tools, P: str, Q: str) -> tuple[dict[str, tuple[int, bytes]], str]:
    """The recorded answers of the sequence, by name, in the order they were given; the raised issue's id."""
    seen: dict[str, tuple[int, bytes]] = {}
    seen["post_request"], seen["fork"] = tool.fork(P, F, "units diff")
    seen["u0"] = tool("get_units", project=F)
    seen["spine"] = tool("get_spine", project=F)
    sid = first(seen["spine"][1], SPEC_ID) or ""
    seen["declare"] = tool("declare_module", project=F, path="ud/m.py", implements=[sid])
    seen["cut"] = tool.cut(F)
    seen["u1"] = tool("get_units", project=F)
    seen["audit"] = tool("record_audit", project=F, scope=[sid], layer="S", outcome="pass", questions=["units?"],
                         auditor=ACTOR, run_id="ud-1")
    seen["u2"] = tool("get_units", project=F)
    seen["raise"] = tool("raise_issue", project=F, target=sid, kind="additive", claim="units diff")
    iid = first(seen["raise"][1], re.compile(r"^iss-\d+$")) or ""
    seen["i1"] = tool("list_issues", project=F)
    seen["close"] = tool("close_issue", project=F, iid=iid, status="resolved", note="done")
    seen["i2"] = tool("list_issues", project=F)
    seen["iq"] = tool("list_issues", project=Q)
    return seen, iid


def test_units_and_issues_match_running_unit(request, tmp_path, record_property):
    # S-655's session fixture, looked up in the test; its helpers are taken from the conftest module
    # that defined it, whatever name pytest imported that module under
    inputs = request.getfixturevalue("acceptance_inputs")
    conftest = sys.modules[type(inputs).__module__]
    call, fill = conftest.call, conftest.fill

    from startcheck.ownenv import own_env
    from startcheck.runner import UnitCommand, restore, start, stop
    from unitcheck.session import open_session

    route = cut_route(inputs.rebuilt_install)
    root = tmp_path / "check"
    root.mkdir()
    env = own_env()
    session = open_session(env)
    installs = {"running": inputs.running_install, "rebuilt": inputs.rebuilt_install}

    def started(label: str):
        restore(str(root), inputs.staged_store, inputs.pristine_prompts)
        unit = start(UnitCommand(label, installs[label]), START_VARIANT, str(root), env, session.launcher())
        if unit.outcome != "listening" or unit.port is None:
            stop(unit)
            raise AssertionError((label, unit.outcome, unit.stderr))
        return unit

    try:
        # the source, on the running unit only, a fresh copy for each try
        unit = started("running")
        try:
            status, raw = Tools(call, fill, unit.port, route)("list_projects")
            assert status == 200, f"list_projects answered {status}: {raw!r}"
            projects = sorted(p if isinstance(p, str) else p["name"] for p in listing(raw))
        finally:
            stop(unit)
        P = None
        for candidate in projects:
            unit = started("running")
            try:
                tool = Tools(call, fill, unit.port, route)
                forked = tool.fork(candidate, PROBE, "units probe")
                sid = first(tool("get_spine", project=PROBE)[1], SPEC_ID)
                declared = tool("declare_module", project=PROBE, path="ud/probe.py", implements=[sid or ""])
                cut = tool.cut(PROBE)
            finally:
                stop(unit)
            if all(200 <= s < 300 for s, _ in [*forked, declared, cut]) and sid is not None:
                P = candidate
                break
        assert P is not None, f"no acceptance project's fork admits a declared module and a cut: {projects!r}"
        Q = next((p for p in projects if p != P), None)
        assert Q is not None, f"no acceptance project other than {P!r}"
        record_property("source", P)
        print(f"units diff source: {P}, other project: {Q}")

        seen = {}
        for label in ("running", "rebuilt"):
            w0 = time.time()
            unit = started(label)
            try:
                answers, iid = sequence(Tools(call, fill, unit.port, route), P, Q)
            finally:
                stop(unit)
            seen[label] = (answers, iid, (w0 - 1, time.time() + 1))
    finally:
        session.close()

    (run, iid_run, wr), (reb, iid_reb, wb) = seen["running"], seen["rebuilt"]

    # 1. every answer has the running unit's status, and its body under the clock rule
    for name, (s_run, b_run) in run.items():
        s_reb, b_reb = reb[name]
        assert s_reb == s_run, f"{name}: status {s_run} (running) vs {s_reb} (rebuilt): {b_reb!r}"
        assert agree(b_run, b_reb, wr, wb), f"{name}: {b_run!r} (running) vs {b_reb!r} (rebuilt)"

    for label, answers, iid in (("running", run, iid_run), ("rebuilt", reb, iid_reb)):
        # 2. get_units answers exactly project, cut, drift, live; no cut before the cut, one after
        for u in ("u0", "u1", "u2"):
            assert keys(answers[u][1]) == UNITS_KEYS, f"{label} {u}: {answers[u][1]!r}"
        u0, u1 = decode(answers["u0"][1]), decode(answers["u1"][1])
        assert u0["cut"] is None and u0["drift"] is None, f"{label} u0: {answers['u0'][1]!r}"
        assert u1["cut"] is not None, f"{label} u1 has no cut: {answers['u1'][1]!r}"
        # 3. the audit changes nothing get_units reports
        assert answers["u2"][1] == answers["u1"][1], f"{label}: {answers['u1'][1]!r} vs {answers['u2'][1]!r}"
        # 4. the issue is listed in its last state on its project only
        assert iid, f"{label}: raise_issue named no issue: {answers['raise']!r}"
        assert holds(answers["i1"][1], iid) and holds(answers["i2"][1], iid), (
            f"{label}: {iid} missing: {answers['i1'][1]!r} / {answers['i2'][1]!r}")
        assert answers["i1"][1] != answers["i2"][1], f"{label}: the close changed no listing"
        assert not holds(answers["iq"][1], iid), f"{label}: {Q} lists {iid}: {answers['iq'][1]!r}"
