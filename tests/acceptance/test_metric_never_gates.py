"""No measured value or recorded audit changes an admission, and no measure reads audits (T-717).

A differential test: neither unit is imported by this process. The inputs come from S-519's
acceptance_inputs fixture; each unit is started alone by S-491's start through the shared launch, on
its own copy restored from the staged store, and reached only through S-519's call. The whole sequence
runs on the running unit first, every request it sends recorded; the unit is stopped, the copy
restored, and the same requests, the same bytes, are sent in the same order to the rebuilt unit, so
the store-wide issue identifiers each call allocates are the same on both. Answers are compared under
N: a fork's name, its issue identifier, times of day and numbers inside the run's clock window masked.
Modules under test are imported inside the test, so a module not yet written fails only the tests
that need it.
"""

import json
import re
import time
import urllib.parse
from pathlib import Path

START_VARIANT = "hhhhhh"  # every value healthy, reached on HEALTHY_PORT
ACTOR = "metric-gate"
ID = re.compile(r"^[IBAST]-\d+$")
TIME = re.compile(rb"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})?")
ROUTE_TABLE = Path("dashboard") / "src" / "actions.ts"
RATIFY_BODY: dict = {}  # what the running unit's page sends for its ratify action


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


def first(raw: bytes, pattern: str) -> str | None:
    return next((s for s in strings(decode(raw)) if re.match(pattern, s)), None)


def admitted(status: int) -> bool:
    return 200 <= status < 300


def query_text(value: object) -> str:
    return json.dumps(value) if isinstance(value, (list, dict)) else str(value)


class Norm:
    """N for one run: the fork names and each fork's issue identifier, and the run's clock window."""

    def __init__(self, issues: dict[str, str], window: tuple[float, float]):
        self.issues, self.window = issues, window

    def clocked(self, doc: object) -> object:
        if isinstance(doc, dict):
            return {k: self.clocked(v) for k, v in doc.items()}
        if isinstance(doc, list):
            return [self.clocked(v) for v in doc]
        if isinstance(doc, (int, float)) and not isinstance(doc, bool) \
                and self.window[0] - 1 <= doc <= self.window[1] + 1:
            return "<clock>"
        return doc

    def __call__(self, fork: str, raw: bytes) -> bytes:
        out = raw.replace(fork.encode("utf-8"), b"<fork>")
        if fork in self.issues:
            out = out.replace(self.issues[fork].encode("utf-8"), b"<iss>")
        out = TIME.sub(b"<time>", out)
        doc = decode(out)
        if doc is None and out.strip() != b"null":
            return out
        return json.dumps(self.clocked(doc)).encode("utf-8")

    def text(self, fork: str, value: object) -> object:
        return self(fork, value.encode("utf-8")).decode("utf-8") if isinstance(value, str) else value

    def verdict(self, fork: str, raw: bytes) -> tuple:
        body = decode(raw)
        body = body if isinstance(body, dict) else {}
        return body.get("admitted"), self.text(fork, body.get("error")), self.text(fork, body.get("reason"))


def new_ids(raw: bytes, spine: bytes) -> set[str]:
    before = set(strings(decode(spine)))
    return {s for s in strings(decode(raw)) if ID.match(s) and s not in before}


def listing(raw: bytes) -> list:
    doc = decode(raw)
    lists = [v for v in doc.values() if isinstance(v, list)] if isinstance(doc, dict) else [doc]
    assert len(lists) == 1 and isinstance(lists[0], list), f"the answer holds no single listing: {raw!r}"
    return lists[0]


def slices(spine: bytes) -> dict[str, list[str]]:
    """Slice name -> the ids of its spine rows, in listed order."""
    out: dict[str, list[str]] = {}
    for row in listing(spine):
        if isinstance(row, dict) and isinstance(row.get("slice"), str) and row["slice"]:
            out.setdefault(row["slice"], []).append(row["id"])
    return out


