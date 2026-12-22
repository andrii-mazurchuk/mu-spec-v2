"""Idempotency keys answer as on the running unit: body variants call for call, a replayed raise_issue,
a key reused across the two keyed tools, a replay after a restart, a torn final key line, and the key
log written (T-737).

A differential test: neither unit is imported by this process. The inputs come from S-519's
acceptance_inputs fixture; each unit is started alone by the start check's runner through the shared launch, on
a copy restored from the staged store, and reached only through S-519's call at the routes GET /tools
lists. Values that are times of call agree when each lies in its own run's clock window. Modules
under test are imported inside the test, so a module not yet written fails only the tests that need
it.
"""

import http.client
import json
import re
import sys
import time

START_VARIANT = "hhhhhh"  # every value healthy, reached on HEALTHY_PORT
ACTOR = "keys-diff"
F = "keys-diff"
KEY_LOG = "idempotency.jsonl"  # KEY_LOG_NAME (S-570), the project's key log
NO_ANSWER = ("no answer",)
INTENT_ID = re.compile(r"^I-\d+$")
MESSAGE = re.compile(r"^msg-\d+$")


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


def listing(raw: bytes) -> list:
    doc = decode(raw)
    lists = [v for v in doc.values() if isinstance(v, list)] if isinstance(doc, dict) else [doc]
    assert len(lists) == 1 and isinstance(lists[0], list), f"the answer holds no single listing: {raw!r}"
    return lists[0]


# --- the clock rule ---------------------------------------------------------------------------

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


def agree_lines(a: bytes, b: bytes, wa, wb) -> bool:
    la, lb = a.split(b"\n"), b.split(b"\n")
    return len(la) == len(lb) and all(agree(x, y, wa, wb) for x, y in zip(la, lb))


def answers_agree(x: tuple, y: tuple, wx, wy) -> bool:
    if x == NO_ANSWER or y == NO_ANSWER:
        return x == y
    return x[0] == y[0] and agree(x[1], y[1], wx, wy)


# --- the units --------------------------------------------------------------------------------

class Tools:
    """The started unit's tools, as its GET /tools lists them, each called with a JSON body."""

    def __init__(self, call, fill, port: int):
        self.call, self.fill, self.port = call, fill, port
        status, raw = call(port, "GET", "/tools", None)
        assert status == 200, f"GET /tools answered {status}: {raw!r}"
        self.tools = {t["name"]: t for t in decode(raw)["tools"]}

    def __call__(self, name: str, args: dict) -> tuple:
        """(status, body bytes), or NO_ANSWER when the connection closes before a status line."""
        spec = self.tools[name]
        params = re.findall(r"\{(\w+)\}", spec["path"])
        path = self.fill(spec["path"], {p: str(args[p]) for p in params})
        rest = {k: v for k, v in args.items() if k not in params}
        method = spec["method"].upper()
        try:
            return self.call(self.port, method, path, rest if rest or method != "GET" else None)
        except http.client.RemoteDisconnected:
            return NO_ANSWER

    def ok(self, name: str, /, **args: object) -> bytes:
        """The answer's body bytes, asserted 2xx. The tool name is positional-only, so inputs named
        'name' or 'project' pass through to the call."""
        if "actor" in self.tools[name].get("input_schema", {}).get("properties", {}):
            args.setdefault("actor", ACTOR)
        answer = self(name, args)
        assert answer != NO_ANSWER and 200 <= answer[0] < 300, f"{name} {args!r} answered {answer!r}"
        return answer[1]


def variants(a: dict) -> list[dict]:
    """V1 to V7, each a variant of A."""
    entry = a["entries"][0]
    return [
        dict(reversed(list(a.items()))),
        dict(a, actor="someone-else"),
        dict(a, full=True),
        dict(a, dry_run=True),
        dict(a, dry_run=False),
        dict(a, entries=[dict(entry, title="kd ")]),
        dict(a),
    ]


