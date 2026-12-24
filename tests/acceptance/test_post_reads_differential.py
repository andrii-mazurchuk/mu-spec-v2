"""score_slicing and audit_diff, the two reads declared POST, answer as on the running unit and write
nothing but the request server's one change-log line per POST (T-810).

A differential test: neither unit is imported by this process. The inputs come from S-655's
acceptance_inputs fixture; each unit is started alone by S-692's start through the shared launch, on
its own copy restored from the staged store, and reached only through S-655's call at the method and
path GET /tools lists (a POST tool's further arguments as the JSON body, a GET tool's as the query
string). The proposals and touched paths are taken on the running unit from each project's own
answers; then each unit in turn answers them, its store's files snapshotted before and after.
Modules under test are imported inside the test, so a module not yet written fails only the tests
that need it.
"""

import json
import re
import sys
from pathlib import Path
from urllib.parse import urlencode

START_VARIANT = "hhhhhh"  # every value healthy, reached on HEALTHY_PORT
POST_READS = ("score_slicing", "audit_diff")
UNDECLARED = "none/declared.py"
MEMBER_ID = re.compile(r"^[IBAST]-\d+$")


def decode(raw: bytes) -> object:
    try:
        return json.loads(raw)
    except ValueError:
        return None


def listing(raw: bytes) -> list:
    doc = decode(raw)
    lists = [v for v in doc.values() if isinstance(v, list)] if isinstance(doc, dict) else [doc]
    assert len(lists) == 1 and isinstance(lists[0], list), f"the answer holds no single listing: {raw!r}"
    return lists[0]


def objects(doc: object):
    """Every JSON object in doc, depth first in document order, each before what it holds."""
    if isinstance(doc, dict):
        yield doc
        for v in doc.values():
            yield from objects(v)
    elif isinstance(doc, list):
        for v in doc:
            yield from objects(v)


def is_proposal(doc: dict) -> bool:
    """A non-empty object whose every value is a non-empty list of entry ids: slice name -> member ids."""
    return bool(doc) and all(
        isinstance(v, list) and v and all(isinstance(m, str) and MEMBER_ID.match(m) for m in v) for v in doc.values())


def proposal(*answers: bytes) -> dict | None:
    """The first proposal-shaped object across the answers, in order; None when none holds one."""
    return next((o for raw in answers for o in objects(decode(raw)) if is_proposal(o)), None)


def paths(doc: object):
    """Every string under a key named 'path', anywhere in a decoded answer, in document order."""
    if isinstance(doc, dict):
        for k, v in doc.items():
            if k == "path" and isinstance(v, str):
                yield v
            yield from paths(v)
    elif isinstance(doc, list):
        for v in doc:
            yield from paths(v)


def store_files(folder: Path) -> dict[str, bytes]:
    return {f.relative_to(folder).as_posix(): f.read_bytes() for f in sorted(folder.rglob("*")) if f.is_file()}


class Tools:
    """One unit's tools as GET /tools lists them: a POST tool's arguments as the JSON body, a GET
    tool's as the query string (list and object values as JSON text)."""

    def __init__(self, call, fill, port: int):
        self.call, self.fill, self.port = call, fill, port
        status, raw = call(port, "GET", "/tools", None)
        assert status == 200, f"GET /tools answered {status}: {raw!r}"
        self.tools = {t["name"]: t for t in decode(raw)["tools"]}

    def __call__(self, name: str, **args: object) -> tuple[int, bytes]:
        spec = self.tools[name]
        params = re.findall(r"\{(\w+)\}", spec["path"])
        path = self.fill(spec["path"], {p: str(args[p]) for p in params})
        rest = {k: v for k, v in args.items() if k not in params}
        method = spec["method"].upper()
        if method == "GET":
            query = {k: json.dumps(v) if isinstance(v, (list, dict)) else v for k, v in rest.items()}
            return self.call(self.port, method, path + ("?" + urlencode(query) if query else ""), None)
        return self.call(self.port, method, path, rest)