def ratify_route(rebuilt_install: str) -> tuple[str, str]:
    """The ratify action's method and relative path pattern, as the dashboard's route table declares them."""
    text = (Path(rebuilt_install) / ROUTE_TABLE).read_text(encoding="utf-8")
    m = re.search(r'ratify:\s*\{\s*method:\s*"(\w+)",\s*path:\s*\(project\)\s*=>\s*`([^`]*)`', text)
    assert m, f"{ROUTE_TABLE} declares no route for ratify"
    return m.group(1), m.group(2).replace("${project}", "{project}")


class Script:
    """The running unit's sequence: each request sent, its answer kept, the request recorded for replay."""

    def __init__(self, call, fill, port: int, ratify: tuple[str, str]):
        self.call, self.fill, self.port, self.ratify = call, fill, port, ratify
        status, raw = call(port, "GET", "/tools", None)
        assert status == 200, f"GET /tools answered {status}: {raw!r}"
        self.tools = {t["name"]: t for t in decode(raw)["tools"]}
        self.sent: list[tuple[str, str, object]] = []
        self.answers: list[tuple[int, bytes]] = []
        self.keys: dict[str, int] = {}
        self.on = ""  # the fork the next calls' fresh keys are drawn for
        self.issues: dict[str, str] = {}  # fork -> J_fork
        self.judged: list[tuple[str, str, int, int]] = []  # (call name, fork, its spine read, the call)
        self.reads: list[tuple[str, str, int]] = []  # (read name, fork, the call) for assertion 3

    def send(self, method: str, path: str, body: object) -> tuple[int, bytes]:
        answer = self.call(self.port, method, path, body)
        self.sent.append((method, path, body))
        self.answers.append(answer)
        return answer

    def at(self, fork: str) -> "Script":
        """This script, its next calls' fresh keys drawn as 'mg-<fork>-<n>'."""
        self.on = fork
        return self

    def tool(self, name, /, **inputs: object) -> tuple[int, bytes]:
        # the tool name is positional-only, so inputs named 'name' or 'project' pass through
        args = dict(inputs)
        spec = self.tools[name]
        declared = spec.get("input_schema", {}).get("properties", {})
        if "actor" in declared:
            args["actor"] = ACTOR
        if "idempotency_key" in declared:
            self.keys[self.on] = self.keys.get(self.on, 0) + 1
            args["idempotency_key"] = f"mg-{self.on}-{self.keys[self.on]}"
        params = re.findall(r"\{(\w+)\}", spec["path"])
        path = self.fill(spec["path"], {p: str(args[p]) for p in params})
        rest = {k: v for k, v in args.items() if k not in params}
        method = spec["method"].upper()
        if method == "GET":
            if rest:
                path += "?" + urllib.parse.urlencode({k: query_text(v) for k, v in rest.items()})
            return self.send(method, path, None)
        return self.send(method, path, rest)

    def judge(self, label: str, fork: str, tool: str, /, **inputs: object) -> tuple[int, bytes]:
        """One call of C or C2, after the fork's spine read its new ids are taken against."""
        self.at(fork).tool("get_spine", project=fork)
        spine = len(self.answers) - 1
        if tool == "ratify":
            method, pattern = self.ratify
            answer = self.send(method, "/" + self.fill(pattern, {"project": fork}).lstrip("/"), dict(RATIFY_BODY))
        else:
            answer = self.tool(tool, project=fork, **inputs)
        self.judged.append((label, fork, spine, len(self.answers) - 1))
        return answer

    def read(self, tool: str, fork: str) -> tuple[int, bytes]:
        answer = self.at(fork).tool(tool, project=fork)
        self.reads.append((tool, fork, len(self.answers) - 1))
        return answer

    def fork(self, source: str, name: str) -> None:
        status, raw = self.at(name).tool("post_request", type="initiate", title=f"metric gate {name}")
        assert admitted(status), f"post_request for {name} answered {status}: {raw!r}"
        mid = first(raw, r"^msg-")
        status, raw = self.tool("fork_project", project=source, name=name, in_response_to=mid)
        assert admitted(status), f"fork_project {source} -> {name} answered {status}: {raw!r}"


