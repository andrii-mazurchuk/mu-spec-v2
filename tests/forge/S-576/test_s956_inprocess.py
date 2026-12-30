"""S-956 in process: the root lines each handler's Built names over the replay check's calls, and
record_audit's own path when the lifecycle log cannot be appended.

The rebuilt unit is composed in this process as its start module composes it (mu_spec.main's
UnitComposition, over a copy of the acceptance store taken from acceptance_inputs), and requests are put
through mu_spec.server.route, so the handlers run exactly as they do behind the listener. The replay
check's calls are unitcheck.replay's: the pristine copy's mutation records turned into calls, sent in its
order over its start store. Modules under test are imported inside the tests.
"""

import dataclasses
import datetime
import json
import re
import shutil
import time
from pathlib import Path

ACTOR = "s956"
S_ID = re.compile(r"^S-\d+$")
NOT_RECORDED = {"error": "the audit could not be recorded"}


def compose(state_dir: Path, prompts: str, monkeypatch, cwd: Path):
    """The rebuilt unit's composition over state_dir, and its Served."""
    from mu_spec.main import UnitComposition
    from mu_spec.outside import ENV_NAMES
    from mu_spec.server import Served

    for name in ENV_NAMES.values():
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(ENV_NAMES["state_dir"], str(state_dir))
    monkeypatch.setenv(ENV_NAMES["port"], "9100")
    monkeypatch.setenv(ENV_NAMES["prompts_dir"], prompts)
    monkeypatch.setenv(ENV_NAMES["git_sha"], "c0ffee0")
    cwd.mkdir(parents=True, exist_ok=True)
    monkeypatch.chdir(cwd)
    comp = UnitComposition()
    comp.configure()
    comp.assemble()
    return comp, Served(comp.runtime, comp.bound, comp.counts, comp.dash, comp.structure)


def tool_path(name: str, **params: str) -> str:
    from urllib.parse import quote

    from mu_spec.declarations import TOOLS

    (spec,) = [t for t in TOOLS if t.name == name]
    path = "/" + spec.path.lstrip("/")
    for k, v in params.items():
        path = path.replace("{" + k + "}", quote(v, safe=""))
    return path


class Caller:
    """Tools put through route on the composed unit: '{x}' from the inputs, the rest the JSON body."""

    def __init__(self, served):
        self.served = served

    def __call__(self, tool: str, /, **args):
        from mu_spec.declarations import TOOLS
        from mu_spec.server import route

        name = tool
        (spec,) = [t for t in TOOLS if t.name == name]
        params = {p: str(args[p]) for p in re.findall(r"\{(\w+)\}", spec.path)}
        rest = {k: v for k, v in args.items() if k not in params}
        if spec.method.upper() == "GET":
            reply = route(self.served, "GET", tool_path(name, **params), b"", time.time())
        else:
            reply = route(self.served, "POST", tool_path(name, **params), json.dumps(rest).encode(), time.time())
        try:
            return reply.status, json.loads(reply.body)
        except ValueError:
            return reply.status, None


def further_calls(call) -> None:
    """Calls reaching the build of every write tool outside ROOT_LINE_TOOLS, over the acceptance copy: a
    request posted and resolved, submit_proposal on a fresh project, declare_module and split_slice on a
    fork of the first acceptance project holding a slice."""
    _, d = call("post_request", type="initiate", title="s956 x", project="s956-x")
    mid = d["message_id"]
    _, d = call("post_request", type="comment", title="s956 c", project="s956-x")
    call("resolve_request", mid=d["message_id"], status="accepted", note="s956")
    call("create_project", project="s956-x", in_response_to=mid)
    _, d = call("submit_amendment", project="s956-x", in_response_to=mid,
                entries=[{"layer": "I", "title": "one"}, {"layer": "I", "title": "two"}])
    ones = d["created"]
    _, d = call("submit_amendment", project="s956-x", in_response_to=mid,
                entries=[{"layer": "B", "title": "a", "derives_from": [ones[0]]},
                         {"layer": "B", "title": "b", "derives_from": [ones[1]]}])
    call("submit_proposal", project="s956-x", proposal={"one": [d["created"][0]], "two": [d["created"][1]]})
    _, listed = call("list_projects")
    names = sorted(p if isinstance(p, str) else p["name"]
                   for p in next(v for v in listed.values() if isinstance(v, list)))
    for i, p in enumerate(n for n in names if not n.startswith("s956-")):
        _, d = call("post_request", type="initiate", title="s956 f", project=f"s956-f{i}")
        call("fork_project", project=p, name=f"s956-f{i}", in_response_to=d["message_id"])
        _, spine = call("get_spine", project=f"s956-f{i}")
        entries = [e for e in objects(spine) if isinstance(e.get("id"), str)]
        s0 = next((e["id"] for e in entries if S_ID.match(e["id"])), None)
        if s0 is not None:
            call("declare_module", project=f"s956-f{i}", path=f"s956/m{i}.py", implements=[s0])
        sliced = [e for e in entries if isinstance(e.get("slice"), str)]
        if sliced:
            call("split_slice", project=f"s956-f{i}", slice=sliced[0]["slice"], into="s956-new",
                 members=[sliced[-1]["id"]])
            return