def test_post_reads_match_and_write_nothing(request, tmp_path):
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
    env = own_env()
    session = open_session(env)
    installs = {"running": inputs.running_install, "rebuilt": inputs.rebuilt_install}

    def started(label: str):
        restore(str(root), inputs.staged_store, inputs.pristine_prompts)
        unit = start(UnitCommand(label, installs[label]), START_VARIANT, str(root), env, session.launcher())
        if unit.outcome != "listening" or unit.port is None:
            stop(unit)
            raise AssertionError((label, unit.outcome, unit.stderr))
        return unit

    try:
        # arrange, on the running unit over its restored copy
        unit = started("running")
        try:
            tools = Tools(call, fill, unit.port)
            for name in POST_READS:
                assert name in tools.tools and tools.tools[name]["method"].upper() == "POST", (
                    f"{name} is not listed as POST: {tools.tools.get(name)!r}")
            status, raw = tools("list_projects")
            assert status == 200, f"list_projects answered {status}: {raw!r}"
            ap = [p if isinstance(p, str) else p["name"] for p in listing(raw)]
            props, touched = {}, {}
            for p in ap:
                props[p] = proposal(tools("get_proposal", project=p)[1], tools("propose_slicing", project=p)[1])
                touched[p] = [*dict.fromkeys(paths(decode(tools("list_modules", project=p)[1]))), UNDECLARED]
        finally:
            stop(unit)
        for p in ap:
            if props[p] is None:
                print(f"no proposal on project {p!r}: score_slicing not sent")
        assert any(props[p] is not None for p in ap), f"no project's answers hold a proposal: {ap!r}"
        assert any(len(touched[p]) > 1 for p in ap), f"no project declares a module path: {ap!r}"

        # act, per unit over its own restored copy
        seen = {}
        for label in ("running", "rebuilt"):
            unit = started(label)
            try:
                tools = Tools(call, fill, unit.port)
                s0 = store_files(root / STORE)
                answers = []
                for p in ap:
                    if props[p] is not None:
                        answers.append(("score_slicing", p, tools("score_slicing", project=p, proposal=props[p])))
                    answers.append(("audit_diff", p, tools("audit_diff", project=p, touched=touched[p])))
                s1 = store_files(root / STORE)
            finally:
                stop(unit)
            seen[label] = (answers, s0, s1)
    finally:
        session.close()

    (run, r0, r1), (reb, b0, b1) = seen["running"], seen["rebuilt"]

    # 1. the same status and the same body bytes on both units
    assert len(reb) == len(run)
    for (tool, p, (s_run, b_run)), (_, _, (s_reb, b_reb)) in zip(run, reb):
        assert (s_reb, b_reb) == (s_run, b_run), (
            f"{tool} on {p}: {s_run} {b_run!r} (running) vs {s_reb} {b_reb!r} (rebuilt)")

    # 2. on each unit the reads wrote nothing but one change-log line per POST sent, in one file
    # directly under the projects folder
    for label, answers, s0, s1 in (("running", run, r0, r1), ("rebuilt", reb, b0, b1)):
        n_u = len(answers)
        gone = sorted(set(s0) - set(s1))
        assert gone == [], f"{label}: the reads removed {gone!r}"
        changed = [path for path in sorted(s1) if s1[path] != s0.get(path)]
        assert len(changed) == 1, f"{label}: {len(changed)} files changed, not the one log: {changed!r}"
        lg = changed[0]
        assert re.fullmatch(re.escape(conftest.STAGED_PROJECTS) + r"/[^/]+", lg), f"{label}: {lg!r} is not directly under the projects folder"
        before = s0.get(lg, b"")
        after = s1[lg]
        assert after.startswith(before), f"{label}: {lg} was rewritten, not appended to"
        grown = after[len(before):]
        assert before == b"" or before.endswith(b"\n"), f"{label}: {lg} held a partial line before the calls"
        assert grown.endswith(b"\n"), f"{label}: {lg} grew by a partial line: {grown!r}"
        lines = grown.split(b"\n")[:-1]
        assert len(lines) == n_u, f"{label}: {lg} grew by {len(lines)} lines for {n_u} POST calls: {grown!r}"
        for line in lines:
            doc = decode(line)
            assert isinstance(doc, dict) and doc.get("kind") == "mutation", (
                f"{label}: {lg} grew by a line that is no mutation record: {line!r}")

    # 3. on the running unit each POST read answered 200 on some project
    for name in POST_READS:
        statuses = [s for tool, _, (s, _) in run if tool == name]
        assert 200 in statuses, f"{name} answered no 200 on the running unit: {statuses!r}"
