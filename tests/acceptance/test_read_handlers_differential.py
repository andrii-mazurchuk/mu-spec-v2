"""Every GET tool discovery lists answers as on the running unit, on every acceptance project (T-619).

A differential test: neither unit is imported by this process. The inputs come from S-519's
acceptance_inputs fixture; each unit is started alone by S-491's start through the shared launch, on
a copy restored from the staged store, and reached only through S-519's call. The calls are formed on
the running unit, with path values taken from each project's own answers, then sent in order to each
unit in turn; the answers are compared call for call under the clock rule of
test_replayed_store_equals_running_unit (a read writes nothing, so in practice byte for byte), and
each unit's store must equal the restored copy after its reads. score_slicing and audit_diff,
declared POST, are not in this read set; test_post_reads_match_and_write_nothing compares them.
Modules under test are imported inside the test, so a module not yet written fails only the tests
that need it.
"""

import json
import time
from pathlib import Path

START_VARIANT = "hhhhhh"  # every value healthy, reached on HEALTHY_PORT
MAX_VALUES = 3
PRECONDITION_TOOLS = ("get_spine", "get_waves", "check_gates", "get_reconciliation", "list_issues", "get_units",
                      "list_modules", "list_cuts", "get_plan", "propose_slicing", "get_insights")
POST_READS = ("score_slicing", "audit_diff")  # declared POST, so never in the GET read set


def decode(raw: bytes) -> object:
    try:
        return json.loads(raw)
    except ValueError:
        return None


def keyed(doc: object, key: str):
    """Every string that is the value of a key named key, anywhere in a decoded answer, in document order."""
    if isinstance(doc, dict):
        for k, v in doc.items():
            if k == key and isinstance(v, str):
                yield v
            yield from keyed(v, key)
    elif isinstance(doc, list):
        for v in doc:
            yield from keyed(v, key)


def project_names(raw: bytes) -> list[str]:
    """The project names of a list_projects answer, in listed order."""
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


def first_offset(a: bytes, b: bytes) -> int:
    return next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))


# ---- the calls ----

def form_calls(call, fill, read_calls, rt, port: int) -> tuple[list, dict, list]:
    """K, as (project, call) in order; the running unit's project-only answers; the uncovered reads."""
    tool = next(t for t in rt if t.name == "list_projects")
    status, raw = call(port, "GET", fill(tool.path, {}), None)
    assert status == 200, f"list_projects answered {status}: {raw!r}"
    ap = project_names(raw)
    assert ap, "the running unit lists no project"
    wanted = list(dict.fromkeys(x for t in rt for x in t.params if x != "project"))
    project_only = [t for t in rt if t.params == ("project",)]
    k, answered, uncovered = [], {}, []
    for p in ap:
        docs = []
        for t in project_only:
            status, raw = call(port, "GET", fill(t.path, {"project": p}), None)
            answered[(p, t.name)] = status
            docs.append(decode(raw))
        values = {x: list(dict.fromkeys(v for d in docs for v in keyed(d, x)))[:MAX_VALUES] for x in wanted}
        calls, unc = read_calls(rt, p, values)
        uncovered.extend((p, name) for name in unc)
        k.extend((p, c) for c in calls)
    return k, answered, uncovered


def store_files(folder: Path) -> dict[str, bytes]:
    return {f.relative_to(folder).as_posix(): f.read_bytes() for f in sorted(folder.rglob("*")) if f.is_file()}


def test_every_read_matches_running_unit(request, tmp_path):
    # S-519's session fixture, looked up in the test after its conftest is imported: a conftest
    # not yet written then fails this test as a missing module, not its setup.
    from tests.acceptance.conftest import call, fill, read_calls, read_tools

    inputs = request.getfixturevalue("acceptance_inputs")

    from startcheck.ownenv import own_env
    from startcheck.runner import UnitCommand, restore, start, stop
    from unitcheck.session import open_session

    root = tmp_path / "check"
    root.mkdir()
    restored = store_files(Path(inputs.staged_store))
    env = own_env()
    session = open_session(env)
    installs = {"running": inputs.running_install, "rebuilt": inputs.rebuilt_install}

    runs = {}
    try:
        # arrange: the calls, formed on the running unit alone
        restore(str(root), inputs.staged_store, inputs.pristine_prompts)
        unit = start(UnitCommand("running", installs["running"]), START_VARIANT, str(root), env, session.launcher())
        try:
            assert unit.outcome == "listening" and unit.port is not None, ("running", unit.outcome, unit.stderr)
            status, raw = call(unit.port, "GET", "/tools", None)
            assert status == 200, f"GET /tools answered {status}: {raw!r}"
            rt = read_tools(decode(raw))
            k, project_only, uncovered = form_calls(call, fill, read_calls, rt, unit.port)
        finally:
            stop(unit)
        for p, name in uncovered:
            print(f"uncovered: {name} on project {p!r}")

        # act: every call of K in order on each unit, each started alone on a restored copy
        for label in ("running", "rebuilt"):
            restore(str(root), inputs.staged_store, inputs.pristine_prompts)
            w0 = time.time()
            unit = start(UnitCommand(label, installs[label]), START_VARIANT, str(root), env, session.launcher())
            try:
                assert unit.outcome == "listening" and unit.port is not None, (label, unit.outcome, unit.stderr)
                answers = [call(unit.port, "GET", c.path, dict(c.args) if c.args else None) for _, c in k]
                after = store_files(root / "store")
            finally:
                stop(unit)
            w1 = time.time()
            runs[label] = (answers, (w0, w1), after)
    finally:
        session.close()

    (run, wr, f_run), (reb, wb, f_reb) = runs["running"], runs["rebuilt"]

    # 2. every project-only and parameterless read was called; the named reads answered 200 somewhere
    names = {t.name for t in rt}
    missing = [n for n in PRECONDITION_TOOLS if n not in names]
    assert missing == [], f"the running unit's read set lacks {missing!r}"
    posted = [n for n in POST_READS if n in names]
    assert posted == [], f"the read set holds POST reads {posted!r}"
    called = {c.tool for _, c in k}
    never = [t.name for t in rt if t.params in ((), ("project",)) and t.name not in called]
    assert never == [], f"reads never called: {never!r}"
    for name in PRECONDITION_TOOLS:
        seen = [s for (_, c), (s, _) in zip(k, run) if c.tool == name]
        seen += [s for (_, t), s in project_only.items() if t == name]
        assert 200 in seen, f"{name} answered no 200 on any project on the running unit: {seen!r}"

    # 1. every call answers alike on both units
    assert len(reb) == len(run) == len(k), (len(run), len(reb), len(k))
    for (p, c), (s_run, b_run), (s_reb, b_reb) in zip(k, run, reb):
        assert s_reb == s_run, f"{c.tool} {c.path}: status {s_run} (running) vs {s_reb} (rebuilt)"
        found = text_differs(b_run, b_reb, wr, wb)
        assert found is None, (
            f"{c.tool} {c.path}: first differing byte at offset {first_offset(b_run, b_reb)} ({found})")

    # 3. on each unit, the reads left the restored store byte for byte
    for label, files in (("running", f_run), ("rebuilt", f_reb)):
        assert sorted(files) == sorted(restored), (
            f"{label}: paths on one side only: after {sorted(set(files) - set(restored))!r}, "
            f"restored {sorted(set(restored) - set(files))!r}")
        changed = [path for path in sorted(restored) if files[path] != restored[path]]
        assert changed == [], f"{label}: the reads changed {changed!r}"