def objects(doc: object):
    if isinstance(doc, dict):
        yield doc
        for v in doc.values():
            yield from objects(v)
    elif isinstance(doc, list):
        for v in doc:
            yield from objects(v)


def test_root_lines_only_for_root_line_tools(acceptance_inputs, replay_calls, tmp_path, monkeypatch):
    """S-956#4: a tool not in ROOT_LINE_TOOLS gives root_lines () on every replay-check call.

    Every handler class's build is watched while the replay check's calls run through the composed unit
    over a copy of its start store, followed by further calls that reach the build of post_request,
    resolve_request, submit_proposal, declare_module and split_slice (the replay check's calls may reach
    none on a small acceptance copy). Fails when an inbox handler, split_slice, submit_proposal or
    declare_module names store-root lines, and when a root-lines tool names a file ROOT_LINE_TOOLS does not
    give it.
    """
    import importlib

    from mu_spec.server import route
    from mu_spec.writes import ROOT_LINE_TOOLS, WRITE_TOOLS

    calls, pristine_start = replay_calls
    start = tmp_path / "start"
    shutil.copytree(pristine_start, start)

    seen: list[tuple[str, tuple]] = []
    for tool, (module, symbol, kind, _) in WRITE_TOOLS.items():
        if kind == "own":
            continue
        cls = getattr(importlib.import_module(module), symbol)
        original = cls.build

        def build(self, *a, _original=original, _tool=tool, **k):
            out = _original(self, *a, **k)
            built = out[1] if isinstance(out, tuple) else out
            seen.append((_tool, tuple(built.root_lines)))
            return out

        monkeypatch.setattr(cls, "build", build)

    _, served = compose(start, acceptance_inputs.pristine_prompts, monkeypatch, tmp_path / "cwd")
    for call in calls:
        route(served, call.method, call.path, call.body if call.body is not None else b"", time.time())
    further_calls(Caller(served))

    others = [(t, rl) for t, rl in seen if t not in ROOT_LINE_TOOLS]
    reached = {t for t, _ in others}
    need = {"post_request", "resolve_request", "submit_proposal", "declare_module"}
    assert need <= reached, f"no call reached the build of {sorted(need - reached)}; reached {sorted(reached)}"
    bad = [(t, rl) for t, rl in others if rl != ()]
    assert not bad, bad[:5]
    for t, rl in seen:
        if t in ROOT_LINE_TOOLS:
            files = [r.file for r in rl]
            assert set(files) <= set(ROOT_LINE_TOOLS[t]), (t, files)


class FaultStore:
    """The runtime's store, with append_log raising OSError for the records fail picks."""

    def __init__(self, inner, fail):
        self._inner, self._fail, self.kinds = inner, fail, []

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def append_log(self, record):
        self.kinds.append(record.kind)
        if self._fail(record):
            raise OSError("s956: the lifecycle log cannot be appended")
        return self._inner.append_log(record)


def spine_path(project: str) -> str:
    from mu_spec.declarations import TOOLS

    (spec,) = [t for t in TOOLS if t.name == "get_spine"]
    return "/" + spec.path.lstrip("/").replace("{project}", project)


