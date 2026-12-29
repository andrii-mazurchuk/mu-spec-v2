"""S-946: unitcheck.independence, the independence check, judged over scripted rebuilt units.

Each scripted unit is an install holding an empty mu_spec/__init__.py and its program in the start module
mu_spec/main.py under if __name__ == '__main__'. Its listener is an http.server.ThreadingHTTPServer on the
injected (numeric loopback) host and port; it keeps <state dir>/projects/<p>/record.json per project and
notes every request it answers, in a file outside the store, so what reached it is judged from the unit's
side. One check session (open_session) serves every check_history here. The module under test is imported
inside each test, so while it is absent only these tests fail.
"""

import json
import os
import re

import pytest

# A scripted unit, configured by CONFIG. POST /projects creates <p> (409 when the folder is present), GET
# /projects/<p>/units reads its record (404 when absent), a press of CONFIG["emit"] asks GitHub for
# /repos/o/r/issues and a GET of it answers {"running": false}. CONFIG["write"] answers by CONFIG["mode"]:
# 'quiet' 200; 'wait' first connects to 10.0.0.1:80 and reads until close, 10 s socket timeout, errors caught;
# 'lookup' 503 when getaddrinfo('dep.invalid', 80) fails, else 200; 'reverse' 200 with the results of
# gethostbyaddr('10.0.0.1') and getnameinfo(('10.0.0.1', 80), 0), errors caught. Anything else answers
# 200 {}. Every request is noted in CONFIG["requests"] before its answer is sent.
UNIT_MAIN = r'''
import http.client, json, os, socket, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CONFIG = %r
LOCK = threading.Lock()


def root():
    return os.path.join(os.environ[CONFIG["state"]], "projects")


def record(project):
    return os.path.join(root(), project, "record.json")


def outcome(fn):
    try:
        return repr(fn())
    except Exception as e:
        return type(e).__name__ + ": " + str(e)


def wait():
    try:
        out = socket.socket()
        out.settimeout(10)
        out.connect(("10.0.0.1", 80))
        out.sendall(b"ping")
        while out.recv(65536):
            pass
        out.close()
    except OSError:
        pass


def press():
    try:
        conn = http.client.HTTPSConnection(CONFIG["github"], 443, timeout=10)
        conn.request("GET", "/repos/o/r/issues?state=open&per_page=100&page=1")
        conn.getresponse().read()
        conn.close()
    except Exception:
        pass


def written():
    mode = CONFIG["mode"]
    if mode == "wait":
        wait()
    if mode == "lookup":
        try:
            socket.getaddrinfo("dep.invalid", 80)
        except OSError:
            return 503, b'{"error": "dependency unavailable"}'
    if mode == "reverse":
        found = {"gethostbyaddr": outcome(lambda: socket.gethostbyaddr("10.0.0.1")),
                 "getnameinfo": outcome(lambda: socket.getnameinfo(("10.0.0.1", 80), 0))}
        return 200, json.dumps(found, sort_keys=True).encode()
    return 200, b'{"ok": true}'


def answer(method, path, body):
    parts = path.split("/")
    if method == "POST" and path == "/projects":
        name = json.loads(body or b"{}")["project"]
        if os.path.exists(os.path.join(root(), name)):
            return 409, b'{"error": "exists"}'
        os.mkdir(os.path.join(root(), name))
        with open(record(name), "wb") as f:
            f.write(b'{"n": 0}')
        return 201, b'{"ok": true}'
    if path == CONFIG["emit"]:
        if method == "GET":
            return 200, b'{"running": false}'
        press()
        return 202, b'{"started": true}'
    if method == "POST" and path == CONFIG["write"]:
        return written()
    if method == "GET" and len(parts) == 4 and parts[1] == "projects" and parts[3] == "units":
        if not os.path.exists(record(parts[2])):
            return 404, b'{"error": "not found"}'
        with open(record(parts[2]), "rb") as f:
            return 200, f.read()
    return 200, b"{}"


class Handler(BaseHTTPRequestHandler):
    def _answer(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        status, out = answer(self.command, self.path.split("?")[0], body)
        with LOCK:
            with open(CONFIG["requests"], "a") as f:
                f.write(json.dumps({"method": self.command, "path": self.path, "status": status}) + "\n")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _answer

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    ThreadingHTTPServer((os.environ[CONFIG["host"]], int(os.environ[CONFIG["port"]])), Handler).serve_forever()
'''

