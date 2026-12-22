"""propose_slicing and get_insights answer as on the running unit, the inbox measures after a correction (T-716).

A differential test: neither unit is imported by this process. The inputs come from S-519's
acceptance_inputs fixture; each unit is started alone by S-491's start through the shared launch, on
its own copy restored from the staged store, and reached only through S-519's call. The whole sequence
runs on the running unit first, every request it sends recorded, the correction's amendment chosen
there by dry run; the unit is stopped, the copy restored, and the same requests, the same bytes, are
sent in the same order to the rebuilt unit. The recorded answers are compared under the clock rule of
test_replayed_store_equals_running_unit. Modules under test are imported inside the test, so a module
not yet written fails only the tests that need it.
"""

import json
import re
import time
import urllib.parse

START_VARIANT = "hhhhhh"  # every value healthy, reached on HEALTHY_PORT
ACTOR = "measure-diff"
F = "measure-corr"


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


def message_id(raw: bytes) -> str | None:
    """The 'message_id' a post_request answer names."""
    doc = decode(raw)
    mid = doc.get("message_id") if isinstance(doc, dict) else None
    return mid if isinstance(mid, str) else None


def first_slice(doc: object) -> object:
    """The first value under a key 'slice' that names a slice, anywhere in a decoded answer."""
    if isinstance(doc, dict):
        for k, v in doc.items():
            if k == "slice" and isinstance(v, str) and v:
                return v
            found = first_slice(v)
            if found is not None:
                return found
    elif isinstance(doc, list):
        for v in doc:
            found = first_slice(v)
            if found is not None:
                return found
    return None


def admitted(status: int) -> bool:
    return 200 <= status < 300


def dry_run_admitted(status: int, raw: bytes) -> bool:
    # a dry run answers 200 either way; a refused one says "admitted": false in its body
    if not admitted(status):
        return False
    try:
        doc = json.loads(raw)
    except ValueError:
        return True
    return not (isinstance(doc, dict) and doc.get("admitted") is False)


def query_text(value: object) -> str:
    return json.dumps(value) if isinstance(value, (list, dict)) else str(value)


def project_names(raw: bytes) -> list[str]:
    doc = decode(raw)
    lists = [v for v in doc.values() if isinstance(v, list)] if isinstance(doc, dict) else [doc]
    assert len(lists) == 1 and isinstance(lists[0], list), f"list_projects holds no single listing: {raw!r}"
    return [p if isinstance(p, str) else p["name"] for p in lists[0]]


# ---- the clock rule of test_replayed_store_equals_running_unit ----

def tree(text: bytes) -> object:
    """text decoded keeping key order and number texts; raises ValueError when it does not decode."""
    return json.loads(text, object_pairs_hook=lambda pairs: ("obj", pairs),
                      parse_int=lambda s: ("num", s), parse_float=lambda s: ("num", s))


def inside(node: object, window: tuple[float, float]) -> bool:
    return float(node[1]) >= window[0] - 1 and float(node[1]) <= window[1] + 1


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


def text_differs(ta: bytes, tb: bytes, wa, wb) -> str | None:
    if ta == tb:
        return None
    try:
        a, b = tree(ta), tree(tb)
    except ValueError:
        return "$: bytes differ and do not decode"
    return walk(a, b, wa, wb, "$")


# ---- the calls ----

class Script:
    """The running unit's sequence: each request sent, its answer kept, the request recorded for replay."""

    def __init__(self, call, fill, port: int):
        self.call, self.fill, self.port = call, fill, port
        status, raw = call(port, "GET", "/tools", None)
        assert status == 200, f"GET /tools answered {status}: {raw!r}"
        self.tools = {t["name"]: t for t in decode(raw)["tools"]}
        self.sent: list[tuple[str, str, object]] = []
        self.answers: list[tuple[int, bytes]] = []
        self.recorded: list[tuple[str, int]] = []  # (label, the call) compared between the units

    def tool(self, name: str, /, **args: object) -> tuple[int, bytes]:
        # the tool name positional-only: inputs named 'name' or 'project' pass through to the call
        spec = self.tools[name]
        if "actor" in spec.get("input_schema", {}).get("properties", {}):
            args["actor"] = ACTOR
        params = re.findall(r"\{(\w+)\}", spec["path"])
        path = self.fill(spec["path"], {p: str(args[p]) for p in params})
        rest = {k: v for k, v in args.items() if k not in params}
        method = spec["method"].upper()
        body: object = rest
        if method == "GET":
            if rest:
                path += "?" + urllib.parse.urlencode({k: query_text(v) for k, v in rest.items()})
            body = None
        answer = self.call(self.port, method, path, body)
        self.sent.append((method, path, body))
        self.answers.append(answer)
        return answer

    def record(self, label: str, name: str, /, **args: object) -> tuple[int, bytes]:
        answer = self.tool(name, **args)
        self.recorded.append((label, len(self.answers) - 1))
        return answer


