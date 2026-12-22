"""Work-unit reads and two cuts answer as the running unit's work-unit engine does (T-719).

A differential test: neither unit is imported by this process. The inputs come from S-519's
acceptance_inputs fixture; each unit is started alone by S-491's start through the shared launch, on
a copy restored from the staged store, and reached only through S-519's call: tools at the routes
GET /tools lists, the cut at the route the dashboard's route table declares for cut_units, with the
body the running unit's page sends. The whole sequence runs on the running unit, then, the copy
restored, the same on the rebuilt unit; the unit keys and entries each get_work_unit names come from
that unit's own get_units answer. Answers are compared call for call, and the cut log the two cuts
leave line for line, under the clock rule of test_replay_identical. Modules under test are imported
inside the test, so a module not yet written fails only the tests that need it.
"""

import http.client
import json
import re
import time
import urllib.parse
from pathlib import Path

START_VARIANT = "hhhhhh"  # every value healthy, reached on HEALTHY_PORT
ACTOR = "units-diff2"
FORK = "u2-f"
PROBE = "u2-probe"
PROBE_MODULE = "u2/probe.py"
MODULE = "u2/m.py"
ROUTE_TABLE = Path("dashboard") / "src" / "actions.ts"
CUT_BODY = {"note": ""}  # what the running unit's page sends for its cut action
NO_ANSWER = ("no answer",)
S_ID = re.compile(r"^S-\d+$")


def decode(raw: bytes) -> object:
    try:
        return json.loads(raw)
    except ValueError:
        return None


def strings(doc: object):
    """Every string in a decoded answer, keys included, in document order."""
    if isinstance(doc, str):
        yield doc
    elif isinstance(doc, dict):
        for k, v in doc.items():
            yield from strings(k)
            yield from strings(v)
    elif isinstance(doc, list):
        for v in doc:
            yield from strings(v)


def ok(answer: tuple) -> bool:
    return answer != NO_ANSWER and 200 <= answer[0] < 300


def query_text(value: object) -> str:
    return json.dumps(value) if isinstance(value, (list, dict)) else str(value)


def listing(raw: bytes) -> list:
    doc = decode(raw)
    lists = [v for v in doc.values() if isinstance(v, list)] if isinstance(doc, dict) else [doc]
    assert len(lists) == 1 and isinstance(lists[0], list), f"the answer holds no single listing: {raw!r}"
    return lists[0]


def live_list(raw: bytes) -> list:
    """get_units' live object's 'units' list; [] when 'live' is not an object or holds no 'units' list."""
    doc = decode(raw)
    live = doc.get("live") if isinstance(doc, dict) else None
    units = live.get("units") if isinstance(live, dict) else None
    return units if isinstance(units, list) else []


def cut_route(rebuilt_install: str) -> tuple[str, str]:
    """The cut action's method and relative path pattern, as the dashboard's route table declares them."""
    text = (Path(rebuilt_install) / ROUTE_TABLE).read_text(encoding="utf-8")
    m = re.search(r'cut_units:\s*\{\s*method:\s*"(\w+)",\s*path:\s*\(project\)\s*=>\s*`([^`]*)`', text)
    assert m, f"{ROUTE_TABLE} declares no route for cut_units"
    return m.group(1).upper(), m.group(2).replace("${project}", "{project}")


# ---- the clock rule ----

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


def lines_differ(fa: bytes, fb: bytes, wa, wb) -> str | None:
    """A file of lines, compared line by line under the clock rule."""
    la, lb = fa.split(b"\n"), fb.split(b"\n")
    if len(la) != len(lb):
        return f"{len(la)} lines vs {len(lb)}"
    for i, (x, y) in enumerate(zip(la, lb), 1):
        found = text_differs(x, y, wa, wb, f"line {i}")
        if found is not None:
            return found
    return None


# ---- one unit's run ----

def answered(call, port: int, method: str, path: str, body: object) -> tuple:
    """(status, body bytes), or NO_ANSWER when the connection closes before a status line."""
    try:
        return call(port, method, path, body)
    except (http.client.RemoteDisconnected, http.client.BadStatusLine, ConnectionError):
        return NO_ANSWER