def test_keys_after_restart_and_body_variants(request, tmp_path, record_property):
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
    KL = PL / F / KEY_LOG
    env = own_env()
    session = open_session(env)
    installs = {"running": inputs.running_install, "rebuilt": inputs.rebuilt_install}

    def started(label: str):
        unit = start(UnitCommand(label, installs[label]), START_VARIANT, str(root), env, session.launcher())
        if unit.outcome != "listening" or unit.port is None:
            stop(unit)
            raise AssertionError((label, unit.outcome, unit.stderr))
        return unit

    P = None
    seen = {}
    try:
        for label in ("running", "rebuilt"):
            restore(str(root), inputs.staged_store, inputs.pristine_prompts)
            w0 = time.time()
            unit = started(label)
            try:
                tool = Tools(call, fill, unit.port)
                if P is None:
                    names = [p if isinstance(p, str) else p["name"] for p in listing(tool.ok("list_projects"))]
                    assert names, "the running unit lists no project"
                    P = names[0]
                raw = tool.ok("post_request", type="initiate", title="keys diff", project=F)
                posted = decode(raw)
                mid = posted.get("message_id") if isinstance(posted, dict) else None
                assert isinstance(mid, str) and MESSAGE.match(mid), f"post_request names no message_id: {raw!r}"
                tool.ok("fork_project", project=P, name=F, in_response_to=mid)
                # the seed: an unkeyed intent entry, so mid has produced an entry and A is no origination
                raw = tool.ok("submit_amendment", project=F, in_response_to=mid, actor=ACTOR,
                              entries=[{"layer": "I", "title": "kd-i"}])
                seeded = decode(raw)
                created = seeded.get("created") if isinstance(seeded, dict) else None
                I0 = next((s for s in strings(created) if INTENT_ID.match(s)), None)
                assert I0 is not None, f"the seed created no intent entry: {raw!r}"
                A = {"project": F, "in_response_to": mid, "actor": ACTOR,
                     "entries": [{"layer": "B", "title": "kd", "derives_from": [I0]}]}
                Q = {"project": F, "target": I0, "kind": "additive", "claim": "keys diff", "actor": ACTOR}
                pairs = []
                for n, v in enumerate(variants(A), 1):
                    key = f"kv-{n}"
                    first = tool("submit_amendment", dict(A, idempotency_key=key))
                    second = tool("submit_amendment", dict(v, idempotency_key=key))
                    pairs.append((first, second))
                q1 = tool("raise_issue", dict(Q, idempotency_key="ki"))
                q2 = tool("raise_issue", dict(Q, idempotency_key="ki"))
                x1 = tool("raise_issue", dict(Q, idempotency_key="kv-1"))  # a key submit_amendment recorded
                x2 = tool("submit_amendment", dict(A, idempotency_key="ki"))  # a key raise_issue recorded
                r1 = tool("submit_amendment", dict(A, idempotency_key="kr"))
            finally:
                stop(unit)
            assert KL.is_file(), f"{label}: {F} holds no key log after its keyed writes"
            data = KL.read_bytes()
            assert data.endswith(b"\n"), f"{label}: the key log does not end in a line terminator: {data[-80:]!r}"
            KL.write_bytes(data[:-1])
            KLb = KL.read_bytes()
            unit = started(label)
            try:
                tool = Tools(call, fill, unit.port)
                r2 = tool("submit_amendment", dict(A, idempotency_key="kr"))
                r3 = tool("submit_amendment", dict(A, idempotency_key="kv-7"))
                r4 = tool("raise_issue", dict(Q, idempotency_key="ki"))
            finally:
                stop(unit)
            w1 = time.time()
            seen[label] = {"pairs": pairs, "q": (q1, q2), "x": (x1, x2), "r": (r1, r2, r3, r4),
                           "KLb": KLb, "KLa": KL.read_bytes(), "window": (w0 - 1, w1 + 1)}
    finally:
        session.close()

    run, reb = seen["running"], seen["rebuilt"]
    wr, wb = run["window"], reb["window"]

    # 4. which variants the running unit replays and which it refuses, reported only
    report = {}
    for n in (1, 2, 3, 5):
        second = run["pairs"][n - 1][1]
        doc = decode(second[1]) if second != NO_ANSWER else None
        report[f"V{n}"] = ("replayed" if isinstance(doc, dict) and doc.get("replayed") is True
                           else "409" if second[0] == 409 else repr(second[:1]))
    r4 = run["r"][3]
    r4_doc = decode(r4[1]) if r4 != NO_ANSWER else None
    report["r4"] = "replayed" if isinstance(r4_doc, dict) and r4_doc.get("replayed") is True else repr(r4[:1])
    record_property("running_variants", json.dumps(report))
    print(f"running unit on the body variants: {report}")

    # 2. preconditions on the running unit's answers
    for n, (first, _) in enumerate(run["pairs"], 1):
        assert first != NO_ANSWER and 200 <= first[0] < 300, f"A under kv-{n}: {first!r}"
    assert run["r"][0] != NO_ANSWER and 200 <= run["r"][0][0] < 300, f"A under kr: {run['r'][0]!r}"
    v4, v6, v7 = (run["pairs"][n - 1][1] for n in (4, 6, 7))
    assert v7 != NO_ANSWER and (decode(v7[1]) or {}).get("replayed") is True, f"V7: {v7!r}"
    assert v6 != NO_ANSWER and v6[0] == 409, f"V6: {v6!r}"
    assert v4 != NO_ANSWER and v4[0] == 200, f"V4: {v4!r}"
    v4_doc = decode(v4[1])
    assert isinstance(v4_doc, dict) and "admitted" in v4_doc and "replayed" not in v4_doc, f"V4: {v4!r}"
    q1, q2 = run["q"]
    assert q1 != NO_ANSWER and q1[0] == 201, f"q1: {q1!r}"
    assert q2 != NO_ANSWER and q2[0] == 201, f"q2: {q2!r}"
    assert (decode(q2[1]) or {}).get("replayed") is True, f"q2: {q2!r}"
    for name, x, write in zip(("x1", "x2"), run["x"], ("amendment", "issue")):
        assert x != NO_ANSWER and x[0] == 409, f"{name}: {x!r}"
        assert f"for a different {write}" in x[1].decode("utf-8", "replace"), f"{name}: {x!r}"

    # 1. every recorded answer agrees, call for call
    for n, ((rf, rs), (bf, bs)) in enumerate(zip(run["pairs"], reb["pairs"]), 1):
        assert answers_agree(rf, bf, wr, wb), f"A under kv-{n}: running={rf!r} rebuilt={bf!r}"
        assert answers_agree(rs, bs, wr, wb), f"V{n} under kv-{n}: running={rs!r} rebuilt={bs!r}"
    names = ("q1", "q2", "x1", "x2", "r1", "r2", "r3", "r4")
    for name, x, y in zip(names, run["q"] + run["x"] + run["r"], reb["q"] + reb["x"] + reb["r"]):
        assert answers_agree(x, y, wr, wb), f"{name}: running={x!r} rebuilt={y!r}"

    # 3. the key logs: the same torn form, then equal line for line
    assert run["KLb"].count(b"\n") == reb["KLb"].count(b"\n"), (run["KLb"], reb["KLb"])
    assert agree_lines(run["KLa"], reb["KLa"], wr, wb), (run["KLa"], reb["KLa"])
