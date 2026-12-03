"""Idempotency keys: the running unit's digest, the key log's last line wins, a replay answers its tool's
REPLAY_STATUS, a conflict names the stored line's kind, a refused call's key stays free, and keys live in
the key log (T-568).

A plain unit test of the rebuilt package in process: no acceptance input, no unit launched. Part 1
calls mu_spec.keys' pure functions; part 2 drives the tools through dispatch over a scratch state
directory. Modules under test are imported inside the test, so a module not yet written fails only
the tests that need it.
"""

import collections.abc
import hashlib
import json
import re

import pytest

ACTOR = "keys"
MESSAGE = re.compile(r"^msg-\d+$")
SENTINEL = object()
K1 = "kx-7f3a-one"
K2 = "kx-7f3a-two"
K3 = "kx-7f3a-three"
K_CREATE = "kx-7f3a-create"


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


def strings(doc: object):
    """Every string in a plain answer, keys included, in document order."""
    if isinstance(doc, str):
        yield doc
    elif isinstance(doc, dict):
        for k, v in doc.items():
            yield from strings(k)
            yield from strings(v)
    elif isinstance(doc, list):
        for v in doc:
            yield from strings(v)


def ref(kind: str, body: dict) -> str:
    return hashlib.sha256(json.dumps({"kind": kind, "body": body}, sort_keys=True, default=str)
                          .encode("utf-8")).hexdigest()


def test_digest_and_lookup():
    from mu_spec.codec import (
        ProjectRecord,
        decode_project_log,
        encode_key_line,
        thaw_value,
    )
    from mu_spec.keys import (
        DIGEST_DROPPED,
        KEY_LINE_FIELDS,
        KEYED_TOOLS,
        REPLAY_STATUS,
        KeyRecord,
        conflict_write,
        digest,
        find,
        key_line,
        lookup,
        replay_body,
    )
    from mu_spec.refusals import CATALOGUE, Refused

    b1 = {"project": "p", "target": "I-1", "kind": "additive", "claim": "c", "actor": "a",
          "idempotency_key": "k", "full": True}
    core = {"project": "p", "target": "I-1", "kind": "additive", "claim": "c"}
    b1r = dict(reversed(list(b1.items())))
    b2 = dict(b1, claim="c2")
    result1 = {"id": "iss-1", "n": 1}
    result2 = {"id": "iss-2", "n": 2}
    C = CATALOGUE["IDEMPOTENCY_CONFLICT"]

    # 1. the keyed tools, the dropped fields and each tool's replay status
    assert KEYED_TOOLS == ("submit_amendment", "raise_issue")
    assert DIGEST_DROPPED == ("idempotency_key", "actor", "full")
    assert dict(REPLAY_STATUS) == {"submit_amendment": 200, "raise_issue": 201}

    # 2. the digest: kind and body less the dropped fields, keys sorted
    assert digest("raise_issue", b1) == ref("issue", core)
    assert digest("submit_amendment", b1) == ref("amendment", core)
    assert digest("raise_issue", b1) != digest("submit_amendment", b1)
    assert list(b1r) != list(b1)
    assert digest("raise_issue", b1r) == digest("raise_issue", b1)
    assert digest("raise_issue", dict(b1, actor="other", full=False, idempotency_key="z")) == digest("raise_issue", b1)
    assert digest("raise_issue", dict(b1, dry_run=True)) != digest("raise_issue", b1)
    with pytest.raises(KeyError):
        digest("create_project", b1)

    # 3. the key line, fields in KEY_LINE_FIELDS order
    l1 = key_line("k", "raise_issue", b1, result1)
    assert list(l1) == list(KEY_LINE_FIELDS)
    assert list(l1.values()) == ["k", "issue", digest("raise_issue", b1), result1]
    l2 = key_line("k", "raise_issue", b2, result2)
    l0 = key_line("k0", "raise_issue", b1, result1)

    # 4. find keeps the last line for a key
    log = decode_project_log("loc", encode_key_line(l1) + encode_key_line(l0) + encode_key_line(l2))
    st = ProjectRecord.from_doc("p", {"name": "p"}, None, log)
    f = find(st, "k")
    assert f is not None
    assert f.key == "k"
    assert f.kind == "issue"
    assert f.digest == digest("raise_issue", b2)
    assert thaw_value(f.result) == result2
    assert find(st, "zz") is None
    bare = ProjectRecord.from_doc("p", {"name": "p"})
    assert bare.keys is None
    assert find(bare, "k") is None

    # 5. lookup: a replay, a fresh write, or the conflict
    assert lookup(st, "raise_issue", "k", b2) == f
    assert lookup(st, "raise_issue", "zz", b2) is None
    # the stored line's kind is 'issue', so both conflicts word 'issue', whichever tool is called
    for tool, args in (("raise_issue", b1), ("submit_amendment", b2)):
        with pytest.raises(Refused) as caught:
            lookup(st, tool, "k", args)
        r = caught.value
        assert r.refusal.name == "IDEMPOTENCY_CONFLICT", (tool, r.refusal.name)
        assert r.status == C.status
        assert r.message == C.template.format(key="k", project="p", write="issue"), (tool, r.message)

    # 6. conflict_write: the stored kind, the called tool's only when the line holds none
    d = digest("raise_issue", b1)
    assert conflict_write(KeyRecord("k", "amendment", d, {}), "raise_issue") == "amendment"
    assert conflict_write(KeyRecord("k", None, d, {}), "raise_issue") == "issue"
    assert conflict_write(KeyRecord("k", None, d, {}), "submit_amendment") == "amendment"

    # 7. replay_body: a new dict, the stored result untouched
    rb = replay_body(f)
    assert isinstance(rb, dict)
    assert rb["replayed"] is True
    assert {k: v for k, v in rb.items() if k != "replayed"} == result2
    rb["x"] = 1
    assert thaw_value(f.result) == result2
    assert "replayed" not in thaw_value(f.result)