class Script:
    """One unit's run: every request sent and its answer kept, in order."""

    def __init__(self, call, fill, port: int, cut: tuple[str, str]):
        self.call, self.fill, self.port, self.cut_route = call, fill, port, cut
        status, raw = call(port, "GET", "/tools", None)
        assert status == 200, f"GET /tools answered {status}: {raw!r}"
        self.tools = {t["name"]: t for t in decode(raw)["tools"]}
        wu = [p for p in re.findall(r"\{(\w+)\}", self.tools["get_work_unit"]["path"]) if p != "project"]
        assert len(wu) == 1, f"get_work_unit's path {self.tools['get_work_unit']['path']!r} names {wu!r}"
        self.wu = wu[0]
        self.sent: list[tuple[str, str, str, str]] = []  # (label, project, method, path)
        self.answers: list[tuple] = []

    def send(self, label: str, project: str, method: str, path: str, body: object) -> tuple:
        answer = answered(self.call, self.port, method, path, body)
        self.sent.append((label, project, method, path))
        self.answers.append(answer)
        return answer

    def tool(self, name, /, **inputs: object) -> tuple:
        # the tool name is positional-only, so inputs named 'name' or 'project' pass through
        args = dict(inputs)
        project = str(args.get("project", ""))
        spec = self.tools[name]
        if "actor" in spec.get("input_schema", {}).get("properties", {}):
            args["actor"] = ACTOR
        params = re.findall(r"\{(\w+)\}", spec["path"])
        path = self.fill(spec["path"], {p: str(args[p]) for p in params})
        rest = {k: v for k, v in args.items() if k not in params}
        method = spec["method"].upper()
        if method == "GET":
            if rest:
                path += "?" + urllib.parse.urlencode({k: query_text(v) for k, v in rest.items()})
            return self.send(name, project, method, path, None)
        return self.send(name, project, method, path, rest)

    def cut(self, project: str) -> tuple:
        method, pattern = self.cut_route
        return self.send("cut", project, method, "/" + self.fill(pattern, {"project": project}).lstrip("/"),
                         dict(CUT_BODY))

    def reads(self, p: str) -> tuple:
        """get_units, list_cuts, get_plan, then get_work_unit of every live unit's key and first entry."""
        units = self.tool("get_units", project=p)
        self.tool("list_cuts", project=p)
        self.tool("get_plan", project=p)
        for o in live_list(units[1]) if units != NO_ANSWER else []:
            if not isinstance(o, dict) or not isinstance(o.get("key"), str):
                continue
            self.tool("get_work_unit", project=p, **{self.wu: o["key"]})
            entries = o.get("entries")
            if isinstance(entries, list) and entries and isinstance(entries[0], str):
                self.tool("get_work_unit", project=p, **{self.wu: entries[0]})
        return units

    def request(self, title: str, project: str) -> str:
        answer = self.tool("post_request", type="initiate", title=title, project=project)
        doc = decode(answer[1]) if ok(answer) else None
        mid = doc.get("message_id") if isinstance(doc, dict) else None
        assert isinstance(mid, str), f"post_request for {project!r} answers no 'message_id': {answer!r}"
        return mid

    def first_s(self, project: str) -> str | None:
        answer = self.tool("get_spine", project=project)
        doc = decode(answer[1]) if answer != NO_ANSWER else None
        return next((s for s in strings(doc) if S_ID.match(s)), None)


def files_under(d: Path) -> dict[str, bytes]:
    return {p.relative_to(d).as_posix(): p.read_bytes() for p in sorted(d.rglob("*")) if p.is_file()}


