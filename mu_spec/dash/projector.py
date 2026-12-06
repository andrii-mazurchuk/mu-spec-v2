"""build, one snapshot to one project's Projection (S-612).

Every BUNDLE read is answered once per build through run_read on a ReadRuntime over the snapshot,
and each view's head and rest join those answers' bytes. The spine, order and read selections hold
the entry and layer reads a filter needs. Each view's token covers the digests its COVERAGE names,
the cached identity's beside the marker, and a given build's store-root digests marked. The run
part is copied from the snapshot's progress view. build holds no state, writes nothing and reaches
nothing outside the ReadRuntime.
"""

from __future__ import annotations

import json
from collections.abc import Mapping

from mu_spec.dash.projection import VIEWS, Item, Part, Projection, ViewProjection
from mu_spec.dash.readsource import Given, ReadRuntime, run_read
from mu_spec.dash.runpart import run_part
from mu_spec.dash.snapshot import COVERAGE, INBOX, ISSUES, MARKER, Snapshot, digests
from mu_spec.dash.stamps import canonical, record_digest, screen_token
from mu_spec.dash.views import (
    BUNDLE,
    DEFAULT_LAYER,
    ENTRY_TOOL,
    HEAD,
    LAYER_TOOL,
    LAYERS,
    REST,
)
from mu_spec.outside import Clock, Config

__all__ = ["Given", "ReadRuntime", "build"]

NEXT_FIELD: str = "next_after"   # the review_layer answer's next-page field and the 'after' value it feeds
EMPTY_FIELDS = b"{}"
GIVEN_PREFIX = "given:"          # prefixed to each store-root digest in the tokens of a build with given
GIVEN_RECORDS = (INBOX, ISSUES)  # the coverage records whose digest a build with given prefixes
IDENTITY_PREFIX = "identity:"    # prefixes the cached identity's digest among a MARKER view's token digests


def _body(answer: bytes) -> object:
    """The answer's body when its status is 2xx, as today's page reads it; else None."""
    read = json.loads(answer)
    return read["body"] if 200 <= read["status"] < 300 else None


def _obj(value: object) -> Mapping[str, object]:
    return value if isinstance(value, Mapping) else {}


def _list(value: object) -> list:
    return value if isinstance(value, list) else []


def fields_of(names: tuple[str, ...], answers: dict[str, bytes]) -> bytes:
    return b"{" + b",".join(canonical(n) + b":" + answers[n] for n in names) + b"}"


def layer_fields(rt: ReadRuntime, layer: str) -> bytes:
    pages: list[bytes] = []
    args: dict[str, object] = {"layer": layer}
    while True:
        page = run_read(rt, LAYER_TOOL, args)
        pages.append(page)
        after = _obj(_body(page)).get(NEXT_FIELD)
        if after is None:
            break
        args = {"layer": layer, "after": after}
    return b'{"layer":' + canonical(layer) + b',"pages":[' + b",".join(pages) + b"]}"


def entry_item(rt: ReadRuntime, entry_id: str) -> Item:
    read = run_read(rt, ENTRY_TOOL, {"id": entry_id})
    return Item(frozenset({entry_id}), b'{"id":' + canonical(entry_id) + b',"read":' + read + b"}")


def _layer_of(entry_id: str) -> str:
    """An entry's layer letter as today's page reads it; "M" for a module path."""
    if len(entry_id) > 2 and "A" <= entry_id[0] <= "Z" and entry_id[1] in "-·" and entry_id[2].isdigit():
        return entry_id[0]
    return "M"


def _walk(start: str, after: dict[str, list[str]], out: dict[str, None]) -> None:
    stack = [start]
    while stack:
        for n in after.get(stack.pop(), []):
            if n not in out:
                out[n] = None
                stack.append(n)


