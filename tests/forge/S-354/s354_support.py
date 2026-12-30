"""S-354 (S-944): shared fakes of the invariants check's run tests.

run is driven over fakes of open_session, unit_run and outbound_faults, replaced as unitcheck.invariants calls
them; every unit answer is built from FACT_SOURCES and CATALOGUE, never retyped. Nothing here imports the unit's
modules at module top; each helper imports what it needs when called.
"""

import inspect
import json
import string
from pathlib import Path

MUTATION_LINE = b'{"kind":"mutation","at":"2026-12-30T10:00:00Z"}'


def placed(path, value):
    """value nested under the keys of path; path () makes value the whole doc."""
    for step in reversed(tuple(path)):
        value = {step: value}
    return value


def doc(fact, value):
    """value placed at FACT_SOURCES[fact].path, its elements keyed as FACT_SOURCES says."""
    from unitcheck.invariants import FACT_SOURCES

    src = FACT_SOURCES[fact]

    def keyed(el):
        return {src.keys[n]: list(v) if isinstance(v, tuple) else v for n, v in el.items()}

    laid = [keyed(el) for el in value] if src.shape == "list" else keyed(value)
    return placed(src.path, laid)


def row(eid, slice_name):
    return {"id": eid, "title": "t" + eid, "derives_from": ["A-1"], "depends_on": [], "slice": slice_name}


def store(base, names):
    """A scratch pristine store under base holding one manifest per name; its path as a str."""
    from mu_spec.codec import record_path
    from mu_spec.outside import PROJECTS_SUBDIR

    for name in names:
        manifest = Path(record_path(base / PROJECTS_SUBDIR, name))
        manifest.parent.mkdir(parents=True)
        manifest.write_bytes(b"{}")
    return str(base)


def files(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in Path(root).rglob("*") if p.is_file()}


def full_facts(projects, spine_status=None):
    """Facts-run answers under which every ATTEMPTS member forms on each project: two slices, a sliced succession
    (S-2 replaced S-0, both in slice a), a foreign member S-5 in slice b, and an open issue to cite.

    spine_status: project -> the status of its spine read (default 200). Returns answer(call) -> (status, body)
    or None for a call the table does not answer.
    """
    from unitcheck.invariants import FACT_SOURCES, OPEN_VALUES, detail_call, store_call

    spine_status = spine_status or {}
    rows = [row("S-0", "a"), row("S-2", "a"), row("S-5", "b")]
    detail = {"S-0": {"id": "S-0", "superseded_by": None, "supersedes": []},
              "S-2": {"id": "S-2", "superseded_by": None, "supersedes": ["S-0"]},
              "S-5": {"id": "S-5", "superseded_by": None, "supersedes": []}}
    details = {}
    for p in projects:
        for x, el in detail.items():
            c = detail_call(p, x)
            details[(c.name, c.path)] = el

    def answer(call):
        if call.name == FACT_SOURCES["spine"].tool and call.project in projects:
            return spine_status.get(call.project, 200), json.dumps(doc("spine", rows)).encode()
        if call.name == FACT_SOURCES["issues"].tool and call.project in projects:
            return 200, json.dumps(doc("issues", [{"id": "iss-1", "open": OPEN_VALUES[0]}])).encode()
        if call.method == "GET" and (call.name, call.path) in details:
            return 200, json.dumps(doc("detail", details[(call.name, call.path)])).encode()
        if call == store_call():
            return 200, json.dumps(doc("requests", [])).encode()
        return None

    return answer


class FakeSession:
    def __init__(self):
        self.standin = None
        self.neighbour = None
        self.closed = 0

    def close(self):
        self.closed += 1


def faked(monkeypatch, answer, outbound=lambda r: ()):
    """Replace open_session, unit_run and outbound_faults as unitcheck.invariants calls them.

    unit_run answers call i of a history with answer(unit_label, setting_label, calls, i): a dict over status
    400, body b'{}', events and wide (200, b'[]'), no log line, nothing changed. Returns (runs, sessions); runs
    holds the bound arguments of each unit_run, with 'out', the UnitRun it gave.
    """
    import unitcheck.invariants
    import unitcheck.runs
    from unitcheck.runs import CallResult, UnitRun

    real = unitcheck.runs.unit_run
    runs, sessions = [], []

    def opening(*args, **kwargs):
        sessions.append(FakeSession())
        return sessions[-1]

    def running(*args, **kwargs):
        a = dict(inspect.signature(real).bind(*args, **kwargs).arguments)
        history, cmd, setting = a["history"], a["cmd"], a["setting"]
        results = []
        for i in range(len(history.calls)):
            got = {"status": 400, "body": b"{}", "events": (200, b"[]"), "wide": (200, b"[]"), "log_lines": (),
                   "changed": ()}
            got.update(answer(cmd.label, setting.label, history.calls, i))
            results.append(CallResult(index=i, elapsed_s=0.0, ended=True, window=None, read_s=(0.0, 0.0),
                                      state=(), **got))
        out = UnitRun(history=history.name, unit=cmd.label, setting=setting, not_driven=(), digest_ok=True,
                      calls=tuple(results), final=None, attempts=(), records=(), breaks=(), requests=(), reached=(),
                      login_lookups=0)
        a["out"] = out
        runs.append(a)
        return out

    monkeypatch.setattr(unitcheck.invariants, "open_session", opening)
    monkeypatch.setattr(unitcheck.invariants, "unit_run", running)
    monkeypatch.setattr(unitcheck.invariants, "outbound_faults", outbound)
    return runs, sessions


