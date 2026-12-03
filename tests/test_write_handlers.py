"""The write tools' handler table in mu_spec.writes and record_audit's own path (T-577).

WRITE_TOOLS names the 11 write tools, each with its declared bind kind and dry_run flag, each symbol a
top-level class or function of its module; every handler class is built per call from the runtime
with a check order of named steps; no module under mu_spec.writes reads ship, assets or prompts.
record_audit appends on its own path, never through a writer: its audit record, then its change-log
line, a failed change-log line still admitted. A plain unit test of the rebuilt package in process:
no acceptance input, no unit launched. Modules under test are imported inside each test, so a module
not yet written fails only the tests that need it.
"""

import ast
import collections.abc
import dataclasses
import importlib
import importlib.util
import pathlib
import re

SHIP = object()  # the sentinel Ship part: no write tool reaches it

ELEVEN = {
    "post_request", "resolve_request", "create_project", "fork_project", "submit_amendment", "split_slice",
    "submit_proposal", "raise_issue", "close_issue", "declare_module", "record_audit",
}
KIND_OF = {"post_request": "inbox", "resolve_request": "inbox", "create_project": "create",
           "fork_project": "fork", "record_audit": "own"}  # every other write tool binds as 'project'


class RecordingGitHub:
    """A GitHub client stand-in: every method call on it is recorded as a request, none is sent."""

    def __init__(self) -> None:
        self.requests = []

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)

        def request(*args, **kwargs):
            self.requests.append((name, args, kwargs))

        return request


class Boom:
    """A registry stand-in: reading any member of it fails the test."""

    def __getattr__(self, name):
        raise AssertionError(f"registry.{name} read on record_audit's own path")


def loads(src: str) -> set[str]:
    """The attr of every attribute read (ctx Load) in src."""
    return {n.attr for n in ast.walk(ast.parse(src)) if isinstance(n, ast.Attribute) and isinstance(n.ctx, ast.Load)}


def plain(x):
    """x with every Mapping turned into a dict and every tuple into a list, recursively."""
    if isinstance(x, collections.abc.Mapping):
        return {k: plain(v) for k, v in x.items()}
    if isinstance(x, (tuple, list)):
        return [plain(v) for v in x]
    return x


def strings(doc):
    if isinstance(doc, str):
        yield doc
    elif isinstance(doc, dict):
        for v in doc.values():
            yield from strings(v)
    elif isinstance(doc, list):
        for v in doc:
            yield from strings(v)


def one_match(body, pattern: str) -> str:
    found = sorted({s for s in strings(plain(body)) if re.fullmatch(pattern, s)})
    assert len(found) == 1, (pattern, body)
    return found[0]


def ok(outcome) -> None:
    assert 200 <= outcome.status < 300, outcome


