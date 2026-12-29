"""S-945 check_history over scripted units launched through the shared interposed launch.

One check session serves every test in this module; each case gets its own installs and a scratch start
store. Each scripted unit's listener is a ThreadingHTTPServer on the injected host and port. The modules
under test are imported inside each test or fixture, so while they are absent only these tests fail.
"""

import inspect
import json
import os
import re

import pytest

# A scripted unit, configured by CONFIG. It keeps <store root>/projects/<p>/record.json per project and
# appends its records, one JSON line each, to CONFIG["log"]: opened per append, or with CONFIG["held"]
# opened once at the first append and kept open. CONFIG["routes"] maps "<method> <path>" to what the
# request does: 'create' makes the project its body names (409 when the folder is present), 'write'
# rewrites the named project's record, 'press' answers 202 and starts a run that records an end event
# with a fresh run id 0.3 s later, 'status' answers {"running": ...}; each admitted 'create', 'write' and
# 'press' appends CONFIG["records"][route] in order. The events tool (CONFIG["events"]) answers the
# project's records after since and the count of every record it holds for the project; the unit-wide
# read (CONFIG["wide"]) answers every record; anything else answers 200 {}. A failed append leaves a gap
# in the sequence numbers unless CONFIG["gap"] is false; the request then answers as healthy, unless
# CONFIG["on_fail"] is 'status500' (answers 500) or 'sleep' (answers after 6 s). With CONFIG["pending"],
# each failed line is kept there and written to the log by the next process that finds the log non-empty
# at start, that is after a restart within one run.
UNIT_MAIN = r'''
import json, os, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CONFIG = %r
LOCK = threading.Lock()
EMISSION = {"running": False}
SEQ = [0]
LOCAL = threading.local()
HELD = [None]


def root():
    return os.path.join(os.environ[CONFIG["state"]], "projects")


def record_file(project):
    return os.path.join(root(), project, "record.json")


def held():
    """Every whole record in the log, in order."""
    if not os.path.exists(CONFIG["log"]):
        return []
    with open(CONFIG["log"], "rb") as f:
        data = f.read()
    out = []
    for line in data.split(b"\n"):
        try:
            out.append(json.loads(line))
        except ValueError:
            pass
    return out


def write_line(line):
    if CONFIG["held"]:
        if HELD[0] is None:
            HELD[0] = open(CONFIG["log"], "ab", buffering=0)
        HELD[0].write(line)
        return
    with open(CONFIG["log"], "ab", buffering=0) as f:
        f.write(line)


def append(project, kind, facts):
    with LOCK:
        seq = SEQ[0] + 1
        line = json.dumps({"seq": seq, "at": time.time(), "project": project, "kind": kind, "refs": [],
                           "facts": facts}).encode() + b"\n"
        try:
            write_line(line)
        except OSError:
            LOCAL.failed = True
            if CONFIG["gap"]:
                SEQ[0] = seq
            if CONFIG["pending"]:
                with open(CONFIG["pending"], "ab") as f:
                    f.write(line)
            return
        SEQ[0] = seq


def recorded(route, project):
    for kind, tag in CONFIG["records"].get(route, ()):
        append(project, kind, {"tag": tag})


def emission(project):
    time.sleep(0.3)
    append(project, "tickets_emitted", {"run_id": os.urandom(6).hex()})
    with LOCK:
        EMISSION["running"] = False


def answer(method, path, query, body):
    route = method + " " + path
    what = CONFIG["routes"].get(route)
    parts = path.split("/")
    if what == "create":
        name = json.loads(body or b"{}")["project"]
        if os.path.exists(os.path.join(root(), name)):
            return 409, {"error": "exists"}
        os.mkdir(os.path.join(root(), name))
        with open(record_file(name), "wb") as f:
            f.write(json.dumps({"n": 0}).encode())
        recorded(route, name)
        return 201, {"ok": True}
    if what == "write":
        project = parts[2]
        with open(record_file(project), "rb") as f:
            n = json.loads(f.read())["n"]
        with open(record_file(project), "wb") as f:
            f.write(json.dumps({"n": n + 1}).encode())
        recorded(route, project)
        return 200, {"ok": True}
    if what == "press":
        with LOCK:
            EMISSION["running"] = True
        recorded(route, parts[2])
        threading.Thread(target=emission, args=(parts[2],), daemon=True).start()
        return 202, {"started": True}
    if what == "status":
        with LOCK:
            return 200, {"running": EMISSION["running"]}
    if method == "GET" and len(parts) > 2 and path == CONFIG["events"].format(project=parts[2]):
        since = 0
        for pair in query.split("&"):
            key, _, value = pair.partition("=")
            if key == "since" and value:
                since = int(value)
        mine = [r for r in held() if r.get("project") == parts[2]]
        return 200, {"count": len(mine), "events": [r for r in mine if r["seq"] > since]}
    if [method, path] == CONFIG["wide"]:
        return 200, {"events": held()}
    return 200, {}


class Handler(BaseHTTPRequestHandler):
    def _answer(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        path, _, query = self.path.partition("?")
        LOCAL.failed = False
        status, doc = answer(self.command, path, query, body)
        if LOCAL.failed and CONFIG["on_fail"] == "status500":
            status, doc = 500, {"error": "log"}
        if LOCAL.failed and CONFIG["on_fail"] == "sleep":
            time.sleep(6)
        out = json.dumps(doc).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _answer

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    found = held()
    SEQ[0] = max([r.get("seq", 0) for r in found] or [0])
    if CONFIG["pending"] and os.path.exists(CONFIG["pending"]):
        with open(CONFIG["pending"], "rb") as f:
            lines = f.read()
        os.remove(CONFIG["pending"])
        if found:
            with open(CONFIG["log"], "ab", buffering=0) as f:
                f.write(lines)
    ThreadingHTTPServer((os.environ[CONFIG["host"]], int(os.environ[CONFIG["port"]])), Handler).serve_forever()
'''


