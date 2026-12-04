"""mu_spec/measure.py's declared surface, and its measures pure over every held record and the inbox (T-617).

An in-process check over the stored copy (S-519's second kind): it runs only the rebuilt package, in
the test process, which the subtree's rebuilt_package fixture checks is imported from the rebuilt
install. It launches no unit, never calls call or compare_reads and imports nothing of the start
check: the working copy is made with shutil.copytree. The surface is read from the module's source by
AST; the measures are then called on every project's record, read through the rebuilt Store, with the
held inbox, and must leave the record, the inbox and every stored file as they were. Modules under
test are imported inside the test, so a module not yet written fails only the tests that need it.
"""

import ast
import importlib.util
import shutil
from collections.abc import Mapping
from pathlib import Path

# name -> (parameter names, defaults aligned to the last parameters), as S-624 declares them
EXPECTED = {
    "candidates": (["record", "layer"], ["B"]),
    "score": (["record", "proposal"], []),
    "change_locality": (["record", "inbox"], [None]),
    "corrections_by_layer": (["record", "inbox"], [None]),
    "structural": (["record"], []),
}
INBOX = ("change_locality", "corrections_by_layer")


def plain(value: object) -> object:
    """A frozen value as plain dicts and lists."""
    if isinstance(value, Mapping):
        return {k: plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(v) for v in value]
    return value


def keyed(doc: object, key: str):
    """Every value under a key named key, anywhere in a decoded answer, in document order."""
    if isinstance(doc, dict):
        for k, v in doc.items():
            if k == key:
                yield v
            yield from keyed(v, key)
    elif isinstance(doc, list):
        for v in doc:
            yield from keyed(v, key)


def files(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


class FakeGitHub:
    """A GitHubClient stand-in that records every request it is given."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, str, object]] = []

    def request(self, method, path, body=None):
        self.requests.append((method, path, body))
        raise AssertionError(f"a measure reached GitHub: {method} {path}")


def test_measure_surface_and_purity(acceptance_inputs, tmp_path, monkeypatch):
    from mu_spec.tools.catalogue import dispatch

    import mu_spec
    from mu_spec.codec import EMPTY_INBOX, encode_record
    from mu_spec.measure import (
        CALLERS,
        INBOX_MEASURES,
        MEASURES,
        candidates,
        change_locality,
        corrections_by_layer,
        score,
        structural,
    )
    from mu_spec.registry import build_runtime

    # Arrange 1. the surface, by AST
    origin = Path(importlib.util.find_spec("mu_spec.measure").origin)
    assert origin.name == "measure.py", origin
    assert origin.parent.resolve() == Path(mu_spec.__file__).parent.resolve(), origin
    module = ast.parse(origin.read_text(encoding="utf-8"))
    defs = [n for n in module.body if isinstance(n, ast.FunctionDef) and not n.name.startswith("_")]

    # Arrange 2. the copy and the runtime over it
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
    projects = list(rt.store.project_names())
    assert projects, f"no project found under {W / 'projects'}"
    inbox = rt.store.read_inbox()

    # 1. exactly the five measures, each with its declared parameters and defaults
    assert {d.name for d in defs} == set(MEASURES) == set(EXPECTED), sorted(d.name for d in defs)
    for d in defs:
        names = [a.arg for a in d.args.posonlyargs + d.args.args]
        defaults = [ast.literal_eval(v) for v in d.args.defaults]
        assert (names, defaults) == EXPECTED[d.name], (d.name, names, defaults)

    # 2. the inbox measures and the callers
    assert set(INBOX_MEASURES) == set(INBOX)
    assert set(INBOX_MEASURES) <= set(MEASURES)
    assert set().union(*CALLERS.values()) == set(MEASURES), dict(CALLERS)
    assert "get_units" not in CALLERS

    # 3. every measure returns on every readable record and changes neither the record nor the inbox
    unreadable, held, scored = [], [], 0
    for p in projects:
        try:
            rt.store.read(p)
        except Exception as e:  # noqa: BLE001 -- counted and reported, as the check says
            unreadable.append((p, repr(e)))
            continue
        record = rt.store.read(p)
        b0 = encode_record(record)
        t0 = record.thaw()
        d0 = inbox.data if inbox is not None else None
        candidates(record)
        structural(record)
        change_locality(record, inbox)
        corrections_by_layer(record, inbox)
        spine = plain(dispatch(rt, "get_spine", {"project": p}).body)
        bs = list(dict.fromkeys(v for v in keyed(spine, "id") if isinstance(v, str) and v.startswith("B-")))
        if bs:
            score(record, {"one": bs})
            scored += 1
        assert encode_record(rt.store.read(p)) == b0, p
        assert rt.store.read(p).thaw() == t0, p
        assert rt.store.read(p) is record, p
        if inbox is not None:
            assert rt.store.read_inbox().data == d0, p
        held.append((p, record))
    print(f"unreadable projects: {len(unreadable)} {unreadable!r}")
    assert scored >= 1, "no readable project lists a 'B-' entry, so score was never called"

    # 4. a None inbox reads as EMPTY_INBOX
    for p, record in held:
        assert plain(change_locality(record, None)) == plain(change_locality(record, EMPTY_INBOX)), p
        assert plain(corrections_by_layer(record, None)) == plain(corrections_by_layer(record, EMPTY_INBOX)), p

    # 5. no GitHub request, and not a byte of the copy written
    assert fake.requests == [], fake.requests
    after = files(W)
    assert sorted(after) == sorted(copied), sorted(set(after) ^ set(copied))
    assert [k for k in copied if after[k] != copied[k]] == []
