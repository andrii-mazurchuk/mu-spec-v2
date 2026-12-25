"""Work-unit reads answer as the running unit's work-unit engine does, over stored state (T-847).

A differential test: neither unit is imported by this process. The harness is that of
test_corrupt_store_refusals_differential, imported from tests/acceptance/test_refusal_catalogue.py: the
inputs from S-655's acceptance_inputs fixture; each unit started alone by S-692's start through the
shared launch, the same healthy variant on both, over its own copy restored from the staged store, and
stopped on every path. Only tools are called, at the method and path GET /tools lists (a GET tool's
further arguments in the query string, a POST tool's as the JSON body); no person-only action is sent,
so nothing waits on a served dashboard projection. The whole sequence runs on the running unit, then,
the copy restored, on the rebuilt unit; the unit keys and entries each get_work_unit names come from
that unit's own get_units answer, and the module's spec entry from its own get_spine answer. Every
answer is compared call for call under the clock rule of test_replayed_store_equals_running_unit.
Modules under test are imported inside the test, so a module not yet written fails only the tests that
need it.
"""

import json
import re
import time
from pathlib import Path

from tests.acceptance.test_refusal_catalogue import (
    Harness,
    Unit,
    conftest_of,
    decode,
    strings,
    take,
)
from tests.acceptance.test_replay_identical import text_differs

ACTOR = "units-diff2"
FORK = "u2-f"
MODULE = "u2/m.py"
CUT_LOG_NAME = "units.jsonl"  # S-758's, mirrored: this process imports no mu_spec module
S_ID = re.compile(r"^S-\d+$")


class Recorder(Unit):
    """A started unit whose tool answers are kept in order, (label, project, status, body bytes), and
    whose actor is this test's wherever a tool declares one."""

    def __init__(self, call, fill, port: int):
        super().__init__(call, fill, port, {})
        self.answers: list[tuple[str, str, int, bytes]] = []
        params = [p for p in re.findall(r"\{(\w+)\}", self.tools["get_work_unit"]["path"]) if p != "project"]
        assert len(params) == 1, f"get_work_unit's path {self.tools['get_work_unit']['path']!r} names {params!r}"
        self.wu = params[0]

    def tool(self, name, /, **inputs: object) -> tuple[int, bytes]:
        # the tool name is positional-only, so inputs named 'name' or 'project' pass through
        args = dict(inputs)
        if "actor" in self.tools[name].get("input_schema", {}).get("properties", {}):
            args["actor"] = ACTOR
        status, raw = self.send(name, args)
        self.answers.append((name, str(inputs.get("project", "")), status, raw))
        return status, raw

    def reads(self, p: str) -> tuple[int, bytes]:
        """get_units, list_cuts, get_plan, then get_work_unit of every live unit's key and first entry."""
        units = self.tool("get_units", project=p)
        self.tool("list_cuts", project=p)
        self.tool("get_plan", project=p)
        for o in live_list(units):
            if not isinstance(o, dict) or not isinstance(o.get("key"), str):
                continue
            self.tool("get_work_unit", project=p, **{self.wu: o["key"]})
            entries = o.get("entries")
            if isinstance(entries, list) and entries:
                self.tool("get_work_unit", project=p, **{self.wu: entries[0]})
        return units


def live_list(answer: tuple[int, bytes]) -> list:
    """U['live']['units'], [] when absent."""
    doc = decode(answer[1])
    live = doc.get("live") if isinstance(doc, dict) else None
    units = live.get("units") if isinstance(live, dict) else None
    return units if isinstance(units, list) else []


def ok(answer: tuple[int, bytes]) -> bool:
    return 200 <= answer[0] < 300


def projects_of(raw: bytes) -> list[str]:
    doc = decode(raw)
    listed = [v for v in doc.values() if isinstance(v, list)] if isinstance(doc, dict) else [doc]
    assert len(listed) == 1 and isinstance(listed[0], list), f"list_projects holds no single listing: {raw!r}"
    return [p if isinstance(p, str) else p["name"] for p in listed[0]]


