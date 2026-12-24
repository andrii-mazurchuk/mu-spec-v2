"""On fixture views, the graph engine finds orphans, transitive supersession reach, preserving
successors, repointing, slice cycles, same-wave edges and bad splits (T-804).

An in-process check under the subtree's rules (S-655): it runs only the rebuilt package, in the test
process, which the subtree's rebuilt_package fixture checks is imported from the rebuilt install. It
launches no unit and calls no read or write handler: the engine of mu_spec.rules.graph is judged on
its own. The precondition reads a working copy of the restored acceptance store through the rebuilt
Store, so the fixture's field forms are the stored ones; every other step works on the fixture view
V0, whose identifiers are written zero-padded, as stored. Modules under test are imported inside the
test, so a module not yet written fails only the tests that need it.
"""

import shutil
from collections.abc import Mapping

MODULE = "gd/s1.py"


def plain(value: object) -> object:
    """value with every Mapping turned to a dict and every tuple to a list."""
    if isinstance(value, Mapping):
        return {k: plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(v) for v in value]
    return value


class NoGitHub:
    """A GitHubClient stand-in: this check never reaches GitHub."""

    def request(self, method, path, body=None):
        raise AssertionError(f"the check reached GitHub: {method} {path}")


def entry(identifier: str, derives: list[str], depends: list[str] | None = None, **extra: object) -> dict:
    layer = identifier.split("-")[0]
    return {"id": identifier, "layer": layer, "title": identifier.lower(), "derives_from": derives,
            "depends_on": depends or [], **extra}


def fixture_view():
    """V0: one intent, three behaviours, four architectures, six specs and two tests in three slices."""
    from mu_spec.rules.graph import GraphView

    entries = (
        entry("I-01", []),
        entry("B-01", ["I-01"]), entry("B-02", ["I-01"]), entry("B-03", ["I-01"]),
        entry("A-01", ["B-01"]), entry("A-02", ["B-02"]), entry("A-04", ["B-03"]),
        entry("A-03", ["B-01"], ["A-02"]),
        entry("S-01", ["A-01"]), entry("S-02", ["A-01"], ["S-01"]), entry("S-06", ["A-01"], ["S-02"]),
        entry("S-03", ["A-01"]), entry("S-04", ["A-01"], ["S-03"]), entry("S-05", ["A-01"], ["S-04"]),
        entry("T-01", ["S-01"]), entry("T-02", ["S-06"]),
    )
    slices = {
        "one": ("B-01", "A-01", "A-03", "S-01", "S-02", "S-03", "S-04", "S-05", "S-06"),
        "two": ("B-02", "A-02"),
        "three": ("B-03", "A-04"),
    }
    return GraphView(entries, slices, ({"path": MODULE, "implements": ("S-01",)},))


def test_graph_facts_on_fixture_views(acceptance_inputs, tmp_path, monkeypatch):
    from mu_spec.registry import build_runtime
    from mu_spec.rules.graph import (
        Graph,
        gate_report,
        new_edge_findings,
        repoint_modules,
        same_wave_edges,
        slice_findings,
        split_view,
        supersession_facts,
        tests_of_dependents,
        view_of,
        with_entries,
    )

    # Precondition: on the restored acceptance copy some entry supersedes an id (a str) and derives
    # from a non-empty list, so the fixture's forms are the stored ones
    W = tmp_path / "work"
    shutil.copytree(acceptance_inputs.staged_store, W)
    monkeypatch.setenv("MU_SPEC_ROOT", str(W / "projects"))
    monkeypatch.setenv("HOLONIC_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("MU_SPEC_PORT", "9100")
    monkeypatch.delenv("MU_SPEC_GITHUB_TOKEN", raising=False)
    rt = build_runtime(ship_builder=lambda client: object(), github=NoGitHub())
    stored = []
    for p in rt.store.project_names():
        try:
            record = rt.store.read(p)
        except Exception:  # noqa: BLE001, S112 -- an unreadable project holds no precondition entry
            continue
        stored += [e for e in view_of(record).entries
                   if isinstance(e.get("supersedes"), str) and e["supersedes"]
                   and isinstance(e.get("derives_from"), (list, tuple)) and e["derives_from"]]
    assert stored, "no entry of the acceptance copy supersedes an id and derives from one"

    V0 = fixture_view()

    def W(e: dict, s: str | None):
        return with_entries(V0, [e], s)

    # 1. the fixture is sound and its slices hold
    assert gate_report(V0)["sound"] is True, plain(gate_report(V0))
    assert plain(slice_findings(V0)) == []

    # 2. an orphan and a broken edge are found; an entry deriving from a live parent is not
    orphan = W(entry("S-08", []), "one")
    assert plain(new_edge_findings(V0, orphan)) != []
    assert plain(new_edge_findings(V0, W(entry("S-08", ["A-999999"]), "one"))) != []
    assert plain(new_edge_findings(V0, W(entry("S-08", ["A-01"]), "one"))) == []
    assert gate_report(orphan)["sound"] is False, plain(gate_report(orphan))

    # 3. a supersession reaches tests two hops away and strands direct dependents only
    Su = entry("S-07", ["A-01"], supersedes="S-01")
    assert Graph(W(Su, "one")).superseded_by("S-01") is not None
    assert "T-02" in plain(tests_of_dependents(Graph(V0), ["S-01"]))
    assert plain(supersession_facts(V0, W(Su, "one"), ["S-07"])) == {
        "blast_radius": ["T-01"],
        "restate_or_keep": ["T-01"],
        "dependents_stranded": ["S-02"],
        "tests_of_dependents": ["T-02"],
    }
    kept = dict(Su, preserves_interface=True)
    assert plain(supersession_facts(V0, W(kept, "one"), ["S-07"]))["dependents_stranded"] == []

    # 4. a module on the retired id is repointed, was and now as id lists
    m, r = repoint_modules(V0.modules, {"S-01": "S-07"})
    assert plain(m[0]["implements"]) == ["S-07"]
    assert plain(r) == [{"module": MODULE, "was": ["S-01"], "now": ["S-07"]}]

    # 5. a slice cycle is found; a same-wave edge is found against the waves before the amendment
    assert plain(slice_findings(W(entry("A-05", ["B-02"], ["A-01"]), "two"))) != []
    side = [entry("A-06", ["B-03"], ["A-02"])]
    assert plain(same_wave_edges(V0, side, "three")) != []
    assert plain(same_wave_edges(V0, side, "one")) == []

    # 6. a split that closes a cycle is found; one that does not is not
    assert plain(slice_findings(split_view(V0, "one", "y", ["S-04"]))) != []
    assert plain(slice_findings(split_view(V0, "one", "w", ["S-05"]))) == []
