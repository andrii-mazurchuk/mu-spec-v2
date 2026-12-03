"""The adapter from a write handler to a tool function in mu_spec.writes.bind (T-576).

write_call forms the WriteCall: a key only on a keyed tool and only as a non-empty text, dry_run only
where the tool takes it. project_tool builds a fresh handler per call and hands it to the project's
writer in call order; on an unknown project it runs the handler's checks with no state, so a check
placed before UNKNOWN_PROJECT wins, recasts a refusal for a dry run, and raises NoProjectStep when no
check refuses; a writer's OSError propagates. create, fork and inbox tools reach only their registry
job. The runtime is a stand-in offering only what the adapter reads, so any other read raises
AttributeError. Modules under test are imported inside the test, so a module not yet written fails
only the tests that need it.
"""

import types

import pytest


class RecordingWriter:
    """A project writer recording each submit as (call, handler) and answering its arrival number."""

    def __init__(self):
        self.calls = []

    def submit(self, call, handler):
        from mu_spec.writer import Outcome

        self.calls.append((call, handler))
        return Outcome(200, {"n": len(self.calls)})


class Registry:
    """A registry offering writer, create, fork and request; only project 'p' has a writer."""

    def __init__(self, writer):
        self._writer = writer
        self.asked = []
        self.jobs = []

    def writer(self, name):
        self.asked.append(name)
        return self._writer if name == "p" else None

    def _job(self, name, call, handler):
        from mu_spec.writer import Outcome

        self.jobs.append((name, call, handler))
        return Outcome(201, {"job": name})

    def create(self, call, handler):
        return self._job("create", call, handler)

    def fork(self, call, handler):
        return self._job("fork", call, handler)

    def request(self, call, handler):
        return self._job("request", call, handler)


def _world():
    """A fresh writer, registry, runtime stand-in and fixture handler classes H and H0."""
    from mu_spec.refusals import refuse
    from mu_spec.writer import Outcome

    made, seen, factories = [], [], []

    def ck(ctx):
        seen.append(ctx.project)
        if "idempotency_key" in ctx.args:
            key = ctx.args["idempotency_key"]
            if not isinstance(key, str) or not key:
                refuse("KEY_NOT_STRING")

    def cp(ctx):
        if ctx.state is None:
            refuse("UNKNOWN_PROJECT", project=ctx.project)

    class H:
        check_order = (("key", ck), ("project", cp))

        def __init__(self):
            made.append(self)

        def recast_dry(self, r):
            return Outcome(200, {"dry": r.refusal.name})

    class H0(H):
        check_order = (("key", ck),)

    rw = RecordingWriter()
    reg = Registry(rw)
    w = types.SimpleNamespace(
        RW=rw, REG=reg, rt=types.SimpleNamespace(registry=reg), H=H, H0=H0,
        made=made, seen=seen, factories=factories,
    )
    w.factory = lambda runtime: (factories.append(runtime), H())[1]
    return w


def _plain(outcome):
    return outcome.status, dict(outcome.body)


def test_write_call_and_project_tool():
    from mu_spec.refusals import CATALOGUE
    from mu_spec.writer import Outcome
    from mu_spec.writes.bind import NoProjectStep, project_tool, write_call

    kn = CATALOGUE["KEY_NOT_STRING"]
    up = CATALOGUE["UNKNOWN_PROJECT"]
    w = _world()

    # 1. the call's inputs, kept as given
    given = {"idempotency_key": "k", "actor": "a", "dry_run": True}
    c = write_call("submit_amendment", given, True)
    assert c.tool == "submit_amendment"
    assert c.key == "k"
    assert c.actor == "a"
    assert c.dry_run is True
    assert dict(c.args) == given

    # 2. a key only as non-empty text on a keyed tool; an actor only as text; dry_run only where taken
    assert write_call("submit_amendment", {"idempotency_key": ""}, True).key is None
    assert write_call("submit_amendment", {"idempotency_key": 3}, True).key is None
    assert write_call("submit_amendment", {"actor": 5}, True).actor is None
    assert write_call("create_project", {"idempotency_key": "k"}, False).key is None
    assert write_call("raise_issue", {"idempotency_key": "k"}, False).key == "k"
    assert write_call("submit_amendment", {"dry_run": True}, False).dry_run is False

    # 3. an existing project: a fresh handler per call, handed to its writer in call order
    f = project_tool("submit_amendment", w.factory, True)
    out1 = f(w.rt, {"project": "p", "actor": "a"})
    out2 = f(w.rt, {"project": "p", "actor": "b"})
    assert out1 == Outcome(200, {"n": 1})
    assert out2 == Outcome(200, {"n": 2})
    assert [call.actor for call, _h in w.RW.calls] == ["a", "b"]
    handlers = [h for _call, h in w.RW.calls]
    assert len(w.made) == 2
    assert handlers[0] is not handlers[1]
    assert all(isinstance(h, w.H) for h in handlers)
    assert set(map(id, handlers)) == set(map(id, w.made))
    assert w.factories == [w.rt, w.rt]
    assert w.seen == []  # with a writer the adapter runs no check itself

    # 4. an unknown project: the checks run with no state, the earlier check wins, dry runs recast
    w.made.clear()
    w.seen.clear()
    w.RW.calls.clear()
    assert _plain(f(w.rt, {"project": "zz", "idempotency_key": 3})) == (400, {"error": kn.template})
    assert _plain(f(w.rt, {"project": "zz", "idempotency_key": "k"})) == (
        404, {"error": up.template.format(project="zz")})
    assert _plain(f(w.rt, {"project": "zz", "dry_run": True})) == (200, {"dry": "UNKNOWN_PROJECT"})
    assert w.RW.calls == []

    # 5. a non-text project is never looked up and reaches the checks as None
    w.REG.asked.clear()
    out = f(w.rt, {"project": 5})
    assert w.REG.asked == []
    assert w.seen[-1] is None
    assert _plain(out) == (404, {"error": up.template.format(project=None)})

    # 6. an order with no UNKNOWN_PROJECT step that admits an unknown project
    g = project_tool("fx", lambda runtime: w.H0())
    with pytest.raises(NoProjectStep) as caught:
        g(w.rt, {"project": "zz"})
    assert caught.value.tool == "fx"

    # 7. a failed save propagates unchanged
    e = OSError("save")

    def failing_submit(call, handler):
        raise e

    w.RW.submit = failing_submit
    with pytest.raises(OSError) as raised:
        f(w.rt, {"project": "p"})
    assert raised.value is e


def test_registry_tools_route():
    from mu_spec.writer import Outcome
    from mu_spec.writes.bind import create_tool, fork_tool, inbox_tool

    w = _world()
    w.REG.jobs.clear()
    w.REG.asked.clear()

    # 8. each registry tool reaches only its registry job, never a project writer
    created = create_tool("create_project", w.factory)(w.rt, {"project": "n", "idempotency_key": "k"})
    forked = fork_tool("fork_project", w.factory)(w.rt, {"name": "n2"})
    requested = inbox_tool("post_request", w.factory)(w.rt, {"project": "p", "dry_run": True})
    assert created == Outcome(201, {"job": "create"})
    assert forked == Outcome(201, {"job": "fork"})
    assert requested == Outcome(201, {"job": "request"})
    assert [j[0] for j in w.REG.jobs] == ["create", "fork", "request"]
    jobs = {name: (call, handler) for name, call, handler in w.REG.jobs}
    assert jobs["create"][0].key is None
    assert jobs["request"][0].dry_run is False
    assert all(isinstance(handler, w.H) for _call, handler in jobs.values())
    assert w.REG.asked == []
    assert w.RW.calls == []
