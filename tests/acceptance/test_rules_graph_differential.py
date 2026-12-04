"""Graph, gate and wave facts of writes and reads answer as the running unit's engine does (T-629).

A differential test: neither unit is imported by this process. The inputs come from S-519's
acceptance_inputs fixture; each unit is started alone by S-491's start through the shared launch, on
a copy restored from the staged store, and reached only through S-519's call: tools at the routes
GET /tools lists, the ratify at the route the dashboard's route table declares for it, with the body
the running unit's page sends. The whole sequence runs on the running unit first, every request it
sends recorded; the unit is stopped, the copy restored, and the same requests, the same bytes, are
sent in the same order to the rebuilt unit, so every identifier allocated is allocated alike. Answers
are compared call for call under the clock rule of test_replay_identical. Modules under test are
imported inside the test, so a module not yet written fails only the tests that need it.
"""

import http.client
import json
import re
import time
import urllib.parse
from pathlib import Path

START_VARIANT = "hhhhhh"  # every value healthy, reached on HEALTHY_PORT
ACTOR = "graph-diff"
G = "gd-g"
FORKS = ("gd-a1", "gd-a2", "gd-b", "gd-c", "gd-d", "gd-e", "gd-sp")
FORK_READS = ("check_gates", "get_waves", "get_spine", "list_modules")
ROUTE_TABLE = Path("dashboard") / "src" / "actions.ts"
RATIFY_BODY: dict = {}  # what the running unit's page sends for its ratify action
NO_ANSWER = ("no answer",)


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


def ratify_route(rebuilt_install: str) -> tuple[str, str]:
    """The ratify action's method and relative path pattern, as the dashboard's route table declares them."""
    text = (Path(rebuilt_install) / ROUTE_TABLE).read_text(encoding="utf-8")
    m = re.search(r'ratify:\s*\{\s*method:\s*"(\w+)",\s*path:\s*\(project\)\s*=>\s*`([^`]*)`', text)
    assert m, f"{ROUTE_TABLE} declares no route for ratify"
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


# ---- the running unit's sequence ----

def answered(call, port: int, method: str, path: str, body: object) -> tuple:
    """(status, body bytes), or NO_ANSWER when the connection closes before a status line."""
    try:
        return call(port, method, path, body)
    except (http.client.RemoteDisconnected, http.client.BadStatusLine, ConnectionError):
        return NO_ANSWER


class Script:
    """The running unit's sequence: each request sent, its answer kept, the request recorded for replay."""

    def __init__(self, call, fill, port: int, ratify: tuple[str, str]):
        self.call, self.fill, self.port, self.ratify_route = call, fill, port, ratify
        status, raw = call(port, "GET", "/tools", None)
        assert status == 200, f"GET /tools answered {status}: {raw!r}"
        self.tools = {t["name"]: t for t in decode(raw)["tools"]}
        self.sent: list[tuple[str, str, str, str, object]] = []  # (label, project, method, path, body)
        self.answers: list[tuple] = []
        self.keys = 0
        self.at: dict[tuple[str, str], tuple] = {}  # (label, project) -> its answer

    def send(self, label: str, project: str, method: str, path: str, body: object) -> tuple:
        answer = answered(self.call, self.port, method, path, body)
        self.sent.append((label, project, method, path, body))
        self.answers.append(answer)
        self.at[(label, project)] = answer
        return answer

    def tool(self, label: str, project: str, name: str, **args: object) -> tuple:
        spec = self.tools[name]
        declared = spec.get("input_schema", {}).get("properties", {})
        if "actor" in declared:
            args["actor"] = ACTOR
        if name == "submit_amendment" and not args.get("dry_run"):
            self.keys += 1
            args["idempotency_key"] = f"gd-{self.keys}"
        params = re.findall(r"\{(\w+)\}", spec["path"])
        path = self.fill(spec["path"], {p: str(args[p]) for p in params})
        rest = {k: v for k, v in args.items() if k not in params}
        method = spec["method"].upper()
        if method == "GET":
            if rest:
                path += "?" + urllib.parse.urlencode({k: query_text(v) for k, v in rest.items()})
            return self.send(label, project, method, path, None)
        return self.send(label, project, method, path, rest)

    def ratify(self, label: str, project: str) -> tuple:
        method, pattern = self.ratify_route
        return self.send(label, project, method, "/" + self.fill(pattern, {"project": project}).lstrip("/"),
                         dict(RATIFY_BODY))

    def built(self, label: str, name: str, **args: object) -> tuple:
        """A build step on 'gd-g' or a fork, asserted 2xx on the running unit."""
        answer = self.tool(label, args.get("project", args.get("name", G)), name, **args)
        assert ok(answer), f"build step {label} ({name}) answered {answer!r}"
        return answer

    def created(self, label: str, **args: object) -> list[str]:
        _, raw = self.built(label, "submit_amendment", **args)
        doc = decode(raw)
        assert isinstance(doc, dict) and isinstance(doc.get("created"), list), f"{label}: {raw!r}"
        return doc["created"]

    def request(self, label: str, project: str, title: str) -> str:
        _, raw = self.built(label, "post_request", type="initiate", title=title, project=project)
        mid = next((s for s in strings(decode(raw)) if s.startswith("msg-")), None)
        assert mid is not None, f"{label} names no request: {raw!r}"
        return mid

    def amend(self, label: str, fork: str, mid: str, entries: list, slice: str | None = None,
              **extra: object) -> tuple:
        """A scenario's dry run, then its commit."""
        args = dict(project=fork, in_response_to=mid, entries=entries, **extra)
        if slice is not None:
            args["slice"] = slice
        self.tool(f"{label} dry run", fork, "submit_amendment", dry_run=True, **args)
        return self.tool(f"{label} commit", fork, "submit_amendment", **args)


