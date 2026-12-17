"""StoreSlicingFacts reads the stored proposal state and behaviour files, and lays given slices over the
existing slicing, over a restored acceptance copy (T-684).

An in-process check over the stored copy (S-519's second kind): it runs only the rebuilt package, in
the test process, which the subtree's rebuilt_package fixture checks is imported from the rebuilt
install. It launches no unit and imports nothing of the start check: the working copy is made with
shutil.copytree and read through the rebuilt Store. Every file under the copy must be left as it was.
Modules under test are imported inside the test, so a module not yet written fails only the tests that
need it.
"""

import os
import re
import shutil
from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace

import pytest

OV = "overlapping_membership"
CYCLE = "dependency_cycle"
TAIL = ". An entry belongs to exactly one slice -- slices define write ownership, and two owners is no owner"
NEW = "~new"  # sorts after every name made of letters, digits, '-' and '_'
NO_PROJECT_TEXT = ("no acceptance project has at least two slices with a member in the first of them by name "
                   "order and no overlapping_membership finding over its existing slicing")
STATE_BYTES = b'{"status":"pending","proposal":{"a":["B-1"]},"note":""}'
HELD_BYTES = b'{"id":"B-2"}\n{"id":"B-1"}\n'
# the running unit's identifier: a layer letter, either separator, a number from 1; written with a hyphen
ID_PATTERN = re.compile(r"^([IBAST])[-·]([0-9]+)$")


def canonical(text: object) -> str | None:
    """text in the spelling the running unit writes; None when it does not parse."""
    m = ID_PATTERN.match(text.strip() if isinstance(text, str) else "")
    if m is None or int(m.group(2)) < 1:
        return None
    return f"{m.group(1)}-{int(m.group(2)):02d}"


def plain(value: object) -> object:
    """A frozen value as plain dicts and lists."""
    if isinstance(value, Mapping):
        return {k: plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(v) for v in value]
    return value


def snap(root: Path) -> dict[str, tuple[bytes, int]]:
    return {p.relative_to(root).as_posix(): (p.read_bytes(), os.stat(p).st_mtime_ns)
            for p in sorted(root.rglob("*")) if p.is_file()}


def ov(findings) -> list:
    return [f for f in findings if f[0] == OV]


def test_store_slicing_facts(acceptance_inputs, tmp_path):
    from mu_spec.slicing import EMPTY_STATE, HELD_FILE, bind_slicing

    from mu_spec.codec import PROPOSAL_NAME, ProjectRecord, decode_stored_file
    from mu_spec.rules.graph import live_ids, view_of
    from mu_spec.store import Store

    # Arrange: the copy, the store over its projects location, the facts
    state = tmp_path / "state"
    shutil.copytree(acceptance_inputs.staged_store, state)
    before = snap(state)
    projects = state / "projects"
    store = Store(SimpleNamespace(root=projects, root_text=str(projects)))
    facts = bind_slicing(SimpleNamespace())

    P = r = V = None
    for n in store.project_names():
        rn = store.read(n)
        if rn is None:
            continue
        vn = view_of(rn)
        names = sorted(vn.slices)
        if len(names) < 2 or not vn.slices[names[0]]:
            continue
        if ov(facts.slice_findings(rn, {})):
            continue
        P, r, V = n, rn, vn
        break
    if P is None:
        pytest.fail(NO_PROJECT_TEXT, pytrace=False)
    x, y = sorted(V.slices)[:2]
    m = V.slices[x][0]
    print(f"project {P!r}: x={x!r}, y={y!r}, m={m!r}")

    def rec(files):
        return ProjectRecord.from_doc(P, r.doc, logs=r.logs, keys=None, files=files)

    def sf(relpath, data):
        return decode_stored_file(relpath, "scratch/" + relpath, data)

    # 1. the proposal state: absent and unparsable read as EMPTY_STATE, a stored one as it lies
    assert EMPTY_STATE == {}
    assert facts.proposal_state(rec({})) == EMPTY_STATE
    assert facts.proposal_state(rec({PROPOSAL_NAME: sf(PROPOSAL_NAME, b"not json")})) == {}
    held_state = facts.proposal_state(rec({PROPOSAL_NAME: sf(PROPOSAL_NAME, STATE_BYTES)}))
    assert isinstance(held_state, Mapping), type(held_state)
    assert plain(held_state) == {"status": "pending", "proposal": {"a": ["B-1"]}, "note": ""}, held_state
    assert list(held_state) == ["status", "proposal", "note"], list(held_state)

    # 2. every stored entry id in its canonical spelling, superseded ones included
    ids = facts.entry_ids(r)
    assert isinstance(ids, frozenset), type(ids)
    carried = {c for c in (canonical(e.get("id")) for e in V.entries) if c is not None}
    assert ids == frozenset(carried), sorted(set(ids) ^ carried)
    live = {i for layer in "IBAST" for i in live_ids(V, layer)}
    retired = carried - live
    if retired:
        assert ids & retired, sorted(retired)
    print(f"ids not live in any layer: {len(retired)}")

    # 3. a given slice laid over the existing slicing: one overlap, cycles first, triples of str
    f = facts.slice_findings(r, {y: list(V.slices[y]) + [m]})
    assert ov(f) == [(OV, x, m + " is a member of " + x + ", " + y + TAIL)], f
    for finding in f:
        assert isinstance(finding, tuple) and len(finding) == 3, finding
        assert all(isinstance(part, str) for part in finding), finding
    kinds = [finding[0] for finding in f]
    if CYCLE in kinds and OV in kinds:
        assert max(i for i, k in enumerate(kinds) if k == CYCLE) < min(i for i, k in enumerate(kinds) if k == OV), kinds

    # 4. a given slice replaces the stored one of the same name, never merges with it
    f = facts.slice_findings(r, {x: [], y: list(V.slices[y]) + list(V.slices[x])})
    assert ov(f) == [], f

    # 5. existing slices the map does not name stay
    assert min(x, NEW) == x
    f = facts.slice_findings(r, {NEW: [m]})
    assert (OV, x, m + " is a member of " + x + ", " + NEW + TAIL) in f, f

    # 6. a slice given as stored changes nothing
    assert facts.slice_findings(r, {}) == facts.slice_findings(r, {y: list(V.slices[y])})

    # 7. held and slice behaviour read their files' docs in stored order
    assert HELD_FILE == "behaviour/_unassigned.jsonl"
    assert facts.held_behaviour(rec({})) == ()
    held = facts.held_behaviour(rec({HELD_FILE: sf(HELD_FILE, HELD_BYTES)}))
    assert isinstance(held, tuple) and plain(held) == [{"id": "B-2"}, {"id": "B-1"}], held
    sliced = rec({"behaviour/s1.jsonl": sf("behaviour/s1.jsonl", b'{"id":"B-3"}\n')})
    s1 = facts.slice_behaviour(sliced, "s1")
    assert isinstance(s1, tuple) and plain(s1) == [{"id": "B-3"}], s1
    assert facts.slice_behaviour(sliced, "s2") == ()

    # 8. nothing under the copy changed
    after = snap(state)
    assert sorted(after) == sorted(before), sorted(set(after) ^ set(before))
    assert [k for k in before if after[k] != before[k]] == []
