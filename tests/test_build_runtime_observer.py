"""build_runtime hands the observer it is given to the Store and the Registry, which alone call it.

Start-up installs, the inbox included, reach it before the Ship builder runs; a write through the
registry's writer reaches installed and committed once each; a create reaches installed(name,
notify False), then installed(None, the whole inbox, notify True), then committed(None) and never
committed(name); a dry run reaches nothing; and no Runtime field is it (T-607). A plain unit test of
the rebuilt package: records and inbox lines are encoded by the rebuilt codec from literal
documents. Modules under test are imported inside the test, so a module not yet written fails only
the tests that need it.
"""

import dataclasses
from collections import Counter

P = {"id": "msg-0001", "status": "accepted", "produced": ["I-1"]}


def pdoc(name: str) -> dict:
    return {"name": name, "entries": [{"id": "I-1", "title": "t-" + name}], "counters": {"I": 1}}


def set_environment(monkeypatch, **texts: str) -> None:
    """Every configuration variable absent but those given, by field name."""
    from mu_spec.outside import ENV_NAMES

    for name in ENV_NAMES.values():
        monkeypatch.delenv(name, raising=False)
    for field, text in texts.items():
        monkeypatch.setenv(ENV_NAMES[field], text)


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


class EventObserver:
    """An InstallObserver appending its installs and commits to events; it has no appeared method."""

    def __init__(self, events: list) -> None:
        self.events = events

    def installed(self, project, data, *, notify):
        self.events.append(("installed", project, data, notify))

    def committed(self, project):
        self.events.append(("committed", project))


class FieldWrite:
    """A WriteHandler setting doc['fx'] = 1."""

    check_order = ()

    def build(self, state, call, doc, ids, at):
        from mu_spec.writer import Built

        doc["fx"] = 1
        return Built({"ok": True}, 200)

    def log_records(self, call, built, at):
        return ()

    def replay_log_records(self, call, body, at):
        return ()

    def recast_dry(self, result):
        from mu_spec.writer import Outcome

        return Outcome(200, {"admitted": True})


class InboxCreate:
    """A CreateHandler creating 'c' with the one inbox RootLines holding P."""

    check_order = ()

    def name_of(self, call):
        return "c"

    def build(self, call, at):
        from mu_spec.codec import ProjectRecord
        from mu_spec.writer import INBOX_FILE, Built, RootLines

        built = Built({"ok": True}, 200, root_lines=(RootLines(INBOX_FILE, (P,)),))
        return ProjectRecord.from_doc("c", pdoc("c")), built

    def log_records(self, call, built, at):
        return ()


def attributes(value: object) -> list:
    """The values value holds as attributes, one level down."""
    held = list(vars(value).values()) if hasattr(value, "__dict__") else []
    for cls in type(value).__mro__:
        for slot in getattr(cls, "__slots__", ()):
            if hasattr(value, slot):
                held.append(getattr(value, slot))
    return held


def test_observer_handover(tmp_path, monkeypatch):
    from mu_spec.codec import (
        ProjectRecord,
        encode_inbox_line,
        encode_record,
        inbox_path,
        record_path,
    )
    from mu_spec.registry import build_runtime
    from mu_spec.writer import WriteCall

    D = tmp_path / "state"
    R = D / "projects"
    set_environment(monkeypatch, port="9100", state_dir=str(D))
    A0 = encode_record(ProjectRecord("a", pdoc("a")))
    B0 = encode_record(ProjectRecord("b", pdoc("b")))
    IB0 = encode_inbox_line({"id": "msg-0001", "type": "initiate", "title": "x"})
    for path, data in ((record_path(R, "a"), A0), (record_path(R, "b"), B0), (inbox_path(R), IB0)):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    events = []
    obs = EventObserver(events)

    def recorder(client):
        events.append(("ship", len(events)))
        return object()

    # 1. the two record installs and the inbox install, in any order, then the Ship builder
    rt = build_runtime(ship_builder=recorder, observer=obs, github=FakeGitHub())
    assert rt.config.root == R
    assert Counter(events[:3]) == Counter([("installed", "a", A0, False), ("installed", "b", B0, False),
                                           ("installed", None, IB0, False)]), events
    assert events[3:] == [("ship", 3)], events

    # 2. no Runtime field is obs; only the Store and the Registry hold it
    for field in dataclasses.fields(rt):
        value = getattr(rt, field.name)
        assert value is not obs, field.name
        if value is not rt.store and value is not rt.registry:
            assert all(held is not obs for held in attributes(value)), field.name

    call = WriteCall("fx", {}, "x", None, False)

    # 3. a write through the registry's writer: installed with notify True, then committed, once each
    events.clear()
    outcome = rt.registry.writer("a").submit(call, FieldWrite())
    assert outcome.status == 200 and dict(outcome.body) == {"ok": True}
    N = record_path(R, "a").read_bytes()
    assert events == [("installed", "a", N, True), ("committed", "a")]

    # 4. a create: installed('c', notify False), then the whole inbox with notify True, then committed(None)
    events.clear()
    outcome = rt.registry.create(call, InboxCreate())
    assert outcome.status == 200 and dict(outcome.body) == {"ok": True}
    C = record_path(R, "c").read_bytes()
    I1 = inbox_path(R).read_bytes()
    assert I1 == IB0 + encode_inbox_line(P)
    assert events == [("installed", "c", C, False), ("installed", None, I1, True), ("committed", None)]
    assert ("committed", "c") not in events

    # 5. a dry run reports nothing
    events.clear()
    rt.registry.writer("a").submit(WriteCall("fx", {}, "x", None, True), FieldWrite())
    assert events == []
