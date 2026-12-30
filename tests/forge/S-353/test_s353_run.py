"""S-353 (S-943): unitcheck.replay's run over scripted running and rebuilt units launched through the shared
launch: left-out lines, stored-state and ending projects, the no-project ending, the declaration gap and a
difference failing.

Each scripted unit is a ThreadingHTTPServer on the injected host and port. unitcheck.replay is imported inside
each test and fixture, so while it is absent these tests fail on their own.
"""

import inspect
import json
import time

import pytest
from s353_support import (
    IDS,
    W,
    action_path,
    amendment_text,
    clip,
    dumps,
    entries,
    path_of,
    pristine,
    standalone,
    stored_entries,
    stored_inputs_table,
    tool_spec,
    write_entries,
)

COUNTER = "scripted-counter.json"  # the scripted unit's own file in a project folder

# A scripted unit, configured by CONFIG: POST CONFIG["create"] makes the project its body names under
# CONFIG["create_input"]; POST /projects/<p>/fork makes the one named under CONFIG["fork_input"]; any other POST
# under /projects/<p>/ adds one to <p>'s count and any GET there reads it; any other path answers 404.
# CONFIG["tweak"] ("<method> <path>") changes one byte of that request's answer. Every request but GET /health is
# noted in CONFIG["requests"], after a {"start": true} line each process writes first.
UNIT_MAIN = r'''
import json, os, random, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CONFIG = %r
LOCK = threading.Lock()
NONCE = random.SystemRandom().randrange(1, 10 ** 12)


def root():
    return os.path.join(os.environ[CONFIG["state"]], CONFIG["projects"])


def present(project):
    return isinstance(project, str) and project != "" and os.path.isdir(os.path.join(root(), project))


def count(project):
    path = os.path.join(root(), project, CONFIG["counter"])
    if not os.path.exists(path):
        return 0
    with open(path, "rb") as f:
        return json.loads(f.read())["n"]


def keep(project, n):
    with open(os.path.join(root(), project, CONFIG["counter"]), "wb") as f:
        f.write(json.dumps({"n": n}).encode())


def made(name, n):
    if not isinstance(name, str) or not name:
        return 400, {"error": "no name"}
    if present(name):
        return 409, {"error": "exists"}
    os.makedirs(os.path.join(root(), name))
    keep(name, n)
    return 201, {"project": name, "n": n}


def answer(method, path, body):
    try:
        doc = json.loads(body) if body else {}
    except ValueError:
        doc = {}
    if not isinstance(doc, dict):
        doc = {}
    if method == "POST" and path == CONFIG["create"]:
        return made(doc.get(CONFIG["create_input"]), 0)
    parts = path.split("/")
    if len(parts) < 4 or parts[0] != "" or parts[1] != "projects":
        return 404, {"error": "no such route"}
    project, leaf = parts[2], "/".join(parts[3:])
    if not present(project):
        return 404, {"error": "no such project"}
    if method == "POST" and leaf == "fork":
        return made(doc.get(CONFIG["fork_input"]), count(project))
    if method == "POST":
        n = count(project) + 1
        keep(project, n)
        return 200, {"project": project, "n": n, "wrote": leaf}
    return 200, {"project": project, "n": count(project), "read": leaf}


def note(line):
    with LOCK:
        with open(CONFIG["requests"], "a") as f:
            f.write(json.dumps(line) + "\n")


class Handler(BaseHTTPRequestHandler):
    def _answer(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        path = self.path.split("?")[0]
        if self.command == "GET" and path == "/health":
            status, out = 200, b"{}"
        else:
            with LOCK:
                status, doc = answer(self.command, path, body)
            note({"method": self.command, "path": self.path, "body": body.decode("latin-1"), "status": status})
            if CONFIG["nonce"]:
                doc["nonce"] = NONCE
            out = json.dumps(doc, sort_keys=True).encode()
            if CONFIG["tweak"] == self.command + " " + path:
                out = out.replace(b'"n"', b'"m"', 1)
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _answer

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    note({"start": True})
    ThreadingHTTPServer((os.environ[CONFIG["host"]], int(os.environ[CONFIG["port"]])), Handler).serve_forever()
'''