def cut_log_report(pristine: str, projects: list[str]) -> tuple[int, int]:
    """(acceptance projects holding a cut-log line, those whose last line names a member by key only, i.e.
    a member its own 'units' does not carry), read off the acceptance copy as it lies."""
    held = key_only = 0
    for p in projects:
        f = Path(pristine) / p / CUT_LOG_NAME
        pieces = [piece for piece in f.read_bytes().split(b"\n") if piece.strip()] if f.is_file() else []
        if not pieces:
            continue
        held += 1
        try:
            last = json.loads(pieces[-1])
        except ValueError:
            continue
        units = last.get("units") if isinstance(last, dict) else None
        members = last.get("members") if isinstance(last, dict) else None
        carried = set(units) if isinstance(units, dict) else set()
        if isinstance(members, list) and any(m not in carried for m in members if isinstance(m, str)):
            key_only += 1
    return held, key_only


def run_unit(harness: Harness, label: str, projects: list[str] | None) -> dict:
    """The sequence on one unit; projects is the running unit's list, None on the running unit itself."""
    out: dict = {}
    started = harness.start(label)
    w0 = harness.restored_at
    conftest = conftest_of(harness.inputs)
    try:
        unit = Recorder(conftest.call, conftest.fill, started.port)
        status, raw = unit.tool("list_projects")
        assert status == 200, f"{label}: list_projects answered {status}: {raw!r}"
        out["projects"] = projects if projects is not None else projects_of(raw)
        assert FORK not in out["projects"], f"{FORK!r} already in the acceptance store"
        out["units_of"] = {p: unit.reads(p) for p in out["projects"]}
        request = unit.tool("post_request", type="initiate", title="units diff2", project=FORK)
        assert ok(request), f"{label}: post_request answered {request[0]}: {request[1]!r}"
        rid = take(decode(request[1]), ("message_id", "msg-"))
        unit.tool("fork_project", project=min(out["projects"]), name=FORK, in_response_to=rid)
        unit.reads(FORK)
        spine = unit.tool("get_spine", project=FORK)
        s0 = next((s for s in strings(decode(spine[1])) if S_ID.match(s)), None)
        out["declared"] = unit.tool("declare_module", project=FORK, path=MODULE, implements=[s0])
        out["after"] = unit.reads(FORK)
    finally:
        harness.stop()
    out["window"] = (w0, time.time())
    out["answers"] = unit.answers
    return out


def test_unit_reads_match_running_unit(acceptance_inputs, tmp_path, record_property):
    root = tmp_path / "check"
    root.mkdir()
    harness = Harness(acceptance_inputs, root)
    runs = {}
    try:
        runs["running"] = run_unit(harness, "running", None)
        runs["rebuilt"] = run_unit(harness, "rebuilt", runs["running"]["projects"])
    finally:
        harness.stop()
    run, reb = runs["running"], runs["rebuilt"]

    # reported, never asserted: the acceptance copy's cut logs
    held, key_only = cut_log_report(acceptance_inputs.pristine_projects, run["projects"])
    record_property("cut_logs", held)
    record_property("key_only_last_lines", key_only)
    print(f"units diff2: {held} acceptance project(s) hold a cut log, {key_only} of them a last line naming "
          f"units by key only")

    # 2. preconditions on the running unit
    assert any(a[0] == 200 for a in run["units_of"].values()), "get_units answered 200 on no project"
    for label, project, status, raw in run["answers"]:
        if label == "get_units" and status == 200:
            doc = decode(raw)
            live = doc.get("live") if isinstance(doc, dict) else None
            assert isinstance(live, dict) and "units" in live, \
                f"get_units on {project!r}: 'live' is not an object holding 'units': {raw!r}"
    assert ok(run["declared"]), f"running unit: declare_module answered {run['declared'][0]}: {run['declared'][1]!r}"
    assert live_list(run["after"]) != [], f"no live unit on {FORK!r} after the declare_module"
    assert any(label == "get_work_unit" and status == 200 for label, _, status, _ in run["answers"]), \
        "no get_work_unit call answered 200"

    # 1. every answer agrees, call for call, in status and under the clock rule
    wr, wb = run["window"], reb["window"]
    for i, (a, b) in enumerate(zip(run["answers"], reb["answers"])):
        where = f"call {i}: {a[0]} on {a[1]!r}"
        assert b[:2] == a[:2], f"{where}: the rebuilt unit made {b[0]} on {b[1]!r}"
        assert b[2] == a[2], f"{where}: status {a[2]} (running) vs {b[2]} (rebuilt): {a[3]!r} {b[3]!r}"
        found = text_differs(a[3], b[3], wr, wb)
        assert found is None, f"{where}: first difference at {found}: {a[3]!r} vs {b[3]!r}"
    assert len(reb["answers"]) == len(run["answers"]), (len(run["answers"]), len(reb["answers"]))
