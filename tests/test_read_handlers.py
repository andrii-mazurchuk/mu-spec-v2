"""mu_spec.reads: the read tools' table, the R-form refusal and the read handlers' reach (T-620).

READ_HANDLERS names the 25 read tools, none of them a write tool, each bound to a top-level def of
its own name in a module under mu_spec.reads; 23 are declared GET and score_slicing and audit_diff,
read-only all the same, are declared POST as the running unit declares them (S-632). UNITS_FIELDS
is get_units' key order. reason_outcome answers an R-form refusal with its extra fields and the
message under 'reason'. Every read handler answers an Outcome over a runtime whose registry,
assets, prompts and ship raise, get_units with exactly UNITS_FIELDS and no cut, list_issues from the
store-wide issue log, and writes no file. Modules under test are imported inside the test, so a
module not yet written fails only the tests that need it.
"""

import ast
import collections.abc
import dataclasses
import importlib
import importlib.util
import json
import pathlib
import re

import pytest

ACTOR = "rh"
PROJECT = "p"
READ_COUNT = 25
POST_READS = frozenset({"score_slicing", "audit_diff"})  # read-only tools the running unit declares POST
MESSAGE_ID = re.compile(r"^msg-\d+$")
ISSUE_ID = re.compile(r"^iss-\d+$")


class FakeGitHub:
    """A GitHubClient stand-in: every method call on it is recorded as a request, none is sent."""

    def __init__(self) -> None:
        self.requests = []

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)

        def request(*args, **kwargs):
            self.requests.append((name, args, kwargs))

        return request


class Boom:
    """A part no read handler may touch: any attribute read raises."""

    def __getattr__(self, name):
        raise AssertionError(f"a read handler read .{name} of a part it must never touch")


