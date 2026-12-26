"""Manifests saved by declare_module and submit_amendment, on plain forks and on forks edited to hold
unpadded, legacy and repeated ids, match the running unit (T-891).

A differential test: neither unit is imported by this process. The inputs come from the acceptance
conftest's acceptance_inputs fixture; each unit in turn is started alone by the start check's start
through the shared launch, on its own copy restored from the staged store, stopped on every path, and
reached only through the conftest's call: tools at the method and path GET /tools lists, a POST tool's
further arguments as the JSON body, a GET tool's as the query string. Between two starts of one unit,
both stopped, two forks' manifests are edited the same way on each copy. Answers and the manifests each
fork is left with are compared under the clock rule of test_replayed_store_equals_running_unit. Modules
under test are imported inside the test, so a module not yet written fails only the tests that need it.
"""

import http.client
import json
import re
import sys
import time
import urllib.parse
from pathlib import Path

START_VARIANT = "hhhhhh"  # every value healthy, reached on HEALTHY_PORT
ACTOR = "cm-diff"
EDITED = "cm-e"  # the fork edited to hold unpadded, legacy and repeated ids, repo '', labels 'ab', delegation []
FIVE = "cm-five"  # the fork edited to hold labels 5
SEED = "cm/seed.py"
MODULE = "cm/m.py"
ID_TEXT = re.compile(r"^[IBAST]-\d+$")
SPEC_ID = re.compile(r"^S-\d+$")
NO_ANSWER = ("no answer",)
NO_SOURCE_TEXT = ("no acceptance project has a manifest slice of exactly two keys, one a non-empty list of "
                  "identifiers, and a get_spine listing an 'S-' id on the running unit")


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


def listing(raw: bytes) -> list:
    doc = decode(raw)
    lists = [v for v in doc.values() if isinstance(v, list)] if isinstance(doc, dict) else [doc]
    assert len(lists) == 1 and isinstance(lists[0], list), f"the answer holds no single listing: {raw!r}"
    return lists[0]


def query_text(value: object) -> str:
    return json.dumps(value) if isinstance(value, (list, dict)) else str(value)


def ok(outcome: tuple) -> bool:
    return outcome != NO_ANSWER and 200 <= outcome[1] < 300


def unpadded(text: str) -> str:
    """An identifier with the zeros after '-' stripped: 'S-09' -> 'S-9'."""
    letter, number = text.split("-", 1)
    return f"{letter}-{number.lstrip('0') or '0'}"


def member_slice(manifest: object) -> tuple[str, str] | None:
    """(MK, TK) of the first slice of exactly two keys, one (MK) a non-empty list of identifier strings."""
    slices = manifest.get("slices") if isinstance(manifest, dict) else None
    for st in (slices.values() if isinstance(slices, dict) else ()):
        if not isinstance(st, dict) or len(st) != 2:
            continue
        for mk, members in st.items():
            if isinstance(members, list) and members and all(isinstance(m, str) and ID_TEXT.match(m) for m in members):
                (tk,) = [k for k in st if k != mk]
                return mk, tk
    return None


# ---- the clock rule of test_replayed_store_equals_running_unit ----

def tree(text: bytes) -> object:
    """text decoded keeping key order and number texts; raises ValueError when it does not decode."""
    return json.loads(text, object_pairs_hook=lambda pairs: ("obj", pairs),
                      parse_int=lambda s: ("num", s), parse_float=lambda s: ("num", s))


def inside(node: object, window: tuple[float, float]) -> bool:
    return window[0] <= float(node[1]) <= window[1]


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


def text_differs(ta: bytes | None, tb: bytes | None, wa, wb, at: str = "$") -> str | None:
    if ta == tb:
        return None
    if ta is None or tb is None:
        return f"{at}: {'absent' if ta is None else 'present'} (running) vs {'absent' if tb is None else 'present'}"
    try:
        a, b = tree(ta), tree(tb)
    except ValueError:
        return f"{at}: bytes differ and do not decode"
    return walk(a, b, wa, wb, at)


# ---- the units ----