ORDER = ["refusing", "absent", "hung"]


def filled(path, project):
    return "/" + re.sub(r"\{[^}]+\}", project, path).lstrip("/")


def tool_call(name, project, body=None):
    from mu_spec.declarations import TOOLS, find_tool
    from unitcheck.runs import Call

    (spec,) = [t for t in TOOLS if t.name == name]
    path = filled(spec.path, project)
    hit = find_tool(spec.method, path)
    assert hit is not None and hit[0].name == name, (name, path, hit)
    return Call("tool", name, spec.method, path, body, project)


def action_call(name, project, body=b"{}"):
    from mu_spec.declarations import ACTIONS, find_action
    from unitcheck.runs import Call

    (spec,) = [a for a in ACTIONS if a.name == name]
    path = filled(spec.path, project)
    hit = find_action(spec.method, path)
    assert hit is not None and hit[0].name == name, (name, path, hit)
    return Call("action", name, spec.method, path, body, project)


def script():
    from shipcheck.standin import Script

    return Script(issues=(), links=(), next_number=1, next_id=1, user={"login": "x"}, push=True,
                  refuse={}, unanswered=frozenset(), hold=None)


def noted(requests):
    """The requests a scripted unit noted, in order."""
    if not requests.exists():
        return []
    return [json.loads(line) for line in requests.read_text().splitlines() if line]


def store_with(base, *projects):
    """A start store holding projects/<p>/record.json, {"n": 0}, for each project named."""
    (base / "projects").mkdir(parents=True)
    for p in projects:
        (base / "projects" / p).mkdir()
        (base / "projects" / p / "record.json").write_bytes(b'{"n": 0}')
    return base


class World:
    """One check session, a scratch check root, prompts, a start store holding project p, and the
    three-call history h: the write (raise_issue on p), an emit_tickets press on p, and a read of p."""

    def __init__(self, base, session, own_env):
        self.base, self.session, self.own_env = base, session, own_env
        self.root = base / "check"
        self.root.mkdir()
        self.prompts = base / "prompts"
        self.prompts.mkdir()
        self.installs = base / "installs"
        self.installs.mkdir()
        self.start_store = store_with(base / "start-store", "p")
        self.write = tool_call("raise_issue", "p", b"{}")
        self.emit = action_call("emit_tickets", "p")
        self.read = tool_call("get_units", "p")
        from unitcheck.runs import ReplayHistory

        self.h = ReplayHistory("h", script(), (self.write, self.emit, self.read))

    def unit(self, name, mode="quiet"):
        """A scratch install of UNIT_MAIN as its start module mu_spec.main, its UnitCommand and its request log."""
        from mu_spec.outside import ENV_NAMES
        from shipcheck.standin import GITHUB_HOST
        from startcheck.runner import UnitCommand

        requests = self.base / f"{name}-requests.jsonl"
        config = {"host": ENV_NAMES["host"], "port": ENV_NAMES["port"], "state": ENV_NAMES["state_dir"],
                  "github": GITHUB_HOST, "requests": str(requests), "mode": mode, "write": self.write.path,
                  "emit": self.emit.path}
        package = self.installs / name / "mu_spec"
        package.mkdir(parents=True)
        (package / "__init__.py").write_text("")
        (package / "main.py").write_text(UNIT_MAIN % (config,))
        return UnitCommand(label="rebuilt", install_root=str(package.parent)), requests

    def check(self, history, cmd, store=None):
        from unitcheck.independence import check_history

        verdicts = check_history(history, cmd, str(self.root), str(store or self.start_store), str(self.prompts),
                                 self.own_env, self.session.standin, self.session.neighbour)
        assert len(verdicts) == 3, verdicts
        assert [v.condition for v in verdicts] == ORDER, verdicts
        assert all(v.history == history.name for v in verdicts), verdicts
        return {v.condition: v for v in verdicts}