def unit(base, name, label, requests, tweak=None):
    """A scratch install of UNIT_MAIN under base/name and its UnitCommand; like the running unit, it reads a
    create's project from body 'project' and a fork's from body 'name'."""
    from mu_spec.outside import ENV_NAMES, PROJECTS_SUBDIR
    from startcheck.runner import ENTRY_FILE, UnitCommand

    config = {"host": ENV_NAMES["host"], "port": ENV_NAMES["port"], "state": ENV_NAMES["state_dir"],
              "projects": PROJECTS_SUBDIR, "counter": COUNTER, "create": tool_spec("create_project").path,
              "create_input": "project", "fork_input": "name", "requests": str(requests), "nonce": False,
              "tweak": tweak}
    install = base / name
    start = install.joinpath(*ENTRY_FILE)
    start.parent.mkdir(parents=True)
    (start.parent / "__init__.py").write_text("")
    start.write_text(UNIT_MAIN % (config,))
    return UnitCommand(label=label, install_root=str(install))


def segments(requests):
    """The (method, path, body) of each request a scripted unit noted, one list per process, in order."""
    out = []
    for text in requests.read_text(encoding="utf-8").split("\n"):
        if not text:
            continue
        doc = json.loads(text)
        if doc.get("start"):
            out.append([])
        else:
            out[-1].append((doc["method"], doc["path"], doc["body"].encode("latin-1")))
    return out


def records():
    """The scratch store's log, positions 0..20."""
    import unitcheck.replay as replay

    CP = tool_spec("create_project").path
    cut_b = clip(amendment_text())
    dry = clip(dumps({replay.DRY_RESULT[0]: replay.DRY_RESULT[1], "created": [f"S-{i}" for i in range(400)]}))
    amend = path_of("submit_amendment", "a")
    pr = tool_spec("post_request").path
    return [
        ("a", CP, 201, {"project": "a"}, {"project": "a"}),                                        # 0
        ("a", path_of(W, "a"), 200, {"actor": "x", "pos": 1}, {}),                                 # 1
        ("a", amend, 200, cut_b, {"created": list(IDS)}),                                          # 2 completed
        ("a", amend, 409, cut_b, {"error": "conflict"}),                                           # 3 cut refused
        ("a", action_path("emit_tickets", "a"), 202, {}, {}),                                      # 4 ship
        ("a", action_path("rollback_tickets", "a"), 202, {}, {}),                                  # 5 ship
        ("a", path_of("auto_ship", "a"), 200, {}, {}),                                             # 6 ship
        ("a", path_of("fork_project", "a"), 201, {"name": "b"}, {"project": "b"}),                 # 7
        ("b", path_of(W, "b"), 200, {"actor": "x", "pos": 8}, {}),                                 # 8
        ("d", path_of(W, "d"), 200, {"actor": "x", "pos": 9}, {}),                                 # 9 stored state
        (None, "/no/such/route", 404, {}, {"error": "no such route"}),                             # 10 unrouted
        ("a", amend, 200, cut_b, dry),                                                             # 11 cut dry run
        ("a", amend, 200, {"dry_run": True, "in_response_to": "msg-1", "entries": [entries()[0]]},
         {replay.DRY_RESULT[0]: replay.DRY_RESULT[1], "created": ["S-20"]}),                       # 12 whole dry run
        ("a", amend, 200, cut_b, {"created": list(IDS),
                                  replay.REPLAYED_RESULT[0]: replay.REPLAYED_RESULT[1]}),          # 13 keyed repeat
        ("e", CP, 201, {"project": "e"}, {"project": "e"}),                                        # 14
        ("e", path_of(W, "e"), 200, {"actor": "x", "pos": 15}, {}),                                # 15
        ("e", path_of("submit_proposal", "e"), 200, clip(dumps({"note": "n" * 3000})), {}),        # 16 cannot
        (None, pr, 200, clip(dumps({"type": "comment", "title": "t" * 3000})), {"message_id": "msg-77"}),  # 17
        (None, pr, 200, {"type": "comment", "title": "t"}, {"message_id": "msg-78"}),             # 18
        (None, "/no/such/route2", 404, {}, {"error": "no such route"}),                            # 19
        ("b", path_of(W, "b"), 200, {"actor": "x", "pos": 20}, {}),                                # 20
    ]


