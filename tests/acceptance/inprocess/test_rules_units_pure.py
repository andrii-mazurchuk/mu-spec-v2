"""The work-unit engine's functions are pure over every project of a restored acceptance copy, and a cut
line numbers, times and resolves as the running unit's does (T-634).

An in-process check over the stored copy (S-519's second kind): it runs only the rebuilt package, in
the test process, which the subtree's rebuilt_package fixture checks is imported from the rebuilt
install. It launches no unit, never calls call or compare_reads and imports nothing of the start
check: the working copy is made with shutil.copytree. Part 1 reads each project's record through the
rebuilt Store; from then until its steps end every way of opening, listing or statting a file is
patched to raise, so an engine function that reads anything but its arguments fails. Every function is
called twice on the same arguments, and must answer alike, or refuse alike with a catalogue refusal,
and leave the record and every log's data as they were. Part 2, unpatched, forms cut lines on one
chosen project, appends them through the store and reads back the resolved cut, its waves and its
drift. Modules under test are imported inside the test, so a module not yet written fails only the
tests that need it.
"""

import builtins
import datetime
import io
import os
import re
import shutil
from collections.abc import Mapping

PATCHED = ((builtins, "open"), (io, "open"), (os, "open"), (os, "listdir"), (os, "scandir"), (os, "stat"))
ACTOR = "units-pure"
FIRST = "ut/first.py"
SECOND = "ut/second.py"
S_ID = re.compile(r"^S-\d+$")


def plain(value: object) -> object:
    """A frozen value as plain dicts and lists."""
    if isinstance(value, Mapping):
        return {k: plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(v) for v in value]
    return value


def string_values(doc: object):
    """Every string value in a plain answer, keys left out, in document order."""
    if isinstance(doc, str):
        yield doc
    elif isinstance(doc, dict):
        for v in doc.values():
            yield from string_values(v)
    elif isinstance(doc, list):
        for v in doc:
            yield from string_values(v)


def flat(waves) -> list:
    """Every member of every group of waves, in order."""
    return [k for group in waves for k in group]


def logdata(record) -> dict:
    return {name: log.data for name, log in record.logs.items()}