def runtime(monkeypatch, tmp_path):
    from mu_spec.registry import build_runtime

    monkeypatch.setenv("HOLONIC_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("MU_SPEC_PORT", "9100")
    monkeypatch.delenv("MU_SPEC_ROOT", raising=False)
    monkeypatch.delenv("MU_SPEC_GITHUB_TOKEN", raising=False)
    return build_runtime(ship_builder=lambda client: SHIP, github=RecordingGitHub())


def top_level(module: str) -> list[ast.stmt]:
    origin = importlib.util.find_spec(module).origin
    return list(ast.parse(pathlib.Path(origin).read_text(encoding="utf-8")).body)


def test_write_tools_table_and_reach(monkeypatch, tmp_path):
    from mu_spec.tools.schemas import DECLS
    from mu_spec.writes import BIND_KINDS, WRITE_TOOLS

    # the helper reads loads, not stores
    assert "ship" in loads("def f(runtime):\n    return runtime.ship.marker")
    assert "ship" not in loads("self.ship = 1")

    # 1. the eleven write tools, each declared, and the five bind kinds
    assert set(WRITE_TOOLS) == ELEVEN
    declared = {d.name for d in DECLS}
    assert set(WRITE_TOOLS) <= declared, set(WRITE_TOOLS) - declared
    assert BIND_KINDS == ("project", "create", "fork", "inbox", "own")

    # 2. each tool's bind kind, dry_run only on submit_amendment, its symbol defined at the top level
    for t, (module, symbol, kind, _dry) in WRITE_TOOLS.items():
        assert kind in BIND_KINDS, (t, kind)
        assert kind == KIND_OF.get(t, "project"), (t, kind)
        wanted = ast.FunctionDef if kind == "own" else ast.ClassDef
        names = [n.name for n in top_level(module) if isinstance(n, wanted)]
        assert symbol in names, f"{t}: no top-level {wanted.__name__} {symbol} in {module}"
    assert [t for t, v in WRITE_TOOLS.items() if v[3]] == ["submit_amendment"]

    # 3. a fresh handler per construction, each with a check order of named steps
    rt = runtime(monkeypatch, tmp_path)
    for t, (module, symbol, kind, _dry) in WRITE_TOOLS.items():
        if kind == "own":
            continue
        Cls = getattr(importlib.import_module(module), symbol)
        h1 = Cls(rt)
        h2 = Cls(rt)
        assert h1 is not h2, t
        order = h1.check_order
        assert isinstance(order, tuple) and order, (t, order)
        for step in order:
            assert isinstance(step, tuple) and len(step) == 2, (t, step)
            assert isinstance(step[0], str) and callable(step[1]), (t, step)

    # 4. no module under mu_spec.writes reads ship, assets or prompts
    dirs = [pathlib.Path(d).resolve() for d in importlib.util.find_spec("mu_spec.writes").submodule_search_locations]
    sources = sorted(p.resolve() for d in dirs for p in d.rglob("*.py"))
    for module in {v[0] for v in WRITE_TOOLS.values()}:
        assert pathlib.Path(importlib.util.find_spec(module).origin).resolve() in sources, module
    for p in sources:
        read = loads(p.read_text(encoding="utf-8")) & {"ship", "assets", "prompts"}
        assert not read, f"{p} reads {sorted(read)}"


def test_record_audit_own_path(monkeypatch, tmp_path):
    from mu_spec.codec import MUTATION_KIND, record_path
    from mu_spec.refusals import CATALOGUE
    from mu_spec.store import Store
    from mu_spec.tools.catalogue import dispatch
    from mu_spec.tools.schemas import DECLS
    from mu_spec.writes import WRITE_TOOLS

    rt = runtime(monkeypatch, tmp_path)
    out = dispatch(rt, "post_request", {"type": "initiate", "title": "ra", "project": "p", "actor": "ra"})
    ok(out)
    mid = one_match(out.body, r"msg-\d+")
    ok(dispatch(rt, "create_project", {"project": "p", "in_response_to": mid, "actor": "ra"}))
    out = dispatch(rt, "submit_amendment", {"project": "p", "in_response_to": mid, "actor": "ra",
                                            "entries": [{"layer": "I", "title": "one"}]})
    ok(out)
    created = plain(out.body)["created"]
    assert len(created) == 1, out
    I1 = created[0]

    (decl,) = [d for d in DECLS if d.name == "record_audit"]
    takes_actor = "actor" in decl.input_schema.get("properties", {})

    def audit(run_id: str) -> dict:
        a = {"project": "p", "scope": [I1], "layer": "I", "outcome": "pass", "questions": ["own path?"],
             "auditor": "ra", "run_id": run_id}
        if takes_actor:
            a["actor"] = "ra"
        return a

    module, symbol, _kind, _dry = WRITE_TOOLS["record_audit"]
    record_audit = getattr(importlib.import_module(module), symbol)
    rt2 = dataclasses.replace(rt, registry=Boom())
    M = record_path(rt.config.root, "p")
    B = M.read_bytes()

    def new(k: int) -> list:
        return rt.store.read_log()[k:]

    # 5. the audit record, then its change-log line, the manifest untouched, no registry read
    k0 = len(rt.store.read_log())
    out = record_audit(rt2, audit("ra-1"))
    ok(out)
    assert [r.kind == MUTATION_KIND for r in new(k0)] == [False, True]
    assert M.read_bytes() == B

    # 6. a failed change-log line is dropped, the audit still admitted
    original = Store.append_log

    def failing_mutation(self, record):
        if record.kind == MUTATION_KIND:
            raise OSError("change-log line")
        return original(self, record)

    monkeypatch.setattr(Store, "append_log", failing_mutation)
    k1 = len(rt.store.read_log())
    out = record_audit(rt2, audit("ra-2"))
    ok(out)
    assert [r.kind == MUTATION_KIND for r in new(k1)] == [False]
    assert M.read_bytes() == B

    # 7. a refusal answered as an outcome, nothing recorded
    monkeypatch.setattr(Store, "append_log", original)
    k2 = len(rt.store.read_log())
    out = record_audit(rt2, dict(audit("ra-3"), outcome="nope"))
    assert out.status == 400, out
    assert plain(out.body) == {"error": CATALOGUE["AUDIT_OUTCOME_BAD"].template}
    assert len(rt.store.read_log()) == k2
