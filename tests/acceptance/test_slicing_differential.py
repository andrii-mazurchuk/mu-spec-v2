"""Ratify and reject on forks answer, read and file as the running unit, moved behaviour in canonical-id
str order (T-844).

A differential test: neither unit is imported by this process. The inputs come from S-519's
acceptance_inputs fixture; each unit in turn is started alone by S-692's start through the shared
launch, on its own copy restored from the staged store, and reached only through S-519's call: tools
at the routes GET /tools lists, ratify and reject at the routes the dashboard's route table declares
for them, with the bodies the running unit's page sends. Both units are driven by the same script on a
new project, each with the identifiers it allocated; the two never run at once. Answers, reads and the
files left under the project's folder are compared under the clock rule of test_replay_identical.
Modules under test are imported inside the test, so a module not yet written fails only the tests that
need it.
"""

import http.client
import json
import os
import re
import time
import urllib.parse
from pathlib import Path

START_VARIANT = "hhhhhh"  # every value healthy, reached on HEALTHY_PORT
ACTOR = "slicing-diff"
F = "sl-diff"
READS = ("get_spine", "get_proposal", "check_gates", "get_waves", "list_requests")
ROUTE_TABLE = Path("dashboard") / "src" / "actions.ts"
RATIFY_BODY: dict = {}  # what the running unit's page sends for its ratify action
REJECT_BODY = {"note": "n1"}  # what the running unit's page sends for its reject action, its note filled
CYCLE_TEXT = "ratifying would break the slice structure: dependency_cycle in P: P -> Q -> P"
OVERLAP_TEXT = "overlapping_membership in P: {a} is a member of P, Q"
NO_ANSWER = ("no answer",)
B_COUNT = 102  # e0..e101; B-a..B-d are e0..e3, Q at step 4 is e2..e100, e101 stays unassigned
AMENDMENT_SIZE = 10  # eleven amendments of up to ten
CROSSING = "B-100"  # an id among e2..e100 whose str order differs from its allocation order
SLICE_FILE = "behaviour/{name}.jsonl"
HELD_FILE = "behaviour/_unassigned.jsonl"


def decode(raw: bytes) -> object:
    try:
        return json.loads(raw)
    except ValueError:
        return None


def ok(answer: tuple) -> bool:
    return answer != NO_ANSWER and 200 <= answer[0] < 300


def query_text(value: object) -> str:
    return json.dumps(value) if isinstance(value, (list, dict)) else str(value)


def listing(raw: bytes) -> list:
    doc = decode(raw)
    lists = [v for v in doc.values() if isinstance(v, list)] if isinstance(doc, dict) else [doc]
    assert len(lists) == 1 and isinstance(lists[0], list), f"the answer holds no single listing: {raw!r}"
    return lists[0]


def action_route(rebuilt_install: str, action: str) -> tuple[str, str]:
    """The action's method and relative path pattern, as the dashboard's route table declares them."""
    text = (Path(rebuilt_install) / ROUTE_TABLE).read_text(encoding="utf-8")
    m = re.search(rf'{action}:\s*\{{\s*method:\s*"(\w+)",\s*path:\s*\(project\)\s*=>\s*`([^`]*)`', text)
    assert m, f"{ROUTE_TABLE} declares no route for {action}"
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


def file_differs(ta: bytes, tb: bytes, wa, wb, at: str) -> str | None:
    """A stored file under the clock rule: one JSON document, or JSON lines compared line by line."""
    if ta == tb:
        return None
    try:
        return walk(tree(ta), tree(tb), wa, wb, at)
    except ValueError:
        pass
    la, lb = ta.splitlines(keepends=True), tb.splitlines(keepends=True)
    if len(la) != len(lb):
        return f"{at}: {len(la)} lines vs {len(lb)}"
    for i, (a, b) in enumerate(zip(la, lb)):
        if a[len(a.rstrip(b"\r\n")):] != b[len(b.rstrip(b"\r\n")):]:
            return f"{at}:{i + 1}: line endings differ"
        found = text_differs(a.rstrip(b"\r\n"), b.rstrip(b"\r\n"), wa, wb, f"{at}:{i + 1}")
        if found is not None:
            return found
    return None


def project_files(folder: str) -> dict[str, bytes]:
    """Every file under folder, by relative path, to its bytes."""
    out = {}
    for dirpath, _, files in os.walk(folder):
        for name in files:
            path = os.path.join(dirpath, name)
            out[os.path.relpath(path, folder).replace(os.sep, "/")] = Path(path).read_bytes()
    return out


def listed_ids(data: bytes | None) -> list | None:
    """The ids a behaviour file's lines carry, in stored order; None when the file is absent."""
    if data is None:
        return None
    return [(decode(line) or {}).get("id") for line in data.splitlines() if line.strip()]


# ---- the script ----

def answered(call, port: int, method: str, path: str, body: object) -> tuple:
    """(status, body bytes), or NO_ANSWER when the connection closes before a status line."""
    try:
        return call(port, method, path, body)
    except (http.client.RemoteDisconnected, http.client.BadStatusLine, ConnectionError):
        return NO_ANSWER


