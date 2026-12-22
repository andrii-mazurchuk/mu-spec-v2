"""Writer identifiers: distinct per write, never reissued after retirement, kept across a restart, and
predicted by a dry run (T-712).

A plain unit test of the rebuilt package in process: the tools are driven through dispatch over a
scratch state directory, no unit is launched. No field of the record's layout is read: every assertion
is made on the ids the unit answers with and on the record file's bytes as a whole. Modules under test
are imported inside the test, so a module not yet written fails only the tests that need it.
"""

import collections.abc

ACTOR = "ids"
SENTINEL = object()
X = "ids behaviour"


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


def plain(x: object) -> object:
    """x with every Mapping a dict and every tuple a list, recursively, key order kept."""
    if isinstance(x, collections.abc.Mapping):
        return {k: plain(v) for k, v in x.items()}
    if isinstance(x, (tuple, list)):
        return [plain(v) for v in x]
    return x


def test_ids_and_dry_run(tmp_path, monkeypatch):
    from mu_spec.codec import record_path
    from mu_spec.order import id_key
    from mu_spec.registry import build_runtime
    from mu_spec.tools.catalogue import dispatch

    monkeypatch.setenv("HOLONIC_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("MU_SPEC_PORT", "9100")
    monkeypatch.delenv("MU_SPEC_ROOT", raising=False)
    monkeypatch.delenv("MU_SPEC_GITHUB_TOKEN", raising=False)

    def runtime():
        return build_runtime(ship_builder=lambda client: SENTINEL, github=FakeGitHub())

    def ok(rt, tool, args):
        outcome = dispatch(rt, tool, args)
        assert 200 <= outcome.status < 300, f"{tool} {args!r} answered {outcome!r}"
        return plain(outcome.body)

    keys = [0]

    def amendment(title, derives_from, supersedes=None, dry_run=False):
        entry = {"layer": "B", "title": title, "body": "a behaviour deriving from the intent",
                 "derives_from": [derives_from]}
        if supersedes is not None:
            entry["supersedes"] = supersedes
        args = {"project": "p", "in_response_to": mid, "actor": ACTOR, "entries": [entry]}
        if dry_run:
            args["dry_run"] = True
        else:
            keys[0] += 1
            args["idempotency_key"] = f"ids-key-{keys[0]}"
        return args

    def created(rt, args):
        """The one id the admitted amendment created."""
        body = ok(rt, "submit_amendment", args)
        assert isinstance(body.get("created"), list) and len(body["created"]) == 1, body
        return body["created"][0]

    rt = runtime()
    posted = ok(rt, "post_request", {"type": "initiate", "title": "ids", "project": "p", "actor": ACTOR})
    mid = posted["message_id"]
    ok(rt, "create_project", {"project": "p", "in_response_to": mid, "actor": ACTOR})
    I = created(rt, {"project": "p", "in_response_to": mid, "actor": ACTOR, "idempotency_key": "ids-intent",
                     "entries": [{"layer": "I", "title": "ids intent", "body": "the intent the behaviours serve"}]})
    record = record_path(rt.config.root, "p")

    # 1. a dry run is admitted, predicts one id and leaves the record's bytes unchanged
    before = record.read_bytes()
    dry = dispatch(rt, "submit_amendment", amendment(X, I, dry_run=True))
    assert dry.status == 200, dry
    body = plain(dry.body)
    assert body.get("admitted") is True, body
    assert isinstance(body.get("created"), list) and len(body["created"]) == 1, body
    d1 = body["created"][0]
    assert record.read_bytes() == before

    # 2. the real call gets the predicted id
    c1 = created(rt, amendment(X, I))
    assert c1 == d1

    # 3. the next write gets the next number of the same prefix
    c2 = created(rt, amendment(X, I))
    assert c2 != c1
    assert id_key(c2)[0] == "B"
    assert id_key(c2)[1] == id_key(c1)[1] + 1

    # 4. retiring c2 frees no number: c4 exceeds every number handed out so far
    c3 = created(rt, amendment("ids successor", I, supersedes=c2))
    c4 = created(rt, amendment(X, I))
    assert all(id_key(c4)[1] > id_key(n)[1] for n in (c1, c2, c3)), (c1, c2, c3, c4)

    # 5. a fresh runtime over the same directory continues from the committed counter
    rt = runtime()
    c5 = created(rt, amendment(X, I))
    assert id_key(c5)[1] == id_key(c4)[1] + 1, (c4, c5)