def commands(tmp_path):
    from startcheck.runner import UnitCommand

    return (UnitCommand(label="running", install_root=str(tmp_path / "running")),
            UnitCommand(label="rebuilt", install_root=str(tmp_path / "rebuilt")))


def spine_only(p):
    """read_calls: the one spine read of p, as project_reads(p) holds it."""
    from unitcheck.invariants import FACT_SOURCES
    from unitcheck.replay import project_reads

    (c,) = [c for c in project_reads(p) if c.name == FACT_SOURCES["spine"].tool]
    return (c,)


def attempt_name(calls, i):
    """The ATTEMPTS name of the POST calls[i]: the judged history sends a project's formed attempts in ATTEMPTS
    order, and under full_facts every attempt forms."""
    from unitcheck.invariants import ATTEMPTS

    k = sum(1 for c in calls[:i] if c.method == "POST" and c.project == calls[i].project)
    return ATTEMPTS[k][1]


def refusal(name, **extra):
    """The catalogued status and body of name's own refusal: its template, its fixed values, 'X' for the rest."""
    from mu_spec.refusals import CATALOGUE, REASON_KEYS
    from unitcheck.invariants import ATTEMPTS

    ((r, fixed),) = [(r, f) for _, n, _, r, f in ATTEMPTS if n == name]
    fields = [f for _, f, _, _ in string.Formatter().parse(CATALOGUE[r].template) if f is not None]
    text = CATALOGUE[r].template.format(**{f: fixed.get(f, "X") for f in fields})
    return {"status": CATALOGUE[r].status,
            "body": json.dumps({"reason" if r in REASON_KEYS else "error": text, **extra}).encode()}


def judged_case(monkeypatch, tmp_path, projects=("a",), attempts=None, reads=None, outbound=lambda r: (),
                spine_status=None):
    """One run of run() over full_facts. Judged answers: each attempt its own catalogued refusal with one
    mutation log line, each read 200 b'{"r":1}'; attempts(unit, project, name) and reads(unit, project, after,
    name) give dicts over that. Returns (report, runs, sessions, pristine_store)."""
    from unitcheck.invariants import JUDGED_LABEL, run

    P = store(tmp_path / "P", projects)
    prompts = tmp_path / "prompts"
    prompts.mkdir()
    running, rebuilt = commands(tmp_path)
    facts = full_facts(projects, spine_status)

    def answer(unit, label, calls, i):
        call = calls[i]
        if label != JUDGED_LABEL:
            got = facts(call)
            return {} if got is None else {"status": got[0], "body": got[1]}
        if call.method == "POST":
            name = attempt_name(calls, i)
            got = {**refusal(name), "log_lines": (MUTATION_LINE,)}
            got.update((attempts or (lambda u, p, n: {}))(unit, call.project, name))
            return got
        after = i > 0 and calls[i - 1].method == "POST"
        j = i - 1 if after else i + 1
        name = attempt_name(calls, j) if 0 <= j < len(calls) and calls[j].method == "POST" else None
        got = {"status": 200, "body": b'{"r":1}'}
        got.update((reads or (lambda u, p, a, n: {}))(unit, call.project, after, name))
        return got

    runs, sessions = faked(monkeypatch, answer, outbound)
    root = tmp_path / "root"
    root.mkdir()
    report = run(running, rebuilt, str(root), P, str(prompts), {}, read_calls=spine_only)
    return report, runs, sessions, P


def verdict(report, name, project="a"):
    (v,) = [v for v in report.verdicts if v.attempt == name and v.project == project]
    return v


def only_fault(report, name, project="a"):
    """The verdict of (project, name) faults, every other verdict passes, and the report fails."""
    for v in report.verdicts:
        assert bool(v.faults) == ((v.project, v.attempt) == (project, name)), (name, v)
    assert report.passed is False, report