class Unit:
    """One started unit, driven over HTTP; every answer kept under its label, in order."""

    def __init__(self, call, fill, port: int, routes: dict[str, tuple[str, str]]):
        self.call, self.fill, self.port, self.routes = call, fill, port, routes
        status, raw = call(port, "GET", "/tools", None)
        assert status == 200, f"GET /tools answered {status}: {raw!r}"
        self.tools = {t["name"]: t for t in decode(raw)["tools"]}
        self.answers: list[tuple[str, tuple]] = []

    def send(self, label: str, method: str, path: str, body: object) -> tuple:
        answer = answered(self.call, self.port, method, path, body)
        self.answers.append((label, answer))
        return answer

    def tool(self, label: str, name: str, **args: object) -> tuple:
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
            return self.send(label, method, path, None)
        return self.send(label, method, path, rest)

    def action(self, label: str, name: str, body: dict) -> tuple:
        method, pattern = self.routes[name]
        return self.send(label, method, "/" + self.fill(pattern, {"project": F}).lstrip("/"), dict(body))

    def built(self, label: str, name: str, **args: object) -> tuple:
        answer = self.tool(label, name, **args)
        assert ok(answer), f"build step {label} ({name}) answered {answer!r}"
        return answer

    def reads(self, step: str) -> None:
        for name in READS:
            self.tool(f"{step} read {name}", name, project=F)


def message_id(raw: bytes) -> str:
    """The request id a post_request answer names, read under 'message_id'."""
    doc = decode(raw)
    mid = doc.get("message_id") if isinstance(doc, dict) else None
    assert isinstance(mid, str), f"post_request answers no 'message_id': {raw!r}"
    return mid


def run_script(unit: Unit, folder: str) -> dict[str, object]:
    """The script on one unit; the ids it allocated at step 1 and the holding file after step 4."""
    status, raw = unit.tool("list_projects", "list_projects")
    assert status == 200, f"list_projects answered {status}: {raw!r}"
    projects = [p if isinstance(p, str) else p["name"] for p in listing(raw)]
    assert F not in projects, f"{F} is already in the acceptance store"
    _, raw = unit.built("request", "post_request", type="initiate", title="slicing diff", project=F)
    mid = message_id(raw)
    unit.built("create", "create_project", project=F, in_response_to=mid)

    # 1. I, then e0..e101 held unassigned in eleven amendments of up to ten: e0 depends on e1, e2 on e3
    _, raw = unit.built("step 1 I", "submit_amendment", project=F, in_response_to=mid,
                        entries=[{"layer": "I", "title": "i"}])
    (I1,) = decode(raw)["created"]
    bs: list[dict] = [{"layer": "B", "title": f"e{k}", "derives_from": [I1]} for k in range(B_COUNT)]
    bs[0]["depends_on"] = ["#1"]
    bs[2]["depends_on"] = ["#3"]
    e: list[str] = []
    for n, at in enumerate(range(0, B_COUNT, AMENDMENT_SIZE)):
        _, raw = unit.built(f"step 1 B{n + 1}", "submit_amendment", project=F, in_response_to=mid,
                            entries=bs[at:at + AMENDMENT_SIZE])
        e += decode(raw)["created"]
    assert n + 1 == 11 and len(e) == B_COUNT, f"step 1 B created {len(e)} ids in {n + 1} amendments: {e!r}"
    Ba, Bb, Bc, Bd = e[:4]
    Q = e[2:101]
    if Q == sorted(Q) or CROSSING not in Q:
        raise AssertionError(f"fixture fault: the ids of e2..e100 {Q!r} are in their str order "
                             f"or do not include {CROSSING!r}")
    unit.reads("step 1")

    # 2. a slice cycle P -> Q -> P
    unit.tool("step 2 submit", "submit_proposal", project=F, proposal={"P": [Ba, Bd], "Q": [Bb, Bc]})
    unit.action("step 2 ratify", "ratify", RATIFY_BODY)
    unit.reads("step 2")

    # 3. rejected with a note
    unit.action("step 3 reject", "reject", REJECT_BODY)
    unit.reads("step 3")

    # 4. admitted: the held behaviour filed into both slices, Q's in canonical-id str order; e101 stays held
    unit.tool("step 4 submit", "submit_proposal", project=F, proposal={"P": [Ba, Bb], "Q": Q})
    unit.action("step 4 ratify", "ratify", RATIFY_BODY)
    unit.reads("step 4")
    held_path = Path(folder) / HELD_FILE
    held_after_4 = held_path.read_bytes() if held_path.is_file() else None

    # 5. Q laid over the existing slicing: B-a in P and Q
    unit.tool("step 5 submit", "submit_proposal", project=F, proposal={"Q": [Bc, Bd, Ba]})
    unit.action("step 5 ratify", "ratify", RATIFY_BODY)
    unit.reads("step 5")

    # 6. P replaced, R added, Q kept
    unit.tool("step 6 submit", "submit_proposal", project=F, proposal={"P": [Bb], "R": [Ba]})
    unit.action("step 6 ratify", "ratify", RATIFY_BODY)
    unit.reads("step 6")
    return {"B-a": Ba, "B-b": Bb, "B-c": Bc, "B-d": Bd, "Q": Q, "e101": e[101], "held after 4": held_after_4}


