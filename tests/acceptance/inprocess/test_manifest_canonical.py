"""canonical_manifest writes the eight keys in order, members and implements as padded sorted sets, a
normalised repo, labels, pickup and delegation, and leaves the document it is given unchanged (T-890).

An in-process check over the stored copy: it runs only the rebuilt mu_spec.manifest, in the test
process, which the subtree's rebuilt_package fixture checks is imported from the rebuilt install. It
launches nothing; the staged copy is only read, as plain JSON, for the slice keys a stored manifest
uses. The module under test is imported inside the test, so its absence fails only this test.
"""

import copy
import json
import re
from pathlib import Path

ID_TEXT = re.compile(r"^[IBAST]-\d+$")
NO_SLICE_TEXT = ("no acceptance project's manifest.json has a slice of exactly two keys, one a non-empty list of "
                 "identifiers")


def slice_keys(projects: Path) -> tuple[str, str, dict]:
    """(MK, TK, ST): the member key, the other key and the slice, from the first project, in sorted() order,
    whose manifest has a slice of exactly two keys, one a non-empty list of identifier strings."""
    for name in sorted(p.name for p in projects.iterdir() if (p / "manifest.json").is_file()):
        doc = json.loads((projects / name / "manifest.json").read_text(encoding="utf-8"))
        slices = doc.get("slices") if isinstance(doc, dict) else None
        for st in (slices.values() if isinstance(slices, dict) else ()):
            if not isinstance(st, dict) or len(st) != 2:
                continue
            for mk, members in st.items():
                if (isinstance(members, list) and members
                        and all(isinstance(m, str) and ID_TEXT.match(m) for m in members)):
                    (tk,) = [k for k in st if k != mk]
                    return mk, tk, st
    raise AssertionError(NO_SLICE_TEXT)


def refusal(unloadable: type, call, *args) -> object:
    """The ManifestUnloadable call(*args) raises; fails when it returns or raises anything else."""
    try:
        got = call(*args)
    except unloadable as e:
        return e
    raise AssertionError(f"{call.__name__}{args!r} gave {got!r}, not ManifestUnloadable")


def test_canonical_manifest(acceptance_inputs):
    from mu_spec.manifest import (
        MANIFEST_KEYS,
        ManifestUnloadable,
        canonical_id,
        canonical_manifest,
    )

    MK, TK, ST = slice_keys(Path(acceptance_inputs.staged_store) / "projects")
    d = {
        "zz": 1,
        "project": "p",
        "slices": {"b": {MK: ["S-100", "S-99", "S-9", "S-09", "S-9", "S-10"]}, "a": dict(ST), "B": dict(ST)},
        "modules": {"z.py": ["S-9", "S-09"], "a.py": []},
        "allocation": {"S": 100},
        "labels": ["b", "a", "b"],
    }
    d0 = copy.deepcopy(d)
    c = canonical_manifest(d)

    # 1. canonical_id pads, keeps a long number, refuses an unknown layer
    for text in ("S-9", "S-9", "S-09"):
        assert canonical_id(text) == "S-09", text
    assert canonical_id("B-100") == "B-100"
    refusal(ManifestUnloadable,canonical_id, "Q-1")

    # 2. exactly the eight keys in the save's order; the extra key dropped; the document unchanged
    assert list(c) == list(MANIFEST_KEYS) == [
        "project", "slices", "allocation", "modules", "repo", "labels", "pickup", "delegation"]
    assert "zz" not in c
    assert d == d0, "canonical_manifest changed the document it was given"

    # 3. slices by name in sorted() order; members padded, collapsed and sorted as plain text; the type filled
    assert list(c["slices"]) == ["B", "a", "b"]
    assert c["slices"]["b"][MK] == ["S-09", "S-10", "S-100", "S-99"]
    assert list(c["slices"]["b"]) == list(c["slices"]["a"]), c["slices"]
    assert TK in c["slices"]["b"], c["slices"]["b"]
    assert c["slices"]["a"][MK] == sorted({canonical_id(x) for x in ST[MK]})

    # 4. modules by path in sorted() order, a module being path -> list of ids; the ids as members are
    assert list(c["modules"]) == ["a.py", "z.py"]
    assert c["modules"]["z.py"] == ["S-09"]

    # 5. the defaults for absent keys; a non-empty labels list kept as stored
    assert c["repo"] is None
    assert c["pickup"] == []
    assert c["delegation"] is None
    assert c["labels"] == ["b", "a", "b"]

    # 6. the truthiness rules, one key at a time
    def with_key(k: str, v: object) -> dict:
        doc = copy.deepcopy(d)
        doc[k] = v
        return doc

    for v in ("", False, 0, [], {}):
        assert canonical_manifest(with_key("repo", v))["repo"] is None, f"repo {v!r}"
    assert canonical_manifest(with_key("repo", "o/r"))["repo"] == "o/r"
    for k in ("labels", "pickup"):
        for v in (None, "", False, 0, {}, []):
            assert canonical_manifest(with_key(k, v))[k] == [], f"{k} {v!r}"
        assert canonical_manifest(with_key(k, "ab"))[k] == ["a", "b"], k
        assert canonical_manifest(with_key(k, {"x": 1, "y": 2}))[k] == ["x", "y"], k
        for v in (5, True):
            e = refusal(ManifestUnloadable,canonical_manifest, with_key(k, v))
            assert e.field == k, f"{k} {v!r}: field {e.field!r}"
            assert type(e.value) is type(v) and e.value == v, f"{k} {v!r}: value {e.value!r}"
    for v in (None, [], "t", 3):
        assert canonical_manifest(with_key("delegation", v))["delegation"] is None, f"delegation {v!r}"
    assert canonical_manifest(with_key("delegation", {"on": True}))["delegation"] == {"on": True}

    # 7. members or a module's ids that do not load
    bad_members = copy.deepcopy(d)
    bad_members["slices"]["b"][MK] = "S-1"
    bad_layer = copy.deepcopy(d)
    bad_layer["slices"]["b"][MK] = ["Q-1"]
    bad_module_layer = copy.deepcopy(d)
    bad_module_layer["modules"]["z.py"] = ["Q-1"]
    bad_module_text = copy.deepcopy(d)
    bad_module_text["modules"]["z.py"] = "S-1"
    for label, doc, field in (("members 'S-1'", bad_members, "slices"), ("members ['Q-1']", bad_layer, "slices"),
                              ("modules['z.py'] ['Q-1']", bad_module_layer, "modules"),
                              ("modules['z.py'] 'S-1'", bad_module_text, "modules")):
        e = refusal(ManifestUnloadable,canonical_manifest, doc)
        assert e.field == field, f"{label}: field {e.field!r}"

    # 8. idempotent, and a plain dict
    assert canonical_manifest(c) == c
    assert type(c) is dict
