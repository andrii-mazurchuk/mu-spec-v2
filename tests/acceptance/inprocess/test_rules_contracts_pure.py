"""The contract-check engine's functions are pure over every project of a restored acceptance copy,
gated on soundness and keyed by the live units, each mapped to its preview ticket's contract, and
would_ship of a record against itself is [] unless something has shipped and the record is unsound
(T-806).

An in-process check over the stored copy (S-655's second kind): it runs only the rebuilt package, in
the test process, which the subtree's rebuilt_package fixture checks is imported from the rebuilt
install. It launches no unit, never calls call or compare_reads and imports nothing of the start
check: the working copy is made with shutil.copytree. Each project's record is read through the
rebuilt Store; from then until its steps end every way of opening, listing or statting a file is
patched to raise, so an engine function that reads anything but its arguments fails. Every function is
called twice on the same arguments, and must answer alike, or refuse alike with a catalogue refusal,
and leave the record and every log's data as they were. Modules under test are imported inside the
test, so a module not yet written fails only the tests that need it.
"""

import builtins
import io
import os
import shutil
from collections.abc import Mapping
from pathlib import Path

PATCHED = ((builtins, "open"), (io, "open"), (os, "open"), (os, "listdir"), (os, "scandir"), (os, "stat"))


def plain(value: object) -> object:
    """A frozen value as plain dicts and lists."""
    if isinstance(value, Mapping):
        return {k: plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(v) for v in value]
    return value


def logdata(record) -> dict:
    return {name: log.data for name, log in record.logs.items()}


def tree_bytes(top: Path) -> dict[str, bytes]:
    """Relative path -> bytes of every file under top."""
    return {p.relative_to(top).as_posix(): p.read_bytes() for p in sorted(top.rglob("*")) if p.is_file()}


class FakeGitHub:
    """A GitHubClient stand-in that records every request it is given."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, str, object]] = []

    def request(self, method, path, body=None):
        self.requests.append((method, path, body))
        raise AssertionError(f"the engine reached GitHub: {method} {path}")


def test_contracts_engine_over_acceptance_copy(acceptance_inputs, tmp_path, monkeypatch):
    from mu_spec.rules.contracts import (
        contracts,
        keyed_by_lineage,
        preview_contract,
        preview_ticket,
        shipped_units,
        would_ship,
    )

    from mu_spec.codec import SHIP_LOG_NAME, ProjectRecord
    from mu_spec.refusals import CATALOGUE, Refused
    from mu_spec.registry import build_runtime
    from mu_spec.rules.graph import gate_report, view_of
    from mu_spec.rules.units import live_units, resolved_cut, work_unit_answer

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
            raise AssertionError(f"a contracts function called {name}{args!r}")
        return raised

    sound_projects, sound_with_live, unsound, shipped, no_cut = [], [], [], [], []
    for p in projects:
        record = rt.store.read(p)
        with monkeypatch.context() as m:
            for owner, name in PATCHED:
                m.setattr(owner, name, refuse(f"{owner.__name__}.{name}"))

            # 1. the starting state, the gate and the live keys
            d0 = record.thaw()
            l0 = logdata(record)
            sound = bool(gate_report(view_of(record))["sound"])
            live = {u["key"] for u in live_units(record)}
            (sound_projects if sound else unsound).append(p)
            try:
                rc = resolved_cut(record)
            except Refused as r:
                assert r.refusal.name in CATALOGUE, (p, r.refusal.name)
                no_cut.append((p, r.refusal.name))
                rc = None

            if rc is not None:
                # 2. shipped units and their lineage keys, keyed only by live units
                su = twice(shipped_units, record)
                if su:
                    shipped.append(p)
                kl = twice(keyed_by_lineage, record, su)
                assert set(kl) <= live, (p, sorted(set(kl) - live))

                # 3. contracts: None exactly when unsound, otherwise keyed by exactly the live units
                c = twice(contracts, record)
                assert (c is None) == (not sound), (p, sound, c is None)
                if c is not None:
                    assert set(c) == live, (p, sorted(set(c) ^ live))
                    assert all(isinstance(v, str) for v in c.values()), p

                # 4. a record against itself moves no contract: [] with nothing shipped or when sound, None
                # only when something has shipped and the record is unsound
                ws = twice(would_ship, record, record)
                if not su or sound:
                    assert ws is not None and plain(ws) == [], (p, bool(su), sound, plain(ws))
                else:
                    assert ws is None, (p, plain(ws))

                # 5. every live unit's ticket and contract, and contracts maps it to that contract
                for k in sorted(live):
                    a = work_unit_answer(record, resolved_cut(record), k)
                    t = twice(preview_ticket, record, a)
                    pc = twice(preview_contract, t)
                    assert isinstance(pc, str), (p, k, type(pc))
                    if c is not None:
                        assert pc == c[k], (p, k)
                if sound and live:
                    sound_with_live.append(p)

                # 6. with its Ship log removed, nothing has shipped
                r0 = ProjectRecord.from_doc(p, d0, {n: lg for n, lg in record.logs.items() if n != SHIP_LOG_NAME},
                                            record.keys, record.files)
                assert shipped_units(r0) == (), (p, plain(shipped_units(r0)))

        # 7. the record held and unchanged, nothing opened
        assert rt.store.read(p) is record, p
        assert record.thaw() == d0, p
        assert logdata(record) == l0, p
        assert opened == [], (p, opened)

    print(f"unsound projects: {len(unsound)} {unsound!r}")
    print(f"projects with shipped units: {len(shipped)} {shipped!r}")
    print(f"projects whose resolved cut refused: {len(no_cut)} {no_cut!r}")
    assert sound_projects, f"no project is sound; read {projects!r}"
    assert sound_with_live, f"no sound project has a live unit; sound {sound_projects!r}"
    assert fake.requests == [], fake.requests
    assert tree_bytes(W) == tree_bytes(Path(acceptance_inputs.staged_store)), "a file under the copy changed"