def drive(base, tweak=None):
    """run over fresh scripted units and a fresh store of records(); what it gave and what the units saw."""
    import unitcheck.replay as replay
    from startcheck.ownenv import own_env
    from startcheck.runner import UnitCommand
    from unitcheck.runs import Call

    base.mkdir(parents=True, exist_ok=True)
    P = pristine(base / "P", ("a", "b", "d", "e"), records())
    write_entries(P / "projects", "a", stored_entries())
    check_root, work, prompts = base / "check", base / "work", base / "prompts"
    for d in (check_root, work, prompts):
        d.mkdir()
    requests = {"running": base / "running.jsonl", "rebuilt": base / "rebuilt.jsonl"}
    running = unit(base, "running-install", "running", requests["running"])
    rebuilt = unit(base, "rebuilt-install", "rebuilt", requests["rebuilt"], tweak=tweak)
    noted = []
    real_launch, real_stop = replay.launch, replay.stop

    def launching(*args, **kwargs):
        bound = inspect.signature(real_launch).bind(*args, **kwargs).arguments
        (cmd,) = [v for v in bound.values() if isinstance(v, UnitCommand)]
        noted.append(("launch", cmd.install_root, time.monotonic()))
        return real_launch(*args, **kwargs)

    def stopping(*args, **kwargs):
        out = real_stop(*args, **kwargs)
        noted.append(("stop", None, time.monotonic()))
        return out

    def read_calls(p):
        return (Call("tool", "get_units", "GET", path_of("get_units", p), None, p),)

    with pytest.MonkeyPatch.context() as m:
        m.setattr(replay, "STORED_INPUTS", stored_inputs_table(replay))
        m.setattr(replay, "launch", launching)
        m.setattr(replay, "stop", stopping)
        report, out = replay.run(running, rebuilt, str(check_root), str(P), str(prompts), own_env(),
                                 read_calls=read_calls, work=str(work))
        lines = replay.read_lines(str(P))
        body2 = replay.completion(str(P), lines, 2).body
    got = {k: segments(v) if v.exists() else [] for k, v in requests.items()}
    return {"report": report, "out": out, "lines": lines, "body2": body2, "noted": noted, "P": P,
            "replay_runs": {"r1": got["running"][0] if got["running"] else [],
                            "r2": got["running"][1] if len(got["running"]) > 1 else [],
                            "b": got["rebuilt"][0] if got["rebuilt"] else []}}


@pytest.fixture(scope="module")
def main_case(tmp_path_factory):
    return drive(tmp_path_factory.mktemp("s353-main"))


def sig(call, body=None):
    return call.method, call.path, call.body if body is None else body


def posts(segment):
    return sorted((m, p, b) for m, p, b in segment if m == "POST")


