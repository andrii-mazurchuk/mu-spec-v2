"""The store scan runs once per committed state of a project's record (T-845).

An in-process check over the stored copy (S-655's second kind): it runs only the rebuilt package, in
the test process, which the subtree's rebuilt_package fixture checks is imported from the rebuilt
install. It launches no unit. The working copy is made by S-692's restore; the store is built from
load_config over that copy, and the runtime is a stand-in holding only what the reads touch.
mu_spec.reads.graph.scan_store is wrapped to count its calls: 100 get_entry reads scan once, an equal
reinstall and a fresh equal record per read reuse that scan, the cache is per project, and a changed
stored file scans again. The arrangement's own get_spine of P is followed by a read of a changed
state of P, so P's cache entry holds another state when the counting starts. Modules under test are
imported inside the test, so a module not yet written fails only the tests that need it.
"""

import datetime
import types

READS = 100
START = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)


class FreshStore:
    """The store, save that read(project) returns make(the held record): a new object on every call."""

    def __init__(self, store, project, make) -> None:
        self.store = store
        self.project = project
        self.make = make

    def read(self, project):
        record = self.store.read(project)
        return self.make(record) if project == self.project else record

    def __getattr__(self, name):
        return getattr(self.store, name)


def test_store_check_scans_each_state_once(acceptance_inputs, tmp_path, monkeypatch):
    from mu_spec.codec import (
        FILE_LINES,
        ProjectRecord,
        decode_project_log,
        decode_stored_file,
        encode_stored_file,
        thaw_value,
    )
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

    def rt(s):
        return types.SimpleNamespace(config=config, clock=FixedClock(START), store=s, registry=None, ship=None)

    get = graph.get_entry

    # P: the readable project whose held record holds the most entries (ties: first in name order)
    names = store.project_names()
    sizes: dict[str, int] = {}
    for p in names:
        try:
            record = store.read(p)
        except Exception:  # noqa: BLE001, S112 -- a project the store could not read is never P or Q
            continue
        if record is not None:
            sizes[p] = sum(1 for f in record.files.values() if f.form == FILE_LINES
                           for line in f.lines if line.doc is not None)
    assert sizes and max(sizes.values()) > 0, f"no project of the copy holds an entry; names {names!r}"
    P = max(sizes, key=lambda p: (sizes[p], -names.index(p)))
    spine = graph.get_spine(rt(store), {"project": P})
    assert spine.status == 200, (P, spine)
    IDS = [row["id"] for row in spine.body["spine"]]
    assert IDS, f"get_spine of {P} lists no entry"
    E = IDS[0]

    def fresh(r, files=None):
        stored = {k: decode_stored_file(k, f.location, f.data) for k, f in r.files.items()}
        stored.update(files or {})
        return ProjectRecord.from_doc(
            P, r.thaw(), {n: decode_project_log(lg.location, lg.data) for n, lg in r.logs.items()},
            None if r.keys is None else decode_project_log(r.keys.location, r.keys.data), stored,
        )

    # the changed state of step 5: F's first line with a doc, its title given ' x'
    held = store.read(P)
    F = min((k for k, f in held.files.items() if f.form == FILE_LINES and any(ln.doc is not None for ln in f.lines)),
            default=None)
    assert F is not None, f"{P} holds no entry file with a readable line"
    docs = [thaw_value(ln.doc) for ln in held.files[F].lines if ln.doc is not None]
    docs[0]["title"] = docs[0]["title"] + " x"
    changed_file = decode_stored_file(F, held.files[F].location, encode_stored_file(F, docs))

    def changed(r):
        return fresh(r, {F: changed_file})

    # the arrangement's get_spine of P left P's state in the cache: a read of the changed state replaces it
    graph.get_spine(rt(FreshStore(store, P, changed)), {"project": P})

    real = graph.scan_store
    calls: list[object] = []

    def counting(record):
        calls.append(record)
        return real(record)

    monkeypatch.setattr(graph, "scan_store", counting)
    args = {"project": P, "id": E}

    # 1. 100 reads of one held record: equal answers, one scan
    first = [get(rt(store), args) for _ in range(READS)]
    assert all(o == first[0] for o in first), P
    assert len(calls) == 1, f"{len(calls)} scans for {READS} reads of {P}'s one held record; 1 expected"

    # 2. a new held object of the same state: the same answers, no scan
    before = store.read(P)
    store.write_record(ProjectRecord.from_doc(P, before.thaw()))
    assert store.read(P) is not before, "write_record installed no new held object"
    second = [get(rt(store), args) for _ in range(READS)]
    assert all(o == first[0] for o in second), P
    assert len(calls) == 1, f"{len(calls)} scans after an equal reinstall of {P} and {READS} more reads; 1 expected"

    # 3. the cache is per project: Q's read scans once, P's following read reuses P's entry
    after = [q for q in names[names.index(P) + 1:] + names[:names.index(P)] if q in sizes]
    if after:
        Q = after[0]
        graph.get_spine(rt(store), {"project": Q})
        assert len(calls) == 2, f"a read of {Q} made {len(calls) - 1} scans; 1 expected"
        assert get(rt(store), args) == first[0], P
        assert len(calls) == 2, f"a read of {P} after {Q} scanned again; {P}'s state was the last checked for {P}"
    else:
        print(f"the copy holds only {P}: the per-project step is not reached")

    # 4. a fresh record of the same state on every read: answers unchanged, no scan
    calls.clear()
    SS = FreshStore(store, P, fresh)
    assert SS.read(P) is not SS.read(P), "the stand-in store handed out one object twice"
    for i in IDS:
        a = {"project": P, "id": i}
        assert get(rt(SS), a) == get(rt(store), a), (P, i)
    assert len(calls) == 0, f"{len(calls)} scans over {len(IDS)} reads of fresh records of {P}'s warm state; 0 expected"

    # 5. a changed stored file: one scan of the changed state, reused for every later id
    SS = FreshStore(store, P, changed)
    for i in IDS:
        get(rt(SS), {"project": P, "id": i})
    assert len(calls) == 1, f"{len(calls)} scans over {len(IDS)} reads of {P} with {F!r} changed; 1 expected"