class Tools:
    """The started unit's tools as its GET /tools lists them; every outcome kept under its label, in order."""

    def __init__(self, call, fill, port: int, outcomes: list | None = None):
        self.call, self.fill, self.port = call, fill, port
        status, raw = call(port, "GET", "/tools", None)
        assert status == 200, f"GET /tools answered {status}: {raw!r}"
        self.tools = {t["name"]: t for t in decode(raw)["tools"]}
        self.outcomes: list[tuple[str, tuple]] = [] if outcomes is None else outcomes

    def __call__(self, tool: str, /, **args: object) -> tuple:
        # tool is positional-only: fork_project takes an input called 'name'
        spec = self.tools[tool]
        if "actor" in spec.get("input_schema", {}).get("properties", {}):
            args.setdefault("actor", ACTOR)
        params = re.findall(r"\{(\w+)\}", spec["path"])
        path = self.fill(spec["path"], {p: str(args[p]) for p in params})
        rest = {k: v for k, v in args.items() if k not in params}
        method = spec["method"].upper()
        body: object = rest
        if method == "GET":
            if rest:
                path += "?" + urllib.parse.urlencode({k: query_text(v) for k, v in rest.items()})
            body = None
        try:
            status, raw = self.call(self.port, method, path, body)
        except (http.client.RemoteDisconnected, http.client.BadStatusLine, ConnectionError):
            return NO_ANSWER
        return ("answer", status, raw)

    def record(self, label: str, tool: str, /, **args: object) -> tuple:
        outcome = self(tool, **args)
        self.outcomes.append((label, outcome))
        return outcome


def project_names(tools: Tools) -> list[str]:
    outcome = tools("list_projects")
    assert ok(outcome), f"list_projects answered {outcome!r}"
    return sorted(p if isinstance(p, str) else p["name"] for p in listing(outcome[2]))