def run_running(script: Script) -> list[str]:
    """The whole sequence on the running unit, its build preconditions asserted; the acceptance projects."""
    status, raw = script.tool("list_projects", "", "list_projects")
    assert status == 200, f"list_projects answered {status}: {raw!r}"
    projects = [p if isinstance(p, str) else p["name"] for p in listing(raw)]
    taken = [n for n in (G, *FORKS) if n in projects]
    assert taken == [], f"{taken!r} already in the acceptance store"

    # the build
    mid = script.request("build 1 request", G, "graph diff")
    script.built("build 1 create", "create_project", project=G, in_response_to=mid)
    a = {"project": G, "in_response_to": mid}
    (I1,) = script.created("build 2 I", **a, entries=[{"layer": "I", "title": "i"}])
    B1, B2, B3 = script.created("build 2 B", **a, entries=[
        {"layer": "B", "title": f"b{n}", "derives_from": [I1]} for n in (1, 2, 3)])
    script.built("build 3 proposal", "submit_proposal", project=G, proposal={"one": [B1], "two": [B2], "three": [B3]})
    assert ok(script.ratify("build 3 ratify", G)), script.answers[-1]
    (A1,) = script.created("build 4 a1", **a, slice="one", entries=[{"layer": "A", "title": "a1", "derives_from": [B1]}])
    (A2,) = script.created("build 4 a2", **a, slice="two", entries=[{"layer": "A", "title": "a2", "derives_from": [B2]}])
    script.created("build 4 a4", **a, slice="three", entries=[{"layer": "A", "title": "a4", "derives_from": [B3]}])
    script.created("build 4 a3", **a, slice="one",
                   entries=[{"layer": "A", "title": "a3", "derives_from": [B1], "depends_on": [A2]}])
    S1, S2 = script.created("build 5 S", **a, slice="one", entries=[
        {"layer": "S", "title": "s1", "derives_from": [A1]},
        {"layer": "S", "title": "s2", "derives_from": [A1], "depends_on": ["#0"]}])
    (T1,) = script.created("build 5 T", **a, entries=[{"layer": "T", "title": "t1", "derives_from": [S1]}])
    script.built("build 5 module", "declare_module", project=G, path="gd/s1.py", implements=[S1])
    _X2, X1, X3 = script.created("build 6 X", **a, slice="one", entries=[
        {"layer": "S", "title": "x2", "derives_from": [A1]},
        {"layer": "S", "title": "x1", "derives_from": [A1], "depends_on": ["#0"]},
        {"layer": "S", "title": "x3", "derives_from": [A1], "depends_on": ["#1"]}])
    fm = {}
    for F in FORKS:
        fm[F] = script.request(f"build 7 request {F}", F, "graph diff fork")
        script.built(f"build 7 fork {F}", "fork_project", project=G, name=F, in_response_to=fm[F])
    script.ids = {"S2": S2, "T1": T1, "A2": A2}

    # the scenarios
    again = {"layer": "S", "title": "s1 again", "derives_from": [A1], "supersedes": [S1]}
    script.amend("(a1)", "gd-a1", fm["gd-a1"], [again], "one")
    script.amend("(a2)", "gd-a2", fm["gd-a2"], [dict(again, preserves_interface=True)], "one")
    script.amend("(b) orphan", "gd-b", fm["gd-b"], [{"layer": "S", "title": "orphan", "derives_from": []}], "one")
    script.amend("(b) broken", "gd-b", fm["gd-b"],
                 [{"layer": "S", "title": "broken", "derives_from": ["A-999999"]}], "one")
    script.amend("(c)", "gd-c", fm["gd-c"],
                 [{"layer": "A", "title": "back", "derives_from": [B2], "depends_on": [A1]}], "two")
    script.amend("(d)", "gd-d", fm["gd-d"],
                 [{"layer": "A", "title": "side", "derives_from": [B3], "depends_on": [A2]}], "three")
    full = [{"layer": "A", "title": "full", "derives_from": [B1]}]
    e = {"project": "gd-e", "in_response_to": fm["gd-e"], "slice": "one", "entries": full}
    script.tool("(e) dry run", "gd-e", "submit_amendment", dry_run=True, **e)
    script.tool("(e) dry run full", "gd-e", "submit_amendment", dry_run=True, full=True, **e)
    script.tool("(e) commit full", "gd-e", "submit_amendment", full=True, **e)
    script.tool("(sp) split y", "gd-sp", "split_slice", project="gd-sp", slice="one", into="y", members=[X1])
    script.tool("(sp) split w", "gd-sp", "split_slice", project="gd-sp", slice="one", into="w", members=[X3])

    # the reads
    for F in (*FORKS, G):
        for name in FORK_READS:
            script.tool(name, F, name, project=F)
    for p in projects:
        for name in ("check_gates", "get_waves"):
            script.tool(name, p, name, project=p)
    return projects