@pytest.fixture(scope="module")
def session():
    from startcheck.ownenv import own_env
    from unitcheck.session import open_session

    s = open_session(own_env())
    try:
        yield s
    finally:
        s.neighbour.set("present")
        s.close()


@pytest.fixture
def world(tmp_path, session):
    from startcheck.ownenv import own_env

    return World(tmp_path, session, own_env())


def test_conditions_and_three_verdicts(world):
    """S-946#1: CONDITIONS has 4 members and check_history returns 3 verdicts (refusing, absent, hung)."""
    from unitcheck.neighbour import CONDITIONS

    assert len(CONDITIONS) == 4, CONDITIONS
    cmd, _ = world.unit("u1count")
    verdicts = world.check(world.h, cmd)   # asserts exactly 3, in ORDER, each naming the history
    assert set(verdicts) == set(CONDITIONS) - {"present"}


def test_not_driven_history(world, monkeypatch):
    """S-946#2: a history holding a call confirm rejects gives three verdicts with not_driven set,
    passed False, and no process started."""
    import subprocess

    from unitcheck.runs import Call, ReplayHistory, confirm

    rejected = ReplayHistory("rejected", script(), (Call("tool", "no_such_tool", "GET", "/x", None, "p"),
                                                    world.write))
    assert confirm(rejected) != ()
    cmd, requests = world.unit("refused")
    started = []

    class NoProcess:
        def __init__(self, *args, **kwargs):
            started.append(args)
            raise AssertionError(f"a process was started: {args!r}")

    import unitcheck.independence  # noqa: F401 -- imported before Popen is replaced

    monkeypatch.setattr(subprocess, "Popen", NoProcess)
    verdicts = world.check(rejected, cmd)
    monkeypatch.undo()
    assert started == [], started
    assert noted(requests) == [], noted(requests)
    assert list(world.root.iterdir()) == [], "nothing may be restored for a history that cannot be driven"
    for v in verdicts.values():
        assert v.not_driven != () and v.not_driven == confirm(rejected), v
        assert v.passed is False, v
        assert v.digests_ok is False, v
        assert (v.answer_faults, v.state_faults, v.late, v.outbound) == ((), (), (), ()), v


def test_contract_history_passes_confirm():
    """S-946#3: CONTRACT_HISTORY passes confirm."""
    from unitcheck.independence import CONTRACT_HISTORY
    from unitcheck.runs import confirm

    assert CONTRACT_HISTORY.name == "contract", CONTRACT_HISTORY.name
    assert confirm(CONTRACT_HISTORY) == (), confirm(CONTRACT_HISTORY)


def test_waiting_unit_is_late_under_hung(world):
    """S-946#4: a scripted unit that connects to a neighbour on a write and waits for an answer is late
    under 'hung'."""
    cmd, _ = world.unit("wait", "wait")
    verdicts = world.check(world.h, cmd)
    assert verdicts["hung"].late != (), verdicts["hung"]
    assert verdicts["hung"].passed is False, verdicts["hung"]


def test_lookup_503_differs_under_absent(world):
    """S-946#5: one that answers 503 when a lookup fails differs under 'absent'."""
    cmd, requests = world.unit("lookup", "lookup")
    verdicts = world.check(world.h, cmd)
    assert verdicts["absent"].answer_faults != (), verdicts["absent"]
    assert verdicts["absent"].passed is False, verdicts["absent"]
    statuses = [q["status"] for q in noted(requests) if q["method"] == "POST" and q["path"] == world.write.path]
    assert 503 in statuses, statuses   # the unit did answer 503 in a run: the fault is the answer's