def unit(base, name, label, check_root, calls, records, on_fail="carry", gap=True, rewrite=False, held=False):
    """A scratch install of UNIT_MAIN under base/name, at its start module, serving calls; its UnitCommand."""
    from unitcheck.launch import followed_log
    from unitcheck.runs import EMISSION_PATH, EVENTS_PATH, UNIT_EVENTS

    from mu_spec.outside import ENV_NAMES
    from startcheck.runner import ENTRY_FILE, UnitCommand

    routes, by_route = {}, {}
    for c, what in calls:
        route = c.method + " " + c.path.split("?")[0]
        routes[route] = what
        by_route[route] = [list(r) for r in records.get(what, ())]
        if what == "press":
            routes["GET " + EMISSION_PATH.format(project=c.project)] = "status"
    install = base / name
    config = {"host": ENV_NAMES["host"], "port": ENV_NAMES["port"], "state": ENV_NAMES["state_dir"],
              "log": str(followed_log(str(check_root))), "routes": routes, "records": by_route,
              "events": EVENTS_PATH.split("?")[0], "wide": [UNIT_EVENTS[0], UNIT_EVENTS[1].split("?")[0]],
              "on_fail": on_fail, "gap": gap, "held": held,
              "pending": str(install / "pending.jsonl") if rewrite else None}
    start = install.joinpath(*ENTRY_FILE)
    start.parent.mkdir(parents=True)
    (start.parent / "__init__.py").write_text("")
    start.write_text(UNIT_MAIN % (config,))
    return UnitCommand(label=label, install_root=str(install))


def store_with(base, *projects):
    """A scratch start store holding projects/<p>/record.json, {"n": 0}, for each project named."""
    (base / "projects").mkdir(parents=True)
    for p in projects:
        (base / "projects" / p).mkdir()
        (base / "projects" / p / "record.json").write_bytes(json.dumps({"n": 0}).encode())
    return base


def script():
    from shipcheck.standin import Script

    return Script(issues=(), links=(), next_number=1, next_id=1, user={"login": "x"}, push=True,
                  refuse={}, unanswered=frozenset(), hold=None)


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


ONE = (("mutation", "m"),)
THREE = {"write": (("mutation", "a"), ("issue_raised", "b"), ("issue_raised", "c"))}


class Checker:
    """check_history over one session, with every launch and every unit_run (and its start_store) kept."""

    def __init__(self, tmp, session, launches, runs, stores):
        self.tmp, self.session, self.launches, self.runs, self.stores = tmp, session, launches, runs, stores
        self.root = tmp / "check"
        self.root.mkdir()
        self.prompts = tmp / "prompts"
        self.prompts.mkdir()
        self.own_env = dict(os.environ)
        self.count = 0

    def case(self, name, calls, start_store, records=None, **rebuilt_variant):
        """check_history of the calls on the plain unit (running) and its variant (rebuilt); verdicts by schedule."""
        from unitcheck.recording import SCHEDULES, check_history
        from unitcheck.runs import ReplayHistory

        records = records or {"create": ONE, "write": ONE, "press": ONE}
        self.count += 1
        base = self.tmp / f"installs-{self.count}"
        running = unit(base, "running", "running", self.root, calls, records)
        rebuilt = unit(base, "rebuilt", "rebuilt", self.root, calls, records, **rebuilt_variant)
        h = ReplayHistory(name, script(), tuple(c for c, _ in calls))
        del self.launches[:]
        del self.stores[:]
        verdicts = check_history(h, running, rebuilt, str(self.root), str(start_store), str(self.prompts),
                                 self.own_env, self.session.standin, self.session.neighbour)
        assert [v.schedule for v in verdicts] == list(SCHEDULES), verdicts
        assert all(v.history == name for v in verdicts), verdicts
        return {v.schedule: v for v in verdicts}


