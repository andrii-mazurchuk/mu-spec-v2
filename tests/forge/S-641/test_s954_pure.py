"""S-954 in process over a restored acceptance copy: every contracts function on every project's record
returns or raises a catalogue refusal, answers alike twice and leaves the record's doc and logs as they
were; and would_ship's soundness gate and item shape. Only the rebuilt package runs, in this process; no
unit is launched. Unsound records are built here by pointing one live entry's derives_from at an id that
does not exist. Modules under test are imported inside each test.
"""

import re
import shutil
from collections.abc import Mapping

IDENT = re.compile(r"^([IBAST])-(\d+)$")


def plain(value: object) -> object:
    if isinstance(value, Mapping):
        return {k: plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(v) for v in value]
    return value


class NoGitHub:
    """A GitHubClient stand-in: any request is a failure."""

    def request(self, method, path, body=None):
        raise AssertionError(f"reached GitHub: {method} {path}")


def records(acceptance_inputs, tmp_path, monkeypatch) -> dict:
    """project -> record, read through the rebuilt runtime over a working copy of the staged store."""
    from mu_spec.registry import build_runtime

    work = tmp_path / "work"
    shutil.copytree(acceptance_inputs.staged_store, work)
    monkeypatch.setenv("MU_SPEC_ROOT", str(work / "projects"))
    monkeypatch.setenv("HOLONIC_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("MU_SPEC_PORT", "9100")
    monkeypatch.delenv("MU_SPEC_GITHUB_TOKEN", raising=False)
    rt = build_runtime(ship_builder=lambda client: object(), github=NoGitHub())
    out = {}
    for p in rt.store.project_names():
        try:
            rec = rt.store.read(p)
        except Exception:  # noqa: BLE001 -- an unreadable project is no contracts record
            continue
        if rec is not None:
            out[p] = rec
    assert out, "the acceptance copy holds no readable project"
    return out


def edited(rec, change):
    """rec with its entry files' line docs passed through change(doc) -> doc | None (None: unchanged);
    the first line change edits is the only one edited. Returns (record, edited id) or (None, None)."""
    from mu_spec.codec import FILE_LINES, ProjectRecord, decode_stored_file, encode_stored_file, thaw_value

    for rel in sorted(rec.files):
        sf = rec.files[rel]
        if sf.form != FILE_LINES:
            continue
        for i, line in enumerate(sf.lines):
            if not isinstance(line.doc, Mapping):
                continue
            new = change(thaw_value(line.doc))
            if new is None:
                continue
            docs = [thaw_value(ln.doc) for ln in sf.lines]
            docs[i] = new
            files = dict(rec.files)
            files[rel] = decode_stored_file(rel, sf.location, encode_stored_file(rel, docs))
            return ProjectRecord.from_doc(rec.name, rec.thaw(), rec.logs, rec.keys, files), new.get("id")
    return None, None


def unsound_of(rec, logs=None):
    """rec with its first live entry that has parents pointed at a missing parent; logs replace rec.logs."""
    from mu_spec.codec import ProjectRecord
    from mu_spec.rules.graph import live_ids, view_of

    view = view_of(rec)
    live = {x for layer in "IBAST" for x in live_ids(view, layer)}

    def change(doc):
        m = IDENT.match(str(doc.get("id")))
        parents = doc.get("derives_from")
        if not m or doc["id"] not in live or not isinstance(parents, list) or not parents:
            return None
        doc["derives_from"] = [str(parents[0]).split("-")[0] + "-999999"]
        return doc

    r, _ = edited(rec, change)
    assert r is not None, f"{rec.name}: no live entry with a parent"
    return ProjectRecord.from_doc(r.name, r.thaw(), rec.logs if logs is None else logs, r.keys, r.files)


def test_every_function_on_every_record(acceptance_inputs, tmp_path, monkeypatch):
    """S-954#4: in process over a restored acceptance copy, each function on each record returns or raises
    a CATALOGUE refusal, equal twice, doc and logs unchanged."""
    from mu_spec.refusals import CATALOGUE, Refused
    from mu_spec.rules.contracts import (
        contracts,
        keyed_by_lineage,
        preview_contract,
        preview_ticket,
        shipped_units,
        would_ship,
    )
    from mu_spec.rules.units import live_units, resolved_cut, work_unit_answer

    calls = 0

    def twice(f, *args):
        nonlocal calls
        calls += 1
        try:
            a = f(*args)
        except Refused as r:
            assert r.refusal.name in CATALOGUE, (f.__name__, r.refusal.name)
            try:
                f(*args)
            except Refused as s:
                assert (s.refusal.name, s.message) == (r.refusal.name, r.message), (f.__name__, s, r)
            else:
                raise AssertionError(f"{f.__name__} refused {r.refusal.name}, then answered") from None
            return None
        assert plain(f(*args)) == plain(a), f.__name__
        return a

    for p, rec in records(acceptance_inputs, tmp_path, monkeypatch).items():
        d0 = rec.thaw()
        l0 = {n: lg.data for n, lg in rec.logs.items()}
        su = twice(shipped_units, rec)
        twice(keyed_by_lineage, rec, su if su is not None else ())
        twice(contracts, rec)
        twice(would_ship, rec, rec)
        try:
            cut = resolved_cut(rec)
        except Refused:
            cut = None
        for u in live_units(rec):
            try:
                answer = work_unit_answer(rec, cut, u["key"])
            except Refused:
                continue
            t = twice(preview_ticket, rec, answer)
            if t is not None:
                assert isinstance(twice(preview_contract, t), str), (p, u["key"])
        assert rec.thaw() == d0, f"{p}: a contracts function changed the record's doc"
        assert {n: lg.data for n, lg in rec.logs.items()} == l0, f"{p}: a contracts function changed a log"
    assert calls, "no function was called"


def test_soundness_gate_and_items(acceptance_inputs, tmp_path, monkeypatch):
    """S-954#5: shipped_units with no Ship log is (); would_ship(r, r) is [] with nothing shipped (sound or
    not) or sound, None when unsound with shipped units; items keyed WOULD_SHIP_FIELDS in order, ship in
    SHIP_KINDS."""
    from mu_spec.codec import SHIP_LOG_NAME, ProjectRecord
    from mu_spec.rules.contracts import (
        SHIP_KINDS,
        WOULD_SHIP_FIELDS,
        contracts,
        keyed_by_lineage,
        shipped_units,
        would_ship,
    )
    from mu_spec.rules.graph import gate_report, view_of
    from mu_spec.rules.units import live_units

    def sound(r) -> bool:
        return gate_report(view_of(r))["sound"] is True

    recs = records(acceptance_inputs, tmp_path, monkeypatch)
    shipped_sound = []
    for p, rec in recs.items():
        no_ship = {n: lg for n, lg in rec.logs.items() if n != SHIP_LOG_NAME}
        r0 = ProjectRecord.from_doc(p, rec.thaw(), no_ship, rec.keys, rec.files)
        assert shipped_units(r0) == (), (p, plain(shipped_units(r0)))
        assert plain(would_ship(r0, r0)) == [], (p, plain(would_ship(r0, r0)))
        if sound(rec):
            assert plain(would_ship(rec, rec)) == [], (p, plain(would_ship(rec, rec)))
            if shipped_units(rec):
                shipped_sound.append(p)
    assert shipped_sound, "no sound acceptance project has shipped units"

    # nothing shipped and unsound: []
    first = next(p for p, r in recs.items() if sound(r))
    rec = recs[first]
    ru = unsound_of(rec, {n: lg for n, lg in rec.logs.items() if n != SHIP_LOG_NAME})
    assert not sound(ru) and contracts(ru) is None, first
    assert plain(would_ship(ru, ru)) == [], (first, plain(would_ship(ru, ru)))

    # shipped and unsound: None, against itself and from the sound record
    p = shipped_sound[0]
    rec = recs[p]
    ru = unsound_of(rec)
    assert not sound(ru), p
    assert would_ship(ru, ru) is None, (p, plain(would_ship(ru, ru)))
    assert would_ship(rec, ru) is None, (p, plain(would_ship(rec, ru)))

    # a shipped unit's spec entry with ' (moved)' appended to its body, edges unchanged: the graph stays
    # sound and the items are keyed WOULD_SHIP_FIELDS in order
    items = []
    for p in shipped_sound:
        rec = recs[p]
        keyed = keyed_by_lineage(rec, shipped_units(rec))
        specs = [e for u in live_units(rec) if u["key"] in keyed for e in u["entries"] if str(e).startswith("S-")]
        for s in specs:
            after, _ = edited(rec, lambda d, s=s: {**d, "body": str(d.get("body", "")) + " (moved)"}
                              if d.get("id") == s else None)
            if after is None or not sound(after):
                continue
            got = would_ship(rec, after)
            assert isinstance(got, list), (p, s, got)
            items.extend(got)
            if got:
                break
        if items:
            break
    assert items, f"no shipped spec entry's moved body moved a contract in {shipped_sound!r}"
    for item in items:
        assert list(item) == list(WOULD_SHIP_FIELDS), item
        assert item["ship"] in SHIP_KINDS, item