def test_graph_facts_match_running_unit(request, tmp_path):
    # S-519's session fixture, looked up in the test after its conftest is imported: a conftest
    # not yet written then fails this test as a missing module, not its setup.
    from tests.acceptance.conftest import call, fill

    inputs = request.getfixturevalue("acceptance_inputs")

    from startcheck.ownenv import own_env
    from startcheck.runner import UnitCommand, restore, start, stop
    from unitcheck.session import open_session

    ratify = ratify_route(inputs.rebuilt_install)
    root = tmp_path / "check"
    root.mkdir()
    env = own_env()
    session = open_session(env)

    def started(label, install):
        restore(str(root), inputs.staged_store, inputs.pristine_prompts)
        unit = start(UnitCommand(label, install), START_VARIANT, str(root), env, session.launcher())
        if unit.outcome != "listening" or unit.port is None:
            stop(unit)
            raise AssertionError((label, unit.outcome, unit.stderr))
        return unit

    try:
        w0 = time.time()
        unit = started("running", inputs.running_install)
        try:
            script = Script(call, fill, unit.port, ratify)
            projects = run_running(script)
        finally:
            stop(unit)
        wr = (w0, time.time())
        w0 = time.time()
        unit = started("rebuilt", inputs.rebuilt_install)
        try:
            rebuilt = [answered(call, unit.port, method, path, body) for _, _, method, path, body in script.sent]
        finally:
            stop(unit)
        wb = (w0, time.time())
    finally:
        session.close()

    run = script.at
    body = {k: (v[1] if v != NO_ANSWER else b"") for k, v in run.items()}

    # 2. preconditions on the running unit's answers
    for label, fork in (("(a1) commit", "gd-a1"), ("(a2) commit", "gd-a2")):
        assert ok(run[(label, fork)]), (label, run[(label, fork)])
        text = body[(label, fork)].decode("utf-8", "replace")
        for needle in (script.ids["S2"], script.ids["T1"], "gd/s1.py"):
            assert needle in text, f"{label} does not name {needle!r}: {text!r}"
    assert body[("list_modules", "gd-a1")] != body[("list_modules", G)], "(a1) repointed no module"
    assert any(ok(run[(label, "gd-b")]) and isinstance(decode(body[(label, "gd-b")]), dict)
               and decode(body[(label, "gd-b")]).get("admitted") is False
               for label in ("(b) orphan dry run", "(b) broken dry run")), "(b) admitted both dry runs"
    assert run[("(c) commit", "gd-c")][0] == 409, run[("(c) commit", "gd-c")]
    assert ok(run[("(d) commit", "gd-d")]), run[("(d) commit", "gd-d")]
    assert len(body[("(e) dry run full", "gd-e")]) > len(body[("(e) dry run", "gd-e")]), "full adds nothing"
    assert run[("(sp) split y", "gd-sp")][0] == 409, run[("(sp) split y", "gd-sp")]
    assert ok(run[("(sp) split w", "gd-sp")]), run[("(sp) split w", "gd-sp")]
    for name in ("check_gates", "get_waves"):
        assert any(run[(name, p)] != NO_ANSWER and run[(name, p)][0] == 200 for p in projects), (
            f"{name} answered 200 on no acceptance project")

    # 3. reported only
    print(f"(a1) and (a2) commit bodies differ: {body[('(a1) commit', 'gd-a1')] != body[('(a2) commit', 'gd-a2')]}")
    print(f"(d) commit names A2: {script.ids['A2'] in body[('(d) commit', 'gd-d')].decode('utf-8', 'replace')}")

    # 1. every answer agrees, call for call
    assert len(rebuilt) == len(script.answers)
    for (label, project, method, path, _), a, b in zip(script.sent, script.answers, rebuilt):
        where = f"{label} on {project!r} ({method} {path})"
        if a == NO_ANSWER or b == NO_ANSWER:
            assert a == b, f"{where}: {a!r} (running) vs {b!r} (rebuilt)"
            continue
        assert b[0] == a[0], f"{where}: status {a[0]} (running) vs {b[0]} (rebuilt): {a[1]!r} {b[1]!r}"
        found = text_differs(a[1], b[1], wr, wb)
        assert found is None, f"{where}: first difference at {found}: {a[1]!r} vs {b[1]!r}"
