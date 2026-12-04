"""mu_spec.dash.snapshot: coverage, the marked projects and take_snapshot (S-609).

T-614 pins that COVERAGE has exactly the VIEWS keys with the issue log covered by
queues alone, which keys mark which projects (the issue log's marking every one),
that digests keep empty inbox and issue-log slots, that a snapshot holds the
issue-log stamp and an issue append moves only queues' third digest, and that
take_snapshot reads the stamps once, then the run views as one agreeing try (or
the last of AGREE_TRIES), then the identity once, with the progress fields only in
progress and no time left anywhere.
"""

import datetime
import types

import pytest

from mu_spec.outside import FixedClock

START = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)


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


class RecordingStamps:
    """Forwards to a real Stamps, appends "read" to log on each read and keeps the keys read."""

    def __init__(self, inner, log: list[str]) -> None:
        self.inner = inner
        self.log = log
        self.keys: list[list[str]] = []

    def read(self, keys):
        self.log.append("read")
        self.keys.append(list(keys))
        return self.inner.read(keys)

    def __getattr__(self, name):
        return getattr(self.inner, name)


class FakeRegistry:
    """A run registry whose state number c starts at 1 and rises after the calls bump names.

    bump(kind, n) is asked after the n-th call (from 1) of kind "marked" or "progress".
    """

    def __init__(self, log: list[str], bump=lambda kind, n: False) -> None:
        self.log = log
        self.bump = bump
        self.c = 1
        self.counts = {"marked": 0, "progress": 0}

    def _after(self, kind: str) -> None:
        self.counts[kind] += 1
        if self.bump(kind, self.counts[kind]):
            self.c += 1

    def marked_view(self, name):
        self.log.append("marked")
        c = self.c
        answer = (("n", c, "bot"), {"running": True, "run_id": "r", "step": "s" + str(c), "processed": c})
        self._after("marked")
        return answer

    def progress_view(self, name):
        self.log.append("progress")
        c = self.c
        answer = (
            {
                "running": True,
                "run_id": "r",
                "admitted": 1,
                "step": "s" + str(c),
                "processed": c,
                "percent": 10 * c,
            },
            None,
        )
        self._after("progress")
        return answer


