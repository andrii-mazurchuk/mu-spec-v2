"""Every refusal a caller or a stored file can provoke answers as the running unit's (T-512, T-501, T-551).

Differential tests: neither unit is imported by this process. The inputs come from S-655's
acceptance_inputs fixture; each unit is started alone by S-692's start through the shared launch, the
same healthy variant for both and the build G inserted the same way, on its own copy restored from
the staged store, and reached only through S-655's call: tools at the method and path GET /tools
lists (a GET tool's further arguments in the query string, a POST tool's as the JSON body), person-
only actions at the route the dashboard's route table declares (ACTION_ROUTES in
dashboard/src/actions.ts, read by running bun; rollback_tickets, which the page does not offer, at
the route the running unit declares in tests/fixtures/running_actions.json). The GitHub stand-in the
launch points every GitHub destination at is opened here, one fresh instance per unit run.

The keys, statuses and templates come from tests/acceptance/refusal_table.py and the attempts from
tests/acceptance/refusal_attempts.py, both read by path, so this process imports no mu_spec module.
An attempt meets key k when its final answer has k's status on both units and the running unit's
message matches pattern(template, fixed); every answer of the attempt is also compared byte for byte.
Modules under test are imported inside the tests, so a module not yet written fails only the tests
that need it.
"""

import http.client
import importlib.util
import json
import re
import shutil
import string
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
START_VARIANT = "hhhhhh"  # every value healthy, reached on HEALTHY_PORT
ACTOR = "rk"
G = "c0ffee0"  # the build both units serve and every press carries
SHA_NAME = "HOLONIC_GIT_SHA"
ROUTE_TABLE = Path("dashboard") / "src" / "actions.ts"
RUNNING_ACTIONS = HERE.parent / "fixtures" / "running_actions.json"
PLACEHOLDER = "zz9rkzz9"  # a project name the route table's path function is given, then put back as {project}
PAGE_BODIES = {"cut_units": {"note": ""}, "reject": {"note": ""}}  # what the page sends beside its fields
ID = re.compile(r"^[IBAST]-\d+$")
NO_ANSWER = -1