def error_text(answer: tuple) -> str:
    doc = decode(answer[1]) if answer != NO_ANSWER else None
    return str(doc.get("error", "")) if isinstance(doc, dict) else ""


def test_ratify_reject_equal_running_unit(request, tmp_path):
    # S-519's session fixture, looked up in the test after its conftest is imported: a conftest
    # not yet written then fails this test as a missing module, not its setup.
    from tests.acceptance.conftest import call, fill

    inputs = request.getfixturevalue("acceptance_inputs")

    from startcheck.ownenv import own_env
    from startcheck.runner import UnitCommand, restore, start, stop
    from startcheck.variants import STORE
    from unitcheck.session import open_session

    routes = {name: action_route(inputs.rebuilt_install, name) for name in ("ratify", "reject")}
    root = tmp_path / "check"
    root.mkdir()
    folder = os.path.join(str(root), STORE, "projects", F)
    env = own_env()
    session = open_session(env)
    seen = {}
    try:
        for label, install in (("running", inputs.running_install), ("rebuilt", inputs.rebuilt_install)):
            restore(str(root), inputs.staged_store, inputs.pristine_prompts)
            w0 = time.time()
            unit = start(UnitCommand(label, install), START_VARIANT, str(root), env, session.launcher())
            try:
                if unit.outcome != "listening" or unit.port is None:
                    raise AssertionError((label, unit.outcome, unit.stderr))
                driven = Unit(call, fill, unit.port, routes)
                ids = run_script(driven, folder)
            finally:
                stop(unit)
            seen[label] = {"answers": driven.answers, "ids": ids, "window": (w0, time.time()),
                           "files": project_files(folder)}
    finally:
        session.close()

    run, reb = seen["running"], seen["rebuilt"]
    at = dict(run["answers"])

    # 3. the steps' outcomes on the running unit, else the fixture is at fault
    for step, admitted in (("step 2", False), ("step 4", True), ("step 5", False), ("step 6", True)):
        answer = at[f"{step} ratify"]
        if admitted:
            assert ok(answer), f"fixture fault: {step} ratify was not admitted on the running unit: {answer!r}"
        else:
            assert answer != NO_ANSWER and answer[0] == 400, (
                f"fixture fault: {step} ratify was not refused 400 on the running unit: {answer!r}")

    # 1. and 2. every answer and every read agrees, call for call
    assert [k for k, _ in reb["answers"]] == [k for k, _ in run["answers"]]
    wr, wb = run["window"], reb["window"]
    for (label, a), (_, b) in zip(run["answers"], reb["answers"]):
        if a == NO_ANSWER or b == NO_ANSWER:
            assert a == b, f"{label}: {a!r} (running) vs {b!r} (rebuilt)"
            continue
        assert b[0] == a[0], f"{label}: status {a[0]} (running) vs {b[0]} (rebuilt): {a[1]!r} {b[1]!r}"
        found = text_differs(a[1], b[1], wr, wb)
        assert found is None, f"{label}: first difference at {found}: {a[1]!r} vs {b[1]!r}"

    # 1. the refusal texts, with the ids each unit allocated
    for side in (run, reb):
        answers = dict(side["answers"])
        assert error_text(answers["step 2 ratify"]).startswith(CYCLE_TEXT), answers["step 2 ratify"]
        overlap = OVERLAP_TEXT.format(a=side["ids"]["B-a"])
        assert overlap in error_text(answers["step 5 ratify"]), answers["step 5 ratify"]

    # 3. every file under f's project folder agrees across the two copies under the clock rule
    files_run, files_reb = run["files"], reb["files"]
    assert files_run, f"the running unit left no file under {F}'s project folder"
    assert sorted(files_reb) == sorted(files_run), sorted(set(files_run) ^ set(files_reb))
    for rel in sorted(files_run):
        found = file_differs(files_run[rel], files_reb[rel], wr, wb, rel)
        assert found is None, f"{F}/{rel}: first difference at {found}"

    # 3. Q's behaviour file lists e2..e100 in str order of id; the holding file held e101 alone after step 4
    q_file = SLICE_FILE.format(name="Q")
    for label, side in (("running", run), ("rebuilt", reb)):
        listed = listed_ids(side["files"].get(q_file))
        assert listed == sorted(side["ids"]["Q"]), f"{label}: {q_file} lists {listed!r}"
        held = listed_ids(side["ids"]["held after 4"])
        assert held == [side["ids"]["e101"]], f"{label}: {HELD_FILE} after step 4 lists {held!r}"