@pytest.fixture(scope="module")
def checker(tmp_path_factory):
    import unitcheck.recording
    import unitcheck.runs
    from unitcheck.session import open_session

    launches, runs, stores = [], {}, []
    real_launch = unitcheck.runs.launch
    real_unit_run = unitcheck.recording.unit_run
    signature = inspect.signature(real_unit_run)

    def launching(*args, **kwargs):
        launches.append(args)
        return real_launch(*args, **kwargs)

    def recording_run(*args, **kwargs):
        stores.append(signature.bind(*args, **kwargs).arguments["start_store"])
        r = real_unit_run(*args, **kwargs)
        runs[(r.history, r.unit, r.setting.label)] = r
        return r

    mp = pytest.MonkeyPatch()
    mp.setattr(unitcheck.runs, "launch", launching)
    mp.setattr(unitcheck.recording, "unit_run", recording_run)
    tmp = tmp_path_factory.mktemp("s945")
    session = open_session(dict(os.environ))
    try:
        yield Checker(tmp, session, launches, runs, stores)
    finally:
        try:
            session.neighbour.set("present")
            session.close()
        finally:
            mp.undo()


def write_call(project="p"):
    return (tool_call("raise_issue", project, b"{}"), "write")


def test_not_driven(checker, monkeypatch):
    """S-945#1: a history confirm rejects gives seven verdicts, not_driven set, passed False, no process."""
    import subprocess

    from unitcheck.runs import Call

    started = []
    real_popen = subprocess.Popen

    def popen(*args, **kwargs):
        started.append(args)
        return real_popen(*args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", popen)
    bad = ((Call("tool", "no_such_tool", "GET", "/x", None, "p"), "write"),)
    verdicts = checker.case("not-driven", bad, store_with(checker.tmp / "s-not-driven", "p"))
    assert len(verdicts) == 7
    assert checker.launches == [], checker.launches
    assert started == [], started
    for v in verdicts.values():
        assert v.not_driven != () and v.passed is False, v
        assert v.skipped is None, v
        assert v.digests_ok is False and v.all_ended is False, v
        for name in ("reporting", "answer_faults", "late", "state_faults", "truth_faults", "drop_faults",
                     "running_drop_faults", "outbound"):
            assert getattr(v, name) == (), (name, v)


def test_start_store_copied_every_run(checker):
    """S-945#13: every run copies the start_store given; a first call creating its project is admitted on all."""
    from unitcheck.recording import SCHEDULES

    store = store_with(checker.tmp / "s-start")   # q is absent: create_project admitted only on a fresh copy
    create = tool_call("create_project", "q", json.dumps({"project": "q"}).encode())
    calls = ((create, "create"), (tool_call("raise_issue", "q", b"{}"), "write"))
    verdicts = checker.case("start", calls, store)
    # Two recording calls skip the stretch: 2 healthy and 6 x 2 faulted runs, each a launch of its own.
    assert len(checker.launches) == 14, len(checker.launches)
    assert len(checker.stores) == 14, checker.stores
    assert all(os.path.normcase(str(s)) == os.path.normcase(str(store)) for s in checker.stores), checker.stores
    start_runs = [r for key, r in checker.runs.items() if key[0] == "start"]
    assert len(start_runs) == 14, sorted(k for k in checker.runs if k[0] == "start")
    for r in start_runs:
        status = r.calls[0].status
        assert status is not None and 200 <= status < 300, (r.unit, r.setting.label, r.calls[0])
    assert isinstance(verdicts["stretch"].skipped, str), verdicts["stretch"]
    assert all(verdicts[s].skipped is None for s in SCHEDULES if s != "stretch"), verdicts


def test_answer_500_on_failed_write(checker):
    """S-945#7: a rebuilt unit answering 500 when its log write fails fails answer_faults."""
    verdicts = checker.case("status500", (write_call(),), store_with(checker.tmp / "s-500", "p"),
                            on_fail="status500")
    v = verdicts["all_records"]
    assert v.answer_faults != (), v
    assert v.passed is False, v


def test_late_answer(checker):
    """S-945#8: a rebuilt unit answering after 6 s under 'every' is late."""
    from mu_spec.dash.settle import NODE_TIMEOUT_S

    assert NODE_TIMEOUT_S < 6
    verdicts = checker.case("sleep", (write_call(),), store_with(checker.tmp / "s-sleep", "p"), on_fail="sleep")
    v = verdicts["all_records"]
    assert v.late != (), v
    assert v.passed is False, v


@pytest.mark.parametrize("held", [False, True], ids=["per-append", "held-open"])
def test_dropped_line_rewritten_after_restart(checker, held):
    """S-945#9: writing the dropped line after the restart fails drop_faults, also when opening per append."""
    from unitcheck.recording import STRETCH_MIN_WRITES

    tag = "held" if held else "append"
    verdicts = checker.case(f"rewrite-{tag}", (write_call(),) * STRETCH_MIN_WRITES,
                            store_with(checker.tmp / f"s-rewrite-{tag}", "p"), rewrite=True, held=held)
    v = verdicts["stretch"]
    assert v.skipped is None, v
    assert v.drop_faults != (), v
    assert v.passed is False, v


def test_dropped_line_not_rewritten_no_drop_fault(checker):
    """S-945#9: control: the same stretch on a unit that never rewrites the dropped line has no drop fault."""
    from unitcheck.recording import STRETCH_MIN_WRITES

    verdicts = checker.case("norewrite", (write_call(),) * STRETCH_MIN_WRITES,
                            store_with(checker.tmp / "s-norewrite", "p"))
    v = verdicts["stretch"]
    assert v.skipped is None, v
    assert v.drop_faults == (), v


def test_ship_event_new_run_id_no_drop_fault(checker):
    """S-945#10: a Ship event in both runs with different run ids, never failed, gives no drop fault."""
    press = (action_call("emit_tickets", "p"), "press")
    # Call 0 makes the most records (3), so the kth schedules fault call 0 only; the press's end event
    # carries a fresh run id in every run and is never failed.
    verdicts = checker.case("ship", (write_call(), press), store_with(checker.tmp / "s-ship", "p"), records=THREE)
    for schedule in ("kth_first", "kth_middle", "kth_last"):
        assert verdicts[schedule].drop_faults == (), verdicts[schedule]
    ended = [r for key, r in checker.runs.items() if key[0] == "ship" and key[1] == "rebuilt"]
    emitted = [r for run in ended for r in run.records if b"tickets_emitted" in r.data]
    assert emitted, "the press's end event was never recorded"


def test_gapless_renumbering_truth_fault(checker):
    """S-945#11: numbering the next record without a gap where the running unit leaves one fails truth_faults."""
    verdicts = checker.case("nogap", (write_call(),), store_with(checker.tmp / "s-nogap", "p"), records=THREE,
                            gap=False)
    v = verdicts["kth_middle"]
    assert v.truth_faults != (), v
    assert v.passed is False, v


@pytest.fixture(scope="module")
def abc(checker):
    """Both units plain: call 0 and 1 make a, b and c in that order; call 2 asks the events count."""
    count_call = (tool_call("list_events", "p"), "count")
    return checker.case("abc", (write_call(), write_call(), count_call), store_with(checker.tmp / "s-abc", "p"),
                        records=THREE)


def test_kth_first_and_last_fail_their_record(checker, abc):
    """S-945#6: over a call making 3 records, kth_first fails its first and kth_last its third."""
    for schedule, tag in (("kth_first", "a"), ("kth_middle", "b"), ("kth_last", "c")):
        faulted = checker.runs[("abc", "rebuilt", schedule)]
        failed = [r for r in faulted.records if r.outcome == "failed"]
        assert [json.loads(r.data)["facts"]["tag"] for r in failed] == [tag], (schedule, failed)
        assert [r.call for r in failed] == [0], (schedule, failed)


def test_counting_answer_is_reporting(checker, abc):
    """S-945#12: an answer counting events that differs healthy vs faulted is reporting, not compared to the twin."""
    v = abc["all_records"]
    assert 2 in v.reporting, v
    # Calls 0 and 1 answer the same under the fault on the running unit: not reporting.
    assert 0 not in v.reporting and 1 not in v.reporting, v
    # The count differs from the rebuilt healthy twin's, yet no answer fault: never compared with it.
    healthy = checker.runs[("abc", "rebuilt", "healthy")]
    faulted = checker.runs[("abc", "rebuilt", "all_records")]
    assert healthy.calls[2].body != faulted.calls[2].body, (healthy.calls[2], faulted.calls[2])
    assert v.answer_faults == (), v
    assert v.passed is True, v
