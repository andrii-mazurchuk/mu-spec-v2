"""The counts reads, mu_spec.counts: stats_metrics, structure_metrics and their binding (T-826).

A plain unit test over a fake store: the graph engine names mu_spec.counts imports are patched on
it, so no stored layout is needed. store_root is the resolved projects location, never its text;
that the module itself reads no path holder is checked over its source. Modules under test are
imported inside the test, so a module not yet written fails only the tests that need it.
"""

import ast
import dataclasses
import json
import os
import pathlib
from types import SimpleNamespace

import pytest


class FakeStore:
    """A store whose listing and reads the step sets; every method call is noted in calls."""

    def __init__(self):
        self.calls: list[str] = []
        self.names: list[str] = []
        self.records: dict[str, object] = {}
        self.unreadable = False

    def projects_unreadable(self):
        self.calls.append("projects_unreadable")
        return self.unreadable

    def project_names(self):
        self.calls.append("project_names")
        return list(self.names)

    def read(self, name):
        self.calls.append("read")
        found = self.records[name]
        if isinstance(found, BaseException):
            raise found
        return found

    def read_inbox(self):
        self.calls.append("read_inbox")

    def read_issues(self):
        self.calls.append("read_issues")


def test_stats_metrics_over_fake_store(monkeypatch, tmp_path):
    from mu_spec import contract, counts
    from mu_spec.codec import RecordUnreadable
    from mu_spec.config import ROOT_NAME, VALUE_FIELDS, VALUE_NAMES
    from mu_spec.counts import (
        PATH_HOLDERS_UNREAD,
        STATS_KEYS,
        STRUCTURE_KEYS,
        VANISHED,
        CountsRefused,
        CountsUnavailable,
        bind_counts,
        bind_structure,
        stats_metrics,
        structure_metrics,
    )
    from mu_spec.outside import load_config

    rec_p, rec_q = object(), object()
    V_p = SimpleNamespace(entries=[object() for _ in range(6)], slices={"x": ["B-1"], "y": ["B-2"]}, modules={})
    V_q = SimpleNamespace(entries=[object() for _ in range(9)], slices={"z": []}, modules={})
    views = {id(rec_p): V_p, id(rec_q): V_q}
    live = {
        id(V_p): {"I": {"I-1"}, "B": {"B-1", "B-2"}, "S": {"S-1"}},
        id(V_q): {"B": {"B-3"}, "A": {"A-1"}, "S": {"S-2", "S-3"}},
    }
    monkeypatch.setattr(counts, "view_of", lambda record: views[id(record)])
    monkeypatch.setattr(counts, "live_ids", lambda V, l: set(live[id(V)].get(l, set())))
    monkeypatch.setattr(counts, "gate_report", lambda V: {"sound": True, "complete": True, "clean": True,
                                                         "findings": [], "cosmetic": [], "slice_findings": []})
    monkeypatch.setattr(counts, "waves", lambda V: {"waves": [], "wave_of": {}, "unschedulable": [],
                                                   "chain": False})

    # a real Config whose root is the unresolved text 'a/../r' under the working directory, its
    # root_text something else entirely: store_root must be the resolved root, never either text
    monkeypatch.chdir(tmp_path)
    loaded, _ = load_config({ROOT_NAME: "a/../r"}, pathlib.Path("."))
    config = dataclasses.replace(loaded, root=pathlib.Path("a/../r"), root_text="R:/projects-text",
                                 git_sha="abc123")
    want = os.path.realpath(tmp_path / "r")

    def store_of(names, records=None):
        store = FakeStore()
        store.names = list(names)
        store.records = dict(records or {})
        return store

    # 1. two projects: live entries counted through live_ids, zero layers left out
    store = store_of(["p", "q"], {"p": rec_p, "q": rec_q})
    m = stats_metrics(store, config)
    assert len(STATS_KEYS) == 12
    assert list(m) == list(STATS_KEYS)
    assert m["projects"] == 2
    assert m["entries"] == 8
    assert m["entries_by_layer"] == {"architecture": 1, "behaviour": 3, "intent": 1, "spec": 3}
    assert list(m["entries_by_layer"]) == ["architecture", "behaviour", "intent", "spec"]
    assert m["slices"] == 3
    assert m["modules"] == 0
    assert m["unimplemented_spec"] == 3
    assert m["open_issues"] == 0
    assert m["semantic_issues"] == 0
    assert m["change_locality_mean"] is None
    assert m["corrections_by_layer"] == {}
    assert m["store_root"] == want
    assert m["git_sha"] == "abc123"

    # 2. no project: zeros and null, and JSON-encodable
    store = store_of([])
    m = stats_metrics(store, config)
    assert m["projects"] == 0
    assert m["entries"] == 0
    assert m["entries_by_layer"] == {}
    assert m["slices"] == 0
    assert m["change_locality_mean"] is None
    json.dumps(m)
    s = structure_metrics(store_of([]))
    assert s == {"projects": 0, "projects_sound": 0, "projects_complete": 0, "max_wave_depth": 0,
                 "chain_projects": 0}
    assert list(s) == list(STRUCTURE_KEYS)

    # 3. a listed project read as None: 404 VANISHED, on both reads
    assert VANISHED == {"error": "unknown project ''"}
    with pytest.raises(CountsRefused) as caught:
        stats_metrics(store_of(["p"], {"p": None}), config)
    assert caught.value.status == 404
    assert caught.value.body == VANISHED
    with pytest.raises(CountsRefused) as caught:
        structure_metrics(store_of(["p"], {"p": None}))
    assert caught.value.status == 404
    assert caught.value.body == VANISHED

    # 4. an unreadable record: 400 with its reason
    with pytest.raises(CountsRefused) as caught:
        stats_metrics(store_of(["p"], {"p": RecordUnreadable("x", "bad")}), config)
    assert caught.value.status == 400
    assert caught.value.body == {"error": "bad"}

    # 5. any other error: CountsUnavailable, and no other type
    with pytest.raises(Exception) as caught:
        stats_metrics(store_of(["p"], {"p": OSError("disk")}), config)
    assert type(caught.value) is CountsUnavailable

    # 6. an unreadable projects location: CountsUnavailable before any read
    store = store_of(["p"], {"p": rec_p})
    store.unreadable = True
    with pytest.raises(CountsUnavailable):
        stats_metrics(store, config)
    assert "read" not in store.calls

    # 7. the refusals are mu_spec.contract's own classes
    assert counts.CountsRefused is contract.CountsRefused
    assert counts.CountsUnavailable is contract.CountsUnavailable

    # 8. binding reads nothing until called
    store = store_of(["p", "q"], {"p": rec_p, "q": rec_q})
    runtime = SimpleNamespace(store=store, config=config)
    r = bind_counts(runtime)
    t = bind_structure(runtime)
    assert store.calls == []
    assert r() == stats_metrics(store, config)
    assert t() == structure_metrics(store)

    # 9. the module's own source reads no path holder and resolves nothing itself
    from sweeps.source import sweep

    source_path = pathlib.Path(counts.__file__)
    tree = ast.parse(source_path.read_text(encoding="utf-8"))
    holders = sorted({node.attr for node in ast.walk(tree)
                      if isinstance(node, ast.Attribute) and node.attr in PATH_HOLDERS_UNREAD})
    assert holders == [], holders
    realpath_calls = [node.lineno for node in ast.walk(tree) if isinstance(node, ast.Call) and (
        (isinstance(node.func, ast.Name) and node.func.id == "realpath")
        or (isinstance(node.func, ast.Attribute) and node.func.attr == "realpath"))]
    assert realpath_calls == [], realpath_calls
    on_counts = [f for f in sweep(source_path.parent.parent)
                 if f.subject == "mu_spec.counts" or f.subject.startswith("mu_spec.counts ->")]
    assert on_counts == [], on_counts

    # 10. every combination of the root override and the state directory: the resolved root
    state_name = VALUE_NAMES[VALUE_FIELDS.index("state_dir")]
    roots = {"absent": None, "absolute": str(tmp_path / "abs" / ".." / "abs-root"), "relative": "rel/../root"}
    states = {"absent": None, "relative": "st"}
    cwd = pathlib.Path(os.getcwd())
    for root_case, root_value in roots.items():
        for state_case, state_value in states.items():
            environ = {}
            if root_value is not None:
                environ[ROOT_NAME] = root_value
            if state_value is not None:
                environ[state_name] = state_value
            cfg, _ = load_config(environ, cwd)
            got = stats_metrics(store_of([]), cfg)["store_root"]
            assert got == os.path.realpath(cfg.root), (root_case, state_case, got)
