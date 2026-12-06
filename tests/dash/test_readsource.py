"""mu_spec.dash.readsource: SnapshotStore, SnapshotShip, ReadRuntime and run_read (S-611).

T-664 pins that a SnapshotStore refuses every WRITE_MEMBERS write (allocating_issues at the call)
and every other project, that the record, inbox and issue log given by the store boundary are
answered without decoding, that given with Ship events is refused, and that the cached identity's
login and type, learned by the real runtime from a GET /user answer built in full, reach the
emission read exactly as on the real runtime. The fixture project is created through the tools
(post_request, create_project) on a temporary store; GitHub is a fake client that answers only
GET /user, and no request leaves the process. Modules under test are imported inside the
test, so a module not yet written fails only the tests that need it.
"""

import collections.abc
import dataclasses
import datetime
import json
import threading
import time

import pytest

from mu_spec.outside import FixedClock

T = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)
POLL_S = 0.05
LEARN_WINDOW_S = 5.0
MISSING = object()
REQUEST_ID_KEY = "message_id"
EXPECTED_WRITE_MEMBERS = (
    "write_record", "replace_file", "append_lines", "append_key_line", "create_project",
    "append_inbox", "append_issues", "allocating_issues", "append_log",
)


U = {"login": "octo", "type": "User"}
RAW = json.dumps(U).encode("utf-8")
USER_REQUEST = ("GET", "/user")


def ok_user_fields() -> dict:
    """The keywords ok_user passes to GitHubResponse."""
    return {"status": 200, "reason_phrase": "OK", "headers": {"content-type": "application/json"},
            "body": U, "raw": RAW}


def check_ok_user_fields() -> None:
    """Every GitHubResponse field without a default is among ok_user's keywords, else a fixture fault naming it."""
    from mu_spec.github import GitHubResponse

    given = ok_user_fields()
    for field in dataclasses.fields(GitHubResponse):
        no_default = field.default is dataclasses.MISSING and field.default_factory is dataclasses.MISSING
        if no_default and field.name not in given:
            pytest.fail(f"fixture fault: ok_user() does not pass the GitHubResponse field {field.name!r}")


def ok_user():
    """The one GitHubResponse the fake answers: GET /user, octo, a User, built in full."""
    from mu_spec.github import GitHubResponse

    return GitHubResponse(**ok_user_fields())


class FakeClient:
    """A GitHubClient stand-in offering its request member: records every request; GET /user answers
    ok_user(); any other request fails the test, naming method and path."""

    def __init__(self) -> None:
        self.requests = []
        self._lock = threading.Lock()

    def request(self, method, path, body=None):
        with self._lock:
            self.requests.append((method, path))
        if (method.upper(), path) == USER_REQUEST:
            return ok_user()
        pytest.fail(f"FakeClient was sent {method} {path}; it answers only GET /user")


def set_environment(monkeypatch, **texts: str) -> None:
    """Every configuration variable absent but those given, by field name (mu_spec.config's table)."""
    from mu_spec.config import ENV_NAMES

    for name in ENV_NAMES.values():
        monkeypatch.delenv(name, raising=False)
    for field, text in texts.items():
        monkeypatch.setenv(ENV_NAMES[field], text)


def request_id(body):
    """The id post_request answers, under REQUEST_ID_KEY and no other."""
    if not isinstance(body, collections.abc.Mapping) or REQUEST_ID_KEY not in body:
        pytest.fail(f"post_request answer has no {REQUEST_ID_KEY!r}: {body!r}")
    return body[REQUEST_ID_KEY]


def dispatched(rt, tool: str, args: dict):
    from mu_spec.tools.catalogue import dispatch

    outcome = dispatch(rt, tool, args)
    assert 200 <= outcome.status < 300, f"{tool} {args!r} refused: {outcome!r}"
    return outcome.body


def wait_until(predicate, timeout, what, detail=lambda: ""):
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            pytest.fail(f"{what} within {timeout} s {detail()}".rstrip())
        time.sleep(POLL_S)


def leaves(value, path=()):
    """Every (key path, value) of a decoded JSON value's non-container leaves."""
    if isinstance(value, dict):
        for k, v in value.items():
            yield from leaves(v, path + (k,))
    elif isinstance(value, list):
        for i, v in enumerate(value):
            yield from leaves(v, path + (i,))
    else:
        yield path, value


def at(value, path):
    """The value at path inside a decoded JSON value, or MISSING."""
    for step in path:
        in_object = isinstance(value, dict) and isinstance(step, str) and step in value
        in_array = isinstance(value, list) and isinstance(step, int) and 0 <= step < len(value)
        if in_object or in_array:
            value = value[step]
        else:
            return MISSING
    return value


