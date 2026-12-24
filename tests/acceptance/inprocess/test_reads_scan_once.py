"""A held record is scanned for corrupt-store refusals once per installed object (T-805).

An in-process check over the stored copy (S-655's second kind): it runs only the rebuilt package, in
the test process, which the subtree's rebuilt_package fixture checks is imported from the rebuilt
install. It launches no unit. The working copy is made by S-692's restore; the store is built from
load_config over that copy, and the runtime is a stand-in holding only what the reads touch.
mu_spec.reads.graph.scan_store is wrapped to count its calls: 100 get_entry reads of one held record
scan it once, a new install of equal bytes makes exactly one more scan, and the cache is per project.
The arrangement's reads go through a probe whose records are equal copies, never the held objects,
so nothing the arrangement does is in the cache when the counting starts. Modules under test are
imported inside the test, so a module not yet written fails only the tests that need it.
"""

import dataclasses
import datetime
import types

READS = 100
START = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)


class ProbeStore:
    """The store's reads, each record handed out as an equal copy that is never the held object."""

    def __init__(self, store) -> None:
        self.store = store

    def read(self, project):
        record = self.store.read(project)
        return None if record is None else dataclasses.replace(record)

    def __getattr__(self, name):
        return getattr(self.store, name)


def test_store_check_scans_each_record_once(acceptance_inputs, tmp_path, monkeypatch):
    from mu_spec.codec import ProjectRecord
    from mu_spec.outside import FixedClock, load_config
    from mu_spec.reads import graph
    from mu_spec.store import Store
    from startcheck.runner import restore

    # Arrange: the working copy, the store over it and the runtime stand-in
    check_root = tmp_path / "check"
    restore(str(check_root), acceptance_inputs.staged_store, acceptance_inputs.pristine_prompts)
    W = check_root / "store" / "projects"
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    config, problems = load_config({"MU_SPEC_ROOT": str(W)}, cwd)
    assert problems == (), problems
    store = Store(config)
    runtime = types.SimpleNamespace(config=config, clock=FixedClock(START), store=store, registry=None, ship=None)
    probe = types.SimpleNamespace(config=config, clock=FixedClock(START), store=ProbeStore(store),
                                  registry=None, ship=None)

    # P: the readable project with the most entries (ties: first in name order); E: its spine's first id
    names = store.project_names()
    readable, spines = [], {}
    for p in names:
        try:
            if store.read(p) is None:
                continue
        except Exception:  # noqa: BLE001, S112 -- a project the store could not read is never P or Q
            continue
        readable.append(p)
        spine = graph.get_spine(probe, {"project": p})
        if spine.status == 200:
            spines[p] = [row["id"] for row in spine.body["spine"]]
    candidates = [p for p in readable if spines.get(p)]
    assert candidates, f"no project of the copy has a spine with an entry; names {names!r}"
    P = max(candidates, key=lambda p: (len(spines[p]), -names.index(p)))
    E = spines[P][0]

    real = graph.scan_store
    calls: list[object] = []

    def counting(record):
        calls.append(record)
        return real(record)

    monkeypatch.setattr(graph, "scan_store", counting)
    args = {"project": P, "id": E}

    # 1. 100 reads of one held record: one answer, one scan
    first = [graph.get_entry(runtime, args) for _ in range(READS)]
    assert all((o.status, o.body) == (first[0].status, first[0].body) for o in first), P
    assert len(calls) == 1, f"{len(calls)} scans for {READS} reads of {P}'s one held record"

    # 2. a new held object of equal bytes: the same answers, exactly one more scan
    held = store.read(P)
    store.write_record(ProjectRecord.from_doc(P, held.thaw()))
    assert store.read(P) is not held, "write_record installed no new held object"
    second = [graph.get_entry(runtime, args) for _ in range(READS)]
    assert all(o == first[0] for o in second), P
    assert len(calls) == 2, f"{len(calls)} scans after a new install of {P} and {READS} more reads; 2 expected"

    # 3. the cache is per project: Q's read scans once, P's following read reuses P's last check
    after = [q for q in names[names.index(P) + 1:] + names[:names.index(P)] if q in readable]
    if after:
        Q = after[0]
        graph.get_spine(runtime, {"project": Q})
        assert len(calls) == 3, f"a read of {Q} made {len(calls) - 2} scans; 1 expected"
        assert graph.get_entry(runtime, args) == first[0], P
        assert len(calls) == 3, f"a read of {P} after {Q} scanned again; {P}'s record was the last checked for {P}"
    else:
        print(f"the copy holds only {P}: the per-project step is not reached")