class FakeGitHub:
    """A GitHubClient stand-in that records every request it is given."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, str, object]] = []

    def request(self, method, path, body=None):
        self.requests.append((method, path, body))
        raise AssertionError(f"the engine reached GitHub: {method} {path}")


def test_units_engine_over_acceptance_copy(acceptance_inputs, tmp_path, monkeypatch):
    from mu_spec.codec import CUT_LOG_NAME, format_time, record_path
    from mu_spec.refusals import CATALOGUE, Refused
    from mu_spec.registry import build_runtime
    from mu_spec.rules.units import (
        cut_line,
        dead_end_body,
        drift,
        live_units,
        resolved_cut,
        retired_citations,
        unit_cycle,
        unit_waves,
        work_unit_answer,
    )
    from mu_spec.tools.catalogue import dispatch

    def twice(f, *args):
        """f called twice on the same arguments: equal results, the first returned; or the same catalogue
        refusal both times, the first re-raised."""
        try:
            a = f(*args)
        except Refused as r:
            assert r.refusal.name in CATALOGUE, (f.__name__, r.refusal.name)
            try:
                f(*args)
            except Refused as s:
                assert (s.refusal.name, s.message) == (r.refusal.name, r.message), (f.__name__, s, r)
            else:
                raise AssertionError(f"{f.__name__} refused {r.refusal.name} once, then answered")
            raise
        b = f(*args)
        assert plain(a) == plain(b), (f.__name__, plain(a), plain(b))
        return a

    def tried(f, *args):
        """twice, a catalogue refusal answered as None (twice has checked it); only for resolved_cut and
        work_unit_answer, the two whose refusal is accepted."""
        try:
            return twice(f, *args)
        except Refused:
            return None

    # Arrange: the copy and the runtime over it
    W = tmp_path / "work"
    shutil.copytree(acceptance_inputs.staged_store, W)
    monkeypatch.setenv("MU_SPEC_ROOT", str(W / "projects"))
    monkeypatch.setenv("HOLONIC_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("MU_SPEC_PORT", "9100")
    monkeypatch.delenv("MU_SPEC_GITHUB_TOKEN", raising=False)
    sentinel = object()
    fake = FakeGitHub()
    rt = build_runtime(ship_builder=lambda client: sentinel, github=fake)
    at1 = datetime.datetime(2026, 12, 4, 12, 0, tzinfo=datetime.UTC)
    at2 = at1 + datetime.timedelta(minutes=1)

    def status(tool: str, args: dict) -> int:
        try:
            return dispatch(rt, tool, args).status
        except Refused as r:
            return r.status

    def spine_S(p: str) -> list[str]:
        body = plain(dispatch(rt, "get_spine", {"project": p}).body)
        return list(dict.fromkeys(s for s in string_values(body) if S_ID.match(s)))

    projects, unreadable = [], []
    for p in rt.store.project_names():
        try:
            rt.store.read(p)
        except Exception as e:  # noqa: BLE001 -- counted and reported, as the check says
            unreadable.append((p, repr(e)))
            continue
        projects.append(p)
    print(f"unreadable projects: {len(unreadable)} {unreadable!r}")

    opened: list[tuple[str, tuple]] = []

    def refuse(name):
        def raised(*args, **kwargs):
            opened.append((name, args))
            raise AssertionError(f"an engine function called {name}{args!r}")
        return raised

    # Part 1: every function on every readable record, nothing opened, nothing changed
    no_cut = []
    for p in projects:
        record = rt.store.read(p)
        with monkeypatch.context() as m:
            for owner, name in PATCHED:
                m.setattr(owner, name, refuse(f"{owner.__name__}.{name}"))

            # 1. the live units, each key once
            d0 = record.thaw()
            l0 = logdata(record)
            lu = twice(live_units, record)
            keys = [u["key"] for u in lu]
            assert len(set(keys)) == len(keys), (p, keys)

            # 2. the resolved cut and every fact of it
            rc = tried(resolved_cut, record)
            if rc is None:
                no_cut.append(p)
            else:
                # none of these refuses (S-651's errors): a refusal here fails the test
                twice(unit_waves, rc)
                twice(drift, record, rc)
                twice(retired_citations, record, rc)
                cy = twice(unit_cycle, rc)
                if cy is not None:
                    assert len(cy) >= 2 and cy[0] == cy[-1], (p, cy)
                twice(dead_end_body, record, rc)

            # 3. the work-unit answer of every live unit
            for k in keys:
                tried(work_unit_answer, record, rc, k)

        # 4. the record held and unchanged, nothing opened
        assert rt.store.read(p) is record, p
        assert record.thaw() == d0, p
        assert logdata(record) == l0, p
        assert opened == [], (p, opened)
    print(f"projects with no resolved cut (none or refused): {len(no_cut)} {no_cut!r}")

    # Part 2: a cut, unpatched, on the first project that admits a module and a cut line
    P = S0 = rec1 = line1 = None
    before = None
    tried_projects = []
    for p in rt.store.project_names():
        if p not in projects:
            continue
        ids = spine_S(p)
        if not ids:
            continue
        tried_projects.append(p)
        if not 200 <= status("declare_module", {"project": p, "path": FIRST, "implements": [ids[0]],
                                                "actor": ACTOR}) < 300:
            continue
        rec = rt.store.read(p)
        path = record_path(rt.config.root, p).parent / CUT_LOG_NAME
        bytes0 = path.read_bytes() if path.is_file() else None
        try:
            line, _answer = cut_line(rec, at1, None)
        except Refused:
            continue
        P, S0, rec1, line1, before = p, ids[0], rec, line, (path, bytes0)
        break
    assert P is not None, f"no project admits a module and a cut line; tried {tried_projects!r}"
    print(f"cut project: {P}")

    # 5. the line's time and number; nothing written
    assert line1["at"] == format_time(at1) and type(line1["at"]) is float, line1
    assert type(line1["seq"]) is int, line1
    log = rec1.logs.get(CUT_LOG_NAME)
    last = log.lines[-1] if log is not None and log.lines else None
    if last is not None and isinstance(last.doc, Mapping) and type(last.doc.get("seq")) is int:
        assert line1["seq"] == last.doc["seq"] + 1, (line1["seq"], last.doc["seq"])
    assert rt.store.read(P) is rec1, P
    path, bytes0 = before
    assert (path.read_bytes() if path.is_file() else None) == bytes0, "cut_line wrote the cut log"

    # 6. appended, the resolved cut is that line and its waves hold every live unit once
    rt.store.append_lines(P, CUT_LOG_NAME, [line1])
    rec2 = rt.store.read(P)
    rc2 = resolved_cut(rec2)
    live2 = [u["key"] for u in live_units(rec2)]
    assert live2, f"{P} has no live unit after declaring {FIRST}"
    assert rc2["seq"] == line1["seq"], (rc2["seq"], line1["seq"])
    f2 = flat(unit_waves(rc2))
    assert len(f2) == len(set(f2)), f2
    assert sorted(f2) == sorted(live2), (f2, live2)

    # 7. a second line, one seq on, its key-only units filled when resolved
    line2, _ans2 = cut_line(rec2, at2, None)
    assert line2["seq"] == line1["seq"] + 1, (line1["seq"], line2["seq"])
    assert line2["at"] == format_time(at2), line2
    rt.store.append_lines(P, CUT_LOG_NAME, [line2])
    rec2b = rt.store.read(P)
    rc2b = resolved_cut(rec2b)
    assert rc2b["seq"] == line2["seq"], (rc2b["seq"], line2["seq"])
    assert sorted(flat(unit_waves(rc2b))) == sorted(live2), (plain(unit_waves(rc2b)), live2)

    # 8. a module file added moves the drift
    assert 200 <= status("declare_module", {"project": P, "path": SECOND, "implements": [S0], "actor": ACTOR}) < 300
    rec3 = rt.store.read(P)
    assert plain(live_units(rec3)) != plain(live_units(rec2b)), f"declaring {SECOND} changed no live unit"
    assert plain(drift(rec3, rc2b)) != plain(drift(rec2b, rc2b)), "a module file added moved no drift"

    assert fake.requests == [], fake.requests