def ids_under(doc: object) -> list[str]:
    out: list[str] = []
    if isinstance(doc, dict):
        for k, v in doc.items():
            if k == "id" and isinstance(v, str):
                out.append(v)
            out.extend(ids_under(v))
    elif isinstance(doc, list):
        for v in doc:
            out.extend(ids_under(v))
    return out


def audit_args(runtime, served) -> dict:
    """record_audit's inputs on the first acceptance project holding a spec entry: a passing audit of it."""
    from urllib.parse import quote

    from mu_spec.server import route
    from mu_spec.tools.schemas import BY_NAME

    for p in sorted(runtime.store.project_names()):
        reply = route(served, "GET", spine_path(quote(p, safe="")), b"", time.time())
        if reply.status != 200:
            continue
        s = next((x for x in ids_under(json.loads(reply.body)) if S_ID.match(x)), None)
        if s is None:
            continue
        args: dict = {"project": p, "scope": [s], "layer": "S", "outcome": "pass"}
        schema = getattr(BY_NAME["record_audit"], "input_schema", {}) or {}
        if "actor" in schema.get("properties", {}):
            args["actor"] = ACTOR
        return args
    raise AssertionError("no acceptance project holds a spec entry to audit")


def audited(acceptance_inputs, tmp_path, monkeypatch, label: str, fail):
    """record_audit on a fresh copy of the acceptance store, at a fixed clock, append_log faulted by fail."""
    from mu_spec.outside import FixedClock
    from mu_spec.writes.audit import record_audit

    state = tmp_path / label
    shutil.copytree(acceptance_inputs.staged_store, state)
    comp, served = compose(state, acceptance_inputs.pristine_prompts, monkeypatch, tmp_path / f"cwd-{label}")
    args = audit_args(comp.runtime, served)
    store = FaultStore(comp.runtime.store, fail)
    runtime = dataclasses.replace(
        comp.runtime, store=store, clock=FixedClock(datetime.datetime(2026, 12, 1, tzinfo=datetime.UTC)))
    return record_audit(runtime, args), store.kinds


def test_record_audit_not_recorded(acceptance_inputs, tmp_path, monkeypatch):
    """S-956#14: append_log raising OSError for the audit record of an otherwise admitted record_audit
    answers 400 {'error': 'the audit could not be recorded'}.

    Fails when the OSError escapes record_audit, when it is answered admitted, or with another status or
    text.
    """
    from mu_spec.codec import MUTATION_KIND

    ok, ok_kinds = audited(acceptance_inputs, tmp_path, monkeypatch, "ok", lambda r: False)
    assert 200 <= ok.status < 300, f"precondition: the unfaulted audit answered {ok.status} {dict(ok.body)!r}"
    assert len(ok_kinds) == 2 and ok_kinds[0] != MUTATION_KIND and ok_kinds[1] == MUTATION_KIND, ok_kinds
    out, kinds = audited(acceptance_inputs, tmp_path, monkeypatch, "audit",
                         lambda r: r.kind != MUTATION_KIND)
    assert out.status == 400, (out.status, dict(out.body))
    assert dict(out.body) == NOT_RECORDED, dict(out.body)
    assert kinds and kinds[0] != MUTATION_KIND, kinds


def test_record_audit_change_log_failure_still_admitted(acceptance_inputs, tmp_path, monkeypatch):
    """S-956#14: append_log raising only for the change-log line leaves the admitted answer as it is with
    nothing failing, at the same clock.

    Fails when the change-log failure escapes, is answered as a refusal, or alters the answer.
    """
    from mu_spec.codec import MUTATION_KIND, thaw_value

    ok, _ = audited(acceptance_inputs, tmp_path, monkeypatch, "ok", lambda r: False)
    assert 200 <= ok.status < 300, f"precondition: the unfaulted audit answered {ok.status} {dict(ok.body)!r}"
    out, kinds = audited(acceptance_inputs, tmp_path, monkeypatch, "changelog",
                         lambda r: r.kind == MUTATION_KIND)
    assert kinds == [kinds[0], MUTATION_KIND] and kinds[0] != MUTATION_KIND, kinds
    assert out.status == ok.status, (out.status, ok.status)
    assert json.dumps(thaw_value(out.body)) == json.dumps(thaw_value(ok.body)), (out.body, ok.body)