def plain(value: object) -> object:
    """value with every Mapping a dict and every tuple a list, recursively."""
    if isinstance(value, collections.abc.Mapping):
        return {k: plain(v) for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [plain(v) for v in value]
    return value


def strings(doc: object):
    """Every string value at any depth of doc, keys excluded, in order of appearance."""
    if isinstance(doc, str):
        yield doc
    elif isinstance(doc, dict):
        for v in doc.values():
            yield from strings(v)
    elif isinstance(doc, list):
        for v in doc:
            yield from strings(v)


def set_environment(monkeypatch, state: pathlib.Path) -> None:
    """HOLONIC_STATE_DIR and MU_SPEC_PORT given; MU_SPEC_ROOT and MU_SPEC_GITHUB_TOKEN unset."""
    monkeypatch.setenv("HOLONIC_STATE_DIR", str(state))
    monkeypatch.setenv("MU_SPEC_PORT", "9100")
    monkeypatch.delenv("MU_SPEC_ROOT", raising=False)
    monkeypatch.delenv("MU_SPEC_GITHUB_TOKEN", raising=False)


def must(rt, tool: str, args: dict) -> object:
    from mu_spec.tools.catalogue import dispatch

    o = dispatch(rt, tool, {**args, "actor": ACTOR})
    assert 200 <= o.status < 300, f"{tool} {args!r} refused: {o!r}"
    return plain(o.body)


def args_for(tool: str, i1: str) -> dict:
    """tool's required inputs, each filled by its declared type."""
    from mu_spec.tools.schemas import BY_NAME

    schema = BY_NAME[tool].input_schema
    properties = schema.get("properties", {})
    out: dict[str, object] = {}
    for name in schema.get("required", ()):
        kind = properties.get(name, {}).get("type")
        if name == "project":
            out[name] = PROJECT
        elif kind == "string" and (name.endswith("id") or name == "entry"):
            out[name] = i1
        elif kind == "string":
            out[name] = "x"
        elif kind in ("integer", "number"):
            out[name] = 1
        elif kind == "boolean":
            out[name] = False
        elif kind == "array":
            out[name] = []
        elif kind == "object":
            out[name] = {}
        else:
            out[name] = "x"
    return out


def snapshot(state: pathlib.Path) -> dict[str, bytes]:
    return {f.relative_to(state).as_posix(): f.read_bytes() for f in sorted(state.rglob("*")) if f.is_file()}


def top_level_defs(module: str) -> set[str]:
    spec = importlib.util.find_spec(module)
    assert spec is not None and spec.origin is not None, f"{module} is not importable"
    tree = ast.parse(pathlib.Path(spec.origin).read_text(encoding="utf-8"))
    return {node.name for node in tree.body if isinstance(node, ast.FunctionDef)}


def test_read_handlers_table_reach_and_reason(tmp_path, monkeypatch):
    from mu_spec.reads import READ_HANDLERS
    from mu_spec.reads.graph import get_spine, reason_outcome
    from mu_spec.reads.units import UNITS_FIELDS

    from mu_spec.refusals import CATALOGUE, Refused, refuse
    from mu_spec.registry import build_runtime
    from mu_spec.tools.schemas import BY_NAME, DECLS
    from mu_spec.writer import Outcome
    from mu_spec.writes import WRITE_TOOLS

    state = tmp_path / "state"
    state.mkdir()
    set_environment(monkeypatch, state)
    sentinel = object()
    rt = build_runtime(ship_builder=lambda client: sentinel, github=FakeGitHub())

    posted = must(rt, "post_request", {"type": "initiate", "title": "rh", "project": PROJECT})
    mid = next((s for s in strings(posted) if MESSAGE_ID.match(s)), None)
    assert mid is not None, f"post_request answer names no msg- id: {posted!r}"
    must(rt, "create_project", {"project": PROJECT, "in_response_to": mid})
    amended = must(rt, "submit_amendment", {"project": PROJECT, "in_response_to": mid,
                                            "entries": [{"layer": "I", "title": "one"}]})
    created = amended.get("created") if isinstance(amended, dict) else None
    assert isinstance(created, list) and len(created) == 1, f"the amendment created no one id: {amended!r}"
    i1 = created[0]
    raised = must(rt, "raise_issue", {"project": PROJECT, "target": i1, "kind": "additive", "claim": "rh"})
    iid = next((s for s in strings(raised) if ISSUE_ID.match(s)), None)
    assert iid is not None, f"raise_issue answer names no iss- id: {raised!r}"

    rt2 = dataclasses.replace(rt, registry=Boom(), assets=Boom(), prompts=Boom(), ship=Boom())

    # 1. the table: 25 read tools, none a write tool, each a top-level def of its own name under mu_spec.reads
    assert len(READ_HANDLERS) == READ_COUNT, sorted(READ_HANDLERS)
    assert not set(READ_HANDLERS) & set(WRITE_TOOLS), sorted(set(READ_HANDLERS) & set(WRITE_TOOLS))
    assert POST_READS <= set(READ_HANDLERS), sorted(POST_READS - set(READ_HANDLERS))
    names = {d.name for d in DECLS}
    for tool, (module, fn) in READ_HANDLERS.items():
        assert fn == tool, (tool, module, fn)
        assert tool in names, f"{tool} is no declared tool"
        expected = "POST" if tool in POST_READS else "GET"
        assert BY_NAME[tool].method == expected, (tool, BY_NAME[tool].method)
        assert module.startswith("mu_spec.reads."), (tool, module)
        assert tool in top_level_defs(module), f"{module} has no top-level def {tool}"
    assert sum(BY_NAME[tool].method == "GET" for tool in READ_HANDLERS) == READ_COUNT - len(POST_READS)
    assert UNITS_FIELDS == ("project", "cut", "drift", "live"), UNITS_FIELDS
    assert READ_HANDLERS["get_units"] == ("mu_spec.reads.units", "get_units"), READ_HANDLERS["get_units"]

    # 2. an R-form refusal: the extra fields and the message under 'reason', at its status
    with pytest.raises(Refused) as caught:
        refuse("PLAN_UNSOUND", extra={"project": PROJECT, "since": 0, "issued": False, "gates": {"g": 1}})
    o = reason_outcome(caught.value)
    assert o.status == CATALOGUE["PLAN_UNSOUND"].status == 409
    assert set(o.body) == {"project", "since", "issued", "gates", "reason"}, o.body
    assert o.body["reason"] == CATALOGUE["PLAN_UNSOUND"].template
    assert o.body["project"] == PROJECT
    assert o.body["issued"] is False
    assert plain(o.body["gates"]) == {"g": 1}

    # 3. every read answers an Outcome without the registry, assets, prompts or ship, writing nothing
    s0 = snapshot(state)
    answers = {}
    for tool, (module, fn) in READ_HANDLERS.items():
        out = getattr(importlib.import_module(module), fn)(rt2, args_for(tool, i1))
        assert isinstance(out, Outcome) and isinstance(out.status, int), (tool, out)
        answers[tool] = out
    for tool in ("get_spine", "get_entry", "list_issues", "get_units"):
        assert answers[tool].status == 200, (tool, answers[tool])
    units = answers["get_units"].body
    assert list(units) == list(UNITS_FIELDS), list(units)
    assert units["project"] == PROJECT, units["project"]
    assert units["cut"] is None and units["drift"] is None, (units["cut"], units["drift"])
    assert iid in json.dumps(plain(answers["list_issues"].body)), (
        f"{iid} is missing from list_issues: {plain(answers['list_issues'].body)!r}")
    out_u = get_spine(rt2, {"project": "zz"})
    assert isinstance(out_u, Outcome)
    assert (out_u.status, plain(out_u.body)) == (
        404, {"error": CATALOGUE["UNKNOWN_PROJECT"].template.format(project="zz")})
    assert snapshot(state) == s0
