"""The graph engine's functions are pure over every project of a restored acceptance copy (T-739).

An in-process check over the stored copy (S-655's second kind): it runs only the rebuilt package, in
the test process, which the subtree's rebuilt_package fixture checks is imported from the rebuilt
install. It launches no unit, never calls call or compare_reads and imports nothing of the start
check: the working copy is made with shutil.copytree. Each project's record is read through the
rebuilt Store; from then until its steps end every way of opening, listing or statting a file is
patched to raise, so an engine function that reads anything but its arguments fails. Every function is
called twice on the same arguments, and must answer alike and leave its arguments, the record and
every stored file as they were. Identifiers are compared by letter and number, so 'B-11' and 'B·11'
are one identifier. Modules under test are imported inside the test, so a module not yet written fails
only the tests that need it.
"""

import builtins
import io
import os
import re
import shutil
from collections.abc import Mapping
from pathlib import Path

PATCHED = ((builtins, "open"), (io, "open"), (os, "open"), (os, "listdir"), (os, "scandir"), (os, "stat"))
SPLIT = "pure-split"
IDENT = re.compile(r"^([IBAST])[-·](\d+)$")


def plain(value: object) -> object:
    """A frozen value as plain dicts and lists."""
    if isinstance(value, Mapping):
        return {k: plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(v) for v in value]
    return value


def ident(s: object) -> object:
    """An identifier as (letter, number), whichever separator it is written with; anything else as it is."""
    match = IDENT.match(s) if isinstance(s, str) else None
    return (match.group(1), int(match.group(2))) if match else s


def canon(value: object) -> object:
    """plain(value) with every string, key or value, read as an identifier where it is one."""
    def walk(x: object) -> object:
        if isinstance(x, dict):
            return {ident(k): walk(v) for k, v in x.items()}
        if isinstance(x, list):
            return [walk(v) for v in x]
        return ident(x)
    return walk(plain(value))


def pv(view) -> dict:
    return {"entries": plain(view.entries), "slices": plain(view.slices), "modules": plain(view.modules)}


def twice(f, *args):
    """f called twice on the same arguments; the two results equal; the first returned."""
    a = f(*args)
    b = f(*args)
    assert plain(a) == plain(b), (getattr(f, "__name__", f), plain(a), plain(b))
    return a


def files(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


class FakeGitHub:
    """A GitHubClient stand-in that records every request it is given."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, str, object]] = []

    def request(self, method, path, body=None):
        self.requests.append((method, path, body))
        raise AssertionError(f"the engine reached GitHub: {method} {path}")


def test_engine_pure_over_acceptance_copy(acceptance_inputs, tmp_path, monkeypatch):
    from mu_spec.registry import build_runtime
    from mu_spec.rules.graph import (
        Graph,
        GraphView,
        gate_report,
        gates_delta,
        new_edge_findings,
        repoint_modules,
        same_wave_edges,
        slice_findings,
        split_view,
        supersession_facts,
        tests_of_dependents,
        view_of,
        waves,
        with_entries,
    )

    # Arrange: the copy and the runtime over it
    W = tmp_path / "work"
    shutil.copytree(acceptance_inputs.staged_store, W)
    copied = files(W)
    monkeypatch.setenv("MU_SPEC_ROOT", str(W / "projects"))
    monkeypatch.setenv("HOLONIC_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("MU_SPEC_PORT", "9100")
    monkeypatch.delenv("MU_SPEC_GITHUB_TOKEN", raising=False)
    sentinel = object()
    fake = FakeGitHub()
    rt = build_runtime(ship_builder=lambda client: sentinel, github=fake)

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

    with_entry, with_pair = 0, 0
    for p in projects:
        record = rt.store.read(p)
        with monkeypatch.context() as m:
            for owner, name in PATCHED:
                m.setattr(owner, name, refuse(f"{owner.__name__}.{name}"))

            # 1. the view, taken twice from the record alone
            d0 = record.thaw()
            v = twice(view_of, record)
            s0 = pv(v)
            assert isinstance(v, GraphView), (p, type(v))

            # 2. the graph walks
            if v.entries:
                with_entry += 1
                x = v.entries[0]["id"]
                g = Graph(v)
                twice(g.superseded_by, x)
                br = twice(g.blast_radius, [x])
                assert isinstance(br, list), (p, type(br))
                twice(tests_of_dependents, g, [x])

            # 3. the gates, the waves, the slice structure and the supersession facts
            gr = twice(gate_report, v)
            twice(gates_delta, gr, gr)
            twice(waves, v)
            twice(slice_findings, v)
            twice(supersession_facts, v, v, [])

            # 4. nothing added introduces nothing
            assert twice(new_edge_findings, v, v) == [], p
            assert twice(same_wave_edges, v, [], None) == [], p

            # 5. an empty map repoints nothing
            mods, rep = twice(repoint_modules, v.modules, {})
            assert canon(mods) == canon(v.modules), p
            assert rep == [], (p, rep)

            # 6. no entry added leaves the view as it was
            assert canon(pv(twice(with_entries, v, [], None))) == canon(s0), p

            # 7. one entry added, into the first slice when there is one
            e = {"id": "B-999999", "layer": "B", "title": "pure", "derives_from": [], "depends_on": []}
            s = next(iter(v.slices), None)
            w = twice(with_entries, v, [e], s)
            assert len(w.entries) == len(v.entries) + 1, p
            if s is not None:
                assert [ident(y) for y in w.slices[s]].count(("B", 999999)) == 1, (p, s, plain(w.slices[s]))
            assert e == {"id": "B-999999", "layer": "B", "title": "pure", "derives_from": [], "depends_on": []}, e

            # 8. a split moves its member
            t = next((n for n, ms in v.slices.items() if len(ms) >= 2), None)
            if t is not None:
                with_pair += 1
                member = v.slices[t][0]
                sv = twice(split_view, v, t, SPLIT, [member])
                assert ident(member) in map(ident, sv.slices[SPLIT]), (p, t, plain(sv.slices))
                assert ident(member) not in map(ident, sv.slices[t]), (p, t, plain(sv.slices))
                assert SPLIT not in v.slices, p

            assert pv(v) == s0, p
        assert rt.store.read(p) is record, p
        assert record.thaw() == d0, p
        assert opened == [], (p, opened)

    assert with_entry >= 1, "no readable project has a view with an entry"
    assert with_pair >= 1, "no readable project has a slice with two members"
    assert fake.requests == [], fake.requests
    after = files(W)
    assert sorted(after) == sorted(copied), sorted(set(after) ^ set(copied))
    assert [k for k in copied if after[k] != copied[k]] == []