def chain_tests(spine_body: object, entry_id: str) -> tuple[str, ...]:
    """The test ids the Spine lists for entry_id's chain: the tests deriving from each spec entry
    linked to it by derives edges up and down, in the page's order."""
    rows = [_obj(r) for r in _list(_obj(spine_body).get("spine"))]
    tests_of: dict[str, list[str]] = {}
    for row in rows:
        if _layer_of(str(row.get("id"))) != "T":
            continue
        for s in _list(row.get("derives_from")):
            tests_of.setdefault(s, []).append(str(row["id"]))
    up: dict[str, list[str]] = {}
    down: dict[str, list[str]] = {}
    for row in rows:
        rid = str(row.get("id"))
        if _layer_of(rid) == "T":
            continue
        for p in _list(row.get("derives_from")):
            down.setdefault(p, []).append(rid)
            up.setdefault(rid, []).append(p)
    linked: dict[str, None] = {entry_id: None}
    _walk(entry_id, up, linked)
    _walk(entry_id, down, linked)
    return tuple(t for s in linked if _layer_of(s) == "S" for t in tests_of.get(s, []))


def identity_digest(snap: Snapshot) -> str:
    identity = None if snap.identity is None else [snap.identity.login, snap.identity.type]
    return IDENTITY_PREFIX + record_digest(canonical(identity))


def token_digests(view: str, snap: Snapshot, given: Given | None) -> tuple[str, ...]:
    covered = [part for part in COVERAGE[view] if part != MARKER]
    out = [
        GIVEN_PREFIX + d if given is not None and part in GIVEN_RECORDS else d
        for part, d in zip(covered, digests(view, snap), strict=True)
    ]
    if MARKER in COVERAGE[view]:
        out.append(identity_digest(snap))
    return tuple(out)


def _unit_source(units_body: object) -> list[Mapping[str, object]]:
    """The units today's page shows: the cut's, else the live projection's."""
    body = _obj(units_body)
    src = body.get("cut")
    if src is None:
        src = body.get("live")
    return [_obj(u) for u in _list(_obj(src).get("units"))]


def build(snap: Snapshot, config: Config, clock: Clock, given: Given | None = None) -> Projection:
    rt = ReadRuntime(snap, config, clock, given)
    answers = {name: run_read(rt, tool, inputs) for name, (tool, inputs) in BUNDLE.items()}

    items: dict[str, Item] = {}

    def item(entry_id: str) -> Item:
        if entry_id not in items:
            items[entry_id] = entry_item(rt, entry_id)
        return items[entry_id]

    views: dict[str, ViewProjection] = {}
    for view in VIEWS:
        token = screen_token(view, token_digests(view, snap, given), snap.marker if MARKER in COVERAGE[view] else None)
        head = Part(fields_of(HEAD[view], answers), ())
        rest = Part(fields_of(REST[view], answers), ()) if REST[view] else None
        selections: dict[str, tuple[Part, Part | None]] = {}
        if view == "spine":
            spine_body = _body(answers["spine"])
            for row in _list(_obj(spine_body).get("spine")):
                x = str(_obj(row).get("id"))
                selections[x] = (head, Part(EMPTY_FIELDS, (item(x), *(item(t) for t in chain_tests(spine_body, x)))))
        elif view == "order":
            units = _unit_source(_body(answers["units"]))
            rest = Part(EMPTY_FIELDS, (item(str(units[0]["anchor"])),) if units else ())
            for u in units:
                selections[str(u["key"])] = (head, Part(EMPTY_FIELDS, (item(str(u["anchor"])),)))
        elif view == "read":
            layer_parts = {layer: Part(layer_fields(rt, layer), ()) for layer in LAYERS}
            head = layer_parts[DEFAULT_LAYER]
            rest = None
            selections = {layer: (part, None) for layer, part in layer_parts.items()}
        views[view] = ViewProjection(token, head, rest, frozenset(), selections)

    run = run_part(snap.progress, snap.marker[0])
    return Projection(snap.project, snap.record.settled, snap.marker, views, run)