def test_reverse_lookups_of_unbound_address(world):
    """S-946#6: one that calls gethostbyaddr('10.0.0.1') and getnameinfo(('10.0.0.1', 80), 0) on a write,
    an address it never bound, answers the same in two present runs and, under 'absent', is caught by both
    answer_faults and outbound."""
    from unitcheck.runs import RunSetting, unit_run

    cmd, _ = world.unit("reverse", "reverse")
    first, second = (unit_run(world.h, cmd, "rebuilt", RunSetting(label, condition="present", skip=frozenset({1})),
                              str(world.root), str(world.start_store), str(world.prompts), world.own_env,
                              world.session.standin, world.session.neighbour) for label in ("present", "present"))
    a = next(c for c in first.calls if c.index == 0)
    b = next(c for c in second.calls if c.index == 0)
    assert a.status == 200 and (a.status, a.body) == (b.status, b.body), (a, b)

    verdicts = world.check(world.h, cmd)
    assert verdicts["absent"].answer_faults != (), verdicts["absent"]
    assert verdicts["absent"].outbound != (), verdicts["absent"]


def test_quiet_unit_passes_all_three(world):
    """S-946#7: one whose listener is an http.server.ThreadingHTTPServer on the numeric loopback host and that
    never reaches out passes all three, its listener's own reverse lookup no fault."""
    cmd, _ = world.unit("quiet")
    verdicts = world.check(world.h, cmd)
    for v in verdicts.values():
        assert v.passed is True, v
        assert v.not_driven == () and v.digests_ok is True, v
        assert v.outbound == (), v


def test_contract_history_holds_every_start_check_call():
    """S-946#8: CONTRACT_HISTORY holds len(CALLS) calls, one Call(kind='contract') per CALLS member, in that
    order, body sent as CALLS sends it, under CONTRACT_SCRIPT."""
    from startcheck.judge import CALLS
    from unitcheck.independence import CONTRACT_HISTORY, CONTRACT_SCRIPT

    assert len(CONTRACT_HISTORY.calls) == len(CALLS), (CONTRACT_HISTORY.calls, CALLS)
    assert CONTRACT_HISTORY.script == CONTRACT_SCRIPT
    for call, (method, path, body) in zip(CONTRACT_HISTORY.calls, CALLS):
        assert call.kind == "contract", call
        assert (call.method, call.path, call.body) == (method, path, body), (call, (method, path, body))
        assert call.name == path, call


def test_emit_tickets_never_sent(world):
    """S-946#9: an emit_tickets call in a history is never sent."""
    from unitcheck.independence import EXCLUDED_ACTIONS

    assert EXCLUDED_ACTIONS == ("emit_tickets", "rollback_tickets")
    cmd, requests = world.unit("emit")
    world.check(world.h, cmd)
    seen = noted(requests)
    writes = [q for q in seen if q["method"] == world.write.method and q["path"] == world.write.path]
    assert len(writes) == 4, seen   # the history was driven, one run per condition
    presses = [q for q in seen if q["method"] == world.emit.method and q["path"].split("?")[0] == world.emit.path]
    assert presses == [], presses


def test_every_run_copies_start_store(world, tmp_path):
    """S-946#10: every run copies the start_store given, so a history whose first call creates its project is
    admitted under all four conditions."""
    from unitcheck.runs import ReplayHistory

    store = store_with(tmp_path / "given-store", "m")   # holds m, not q
    create = tool_call("create_project", "q", json.dumps({"project": "q"}).encode())
    history = ReplayHistory("create", script(), (create, tool_call("get_units", "m")))
    cmd, requests = world.unit("store")
    world.check(history, cmd, store=store)
    seen = noted(requests)
    creates = [q["status"] for q in seen if q["method"] == "POST" and q["path"] == "/projects"]
    reads = [q["status"] for q in seen if q["method"] == "GET" and q["path"] == "/projects/m/units"]
    assert creates == [201] * 4, seen
    assert reads == [200] * 4, seen
    assert not (store / "projects" / "q").exists(), "the start store given is copied, never written"