def test_report_tallies(main_case):
    """S-943#32 S-943#33 S-943#34 (left-out lines listed with their reasons, every reason a member)"""
    from unitcheck.replay import LEFT_OUT_REASONS, NO_PROJECT, ReplayTally

    report = main_case["report"]
    assert report.passed is True, report
    assert set(report.replayed) == {"a", "b", NO_PROJECT}, report.replayed
    assert report.replayed["a"] == ReplayTally(sent=4, completed=1, left_out=(
        (3, "cut_refused"), (4, "ship"), (5, "ship"), (6, "ship"), (11, "cut_dry_run"), (13, "cut_keyed_repeat"))), \
        report.replayed["a"]
    assert report.replayed["b"] == ReplayTally(sent=3, completed=0, left_out=()), report.replayed["b"]
    assert report.replayed[NO_PROJECT].sent == 1, report.replayed[NO_PROJECT]
    for tally in report.replayed.values():
        for pos, reason in tally.left_out:
            assert reason in LEFT_OUT_REASONS, (pos, reason)
    assert 10 in tuple(report.unrouted), report.unrouted


def test_sent_lines(main_case):
    """S-943#22 S-943#25 S-943#32 S-943#33 (left-out lines never sent; a whole dry run sent as recorded)"""
    lines, body2 = main_case["lines"], main_case["body2"]
    assert len(lines) == 21, lines
    assert body2 is not None
    want = sorted([sig(lines[0].call), sig(lines[1].call), sig(lines[2].call, body2), sig(lines[7].call),
                   sig(lines[8].call), sig(lines[10].call), sig(lines[12].call), sig(lines[20].call)])
    for label, sent in main_case["replay_runs"].items():
        assert posts(sent) == want, (label, posts(sent))


def test_dry_run_keeps_project_replayed(main_case):
    """S-943#22"""
    report = main_case["report"]
    assert "a" in report.replayed and "a" not in report.ending and "a" not in report.stored_state, report
    assert (11, "cut_dry_run") in report.replayed["a"].left_out


def test_uncompletable_to_stored_state(main_case):
    """S-943#30"""
    from unitcheck.replay import INCOMPLETE

    report = main_case["report"]
    assert INCOMPLETE == "history incomplete: compared at stored state only"
    assert dict(report.stored_state) == {"d": 1, "e": 3}, report.stored_state
    assert dict(report.ending) == {"e": 16}, report.ending
    assert "e" not in report.replayed
    assert report.passed is True and not report.failures, report.failures
    paths = {p for run in main_case["replay_runs"].values() for _, p, _ in run}
    assert path_of("submit_proposal", "e") not in paths and path_of(W, "e") not in paths


def test_no_project_ending(main_case):
    """S-943#31"""
    from unitcheck.replay import NO_PROJECT

    report, lines = main_case["report"], main_case["lines"]
    assert report.no_project_ending == 17, report.no_project_ending
    assert report.no_project_not_sent == 3, report.no_project_not_sent
    pr = tool_spec("post_request").path
    for label, sent in main_case["replay_runs"].items():
        paths = [p for _, p, _ in sent]
        assert pr not in paths and "/no/such/route2" not in paths, (label, paths)
        assert sig(lines[20].call) in sent, label
    assert report.passed is True, report
    out = main_case["out"]
    assert out is not None
    assert [h.name for h in out.histories] == ["a", "b", NO_PROJECT], out.histories
    from unitcheck.runs import confirm

    for h in out.histories:
        assert confirm(h) == (), (h.name, confirm(h))


def test_declaration_gap(main_case):
    """S-943#35"""
    from unitcheck.replay import DECLARATION_GAP_S

    events = main_case["noted"]
    launches = [i for i, (kind, _, _) in enumerate(events) if kind == "launch"]
    assert len(launches) >= 4, events
    stops = [i for i, (kind, _, _) in enumerate(events) if kind == "stop" and launches[0] < i < launches[1]]
    assert stops, events
    assert events[launches[1]][2] - events[stops[0]][2] >= DECLARATION_GAP_S, events


def test_difference_fails(tmp_path):
    """S-943#36"""
    case = drive(tmp_path / "tweak", tweak="POST " + path_of(W, "b"))
    report = case["report"]
    assert report.passed is False, report
    assert case["out"] is None
    assert any(standalone("b", str(f)) and standalone("8", str(f)) and (W in str(f) or path_of(W, "b") in str(f))
               for f in report.failures), report.failures