def _data(name: str):
    spec = importlib.util.spec_from_file_location(f"_refusal_data_{name}", HERE / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


TABLE = _data("refusal_table")
ATTEMPTS_DATA = _data("refusal_attempts")
CALL_TABLE = TABLE.CALL_TABLE
STORED_TABLE = TABLE.STORED_TABLE
CALL_KEYS = list(CALL_TABLE)


class Precondition(AssertionError):
    pass


# --- JSON helpers -------------------------------------------------------------------------------

def decode(raw: bytes) -> object:
    try:
        return json.loads(raw)
    except ValueError:
        return None


def objects(doc: object):
    if isinstance(doc, dict):
        yield doc
        for v in doc.values():
            yield from objects(v)
    elif isinstance(doc, list):
        for v in doc:
            yield from objects(v)


def under(doc: object, key: str):
    """Every value under key, in document order."""
    for o in objects(doc):
        if key in o:
            yield o[key]


def strings(doc: object):
    if isinstance(doc, str):
        yield doc
    elif isinstance(doc, dict):
        for v in doc.values():
            yield from strings(v)
    elif isinstance(doc, list):
        for v in doc:
            yield from strings(v)


def ids_of(doc: object, letter: str) -> list[str]:
    """The distinct identifiers of one layer among the answer's string values, in document order."""
    return list(dict.fromkeys(s for s in strings(doc) if re.fullmatch(letter + r"-\d+", s)))


def take(doc: object, spec) -> object:
    """The first value under spec's key (the first string starting with its prefix, given (key, prefix))."""
    key, prefix = (spec, None) if isinstance(spec, str) else spec
    for value in under(doc, key):
        if prefix is None:
            return value
        for s in strings(value):
            if s.startswith(prefix):
                return s
    raise Precondition(f"the answer holds no value under {key!r}" + (f" starting {prefix!r}" if prefix else ""))


def message(raw: bytes) -> str | None:
    doc = decode(raw)
    if not isinstance(doc, dict):
        return None
    value = doc.get("error", doc.get("reason"))
    return value if isinstance(value, str) else None


def pattern(template: str, fixed: dict) -> re.Pattern:
    """S-690's meeting rule: fixed fields as the template renders them, {n} digits, any other field any text."""
    out = "^"
    for literal, field, _, conversion in string.Formatter().parse(template):
        out += re.escape(literal)
        if field is None:
            continue
        if field in fixed:
            out += re.escape(repr(fixed[field]) if conversion == "r" else str(fixed[field]))
        elif field == "n":
            out += r"\d+"
        else:
            out += ".*?"
    return re.compile(out + "$", re.DOTALL)


def quoted_fields(template: str) -> set[str]:
    """The fields a template renders with '!r' or between literal quote characters."""
    parts = list(string.Formatter().parse(template))
    out = set()
    for i, (literal, field, _, conversion) in enumerate(parts):
        if field is None:
            continue
        after = parts[i + 1][0] if i + 1 < len(parts) else ""
        if conversion == "r" or (literal[-1:] in ("'", '"') and after[:1] == literal[-1:]):
            out.add(field)
    return out


# --- the clock rule -----------------------------------------------------------------------------

def _load(text: bytes) -> object:
    return json.loads(text, object_pairs_hook=lambda pairs: ("obj", pairs),
                      parse_int=lambda t: ("num", t), parse_float=lambda t: ("num", t))


def _in(window, number: str) -> bool:
    return window[0] <= float(number) <= window[1]


def _walk(x, y, wx, wy) -> bool:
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
    """Byte-equal, or both decode and walk together equal but for numbers each in its own unit's window."""
    if a == b:
        return True
    try:
        return _walk(_load(a), _load(b), wa, wb)
    except ValueError:
        return False


# --- the units ----------------------------------------------------------------------------------

def action_routes(rebuilt_install: str) -> dict[str, tuple[str, str]]:
    """Each person-only action's method and relative path pattern."""
    table = Path(rebuilt_install) / ROUTE_TABLE
    assert table.is_file(), f"{ROUTE_TABLE} is absent"
    script = (
        f"const {{ ACTION_ROUTES }} = await import({json.dumps(table.as_uri())});"
        f"const out = {{}};"
        f"for (const [n, r] of Object.entries(ACTION_ROUTES)) out[n] = [r.method, r.path({json.dumps(PLACEHOLDER)})];"
        f"console.log(JSON.stringify(out));"
    )
    done = subprocess.run(["bun", "-e", script], check=False, cwd=table.parent.parent, capture_output=True,
                          text=True, encoding="utf-8", timeout=120)
    assert done.returncode == 0, done.stderr
    routes = {n: (m.upper(), p.replace(PLACEHOLDER, "{project}"))
              for n, (m, p) in json.loads(done.stdout.strip().splitlines()[-1]).items()}
    declared = json.loads(RUNNING_ACTIONS.read_text(encoding="utf-8"))["actions"]
    (rollback,) = [a for a in declared if a["name"] == "rollback_tickets"]
    routes["rollback_tickets"] = (rollback["method"].upper(), rollback["path"])
    return routes


def raw_call(port: int, method: str, path: str, body: bytes | None) -> tuple[int, bytes]:
    from startcheck.runner import REACH_HOST

    conn = http.client.HTTPConnection(REACH_HOST, port, timeout=60)
    try:
        headers = {"Content-Type": "application/json"} if body is not None else {}
        conn.request(method, path, body=body, headers=headers)
        response = conn.getresponse()
        return response.status, response.read()
    finally:
        conn.close()


def query_text(value: object) -> str:
    return value if isinstance(value, str) else json.dumps(value) if isinstance(value, (list, dict, bool)) \
        or value is None else str(value)


class Unit:
    """One started unit: its tools as GET /tools lists them, and the person-only actions."""

    def __init__(self, call, fill, port: int, routes: dict):
        self.call, self.fill, self.port, self.routes = call, fill, port, routes
        status, raw = call(port, "GET", "/tools", None)
        assert status == 200, f"GET /tools answered {status}: {raw!r}"
        self.discovery = decode(raw)
        self.tools = {t["name"]: t for t in self.discovery["tools"]}

    def send(self, name: str, args: dict) -> tuple[int, bytes]:
        args = dict(args)
        try:
            if name in self.tools:
                spec = self.tools[name]
                if "actor" in spec.get("input_schema", {}).get("properties", {}):
                    args.setdefault("actor", ACTOR)
                params = re.findall(r"\{(\w+)\}", spec["path"])
                path = self.fill(spec["path"], {p: str(args.pop(p)) for p in params})
                if spec["method"].upper() == "GET":
                    if args:
                        path += "?" + urllib.parse.urlencode({k: query_text(v) for k, v in args.items()})
                    return self.call(self.port, "GET", path, None)
                return self.call(self.port, spec["method"].upper(), path, args)
            method, route = self.routes[name]
            path = "/" + self.fill(route, {"project": str(args.pop("project"))}).lstrip("/")
            return self.call(self.port, method, path, {**PAGE_BODIES.get(name, {}), **args})
        except (http.client.RemoteDisconnected, ConnectionError):
            return NO_ANSWER, b""

    def ok(self, name: str, args: dict) -> bytes:
        status, raw = self.send(name, args)
        if not 200 <= status < 300:
            raise Precondition(f"{name} {args!r} answered {status}: {raw!r}")
        return raw

    def fork(self, source: str, name: str, title: str = "refusal check") -> None:
        rid = take(decode(self.ok("post_request", {"type": "initiate", "title": title, "project": name})),
                   ("message_id", "msg-"))
        self.ok("fork_project", {"project": source, "name": name, "in_response_to": rid})

    def projects(self) -> list[str]:
        doc = decode(self.ok("list_projects", {}))
        listed = [v for v in doc.values() if isinstance(v, list)] if isinstance(doc, dict) else [doc]
        return sorted(p if isinstance(p, str) else p["name"] for p in listed[0])


def script(hold: int | None = None):
    from shipcheck.standin import Script

    return Script(issues=(), links=(), next_number=1, next_id=1, user={"login": "x"}, push=True, refuse={},
                  unanswered=frozenset(), hold=hold)


class BuildLauncher:
    """The shared launcher, with the build G set in the started unit before its start module runs."""

    def __init__(self, inner):
        self.inner = inner

    def prepare(self, cmd, check_root):
        from startcheck.runner import Prepared

        p = self.inner.prepare(cmd, check_root)
        argv = list(p.argv)
        i = argv.index("-c", 1)
        argv[i + 1] = f"import os; os.environ[{SHA_NAME!r}] = {G!r}\n" + argv[i + 1]
        return Prepared(tuple(argv), p.extra_env, p.ready, p.done)


class Harness:
    """Starts each unit alone over a restored copy, with a fresh GitHub stand-in per unit run."""

    def __init__(self, inputs, root: Path):
        from startcheck.ownenv import own_env

        self.inputs, self.root = inputs, root
        self.env = own_env()
        self.installs = {"running": inputs.running_install, "rebuilt": inputs.rebuilt_install}
        self.session = None
        self.started = None
        self.restored_at = None

    def start(self, label: str, store: str | None = None):
        from startcheck.runner import UnitCommand, restore, start, stop
        from unitcheck.session import open_session

        self.stop()
        restore(str(self.root), store or self.inputs.staged_store, self.inputs.pristine_prompts)
        self.restored_at = time.time()  # restored, not yet started: a clock window's lower end
        self.session = open_session(self.env)
        self.session.standin.reset(script())
        unit = start(UnitCommand(label, self.installs[label]), START_VARIANT, str(self.root), self.env,
                     BuildLauncher(self.session.launcher()))
        self.started = unit
        if unit.outcome != "listening" or unit.port is None:
            stop(unit)
            raise AssertionError((label, unit.outcome, unit.stderr))
        return unit

    @property
    def standin(self):
        return self.session.standin

    def stop(self) -> None:
        from startcheck.runner import stop

        if self.started is not None:
            stop(self.started)
            self.started = None
        if self.session is not None:
            self.session.close()
            self.session = None


def conftest_of(inputs):
    """S-655's conftest module, whatever name pytest imported it under."""
    return sys.modules[type(inputs).__module__]


def new_unit(harness: Harness, label: str, routes, store: str | None = None) -> Unit:
    started = harness.start(label, store)
    conftest = conftest_of(harness.inputs)
    return Unit(conftest.call, conftest.fill, started.port, routes)


# --- fixtures read off a fork -------------------------------------------------------------------

def spine_entries(doc: object) -> list[dict]:
    return [o for o in objects(doc) if isinstance(o.get("id"), str) and ID.match(o["id"])]


def edges(e: dict, key: str) -> list[str]:
    value = e.get(key)
    return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []


def fork_fixtures(unit: Unit, fork: str) -> dict:
    spine = decode(unit.ok("get_spine", {"project": fork}))
    entries = spine_entries(spine)
    live = [e for e in entries if not e.get("superseded_by")]
    by_id = {e["id"]: e for e in live}
    out: dict = {}
    for letter in "IBAST":
        first = next((e["id"] for e in live if e["id"][0] == letter), None)
        if first is not None:
            out[letter + "0"] = first
    slices = list(dict.fromkeys(v for v in under(spine, "slice") if isinstance(v, str)))
    if slices:
        out["SL"] = slices[0]
        member = next((e["id"] for e in live if e.get("slice") == slices[0]), None)
        if member is not None:
            out["M"], out["ML"] = member, member[0]
    parents = {p for e in live for p in edges(e, "derives_from")}
    xb = next((e for e in live if e["id"][0] == "B" and e["id"] in parents and edges(e, "derives_from")), None)
    if xb is not None:
        out["XB"], out["XBP"], out["XBS"] = xb["id"], edges(xb, "derives_from"), xb.get("slice")
    for a in live:
        for b_id in edges(a, "depends_on"):
            b = by_id.get(b_id)
            if b is None:
                continue
            same = isinstance(a.get("slice"), str) and a.get("slice") == b.get("slice")
            if "CYC_A" not in out and same and a["id"][0] == b_id[0] == "S" and edges(b, "derives_from"):
                out.update(CYC_A=a["id"], CYC_B=b_id, CYC_BP=edges(b, "derives_from"), CYC_S=b["slice"])
            if ("BS_E1" not in out and isinstance(a.get("slice"), str) and isinstance(b.get("slice"), str)
                    and not same and edges(a, "derives_from")):
                out.update(BS_E1=a["id"], BS_E1L=a["id"][0], BS_E1P=edges(a, "derives_from"), BS_Y=b["slice"])
    for x in slices:
        members = {e["id"] for e in live if e.get("slice") == x}
        for b in (e for e in live if e["id"] in members):
            needs = [d for d in edges(b, "depends_on") if d in members]
            needed = [e["id"] for e in live if e["id"] in members and b["id"] in edges(e, "depends_on")]
            if needs and needed:
                out.setdefault("SP_X", x)
                out.setdefault("SP_B", b["id"])
    pairs = [(a["id"], d) for a in live for d in edges(a, "depends_on") if d in by_id and d != a["id"]]
    for a, b in pairs:
        for c, d in pairs:  # a -> b and c -> d with a, d in one slice and b, c in the other
            if "BR_X" not in out and not {a, d} & {b, c}:
                out["BR_X"], out["BR_Y"] = sorted({a, d}), sorted({b, c})
    requests = decode(unit.ok("list_requests", {"project": fork}))
    rid = next((s for s in strings(requests) if s.startswith("msg-")), None)
    if rid is not None:
        out["REQ"] = rid
    out["_spine"] = spine
    return out


WHOLE = re.compile(r"^\$(\w+)$")
PART = re.compile(r"\$(\w+)")


def bind(value: object, env: dict) -> object:
    if isinstance(value, str):
        whole = WHOLE.match(value)
        if whole:
            if whole[1] not in env:
                raise Precondition(f"no {whole[1]} on this fork")
            return env[whole[1]]
        return PART.sub(lambda m: str(env[m[1]]) if m[1] in env else m[0], value)
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            bound = bind(v, env)
            if bound is None and isinstance(v, str) and WHOLE.match(v):
                continue
            out[bind(k, env)] = bound
        return out
    if isinstance(value, (list, tuple)):
        return [bind(v, env) for v in value]
    return value


# --- running one attempt ------------------------------------------------------------------------

def dead_end(unit: Unit, env: dict, record) -> None:
    """SHIP_DEAD_END's steps 1 and 2: a behaviour entry retired from birth by itself, then a spec entry
    naming it in its body only."""
    fork = env["F"]
    first_i = ids_of(decode(unit.ok("get_spine", {"project": fork})), "I")
    if not first_i:
        raise Precondition("the fork's spine names no intent entry")
    e0 = {"layer": "B", "title": "dead end", "derives_from": [first_i[0]]}
    requests = [s for s in strings(decode(unit.ok("list_requests", {"project": fork}))) if s.startswith("msg-")]
    req = x = None
    for rid in dict.fromkeys(requests):
        status, raw = record("submit_amendment", {"project": fork, "in_response_to": rid, "entries": [e0],
                                                  "dry_run": True})
        doc = decode(raw)
        if isinstance(doc, dict) and doc.get("admitted") is True and len(doc.get("created") or []) == 1:
            req, x = rid, doc["created"][0]
            break
    if req is None:
        raise Precondition("no listed request admits the dead-end behaviour entry")
    status, raw = record("submit_amendment", {"project": fork, "in_response_to": req, "idempotency_key": "rk-dead-1",
                                              "entries": [{**e0, "supersedes": [x]}]})
    doc = decode(raw)
    if not (200 <= status < 300 and isinstance(doc, dict) and doc.get("admitted") is not False
            and list(doc.get("created") or []) == [x]):
        raise Precondition(f"the self-superseding entry was not admitted as {x}: {status} {raw!r}")
    spine = decode(unit.ok("get_spine", {"project": fork}))
    slices = list(dict.fromkeys(v for v in under(spine, "slice") if isinstance(v, str)))
    archs = ids_of(spine, "A")
    for sl in slices:
        for a0 in archs:
            body = {"project": fork, "in_response_to": req, "slice": sl,
                    "entries": [{"layer": "S", "title": "dead end spec", "derives_from": [a0],
                                 "body": "Names " + x + " in prose only."}]}
            status, raw = record("submit_amendment", {**body, "dry_run": True})
            doc = decode(raw)
            if isinstance(doc, dict) and doc.get("admitted") is True:
                status, raw = record("submit_amendment", {**body, "idempotency_key": "rk-dead-2"})
                if not 200 <= status < 300:
                    raise Precondition(f"the dead-end spec entry, admitted dry, answered {status}: {raw!r}")
                env.update(X=x, S_new=take(decode(raw), ("created", "S-")))
                return
    raise Precondition("no (slice, architecture entry) pair admits the dead-end spec entry")


def wait_idle(unit: Unit, fork: str, within: float = 60.0) -> None:
    deadline = time.monotonic() + within
    while time.monotonic() < deadline:
        status, raw = unit.send("get_emission", {"project": fork})
        doc = decode(raw)
        if status != 200 or not isinstance(doc, dict) or doc.get("running") is not True:
            return
        time.sleep(0.2)


def run_attempt(unit: Unit, harness: Harness, attempt: dict, fork: str, source: str) -> dict:
    rec: dict = {"answers": [], "error": None, "env": {}, "after_clear": None}
    harness.standin.reset(script())
    env: dict = {"F": fork, "P": source, "G": G}

    def record(name, args):
        status, raw = unit.send(name, args)
        rec["answers"].append((len(rec["answers"]), name, status, raw))
        return status, raw

    mark = None
    try:
        if attempt["source"]:
            unit.fork(source, fork)
            env.update(fork_fixtures(unit, fork))
        for step in attempt["steps"]:
            name, args = step[0], step[1]
            takes = step[2] if len(step) > 2 else {}
            if name == "@hold":
                harness.standin.reset(script(hold=1))
            elif name == "@release":
                if harness.standin.held():
                    harness.standin.release()
                wait_idle(unit, fork)
            elif name == "@clear":
                mark = len(harness.standin.log())
            elif name == "@dead_end":
                dead_end(unit, env, record)
            elif name == "http":
                body = args["body"]
                status, raw = raw_call(unit.port, args["method"], args["path"],
                                       None if body is None else body.encode("utf-8"))
                rec["answers"].append((len(rec["answers"]), "http", status, raw))
            else:
                must = name.startswith("!")
                name = name.lstrip("!")
                status, raw = record(name, bind(args, env))
                if must and not 200 <= status < 300:
                    raise Precondition(f"step {len(rec['answers']) - 1} ({name}) answered {status}: {raw!r}")
                for var, spec in takes.items():
                    env[var] = take(decode(raw), spec)
    except Exception as e:  # noqa: BLE001 -- reported by the attempt's own case, never the whole run
        rec["error"] = f"{type(e).__name__}: {e}"
    finally:
        if harness.standin.held():
            harness.standin.release()
    if mark is not None:
        wait_idle(unit, fork)  # a run the press started sends its requests before the record is read
        rec["after_clear"] = [(r.method, r.path) for r in harness.standin.log()[mark:]]
    rec["env"] = {k: v for k, v in env.items() if not k.startswith("_")}
    return rec


def cases() -> list[tuple[str, str | None, dict, str]]:
    """(key, quoted field or None, attempt, fork name), in CALL_KEYS order."""
    out = []
    for i, key in enumerate(CALL_KEYS):
        attempt = ATTEMPTS_DATA.ATTEMPTS[key]
        out.append((key, None, attempt, attempt.get("fork", f"rk-{i}")))
        for j, ((k, field), quoted) in enumerate((p, a) for p, a in ATTEMPTS_DATA.QUOTED.items() if p[0] == key):
            out.append((key, field, quoted, f"rk-{i}-q{j}"))
    return out


def choose_source(harness: Harness, routes, probe: str, path: str) -> str:
    """The first acceptance project, in sorted() order, whose fork admits declare_module of path
    implementing its first spec entry followed by a cut, on the running unit, a fresh copy per try."""
    unit = new_unit(harness, "running", routes)
    try:
        projects = unit.projects()
    finally:
        harness.stop()
    for candidate in projects:
        unit = new_unit(harness, "running", routes)
        try:
            unit.fork(candidate, probe)
            s0 = next(iter(ids_of(decode(unit.ok("get_spine", {"project": probe})), "S")))
            unit.ok("declare_module", {"project": probe, "path": path, "implements": [s0]})
            unit.ok("cut_units", {"project": probe})
            return candidate
        except (Precondition, StopIteration):
            continue
        finally:
            harness.stop()
    raise AssertionError(f"no acceptance project admits declare_module of {path!r} and a cut on its fork")


@pytest.fixture(scope="module")
def recorded(acceptance_inputs, tmp_path_factory):
    """Every attempt run on the running unit, then the same list on the rebuilt unit."""
    attempts, quoted = ATTEMPTS_DATA.ATTEMPTS, ATTEMPTS_DATA.QUOTED
    assert set(attempts) == set(CALL_TABLE)
    assert not set(attempts) & set(TABLE.UNREACHED)
    needed = {(k, f) for k in CALL_KEYS for f in quoted_fields(CALL_TABLE[k][1]) if f in attempts[k]["fixed"]}
    assert set(quoted) == needed, (needed - set(quoted), set(quoted) - needed)
    assert all(f[field] in (ATTEMPTS_DATA.Q, [ATTEMPTS_DATA.Q]) or ATTEMPTS_DATA.Q in str(f[field])
               for (k, field), a in quoted.items() for f in [a["fixed"]])

    routes = action_routes(acceptance_inputs.rebuilt_install)
    root = tmp_path_factory.mktemp("refusals") / "check"
    root.mkdir()
    harness = Harness(acceptance_inputs, root)
    out: dict = {}
    try:
        source = choose_source(harness, routes, "rk-probe", "dead/probe.py")
        for label in ("running", "rebuilt"):
            unit = new_unit(harness, label, routes)
            try:
                out[label] = {(key, field): run_attempt(unit, harness, attempt, fork, source)
                              for key, field, attempt, fork in cases()}
            finally:
                harness.stop()
    finally:
        harness.stop()
    out["source"] = source
    return out


def judge(key: str, field: str | None, run: dict, reb: dict) -> None:
    status, template = CALL_TABLE[key]
    case = key if field is None else f"{key} (quoted {field})"
    assert run["error"] is None, f"{case}: running unit: {run['error']}"
    assert reb["error"] is None, f"{case}: rebuilt unit: {reb['error']}"
    assert run["answers"] and len(run["answers"]) == len(reb["answers"]), \
        (case, [a[:3] for a in run["answers"]], [a[:3] for a in reb["answers"]])
    attempt = ATTEMPTS_DATA.ATTEMPTS[key] if field is None else ATTEMPTS_DATA.QUOTED[(key, field)]
    fixed = {k: bind(v, run["env"]) for k, v in attempt["fixed"].items()}
    # 2. every answer, earlier steps included, the same status and bytes on both units
    for (i, name, s_run, b_run), (_, _, s_reb, b_reb) in zip(run["answers"], reb["answers"]):
        assert (s_run, b_run) == (s_reb, b_reb), \
            f"{case}: step {i} ({name}): running {s_run} {message(b_run)!r} vs rebuilt {s_reb} {message(b_reb)!r}"
    # 1. the final answer meets the key
    _, name, s_run, b_run = run["answers"][-1]
    s_reb = reb["answers"][-1][2]
    msg = message(b_run)
    template_fields = {f for _, f, _, _ in string.Formatter().parse(template) if f}
    assert s_run == status and s_reb == status, f"{case}: {name} answered {s_run} (running), {s_reb} (rebuilt)"
    assert msg is not None and pattern(template, fixed).match(msg), \
        f"{case}: {name}: the running unit's message {msg!r} does not meet {template!r} with {fixed!r}"
    citation = {k: v for k, v in fixed.items() if k not in template_fields}
    if citation:  # SHIP_DEAD_END: the citation's own fields, inside {citations}
        fragment = f" cites {citation['retired']} (in {citation['where']})"
        assert fragment in msg, f"{case}: {msg!r} holds no {fragment!r}"


@pytest.mark.parametrize("key", CALL_KEYS)
def test_every_refusal_differential(recorded, key):
    run, reb = recorded["running"], recorded["rebuilt"]
    judge(key, None, run[(key, None)], reb[(key, None)])
    for (k, field) in ATTEMPTS_DATA.QUOTED:
        if k == key:
            judge(key, field, run[(key, field)], reb[(key, field)])
    if key == "SHIP_DEAD_END":
        for label in ("running", "rebuilt"):
            sent = recorded[label][(key, None)]["after_clear"]
            assert sent == [], f"SHIP_DEAD_END: the {label} unit sent {sent!r} to GitHub during its press"


# --- the stored keys (T-501) --------------------------------------------------------------------

ENTRY_FORKS = {f"sk-e{i}": k for i, k in enumerate(
    ("STORE_LINE_NOT_JSON", "STORE_LINE_NOT_OBJECT", "STORE_LINE_NO_ID", "STORE_LINE_ID_BAD",
     "STORE_FIELD_NOT_LIST", "STORE_FIELD_ID_BAD", "STORE_ID_TWICE"), start=1)}
CUT_FORKS = {"sk-cut2-a": "CUT_LOG_NOT_JSON", "sk-cut2-b": "CUT_LOG_UNSEEN_UNITS", "sk-cut1": "UNIT_NO_WRITE_SET"}
SHIP_FORKS = {"sk-ship-a": "EMISSION_LOG_BAD", "sk-ship-b": "ROLLBACK_LOG_BAD"}
STORED_FORKS = {**ENTRY_FORKS, **CUT_FORKS, **SHIP_FORKS}
FORK_OF = {k: f for f, k in STORED_FORKS.items()}


def files_under(d: Path) -> dict[str, Path]:
    """Every file under d by its relative path, in code point order of that path."""
    found = {p.relative_to(d).as_posix(): p for p in d.rglob("*") if p.is_file()}
    return {rel: found[rel] for rel in sorted(found)}


def lines_of(data: bytes) -> list[bytes]:
    return [piece for piece in data.split(b"\n") if piece]


def joined(pieces: list[bytes]) -> bytes:
    return b"\n".join(pieces) + b"\n"


def dumped(obj: object) -> bytes:
    return json.dumps(obj, ensure_ascii=False).encode("utf-8")


def json_lines(data: bytes) -> list | None:
    try:
        return [json.loads(p) for p in lines_of(data)]
    except ValueError:
        return None


def ship_phase(unit: Unit, harness: Harness, fork: str, d: Path, plain: Path, s0: str) -> None:
    """declare, cut, set_repo, a press, then a rollback, each Ship line awaited in the fork's directory."""
    harness.standin.reset(script())
    unit.ok("declare_module", {"project": fork, "path": "sk/m.py", "implements": [s0]})
    unit.ok("cut_units", {"project": fork})
    new = [rel for rel in files_under(d) if rel not in set(files_under(plain))]
    if len(new) != 1:
        raise Precondition(f"{fork}: the cut left {new!r} beside the plain fork's files")
    cut_log = new[0]
    unit.ok("set_repo", {"project": fork, "repo": "o/r"})
    unit.ok("emit_tickets", {"project": fork, "build": G})

    def ship_log(count: int, only: str | None) -> str | None:
        reference = set(files_under(plain))
        for rel, p in files_under(d).items():
            if rel in reference or rel == cut_log or (only is not None and rel != only):
                continue
            data = p.read_bytes()
            if data.endswith(b"\n") and len(lines_of(data)) == count:
                return rel
        return None

    def wait(count: int, within: float, only: str | None = None) -> str:
        deadline = time.monotonic() + within
        while time.monotonic() < deadline:
            found = ship_log(count, only)
            if found:
                return found
            time.sleep(0.2)
        raise Precondition(f"{fork}: no Ship log with {count} line(s) appeared" + (f" at {only}" if only else ""))

    emitted = wait(1, 60.0)
    running = pattern(CALL_TABLE["EMISSION_RUNNING"][1], {"project": fork})
    for _ in range(20):
        status, raw = unit.send("rollback_tickets", {"project": fork})
        if not (status == CALL_TABLE["EMISSION_RUNNING"][0] and running.match(message(raw) or "")):
            break
        time.sleep(0.5)
    if not 200 <= status < 300:
        raise Precondition(f"{fork}: rollback_tickets answered {status}: {raw!r}")
    wait(2, 60.0, emitted)
    log = harness.standin.log()
    created = [r for r in log if r.method == "POST" and re.fullmatch(r"/repos/o/r/issues", r.path)]
    closed = [r for r in log if r.method == "PATCH" and b"closed" in (r.body or b"")]
    if not created or not closed:
        raise Precondition(f"{fork}: the stand-in recorded {len(created)} created and {len(closed)} closed")


def read_values(unit: Unit, tools, fork: str) -> dict:
    """Up to three distinct values under each route parameter's key in the fork's project-only reads."""
    found: dict[str, list[str]] = {}
    params = {p for t in tools for p in t.params if p != "project"}
    for t in tools:
        if t.params != ("project",):
            continue
        _, raw = unit.call(unit.port, "GET", unit.fill(t.path, {"project": fork}), None)
        doc = decode(raw)
        for p in params:
            for v in under(doc, p):
                if isinstance(v, str) and v not in found.setdefault(p, []) and len(found[p]) < 3:
                    found[p].append(v)
    return {p: v for p, v in found.items() if v}


@pytest.fixture(scope="module")
def stored(acceptance_inputs, tmp_path_factory):
    conftest = conftest_of(acceptance_inputs)
    routes = action_routes(acceptance_inputs.rebuilt_install)
    base = tmp_path_factory.mktemp("stored")
    root = base / "check"
    root.mkdir()
    harness = Harness(acceptance_inputs, root)
    from startcheck.runner import STORE

    out: dict = {"windows": {}, "after": {}, "edited": {}, "reads": {}, "fixed": {}, "unc": {}}
    try:
        source = choose_source(harness, routes, "sk-probe", "sk/probe.py")
        # phase 1: the same calls on each unit
        for label in ("running", "rebuilt"):
            unit = new_unit(harness, label, routes)
            w0 = harness.restored_at
            try:
                s0s = ids_of(decode(unit.ok("get_spine", {"project": source})), "S")
                if not s0s:
                    raise Precondition(f"{label}: {source}'s spine names no spec entry")
                s0 = s0s[0]
                for fork in STORED_FORKS:
                    unit.fork(source, fork, "stored check")
                pl = root / STORE / "projects"
                for fork in ("sk-cut2-a", "sk-cut2-b", "sk-cut1"):
                    unit.ok("declare_module", {"project": fork, "path": "sk/m.py", "implements": [s0]})
                    unit.ok("cut_units", {"project": fork})
                    if fork != "sk-cut1":
                        unit.ok("cut_units", {"project": fork})
                for fork in SHIP_FORKS:
                    ship_phase(unit, harness, fork, pl / fork, pl / "sk-e1", s0)
            finally:
                harness.stop()
            w1 = time.time()
            out["windows"][label] = (w0 - 1, w1 + 1)
            after = base / ("after-" + label)
            shutil.copytree(root / STORE, after)
            out["after"][label] = after
        # locating and editing, the same on both copies
        for label, after in out["after"].items():
            out["fixed"][label] = edit(after / "projects")
        assert out["fixed"]["running"]["paths"] == out["fixed"]["rebuilt"]["paths"], \
            (out["fixed"]["running"]["paths"], out["fixed"]["rebuilt"]["paths"])
        # phase 2: every read of each edited fork
        for label in ("running", "rebuilt"):
            after = out["after"][label]
            edited = {rel: p.read_bytes() for rel, p in files_under(after).items()}
            unit = new_unit(harness, label, routes, str(after))
            try:
                rt = conftest.read_tools(unit.discovery)
                reads = {}
                for fork in STORED_FORKS:
                    calls, unc = conftest.read_calls(rt, fork, read_values(unit, rt, fork))
                    out["unc"].setdefault(label, {})[fork] = unc
                    reads[fork] = [(c.path, *unit.call(unit.port, "GET", c.path, None)) for c in calls]
                out["reads"][label] = reads
            finally:
                harness.stop()
            now = {rel: p.read_bytes() for rel, p in files_under(root / STORE).items()}
            out["edited"][label] = (edited, now)
    finally:
        harness.stop()
    for label, unc in out["unc"].items():
        print(f"{label}: uncovered reads {unc!r}")
    return out


def edit(projects: Path) -> dict:
    """The twelve edits on one unit's copy; the located relative paths and the fixed fields."""
    plain = set(files_under(projects / "sk-e1"))
    paths, fixed = {}, {}
    for fork in ENTRY_FORKS:
        d = projects / fork
        for rel, p in files_under(d).items():
            parsed = json_lines(p.read_bytes())
            if parsed and all(isinstance(o, dict) and isinstance(o.get("id"), str) and ID.match(o["id"])
                              for o in parsed):
                paths[fork] = rel
                break
        else:
            raise AssertionError(f"{fork}: no entry file")
    for fork, lines in (("sk-cut2-a", 2), ("sk-cut2-b", 2), ("sk-cut1", 1)):
        new = [rel for rel in files_under(projects / fork) if rel not in plain]
        assert len(new) == 1, (fork, new)
        assert len(lines_of((projects / fork / new[0]).read_bytes())) == lines, fork
        paths[fork] = new[0]
    for fork in SHIP_FORKS:
        new = [rel for rel in files_under(projects / fork) if rel not in plain]
        assert len(new) == 2, (fork, new)
        logs = [rel for rel in new
                if any(isinstance(o, dict) and o.get("kind") == "rollback"
                       for o in json_lines((projects / fork / rel).read_bytes()) or [])]
        assert len(logs) == 1, (fork, logs)
        parsed = json_lines((projects / fork / logs[0]).read_bytes())
        assert len(parsed) == 2 and sum(o.get("kind") == "rollback" for o in parsed) == 1, (fork, parsed)
        paths[fork] = logs[0]

    def rewrite(fork: str, change) -> None:
        p = projects / fork / paths[fork]
        p.write_bytes(joined(change(lines_of(p.read_bytes()))))

    def first_object(fork: str, change) -> None:
        def go(pieces):
            obj = json.loads(pieces[0])
            change(obj)
            return [dumped(obj)] + pieces[1:]
        rewrite(fork, go)

    unknown_q = CALL_TABLE["ID_UNKNOWN_LAYER"][1].format(letter="Q")
    rewrite("sk-e1", lambda ps: [b"{"] + ps[1:])
    rewrite("sk-e2", lambda ps: [b"[]"] + ps[1:])
    first_object("sk-e3", lambda o: o.pop("id"))
    first_object("sk-e4", lambda o: o.__setitem__("id", "Q-1"))
    fixed["sk-e4"] = {"detail": unknown_q}
    first_object("sk-e5", lambda o: o.__setitem__("derives_from", "B-1"))
    fixed["sk-e5"] = {"field": "derives_from"}
    first_object("sk-e6", lambda o: o.__setitem__("derives_from", ["Q-1"]))
    fixed["sk-e6"] = {"field": "derives_from", "detail": unknown_q}
    l1 = lines_of((projects / "sk-e7" / paths["sk-e7"]).read_bytes())[0]
    rewrite("sk-e7", lambda ps: [ps[0], ps[0]] + ps[1:])
    fixed["sk-e7"] = {"id": json.loads(l1)["id"]}
    rewrite("sk-cut2-a", lambda ps: ps[:-1] + [b"{"])
    rewrite("sk-cut2-b", lambda ps: ps[1:])

    def no_write_set(pieces):
        obj = json.loads(pieces[0])
        unit = next((o for o in objects(obj) if {"key", "anchor", "entries"} <= set(o)), None)
        assert unit is not None, "sk-cut1: no unit object in the cut line"
        del unit["anchor"], unit["entries"]
        fixed["sk-cut1"] = {"key": unit["key"]}
        return [dumped(obj)]

    rewrite("sk-cut1", no_write_set)

    def drop_seq(rollback: bool):
        def go(pieces):
            out = []
            for piece in pieces:
                obj = json.loads(piece)
                if (obj.get("kind") == "rollback") == rollback:
                    obj.pop("seq", None)
                    piece = dumped(obj)
                out.append(piece)
            return out
        return go

    rewrite("sk-ship-a", drop_seq(False))
    rewrite("sk-ship-b", drop_seq(True))
    fixed["sk-ship-a"] = fixed["sk-ship-b"] = {"detail": "'seq'"}
    return {"paths": paths, "fixed": fixed}


@pytest.mark.parametrize("key", list(STORED_TABLE))
def test_corrupt_store_refusals_differential(stored, key):
    fork = FORK_OF[key]
    status, template = STORED_TABLE[key]
    fixed = stored["fixed"]["running"]["fixed"].get(fork, {})
    run, reb = stored["reads"]["running"][fork], stored["reads"]["rebuilt"][fork]
    wr, wb = stored["windows"]["running"], stored["windows"]["rebuilt"]
    assert [c[0] for c in run] == [c[0] for c in reb], (key, fork)
    # 1. some read meets the key on the running unit, byte for byte the same on the rebuilt unit
    meeting = [(r, b) for r, b in zip(run, reb) if r[1] == status and message(r[2]) is not None
               and pattern(template, fixed).match(message(r[2]))]
    assert meeting, f"{key}: no read of {fork} meets {template!r} with {fixed!r}: {[(c[0], c[1]) for c in run]}"
    assert any((r[1], r[2]) == (b[1], b[2]) for r, b in meeting), \
        f"{key}: no read of {fork} meeting it answers alike: " \
        + "; ".join(f"{r[0]}: running {r[1]} {r[2]!r} vs rebuilt {b[1]} {b[2]!r}" for r, b in meeting)
    # 2. every read of the fork answers alike under the clock rule
    for r, b in zip(run, reb):
        assert r[1] == b[1] and agree(r[2], b[2], wr, wb), f"{key}: {r[0]}: running {r[1]} {r[2]!r} vs {b[1]} {b[2]!r}"
    # 3. no corrupt file was rewritten or repaired
    for label in ("running", "rebuilt"):
        edited, now = stored["edited"][label]
        assert now == edited, f"{label}: the store changed: {sorted(k for k in set(now) | set(edited) if now.get(k) != edited.get(k))}"


# --- the invariant refusals (T-551) -------------------------------------------------------------

INVARIANT_RULES = {  # S-690's, mirrored: this process imports no mu_spec module but the codec's record_path
    "id_never_reused": "ENTRY_UNKNOWN_FIELDS",
    "amendment_append_only": "IDEMPOTENCY_CONFLICT",
    "slice_split_never_merge": "SLICE_EXISTS",
    "no_cross_slice_write": "SPLIT_NOT_MEMBERS",
    "slice_dependency_projected": "ENTRY_UNKNOWN_FIELDS",
}
INV_FORK = "inv-check"


def read_args(tool: dict, entry: str, slice_: str) -> dict:
    schema = tool.get("input_schema", {})
    props = schema.get("properties", {})
    args = {}
    for name in schema.get("required", []):
        kind = props.get(name, {}).get("type")
        kind = next((k for k in kind if k != "null"), None) if isinstance(kind, list) else kind
        if name == "project":
            args[name] = INV_FORK
        elif name == "layer":
            args[name] = "B"
        elif name == "slice":
            args[name] = slice_
        elif kind == "string":
            args[name] = entry if name.endswith("id") or name == "entry" else "x"
        elif kind in ("integer", "number"):
            args[name] = 1
        elif kind == "boolean":
            args[name] = False
        elif kind == "array":
            args[name] = []
        elif kind == "object":
            args[name] = {}
        else:
            args[name] = "x"
    return args


def every_read(unit: Unit, entry: str, slice_: str, record_file: Path) -> tuple:
    """Every GET tool once, path parameters filled and every other argument in the query string."""
    reads = []
    for name, tool in unit.tools.items():
        if tool["method"].upper() != "GET":
            continue
        args = read_args(tool, entry, slice_)
        params = re.findall(r"\{(\w+)\}", tool["path"])
        if any(p not in args for p in params):
            continue
        path = unit.fill(tool["path"], {p: str(args.pop(p)) for p in params})
        if args:
            path += "?" + urllib.parse.urlencode({k: query_text(v) for k, v in args.items()})
        reads.append((name, *unit.call(unit.port, "GET", path, None)))
    return tuple(reads), record_file.read_bytes()


CONTENT_READS = ("review_layer", "get_slice_context")


def listings(doc: object, slice_: str, entry: str) -> list[int]:
    """How many times entry is listed in each listing of slice_'s members the answer holds: a slice name
    mapped to its members, a slice object's member list, or a list of entry objects carrying their slice."""
    def count(items: list) -> int:
        return sum(1 for m in items if m == entry or (isinstance(m, dict) and m.get("id") == entry))

    found = []
    for o in objects(doc):
        if isinstance(o.get(slice_), list):
            found.append(count(o[slice_]))
        if slice_ in (o.get("slice"), o.get("name")):
            found += [count(v) for k, v in o.items() if k in ("members", "entries", "ids") and isinstance(v, list)]
    lists = [doc] if isinstance(doc, list) else []
    lists += [v for o in objects(doc) for v in o.values() if isinstance(v, list)]
    for items in lists:
        n = sum(1 for m in items if isinstance(m, dict) and m.get("id") == entry and m.get("slice") == slice_)
        if n:
            found.append(n)
    return found


def test_invariant_refusals_change_nothing_and_member_collapses(acceptance_inputs, tmp_path):
    from mu_spec.codec import record_path
    from startcheck.runner import STORE

    routes: dict = {}  # every call here is a tool call; no person-only action is sent
    root = tmp_path / "check"
    root.mkdir()
    harness = Harness(acceptance_inputs, root)
    seen: dict = {}
    try:
        # P, X and E, on the running unit
        unit = new_unit(harness, "running", routes)
        try:
            chosen = None
            for p in unit.projects():
                spine = decode(unit.ok("get_spine", {"project": p}))
                for x in dict.fromkeys(v for v in under(spine, "slice") if isinstance(v, str)):
                    status, raw = unit.send("get_slice_context", {"project": p, "slice": x})
                    listed = set(strings(decode(raw))) if status == 200 else set()
                    e = next((o["id"] for o in spine_entries(spine) if o.get("slice") == x and o["id"] in listed),
                             None)
                    if e is not None:
                        chosen = (p, x, e)
                        break
                if chosen:
                    break
        finally:
            harness.stop()
        assert chosen is not None, "no acceptance project holds a slice whose slice read lists an entry of it"
        P, X, E = chosen
        print(f"invariant check: project {P}, slice {X}, entry {E}")

        for label in ("running", "rebuilt"):
            w0 = time.time()
            unit = new_unit(harness, label, routes)
            try:
                record_file = record_path(root / STORE / "projects", INV_FORK)
                unit.fork(P, INV_FORK, "invariant check")
                if label == "running":
                    status, raw = unit.send("get_slice_context", {"project": INV_FORK, "slice": X})
                    assert status == 200 and E in set(strings(decode(raw))), \
                        f"the fork {INV_FORK} of {P}: the slice read of {X!r} does not list {E}: {status} {raw!r}"
                fx = fork_fixtures(unit, INV_FORK)
                req, i0 = fx["REQ"], fx["I0"]
                e0 = {"layer": "I", "title": "inv"}  # an 'initiate' request originates at intent only
                unit.ok("submit_amendment", {"project": INV_FORK, "in_response_to": req, "idempotency_key": "inv-key",
                                             "entries": [e0]})
                attempts = {
                    "id_never_reused": ("submit_amendment", {"project": INV_FORK, "in_response_to": req,
                                                             "entries": [{**e0, "id": "B-1"}]}),
                    "amendment_append_only": ("submit_amendment", {"project": INV_FORK, "in_response_to": req,
                                                                   "idempotency_key": "inv-key",
                                                                   "entries": [{**e0, "title": "inv other"}]}),
                    "slice_split_never_merge": ("split_slice", {"project": INV_FORK, "slice": X, "into": X,
                                                                "members": [E]}),
                    "no_cross_slice_write": ("split_slice", {"project": INV_FORK, "slice": X, "into": "inv-new",
                                                             "members": [i0]}),
                    "slice_dependency_projected": ("submit_amendment", {"project": INV_FORK, "in_response_to": req,
                                                                        "entries": [{**e0, "slice_depends_on": [X]}]}),
                }
                answers = {}
                for rule, (name, args) in attempts.items():
                    before = every_read(unit, E, X, record_file)
                    if label == "running" and not answers:
                        # the reads taking a layer or a slice reach their content, not an argument refusal
                        for read, status, raw in before[0]:
                            assert read not in CONTENT_READS or status == 200, \
                                f"running unit: {read} on {INV_FORK} (layer 'B', slice {X!r}) answered {status}: {raw!r}"
                    answers[rule] = unit.send(name, args)
                    after = every_read(unit, E, X, record_file)
                    changed = [(b[0], b[1], a[1], b[2][-300:], a[2][-300:]) for b, a in zip(before[0], after[0]) if b != a]
                    assert after == before, (f"{label}: {rule}: the refused attempt changed "
                                             f"{'the record and ' if after[1] != before[1] else ''}{changed!r}")
                # the repeated member: the call that adds E to X, the fork's slicing proposed again with E
                # listed a second time in X
                slicing: dict[str, list[str]] = {}
                for o in spine_entries(decode(unit.ok("get_spine", {"project": INV_FORK}))):
                    if isinstance(o.get("slice"), str) and not o.get("superseded_by"):
                        slicing.setdefault(o["slice"], []).append(o["id"])
                slicing[X] = slicing.get(X, []) + [E]
                repeat = [unit.send("submit_proposal", {"project": INV_FORK, "proposal": slicing, "note": "inv"})]
                reads_after = every_read(unit, E, X, record_file)[0]
                spine = decode(unit.ok("get_spine", {"project": INV_FORK}))
            finally:
                harness.stop()
            seen[label] = {"answers": answers, "repeat": repeat, "reads": reads_after, "spine": spine,
                           "window": (w0 - 1, time.time() + 1)}
    finally:
        harness.stop()

    run, reb = seen["running"], seen["rebuilt"]
    # 1. each attempt answers the refusal INVARIANT_RULES names, the same bytes on both units
    for rule, key in INVARIANT_RULES.items():
        status, template = CALL_TABLE[key]
        r, b = run["answers"][rule], reb["answers"][rule]
        assert r[0] == status and message(r[1]) is not None and pattern(template, {}).match(message(r[1])), (rule, r)
        assert b == r, f"{rule}: running {r!r} vs rebuilt {b!r}"
    # 2. the repeated member is admitted alike and listed once
    for r, b in zip(run["repeat"], reb["repeat"]):
        assert 200 <= r[0] < 300, f"the running unit refused the repeated member: {r!r}"
        assert b == r, f"repeated member: running {r!r} vs rebuilt {b!r}"
    for label, s in seen.items():
        holding = [o for o in spine_entries(s["spine"]) if o["id"] == E]
        assert len(holding) == 1 and holding[0].get("slice") == X, (label, holding)
        for name, status, raw in s["reads"]:
            counts = listings(decode(raw), X, E)
            assert all(n == 1 for n in counts), f"{label}: {name} lists {E} {counts!r} times in {X!r}: {raw!r}"
    assert [r[0] for r in run["reads"]] == [r[0] for r in reb["reads"]], \
        ([r[0] for r in run["reads"]], [r[0] for r in reb["reads"]])
    for (name, s_r, b_r), (_, s_b, b_b) in zip(run["reads"], reb["reads"]):
        assert s_r == s_b and agree(b_r, b_b, run["window"], reb["window"]), f"{name}: {s_r} {b_r!r} vs {s_b} {b_b!r}"