def test_unit_reads_and_cuts_match_running_unit(request, tmp_path, record_property):
    # S-519's session fixture, looked up in the test after its conftest is imported: a conftest
    # not yet written then fails this test as a missing module, not its setup.
    from tests.acceptance.conftest import call, fill

    inputs = request.getfixturevalue("acceptance_inputs")

    from startcheck.ownenv import own_env
    from startcheck.runner import STORE, UnitCommand, restore, start, stop
    from unitcheck.session import open_session

    route = cut_route(inputs.rebuilt_install)
    root = tmp_path / "check"
    root.mkdir()
    PL = root / STORE / "projects"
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

    runs = {}
    try:
        # the acceptance projects, from the running unit's list, taken once
        unit = started("running")
        try:
            status, raw = Script(call, fill, unit.port, route).tool("list_projects")
        finally:
            stop(unit)
        assert status == 200, f"list_projects answered {status}: {raw!r}"
        projects = [p if isinstance(p, str) else p["name"] for p in listing(raw)]
        taken = [n for n in (FORK, PROBE) if n in projects]
        assert taken == [], f"{taken!r} already in the acceptance store"

        # the source, on the running unit, a restored copy for each try
        P = None
        for candidate in sorted(projects):
            unit = started("running")
            try:
                s = Script(call, fill, unit.port, route)
                mid = s.request("units diff2 probe", PROBE)
                if not ok(s.tool("fork_project", project=candidate, name=PROBE, in_response_to=mid)):
                    continue
                first = s.first_s(PROBE)
                if first is None:
                    continue
                if not ok(s.tool("declare_module", project=PROBE, path=PROBE_MODULE, implements=[first])):
                    continue
                if ok(s.cut(PROBE)):
                    P = candidate
                    break
            finally:
                stop(unit)
        assert P is not None, "no acceptance project's fork admits a module and a cut"
        record_property("source", P)
        print(f"units diff2 source: {P}")

        # the sequence, on each unit
        for label in ("running", "rebuilt"):
            restore(str(root), inputs.staged_store, inputs.pristine_prompts)
            w0 = time.time()
            unit = start(UnitCommand(label, installs[label]), START_VARIANT, str(root), env, session.launcher())
            if unit.outcome != "listening" or unit.port is None:
                stop(unit)
                raise AssertionError((label, unit.outcome, unit.stderr))
            try:
                s = Script(call, fill, unit.port, route)
                units_of = {p: s.reads(p) for p in projects}
                mid = s.request("units diff2", FORK)
                s.tool("fork_project", project=P, name=FORK, in_response_to=mid)
                s.reads(FORK)
                paths0 = set(files_under(PL / FORK))
                s.tool("declare_module", project=FORK, path=MODULE, implements=[s.first_s(FORK)])
                c1 = s.cut(FORK)
                after_c1 = s.reads(FORK)
                c2 = s.cut(FORK)
                s.reads(FORK)
            finally:
                stop(unit)
            w1 = time.time()
            after = files_under(PL / FORK)
            appeared = sorted(k for k, data in after.items()
                              if k not in paths0 and data.endswith(b"\n") and data.count(b"\n") == 2)
            runs[label] = {"script": s, "window": (w0, w1), "units_of": units_of, "c1": c1, "c2": c2,
                           "after_c1": after_c1, "appeared": appeared, "files": after}
    finally:
        session.close()

    run, reb = runs["running"], runs["rebuilt"]

    # locating the cut log: one path, the same on both units
    assert len(run["appeared"]) == 1, f"running: {run['appeared']!r} appeared holding two lines"
    assert reb["appeared"] == run["appeared"], (run["appeared"], reb["appeared"])
    CL_running = run["files"][run["appeared"][0]]
    CL_rebuilt = reb["files"][reb["appeared"][0]]

    # 3. preconditions on the running unit
    script = run["script"]
    assert any(ok(u) and u[0] == 200 for u in run["units_of"].values()), "get_units answered 200 on no project"
    for (label, project, _, path), answer in zip(script.sent, script.answers):
        if label == "get_units" and answer != NO_ANSWER and answer[0] == 200:
            doc = decode(answer[1])
            live = doc.get("live") if isinstance(doc, dict) else None
            assert isinstance(live, dict) and isinstance(live.get("units"), list), (
                f"get_units on {project!r}: 'live' is not an object holding a 'units' list: {answer[1]!r}")
    assert live_list(run["after_c1"][1]) != [], f"no live unit on {FORK!r} after the first cut"
    wus = [a for (label, *_), a in zip(script.sent, script.answers) if label == "get_work_unit"]
    assert wus, "no get_work_unit call was made"
    assert any(a != NO_ANSWER and a[0] == 200 for a in wus), "no get_work_unit call answered 200"
    assert ok(run["c1"]), run["c1"]
    assert ok(run["c2"]), run["c2"]
    first, second = CL_running.split(b"\n")[:2]
    assert len(second) < len(first), "the running unit's second cut line is not shorter than its first"

    # 1. every answer agrees, call for call
    wr, wb = run["window"], reb["window"]
    rebuilt = reb["script"]
    for i, ((label, project, method, path), a) in enumerate(zip(script.sent, script.answers)):
        assert i < len(rebuilt.sent), f"the rebuilt run made {len(rebuilt.sent)} calls; the running made more, " \
                                      f"next {label} on {project!r} ({method} {path})"
        where = f"call {i}: {label} on {project!r} ({method} {path})"
        assert rebuilt.sent[i][:2] == (label, project), f"{where}: the rebuilt run made {rebuilt.sent[i]!r}"
        b = rebuilt.answers[i]
        if a == NO_ANSWER or b == NO_ANSWER:
            assert a == b, f"{where}: {a!r} (running) vs {b!r} (rebuilt)"
            continue
        assert b[0] == a[0], f"{where}: status {a[0]} (running) vs {b[0]} (rebuilt): {a[1]!r} {b[1]!r}"
        found = text_differs(a[1], b[1], wr, wb)
        assert found is None, f"{where}: first difference at {found}: {a[1]!r} vs {b[1]!r}"
    assert len(rebuilt.sent) == len(script.sent), (len(script.sent), len(rebuilt.sent))

    # 2. the cut logs agree line for line
    found = lines_differ(CL_running, CL_rebuilt, wr, wb)
    assert found is None, f"cut logs differ at {found}: {CL_running!r} vs {CL_rebuilt!r}"