def runtime_with_p(tmp_path, monkeypatch):
    """A runtime with a token over a temporary store, "p" created through the tools, its observer the
    returned Stamps (attached to the store's read), its clock FixedClock(T) and its Ship part's cached
    identity learned by the runtime itself as Identity("octo", "User") from the FakeClient's GET /user.

    The ship builder passes build_ship every argument unchanged but the GitHub client, which becomes
    one FakeClient. create_project is sent {"name": "p", "request": rid} and the inputs its declared
    schema requires, project and in_response_to, naming the same project and request."""
    from mu_spec.dash.stamps import Stamps
    from mu_spec.github import GitHubClient
    from mu_spec.registry import build_runtime
    from mu_spec.ship.access import Identity
    from mu_spec.ship.part import build_ship

    check_ok_user_fields()
    fake = FakeClient()
    replaced = []

    def swap(value):
        if isinstance(value, GitHubClient):
            replaced.append(value)
            return fake
        return value

    def sb(*args, **kwargs):
        return build_ship(*(swap(a) for a in args), **{k: swap(v) for k, v in kwargs.items()})

    state = tmp_path / "state"
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    set_environment(monkeypatch, port="9100", state_dir=str(state), github_token="t")
    stamps = Stamps()
    rt = build_runtime(ship_builder=sb, observer=stamps, clock=FixedClock(T))
    assert len(replaced) == 1, f"the ship builder was given {len(replaced)} GitHub clients, not one"
    stamps.attach(rt.store.read)

    want = Identity("octo", "User")
    rt.ship.learn_identity(rt)
    wait_until(lambda: rt.ship.identity() == want, LEARN_WINDOW_S, "login was not learned",
               lambda: f"(FakeClient requests: {fake.requests!r})")
    assert fake.requests == [USER_REQUEST]

    rid = request_id(dispatched(rt, "post_request", {
        "type": "initiate", "title": "read source project", "body": "a project for the read source"}))
    dispatched(rt, "create_project", {"name": "p", "request": rid, "project": "p", "in_response_to": rid})
    return rt, stamps, fake


def test_read_runtime_isolation(tmp_path, monkeypatch):
    from mu_spec.dash.readsource import (
        WRITE_MEMBERS,
        Given,
        ReadOnly,
        ReadRuntime,
        SnapshotStore,
        run_read,
    )

    from mu_spec.dash import readsource
    from mu_spec.dash.snapshot import take_snapshot
    from mu_spec.dash.stamps import canonical
    from mu_spec.dash.views import BUNDLE
    from mu_spec.ship.access import Identity
    from mu_spec.tools.catalogue import dispatch

    # Arrange: "p" through the tools, its record, the inbox and the issue log, one snapshot of it
    runtime, stamps, fake = runtime_with_p(tmp_path, monkeypatch)
    ship = runtime.ship
    config = runtime.config
    clock = runtime.clock
    r = runtime.store.read("p")
    d = runtime.store.read_inbox()
    i = runtime.store.read_issues()
    assert r is not None
    snap = take_snapshot("p", stamps, ship.marked_view, (), ship.identity)

    # 1. every write member refused, allocating_issues at the call; another project unknown; only "p" listed
    st = SnapshotStore(snap)
    assert WRITE_MEMBERS == EXPECTED_WRITE_MEMBERS
    for m in WRITE_MEMBERS:
        member = getattr(st, m, None)
        assert member is not None, f"SnapshotStore has no {m}"
        with pytest.raises(ReadOnly):
            member()
    entered = []
    with pytest.raises(ReadOnly), st.allocating_issues():
        entered.append(1)
    assert entered == []
    assert st.read("other") is None
    assert st.project_names() == ["p"]

    # 2. with given: no decode function is reached, every bundle read answers, the given objects answered
    def boom(*args, **kwargs):
        raise AssertionError("a decode function was called with given passed")

    with monkeypatch.context() as patched:
        for decoder in ("decode_record", "decode_inbox", "decode_issues", "decode_log_line",
                        "decode_project_log", "decode_stored_file"):
            patched.setattr(readsource, decoder, boom)
        rt = ReadRuntime(snap, config, clock, Given(r, d, i))
        for name in BUNDLE:
            out = run_read(rt, *BUNDLE[name])
            assert isinstance(out, bytes), name
            assert {"status", "body"} <= set(json.loads(out)), name
        assert rt.store.read("p") is r
        assert rt.store.read_inbox() is d
        assert rt.store.read_issues() is i

    # 3. given with Ship events is refused
    with pytest.raises(ValueError):
        SnapshotStore(dataclasses.replace(snap, events=(b"x",)), Given(r, d, i))

    # 4. the emission read through the snapshot equals the real runtime's, login and type included
    assert snap.identity == Identity("octo", "User")
    got = run_read(ReadRuntime(snap, config, clock), *BUNDLE["emission"])
    assert isinstance(got, bytes)
    o = dispatch(runtime, "get_emission", {"project": "p"})
    want = canonical({"status": o.status, "body": o.body})
    assert isinstance(want, bytes)
    assert got == want
    g = json.loads(got)["body"]
    w = json.loads(want)["body"]
    found = {"octo": 0, "User": 0}
    for path, value in leaves(w):
        if isinstance(value, str) and value in found:
            found[value] += 1
            assert at(g, path) == value, (path, value, at(g, path))
    assert found["octo"] >= 1, w
    assert found["User"] >= 1, w
    assert fake.requests == [USER_REQUEST], "a read sent a GitHub request"

    # 5. the identity is the snapshot's own; a snapshot with the default identity answers None
    assert ReadRuntime(snap, config, clock).ship.identity() is snap.identity
    bare = take_snapshot("p", stamps, ship.marked_view, ())
    assert bare.identity is None
    assert ReadRuntime(bare, config, clock).ship.identity() is None