def test_coverage_marks_and_snapshot(tmp_path, monkeypatch):
    from mu_spec.codec import (
        ProjectRecord,
        encode_issue_line,
        encode_record,
        issues_path,
        record_path,
    )
    from mu_spec.dash.projection import VIEWS
    from mu_spec.dash.snapshot import (
        AGREE_TRIES,
        COVERAGE,
        INBOX,
        INBOX_VIEWS,
        ISSUES,
        ISSUES_VIEWS,
        MARKER,
        PROJECT,
        digests,
        marked_by,
        strip_progress,
        take_snapshot,
    )
    from mu_spec.dash.stamps import ALL_KEY, INBOX_KEY, ISSUES_KEY, Stamps, project_key
    from mu_spec.ship.access import Identity
    from mu_spec.ship.runs import PROGRESS_FIELDS

    calls: list[str] = []

    def f():
        calls.append("projects")
        return ["p", "q"]

    inner = Stamps()
    inner.installed("p", b"r", notify=False)
    inner.installed(None, b"{}", notify=False)
    inner.issues_installed(b"i1\n", notify=False)
    stamps0 = Stamps()
    stamps0.installed("p", b"r", notify=False)

    def setup(bump=lambda kind, n: False):
        log: list[str] = []
        stamps = RecordingStamps(inner, log)
        registry = FakeRegistry(log, bump)

        def identity():
            log.append("identity")
            return Identity("bot", "Bot")

        return log, stamps, registry, identity

    # 1. coverage keys are the views; the inbox views, the one issue-log view and the one marker view
    assert tuple(COVERAGE) == VIEWS
    assert INBOX_VIEWS == tuple(v for v in VIEWS if INBOX in COVERAGE[v]) == ("spine", "queues")
    assert ISSUES_VIEWS == tuple(v for v in VIEWS if ISSUES in COVERAGE[v]) == ("queues",)
    assert COVERAGE["queues"] == (PROJECT, INBOX, ISSUES)
    assert [v for v in VIEWS if MARKER in COVERAGE[v]] == ["ship"]

    # 2. the inbox, issue-log and every-project keys ask projects once each; a project key and others never
    assert marked_by(INBOX_KEY, f) == ["p", "q"]
    assert marked_by(ISSUES_KEY, f) == ["p", "q"]
    assert marked_by(ALL_KEY, f) == ["p", "q"]
    assert calls == ["projects", "projects", "projects"]
    assert marked_by(project_key("p"), f) == ["p"]
    assert marked_by("x", f) == []
    assert len(calls) == 3

    # 3. NO_PROGRESS: one read of the three covered stamps, one agreeing try of two marked views, then the identity
    log, stamps, registry, identity = setup()
    s = take_snapshot("p", stamps, registry.marked_view, (b"e1",), identity)
    assert log == ["read", "marked", "marked", "identity"]
    assert stamps.keys == [[project_key("p"), INBOX_KEY, ISSUES_KEY]]
    assert s.progress is None
    assert s.marker == ("n", 1, "bot")
    assert s.identity == Identity("bot", "Bot")
    assert s.events == (b"e1",)
    assert s.record.data == b"r"
    assert s.issues == inner.get(ISSUES_KEY)
    assert s.issues.data == b"i1\n"
    s3 = s

    # 4. with a progress view: the progress fields stay out of run
    log, stamps, registry, identity = setup()
    s = take_snapshot("p", stamps, registry.marked_view, (b"e1",), identity, registry.progress_view)
    assert log == ["read", "marked", "progress", "marked", "identity"]
    assert s.run == strip_progress(s.progress)
    assert not any(name in s.run for name in PROGRESS_FIELDS)
    assert s.progress["percent"] == 10
    assert "time_left" not in s.progress

    # 5. the state rises after the first progress read: the second try agrees
    log, stamps, registry, identity = setup(lambda kind, n: kind == "progress" and n == 1)
    s = take_snapshot("p", stamps, registry.marked_view, (), identity, registry.progress_view)
    assert log == ["read", "marked", "progress", "marked", "marked", "progress", "marked", "identity"]
    assert s.marker[1] == 2
    assert s.progress["step"] == "s2"
    assert s.run["step"] == "s2"
    assert s.run == strip_progress(s.progress)

    # 6. the state rises after every read: no try agrees and the last is taken as it is
    log, stamps, registry, identity = setup(lambda kind, n: True)
    s = take_snapshot("p", stamps, registry.marked_view, (), identity, registry.progress_view)
    assert AGREE_TRIES == 3
    assert log == ["read"] + ["marked", "progress", "marked"] * 3 + ["identity"]
    assert s.marker[1] == 9
    assert s.run["processed"] == 9
    assert s.progress["processed"] == 8

    # 7. digests in coverage order, with an empty slot for a missing inbox or issue log
    s = s3
    assert digests("ship", s) == (s.record.digest,)
    assert digests("spine", s) == (s.record.digest, s.inbox.digest)
    assert digests("queues", s) == (s.record.digest, s.inbox.digest, s.issues.digest)
    s0 = take_snapshot("p", stamps0, FakeRegistry([]).marked_view, ())
    assert s0.inbox is None
    assert s0.issues is None
    assert digests("queues", s0) == (s0.record.digest, "", "")
    assert digests("spine", s0) == (s0.record.digest, "")

    # 8. an unstamped project raises KeyError
    log, stamps, registry, identity = setup()
    with pytest.raises(KeyError):
        take_snapshot("zz", stamps, registry.marked_view, (), identity)

    # 9. an issue append on a real store moves only the queues' third digest
    from mu_spec.registry import build_runtime
    from mu_spec.ship.part import build_ship

    state = tmp_path / "state"
    root = state / "projects"
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    set_environment(monkeypatch, port="9100", state_dir=str(state))
    issue_log = encode_issue_line({"id": "iss-0001", "project": "p", "status": "open", "title": "first"})
    for path, data in ((record_path(root, "p"), encode_record(ProjectRecord("p", pdoc("p")))),
                       (issues_path(root), issue_log)):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    rs = Stamps()
    runtime = build_runtime(ship_builder=build_ship, observer=rs, github=FakeGitHub())
    rs.attach(runtime.store.read)
    a = take_snapshot("p", rs, runtime.ship.marked_view, ())
    assert a.issues.data == issues_path(root).read_bytes() == issue_log
    with runtime.store.allocating_issues():
        runtime.store.append_issues([{"id": "iss-0002", "project": "p", "status": "open", "title": "second"}])
    b = take_snapshot("p", rs, runtime.ship.marked_view, ())
    assert digests("queues", b)[2] != digests("queues", a)[2]
    assert digests("queues", b)[:2] == digests("queues", a)[:2]
    assert digests("spine", b) == digests("spine", a)
    assert digests("order", b) == digests("order", a)
    assert b.issues.generation == a.issues.generation + 1

    # 10. a real run registry, through the members the Ship part exposes for it
    from mu_spec.ship.runs import RunRegistry

    runs = RunRegistry(FixedClock(START))
    ship = types.SimpleNamespace(
        marked_view=runs.marked_view, progress_view=runs.progress_view, identity=lambda: None
    )
    run = runs.admit("p", "person_ship", None, runs.generation("p"))
    a = take_snapshot("p", inner, ship.marked_view, (), ship.identity, ship.progress_view)
    assert a.progress["admitted"] == a.marker[1]
    runs.report(run, step="creating", total=10, processed=3)
    b = take_snapshot("p", inner, ship.marked_view, (), ship.identity, ship.progress_view)
    assert b.marker[0] == a.marker[0]
    assert b.marker[1] == b.progress["admitted"] + 1
    assert b.progress["admitted"] == a.progress["admitted"]
    expected = {
        "step": "creating",
        "processed": 3,
        "stage": "issues",
        "stage_done": 3,
        "stage_total": 10,
        "percent": 30,
    }
    now = ship.progress_view("p")[0]
    for name, value in expected.items():
        assert b.progress[name] == value
        assert now[name] == value
    assert "time_left" not in b.progress
    assert b.run == strip_progress(b.progress)
    assert not any(
        name in b.run
        for name in ("admitted", "stage", "stage_done", "stage_total", "percent", "time_left")
    )