def test_saved_manifests_match_running_unit(request, tmp_path, record_property):
    # the acceptance conftest's session fixture, looked up in the test; its helpers are taken from the
    # conftest module that defined it, whatever name pytest imported that module under
    inputs = request.getfixturevalue("acceptance_inputs")
    conftest = sys.modules[type(inputs).__module__]
    call, fill = conftest.call, conftest.fill

    from startcheck.ownenv import own_env
    from startcheck.runner import UnitCommand, restore, start, stop
    from startcheck.variants import STORE
    from unitcheck.session import open_session

    root = tmp_path / "check"
    root.mkdir()
    PL = root / STORE / "projects"
    staged = Path(inputs.staged_store) / "projects"

    def M(F: str) -> Path:
        return PL / F / "manifest.json"

    env = own_env()
    session = open_session(env)
    installs = {"running": inputs.running_install, "rebuilt": inputs.rebuilt_install}

    def started(label: str):
        unit = start(UnitCommand(label, installs[label]), START_VARIANT, str(root), env, session.launcher())
        if unit.outcome != "listening" or unit.port is None:
            stop(unit)
            raise AssertionError((label, unit.outcome, unit.stderr))
        return unit

    try:
        # the choice, on the running unit: Pe, its slice keys and S0
        restore(str(root), inputs.staged_store, inputs.pristine_prompts)
        unit = started("running")
        try:
            probe = Tools(call, fill, unit.port)
            AP = project_names(probe)
            Pe = MK = TK = S0 = None
            for p in AP:
                path = staged / p / "manifest.json"
                keys = member_slice(decode(path.read_bytes())) if path.is_file() else None
                if keys is None:
                    continue
                spine = probe("get_spine", project=p)
                sid = first(spine[2], SPEC_ID) if ok(spine) else None
                if sid is not None:
                    Pe, (MK, TK), S0 = p, keys, sid
                    break
        finally:
            stop(unit)
        assert Pe is not None, NO_SOURCE_TEXT
        record_property("source", Pe)
        print(f"manifest canonical source: {Pe}, member key {MK!r}, type key {TK!r}, S0 {S0}")

        sources = [(p, f"cm-{i}") for i, p in enumerate(AP)] + [(Pe, EDITED), (Pe, FIVE)]
        forks = [F for _, F in sources]
        seen = {}
        for label in ("running", "rebuilt"):
            restore(str(root), inputs.staged_store, inputs.pristine_prompts)
            w0 = time.time()
            outcomes: list[tuple[str, tuple]] = []
            mids: dict[str, str] = {}
            unit = started(label)
            try:
                tools = Tools(call, fill, unit.port, outcomes)
                for p, F in sources:
                    posted = tools.record(f"post_request {F}", "post_request", type="initiate", title=f"cm {F}",
                                          project=F)
                    doc = decode(posted[2]) if posted != NO_ANSWER else None
                    mids[F] = str(doc.get("message_id", "")) if isinstance(doc, dict) else ""
                    tools.record(f"fork_project {p} -> {F}", "fork_project", project=p, name=F,
                                 in_response_to=mids[F])
                tools.record(f"declare_module {SEED} {EDITED}", "declare_module", project=EDITED, path=SEED,
                             implements=[S0])
            finally:
                stop(unit)

            # the edits, the same on both copies, both units stopped
            edited = json.loads(M(EDITED).read_bytes())
            X = next(st for st in edited["slices"].values() if isinstance(st, dict) and st.get(MK))
            head = X[MK][0]
            X[MK] = [unpadded(m) for m in X[MK]] + [head.split("-", 1)[0] + "·" + head.split("-", 1)[1]]
            X.pop(TK, None)
            edited["modules"][SEED] = [S0, unpadded(S0)]  # a module is path -> list of ids
            edited["repo"] = ""
            edited["labels"] = "ab"
            edited["delegation"] = []
            five = json.loads(M(FIVE).read_bytes())
            five["labels"] = 5
            edited_bytes = {EDITED: json.dumps(edited, indent=2).encode("utf-8"),
                            FIVE: json.dumps(five, indent=2).encode("utf-8")}
            for F, data in edited_bytes.items():
                M(F).write_bytes(data)

            unit = started(label)
            try:
                tools = Tools(call, fill, unit.port, outcomes)
                for F in forks:
                    tools.record(f"declare_module {MODULE} {F}", "declare_module", project=F, path=MODULE,
                                 implements=[])
                tools.record(f"submit_amendment {EDITED}", "submit_amendment", project=EDITED,
                             in_response_to=mids[EDITED], entries=[{"layer": "I", "title": "cm"}])
            finally:
                stop(unit)
            manifests = {F: (M(F).read_bytes() if M(F).is_file() else None) for F in forks}
            seen[label] = {"outcomes": outcomes, "window": (w0 - 1, time.time() + 1), "manifests": manifests,
                           "edited": edited_bytes}
    finally:
        session.close()

    run, reb = seen["running"], seen["rebuilt"]
    at = dict(run["outcomes"])

    # 4. reported: what labels 5 gave on the running unit, and whether its manifest kept the edited bytes
    five_outcome = at[f"declare_module {MODULE} {FIVE}"]
    five_kept = run["manifests"][FIVE] == run["edited"][FIVE]
    record_property("cm-five outcome", repr(five_outcome))
    record_property("cm-five kept edited bytes", five_kept)
    print(f"{FIVE}: {five_outcome!r}; manifest kept its edited bytes: {five_kept}")

    # 3. the running unit's preconditions, else the fixture is at fault
    for p, F in sources:
        for name in (f"post_request {F}", f"fork_project {p} -> {F}"):
            assert ok(at[name]), f"fixture fault: {name} was not admitted on the running unit: {at[name]!r}"
    for name in [f"declare_module {SEED} {EDITED}", f"submit_amendment {EDITED}"] + [
            f"declare_module {MODULE} {F}" for F in forks if F != FIVE]:
        assert ok(at[name]), f"fixture fault: {name} was not admitted on the running unit: {at[name]!r}"
    assert run["manifests"][EDITED] != run["edited"][EDITED], (
        f"fixture fault: {EDITED}'s manifest kept its edited bytes on the running unit")

    # 1. every outcome agrees, call for call, bodies under the clock rule
    assert [k for k, _ in reb["outcomes"]] == [k for k, _ in run["outcomes"]]
    wr, wb = run["window"], reb["window"]
    for (label, a), (_, b) in zip(run["outcomes"], reb["outcomes"]):
        if a == NO_ANSWER or b == NO_ANSWER:
            assert a == b, f"{label}: {a!r} (running) vs {b!r} (rebuilt)"
            continue
        assert b[1] == a[1], f"{label}: status {a[1]} (running) vs {b[1]} (rebuilt): {a[2]!r} {b[2]!r}"
        found = text_differs(a[2], b[2], wr, wb)
        assert found is None, f"{label}: first difference at {found}: {a[2]!r} vs {b[2]!r}"

    # 2. every fork's manifest agrees across the units under the clock rule
    for F in forks:
        found = text_differs(run["manifests"][F], reb["manifests"][F], wr, wb, f"{F}/manifest.json")
        assert found is None, f"{F}/manifest.json: first difference at {found}"