def test_replay_conflict_and_refused_key_stays_free(tmp_path, monkeypatch):
    from mu_spec.tools.catalogue import dispatch

    from mu_spec.codec import KEY_LOG_NAME, record_path
    from mu_spec.keys import REPLAY_STATUS, find, replay_body
    from mu_spec.refusals import CATALOGUE
    from mu_spec.registry import build_runtime

    C = CATALOGUE["IDEMPOTENCY_CONFLICT"]

    monkeypatch.setenv("HOLONIC_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("MU_SPEC_PORT", "9100")
    monkeypatch.delenv("MU_SPEC_ROOT", raising=False)
    monkeypatch.delenv("MU_SPEC_GITHUB_TOKEN", raising=False)

    def runtime():
        return build_runtime(ship_builder=lambda client: SENTINEL, github=FakeGitHub())

    def ok(rt, tool, args):
        outcome = dispatch(rt, tool, args)
        assert 200 <= outcome.status < 300, f"{tool} {args!r} answered {outcome!r}"
        return outcome

    def request_id(rt, project):
        outcome = ok(rt, "post_request", {"type": "initiate", "title": ACTOR, "project": project, "actor": ACTOR})
        mids = list(dict.fromkeys(s for s in strings(plain(outcome.body)) if MESSAGE.match(s)))
        assert len(mids) == 1, f"post_request answers {mids!r}, not one message id: {outcome!r}"
        return mids[0]

    rt = runtime()
    mid = request_id(rt, "p")
    ok(rt, "create_project", {"project": "p", "in_response_to": mid, "actor": ACTOR})
    seeded = plain(ok(rt, "submit_amendment", {"project": "p", "in_response_to": mid, "actor": ACTOR,
                                               "entries": [{"layer": "I", "title": "one"}]}).body)
    assert len(seeded["created"]) == 1, seeded
    I1 = seeded["created"][0]

    M = record_path(rt.config.root, "p")
    KL = M.parent / KEY_LOG_NAME
    assert not KL.exists(), f"{KL} exists before any keyed call"

    A = {"project": "p", "in_response_to": mid, "actor": ACTOR,
         "entries": [{"layer": "B", "title": "b", "derives_from": [I1]}]}
    A2 = dict(A, entries=[dict(A["entries"][0], title="b2")])
    R = dict(A, entries=[dict(A["entries"][0], derives_from=["B-999999"])])
    Q = {"project": "p", "target": I1, "kind": "additive", "claim": ACTOR, "actor": ACTOR}

    def keyed(body, k):
        return dict(body, idempotency_key=k)

    def conflict(k, w):
        return (C.status, {"error": C.template.format(key=k, project="p", write=w)})

    def answer(outcome):
        return (outcome.status, plain(outcome.body))

    def nlines():
        return KL.read_bytes().count(b"\n") if KL.exists() else 0

    # 1. the first keyed call is admitted; its key goes to the key log, never the manifest
    a1 = dispatch(rt, "submit_amendment", keyed(A, K1))
    assert a1.status == 200, a1
    b1 = M.read_bytes()
    assert nlines() == 1
    assert K1.encode() not in b1, "the manifest holds the key"

    # 2. the same body replays the recorded answer at submit_amendment's status and writes nothing
    a2 = dispatch(rt, "submit_amendment", keyed(A, K1))
    assert a2.status == 200 == REPLAY_STATUS["submit_amendment"], a2
    recorded = find(rt.store.read("p"), K1)
    assert recorded is not None
    replayed = plain(a2.body)
    assert replayed == plain(replay_body(recorded))
    assert {k: v for k, v in replayed.items() if k != "replayed"} == plain(a1.body)
    assert M.read_bytes() == b1
    assert nlines() == 1

    # 3. another body under the same key is the conflict
    assert answer(dispatch(rt, "submit_amendment", keyed(A2, K1))) == conflict(K1, "amendment")
    assert M.read_bytes() == b1
    assert nlines() == 1

    # 4. a call refused by a graph rule records nothing under its key
    a4 = dispatch(rt, "submit_amendment", keyed(R, K2))
    assert not 200 <= a4.status < 300, a4
    assert M.read_bytes() == b1
    assert nlines() == 1

    # 5. the refused call's key is free: a corrected body is a fresh write
    a5 = dispatch(rt, "submit_amendment", keyed(A2, K2))
    assert a5.status == 200, a5
    fresh = plain(a5.body)
    assert "replayed" not in fresh, fresh
    assert len(fresh["created"]) == 1 and fresh["created"][0] not in plain(a1.body)["created"], fresh
    assert M.read_bytes() != b1
    assert nlines() == 2
    assert sum(K2.encode() in line for line in KL.read_bytes().split(b"\n")) == 1

    # 6. a keyed raise_issue is admitted at 201 and replays at 201
    q1 = dispatch(rt, "raise_issue", keyed(Q, K3))
    assert q1.status == 201, q1
    assert nlines() == 3
    b6 = M.read_bytes()
    q2 = dispatch(rt, "raise_issue", keyed(Q, K3))
    assert q2.status == 201 == REPLAY_STATUS["raise_issue"], q2
    issue_replayed = plain(q2.body)
    assert issue_replayed["replayed"] is True, issue_replayed
    assert {k: v for k, v in issue_replayed.items() if k != "replayed"} == plain(q1.body)
    assert M.read_bytes() == b6
    assert nlines() == 3

    # 7. a key resent on the other keyed tool: the conflict names the write the key belongs to
    assert answer(dispatch(rt, "raise_issue", keyed(Q, K1))) == conflict(K1, "amendment")
    assert answer(dispatch(rt, "submit_amendment", keyed(A, K3))) == conflict(K3, "issue")
    assert M.read_bytes() == b6
    assert nlines() == 3

    # 8. a fresh runtime over the same directory still replays, each at its tool's status
    rt2 = runtime()
    a8 = dispatch(rt2, "submit_amendment", keyed(A, K1))
    assert a8.status == 200, a8
    assert plain(a8.body) == replayed
    q8 = dispatch(rt2, "raise_issue", keyed(Q, K3))
    assert q8.status == 201, q8
    assert plain(q8.body) == issue_replayed
    assert M.read_bytes() == b6

    # 9. a key on another tool records nothing
    mid3 = request_id(rt2, "p3")
    ok(rt2, "create_project", {"project": "p3", "in_response_to": mid3, "actor": ACTOR,
                               "idempotency_key": K_CREATE})
    assert not (record_path(rt2.config.root, "p3").parent / KEY_LOG_NAME).exists(), "create_project recorded its key"
