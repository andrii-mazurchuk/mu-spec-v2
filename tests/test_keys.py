"""Idempotency keys: the running unit's digest, the key log's last line wins, and a keyed write replays,
is 409 on another body, keeps a refused call's key free and lives in the key log (T-552).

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
    from mu_spec.keys import (
        DIGEST_DROPPED,
        KEY_LINE_FIELDS,
        KEYED_TOOLS,
        digest,
        find,
        key_line,
        lookup,
        replay_body,
    )

    from mu_spec.codec import (
        ProjectRecord,
        decode_project_log,
        encode_key_line,
        thaw_value,
    )
    from mu_spec.refusals import CATALOGUE, Refused

    b1 = {"project": "p", "target": "I-1", "kind": "additive", "claim": "c", "actor": "a",
          "idempotency_key": "k", "full": True}
    core = {"project": "p", "target": "I-1", "kind": "additive", "claim": "c"}
    b1r = dict(reversed(list(b1.items())))
    b2 = dict(b1, claim="c2")
    result1 = {"id": "iss-1", "n": 1}
    result2 = {"id": "iss-2", "n": 2}

    # 1. the keyed tools and the dropped fields
    assert KEYED_TOOLS == ("submit_amendment", "raise_issue")
    assert DIGEST_DROPPED == ("idempotency_key", "actor", "full")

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
    conflict = CATALOGUE["IDEMPOTENCY_CONFLICT"]
    for tool, write, args in (("raise_issue", "issue", b1), ("submit_amendment", "amendment", b2)):
        with pytest.raises(Refused) as caught:
            lookup(st, tool, "k", args)
        r = caught.value
        assert r.refusal.name == "IDEMPOTENCY_CONFLICT", (tool, r.refusal.name)
        assert r.status == conflict.status
        assert r.message == conflict.template.format(key="k", project="p", write=write)

    # 6. replay_body: a new dict, the stored result untouched
    rb = replay_body(f)
    assert isinstance(rb, dict)
    assert rb["replayed"] is True
    assert {k: v for k, v in rb.items() if k != "replayed"} == result2
    rb["x"] = 1
    assert thaw_value(f.result) == result2
    assert "replayed" not in thaw_value(f.result)


def test_replay_conflict_and_refused_key_stays_free(tmp_path, monkeypatch):
    from mu_spec.keys import REPLAY_STATUS, find, replay_body
    from mu_spec.registry import build_runtime
    from mu_spec.tools.catalogue import dispatch

    from mu_spec.codec import KEY_LOG_NAME, record_path
    from mu_spec.refusals import Refused, refusal_body, refuse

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

    def keyed(body, k):
        return dict(body, idempotency_key=k)

    def nlines():
        return KL.read_bytes().count(b"\n") if KL.exists() else 0

    # 1. the first keyed call is admitted; its key goes to the key log, never the manifest
    a1 = dispatch(rt, "submit_amendment", keyed(A, K1))
    assert 200 <= a1.status < 300, a1
    b1 = M.read_bytes()
    assert nlines() == 1
    assert K1.encode() not in b1, "the manifest holds the key"

    # 2. the same body replays the recorded answer and writes nothing
    a2 = dispatch(rt, "submit_amendment", keyed(A, K1))
    assert a2.status == REPLAY_STATUS, a2
    recorded = find(rt.store.read("p"), K1)
    assert recorded is not None
    replayed = plain(a2.body)
    assert replayed == plain(replay_body(recorded))
    assert {k: v for k, v in replayed.items() if k != "replayed"} == plain(a1.body)
    assert M.read_bytes() == b1
    assert nlines() == 1

    # 3. another body under the same key is the conflict
    try:
        refuse("IDEMPOTENCY_CONFLICT", key=K1, project="p", write="amendment")
    except Refused as r:
        expected = (r.status, plain(refusal_body(r)))
    a3 = dispatch(rt, "submit_amendment", keyed(A2, K1))
    assert (a3.status, plain(a3.body)) == expected
    assert M.read_bytes() == b1
    assert nlines() == 1

    # 4. a call refused by a graph rule records nothing under its key
    a4 = dispatch(rt, "submit_amendment", keyed(R, K2))
    assert not 200 <= a4.status < 300, a4
    assert M.read_bytes() == b1
    assert nlines() == 1

    # 5. the refused call's key is free: a corrected body is a fresh write
    a5 = dispatch(rt, "submit_amendment", keyed(A2, K2))
    assert 200 <= a5.status < 300, a5
    fresh = plain(a5.body)
    assert "replayed" not in fresh, fresh
    assert len(fresh["created"]) == 1 and fresh["created"][0] not in plain(a1.body)["created"], fresh
    assert M.read_bytes() != b1
    assert nlines() == 2
    assert sum(K2.encode() in line for line in KL.read_bytes().split(b"\n")) == 1

    # 6. a fresh runtime over the same directory still replays
    b5 = M.read_bytes()
    rt2 = runtime()
    a6 = dispatch(rt2, "submit_amendment", keyed(A, K1))
    assert a6.status == REPLAY_STATUS, a6
    assert plain(a6.body) == replayed
    assert M.read_bytes() == b5

    # 7. a key on another tool records nothing
    mid3 = request_id(rt2, "p3")
    ok(rt2, "create_project", {"project": "p3", "in_response_to": mid3, "actor": ACTOR,
                               "idempotency_key": K_CREATE})
    assert not (record_path(rt2.config.root, "p3").parent / KEY_LOG_NAME).exists(), "create_project recorded its key"