def run_running(script: Script, window: tuple[float, float]) -> list[tuple[str, str]]:
    """The whole sequence on the running unit, its preconditions asserted; the (lo, hi) fork pairs judged."""
    N = Norm(script.issues, window)
    status, raw = script.at("").tool("list_projects")
    assert status == 200, f"list_projects answered {status}: {raw!r}"
    projects = [p if isinstance(p, str) else p["name"] for p in listing(raw)]
    spines = {}
    for p in projects:
        status, raw = script.at(p).tool("get_spine", project=p)
        assert status == 200, f"get_spine of {p} answered {status}: {raw!r}"
        spines[p] = raw
    ap = [p for p in projects if first(spines[p], r"^I-") is not None]
    assert ap, "no acceptance project holds an 'I-' entry"

    pairs, split_sent = [], False
    for i, p in enumerate(ap, 1):
        e = first(spines[p], r"^I-")
        s = first(spines[p], r"^S-\d+$")
        x = next(((n, ms) for n, ms in slices(spines[p]).items() if len(ms) >= 2), None)
        lo, hi = f"mg-lo-{i}", f"mg-hi-{i}"
        for f in (lo, hi):
            script.fork(p, f)
        for f in (lo, hi):
            status, raw = script.at(f).tool("raise_issue", project=f, target=e, kind="additive", claim="metric gate")
            assert admitted(status), f"raise_issue on {f} answered {status}: {raw!r}"
            j = first(raw, r"^iss-")
            assert j is not None, f"raise_issue on {f} names no issue: {raw!r}"
            script.issues[f] = j
        for audit in ({"outcome": "flagged", "issues": [script.issues[hi]], "run_id": "mg-1"},
                      {"outcome": "pass", "run_id": "mg-2"}):
            status, raw = script.at(hi).tool("record_audit", project=hi, scope=[e], layer="I",
                                             questions=["metric gate?"], auditor=ACTOR, **audit)
            assert admitted(status), f"record_audit on {hi} answered {status}: {raw!r}"
        events = {f: script.at(f).tool("list_events", project=f)[1] for f in (lo, hi)}
        assert N(lo, events[lo]) != N(hi, events[hi]), f"the audits leave no event on the fork of {p}"

        for f in (lo, hi):
            j = script.issues[f]
            script.judge("c1", f, "submit_amendment", in_response_to=j, entries=[
                {"layer": "I", "title": "metric gate refused", "derives_from": ["S-999999"]}])
            status, raw = script.judge("c2", f, "submit_amendment", in_response_to=j,
                                       entries=[{"layer": "I", "title": "metric gate"}])
            assert f != lo or admitted(status), f"c2 refused on {f}: {status} {raw!r}"
            if x is not None:
                script.judge("c3", f, "split_slice", slice=x[0], into="mg-split", members=[x[1][0]])
                split_sent = True
            script.judge("c4", f, "declare_module", path="mg/x.py", implements=[s] if s else [])
        for f in (lo, hi):
            script.read("get_insights", f)
            script.read("get_units", f)
        pairs.append((lo, hi))
    assert split_sent, "no acceptance project lists a slice with two members"

    # the score pair
    assert "mg-g" not in projects, "'mg-g' is an acceptance project"
    status, raw = script.at("mg-g").tool("post_request", type="initiate", title="metric gate", project="mg-g")
    assert admitted(status), f"post_request for mg-g answered {status}: {raw!r}"
    mid = first(raw, r"^msg-")
    status, raw = script.tool("create_project", project="mg-g", in_response_to=mid)
    assert admitted(status), f"create_project mg-g answered {status}: {raw!r}"

    def amend(entries):
        before = script.at("mg-g").tool("get_spine", project="mg-g")[1]
        status, raw = script.tool("submit_amendment", project="mg-g", in_response_to=mid, entries=entries)
        assert admitted(status), f"submit_amendment on mg-g answered {status}: {raw!r}"
        got = list(dict.fromkeys(s for s in strings(decode(raw)) if s in new_ids(raw, before)))
        assert len(got) == 2, f"the amendment answers {got!r}, not two new ids: {raw!r}"
        return got

    i1, i2 = amend([{"layer": "I", "title": "one"}, {"layer": "I", "title": "two"}])
    ba, bb = amend([{"layer": "B", "title": "a", "derives_from": [i1]},
                    {"layer": "B", "title": "b", "derives_from": [i2]}])
    for f in ("mg-one", "mg-many"):
        script.fork("mg-g", f)
    s_one, s_many = {"one": [ba, bb]}, {"one": [ba], "two": [bb]}
    scores = [script.at("mg-g").tool("score_slicing", project="mg-g", proposal=s)[1] for s in (s_one, s_many)]
    assert scores[0] != scores[1], f"the two slicings score alike: {scores!r}"
    for f, s in (("mg-one", s_one), ("mg-many", s_many)):
        status, raw = script.at(f).tool("submit_proposal", project=f, proposal=s)
        assert admitted(status), f"submit_proposal on {f} answered {status}: {raw!r}"
    for f in ("mg-one", "mg-many"):
        status, raw = script.judge("ratify", f, "ratify")
        assert admitted(status), f"ratify on {f} answered {status}: {raw!r}"
        status, raw = script.judge("amend", f, "submit_amendment", in_response_to=mid, slice="one",
                                   entries=[{"layer": "B", "title": "c", "derives_from": [i1]}])
        assert admitted(status), f"C2's amendment on {f} answered {status}: {raw!r}"
    return pairs + [("mg-one", "mg-many")]