def run_running(script: Script) -> dict:
    """The whole sequence on the running unit; what its preconditions are judged on."""
    status, raw = script.tool("list_projects")
    assert status == 200, f"list_projects answered {status}: {raw!r}"
    ap = project_names(raw)
    assert ap, "the running unit lists no project"

    # 1. propose_slicing and get_insights on every acceptance project
    for p in ap:
        script.record(f"propose_slicing {p}", "propose_slicing", project=p)
        script.record(f"get_insights {p}", "get_insights", project=p)

    # 2. the correction fork
    P = ap[0]
    status, raw = script.tool("post_request", type="initiate", title="measure corr", project=F)
    assert admitted(status), f"post_request for {F} answered {status}: {raw!r}"
    mid = message_id(raw)
    assert mid is not None, f"the initiate post names no message_id: {raw!r}"
    status, raw = script.tool("fork_project", project=P, name=F, in_response_to=mid)
    assert admitted(status), f"fork_project {P} -> {F} answered {status}: {raw!r}"
    g0 = script.record("g0", "get_insights", project=F)
    post = script.record("correction post", "post_request", type="correction", title="measure corr fix", project=F)
    cm = message_id(post[1])
    assert cm is not None, f"the correction post names no message_id: {post!r}"
    status, spine_raw = script.tool("get_spine", project=F)
    assert status == 200, f"get_spine of {F} answered {status}: {spine_raw!r}"
    spine = decode(spine_raw)
    i, a, s = first(spine_raw, r"^I-\d+$"), first(spine_raw, r"^A-\d+$"), first(spine_raw, r"^S-\d+$")
    x = first_slice(spine)
    candidates = {
        "a": ({"entries": [{"layer": "B", "title": "corr", "derives_from": [i]}]}, i is not None),
        "b": ({"entries": [{"layer": "B", "title": "corr", "derives_from": [i]}], "slice": x},
              i is not None and x is not None),
        "c": ({"entries": [{"layer": "S", "title": "corr", "derives_from": [a]}], "slice": x},
              a is not None and x is not None),
        "d": ({"entries": [{"layer": "T", "title": "corr", "derives_from": [s]}]}, s is not None),
    }
    chosen = None
    for letter, (args, formed) in candidates.items():
        if not formed:
            continue
        status, raw = script.tool("submit_amendment", project=F, in_response_to=cm, dry_run=True, **args)
        if dry_run_admitted(status, raw):
            chosen = letter
            break
    assert chosen is not None, "no candidate amendment's dry run was admitted on the running unit"
    print(f"correction candidate: {chosen}")
    amendment = script.record("amendment", "submit_amendment", project=F, in_response_to=cm,
                              **candidates[chosen][0])
    g1 = script.record("g1", "get_insights", project=F)
    return {"g0": g0, "post": post, "amendment": amendment, "g1": g1}


def test_measures_match_running_unit(request, tmp_path):
    # S-519's session fixture, looked up in the test after its conftest is imported: a conftest
    # not yet written then fails this test as a missing module, not its setup.
    from tests.acceptance.conftest import call, fill

    inputs = request.getfixturevalue("acceptance_inputs")

    from startcheck.ownenv import own_env
    from startcheck.runner import UnitCommand, restore, start, stop
    from unitcheck.session import open_session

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
            script = Script(call, fill, unit.port)
            seen = run_running(script)
        finally:
            stop(unit)
        wr = (w0, time.time())
        w0 = time.time()
        unit = started("rebuilt", inputs.rebuilt_install)
        try:
            rebuilt = [call(unit.port, method, path, body) for method, path, body in script.sent]
        finally:
            stop(unit)
        wb = (w0, time.time())
    finally:
        session.close()

    running = script.answers
    # 2. preconditions on the running unit
    for name in ("propose_slicing", "get_insights"):
        statuses = [running[at][0] for label, at in script.recorded if label.startswith(name + " ")]
        assert 200 in statuses, f"{name} answered no 200 on any project: {statuses!r}"
    assert admitted(seen["amendment"][0]), f"the chosen amendment was refused for real: {seen['amendment']!r}"
    assert seen["g1"][1] != seen["g0"][1], "the correction moved nothing get_insights reports on the running unit"

    # 1. every recorded answer has the same status, and bodies agreeing under the clock rule
    differs = []
    for label, at in script.recorded:
        (s_run, b_run), (s_reb, b_reb) = running[at], rebuilt[at]
        if s_reb != s_run:
            differs.append(f"{label}: status {s_run} (running) vs {s_reb} (rebuilt)")
            continue
        found = text_differs(b_run, b_reb, wr, wb)
        if found is not None:
            differs.append(f"{label}: {found}")
    assert differs == [], differs