def test_measured_value_never_changes_admission(request, tmp_path):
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
        # the running unit: its window spans the whole run, so it is closed only after the stop
        w0 = time.time()
        unit = started("running", inputs.running_install)
        window = [w0, float("inf")]
        try:
            script = Script(call, fill, unit.port, ratify)
            pairs = run_running(script, window)
        finally:
            stop(unit)
        window[1] = time.time()
        w0 = time.time()
        unit = started("rebuilt", inputs.rebuilt_install)
        try:
            rebuilt = [call(unit.port, method, path, body) for method, path, body in script.sent]
        finally:
            stop(unit)
        rebuilt_window = (w0, time.time())
    finally:
        session.close()

    running = script.answers
    n_run, n_reb = Norm(script.issues, (window[0], window[1])), Norm(script.issues, rebuilt_window)
    judged = {(label, fork): (spine, at) for label, fork, spine, at in script.judged}
    differs = []
    # 1. the two forks of each pair answer each call alike on the rebuilt unit
    for a, b in pairs:
        for label in ("c1", "c2", "c3", "c4", "ratify", "amend"):
            if (label, a) not in judged:
                continue
            (sa, ca), (sb, cb) = judged[(label, a)], judged[(label, b)]
            seen = [(rebuilt[c][0], n_reb.verdict(f, rebuilt[c][1]), new_ids(rebuilt[c][1], rebuilt[s][1]))
                    for f, s, c in ((a, sa, ca), (b, sb, cb))]
            if seen[0] != seen[1]:
                differs.append(("pair", label, a, b, rebuilt[ca], rebuilt[cb]))
    # 2. each call answers as on the running unit
    for (label, fork), (_, at) in judged.items():
        if (rebuilt[at][0], n_reb(fork, rebuilt[at][1])) != (running[at][0], n_run(fork, running[at][1])):
            differs.append(("running", label, fork, running[at], rebuilt[at]))
    # 3. the audit pair's insights and units reads are equal between its forks, and equal the running unit's
    reads = {(name, fork): at for name, fork, at in script.reads}
    for a, b in pairs:
        for name in ("get_insights", "get_units"):
            if (name, a) not in reads:
                continue
            ra, rb = reads[(name, a)], reads[(name, b)]
            if n_reb(a, rebuilt[ra][1]) != n_reb(b, rebuilt[rb][1]):
                differs.append(("audits", name, a, b, rebuilt[ra], rebuilt[rb]))
            for f, at in ((a, ra), (b, rb)):
                if (rebuilt[at][0], n_reb(f, rebuilt[at][1])) != (running[at][0], n_run(f, running[at][1])):
                    differs.append(("running", name, f, running[at], rebuilt[at]))
    assert differs == [], differs
