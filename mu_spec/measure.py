"""Measurement: read-only functions over committed ProjectRecord values, never reached by admission.

Every measure function is pure: it takes one committed ProjectRecord (from Store.read, via its
caller), plain call arguments and, where the running unit's function reads it, the held request
inbox, and returns plain data, lists in the running unit's order. It never receives a Store, a
ProjectWriter, a Registry or a GitHubClient, never calls with_key, write_record or append_log, never
reads the clock, the environment, the lifecycle log or a file, and never raises Refused. The record
and the inbox are read without being changed.

Each function in MEASURES is a port of the running unit's function named beside it (5556b7f):
slicing.candidates, slicing.score, metrics.change_locality, metrics.corrections_by_layer and
metrics.structural. Where that function takes a loaded manifest, a graph or the inbox reader, the
port derives the same form from the record (its manifest doc and its stored entry files) or from the
held Inbox, as the running unit derives it from the stored files. A malformed input is the read
handler's to refuse before the call; here it is skipped, never raised.

The dependency points one way: only the read handlers under mu_spec.reads import this module, and no
module that admits or refuses a write or a ratification reaches it through any chain of imports, so
two projects differing only in a measured value get the same admission or refusal. The source sweep
holds both from the AST; this module imports none of mu_spec.writer, mu_spec.registry, mu_spec.store.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Protocol

from mu_spec.codec import EMPTY_INBOX, Inbox, ProjectRecord, thaw_value

# the measurements, each a port of the running unit's function of the same name
MEASURES: tuple[str, ...] = ("candidates", "score", "change_locality", "corrections_by_layer", "structural")

# the measures that take the held inbox
INBOX_MEASURES: tuple[str, ...] = ("change_locality", "corrections_by_layer")

# read tool -> the measure functions its handler calls; the union of the values is exactly MEASURES
CALLERS: Mapping[str, tuple[str, ...]] = {
    "propose_slicing": ("candidates", "score"),
    "score_slicing": ("score",),
    "get_insights": ("change_locality", "corrections_by_layer", "structural"),
}

# every module that admits or refuses a write or a ratification; '.*' is every module under that package
ADMISSION_MODULES: tuple[str, ...] = (
    "mu_spec.refusals", "mu_spec.keys", "mu_spec.writer", "mu_spec.registry", "mu_spec.rules.*", "mu_spec.writes.*",
)

# the only modules that import mu_spec.measure directly
MEASURE_IMPORTERS: tuple[str, ...] = ("mu_spec.reads.*",)


class MeasureFn(Protocol):
    """The shape every measure function follows."""

    def __call__(self, record: ProjectRecord, /, **inputs: object) -> object: ...


# -- identifiers, as the running unit's identifiers module reads them --------------------------------

_LAYERS = ("I", "B", "A", "S")
_TEST = "T"
_ALL_LAYERS = _LAYERS + (_TEST,)
_LAYER_NAMES = {"I": "intent", "B": "behaviour", "A": "architecture", "S": "spec", "T": "test"}
_UNSLICED = ("I", "T")
_ID = re.compile(r"^([A-Z])[-·]([0-9]+)$")

_Id = tuple[str, int]  # (layer, number)


def _parse(text: object) -> _Id | None:
    """identifiers.parse, None where it raises InvalidIdentifier."""
    match = _ID.match(text.strip() if isinstance(text, str) else "")
    if match is None:
        return None
    layer, number = match.group(1), int(match.group(2))
    if layer not in _ALL_LAYERS or number < 1:
        return None
    return layer, number


def _depth(i: _Id) -> int:
    return len(_LAYERS) if i[0] == _TEST else _LAYERS.index(i[0])


def _sort_key(i: _Id) -> tuple[int, int]:
    return _depth(i), i[1]


def _text(i: _Id) -> str:
    return f"{i[0]}-{i[1]:02d}"


# -- the entries and the graph, as storage.load_all and graph.Graph give them -------------------------

_ENTRY_FILES = ("intent.jsonl", "tests.jsonl")
_LAYER_DIRS = ("behaviour", "architecture", "spec")


@dataclass(frozen=True)
class _Entry:
    id: _Id
    derives_from: tuple[_Id, ...] = ()
    depends_on: tuple[_Id, ...] = ()
    title: str = ""
    body: str = ""
    supersedes: _Id | None = None
    preserves_interface: bool = False

    @property
    def display_title(self) -> str:
        if self.title.strip():
            return self.title.strip()
        first = self.body.strip().splitlines()[0] if self.body.strip() else ""
        return first.lstrip("#").strip()


def _ids(raw: object) -> tuple[_Id, ...]:
    if not isinstance(raw, list):
        return ()
    return tuple(i for i in (_parse(str(x)) for x in raw) if i is not None)


def _entry(raw: object) -> _Entry | None:
    if not isinstance(raw, dict) or "id" not in raw:
        return None
    identifier = _parse(str(raw["id"]))
    if identifier is None:
        return None
    supersedes = raw.get("supersedes")
    return _Entry(
        id=identifier,
        derives_from=_ids(raw.get("derives_from")),
        depends_on=_ids(raw.get("depends_on")),
        title=str(raw.get("title", "")),
        body=str(raw.get("body", "")),
        supersedes=_parse(str(supersedes)) if supersedes is not None else None,
        preserves_interface=bool(raw.get("preserves_interface", False)),
    )


def _entry_files(record: ProjectRecord) -> list[str]:
    """The stored entry files in load_all's order: intent, tests, then each sliced layer's directory."""
    out = [name for name in _ENTRY_FILES if name in record.files]
    for layer_dir in _LAYER_DIRS:
        out.extend(sorted(p for p in record.files if p.startswith(layer_dir + "/") and p.endswith(".jsonl")))
    return out


class _Graph:
    """graph.Graph over the record's entries: the live entries, every entry by id, carried edges."""

    def __init__(self, record: ProjectRecord) -> None:
        self._entries: dict[_Id, _Entry] = {}
        for relpath in _entry_files(record):
            for line in record.files[relpath].lines:
                entry = _entry(thaw_value(line.doc))
                if entry is not None and entry.id not in self._entries:
                    self._entries[entry.id] = entry

        claims: dict[_Id, list[_Id]] = {}
        for entry in self._entries.values():
            if entry.supersedes is not None:
                claims.setdefault(entry.supersedes, []).append(entry.id)
        superseded = {old: new[-1] for old, new in claims.items()}

        def carried(target: _Id) -> _Id:
            seen = {target}
            while target in superseded:
                successor = superseded[target]
                if not self._entries[successor].preserves_interface or successor in seen:
                    break
                seen.add(successor)
                target = successor
            return target

        self._live: dict[_Id, _Entry] = {}
        for ident, entry in self._entries.items():
            if ident in superseded:
                continue
            derives = tuple(carried(t) for t in entry.derives_from)
            depends = tuple(carried(t) for t in entry.depends_on)
            if (derives, depends) != (entry.derives_from, entry.depends_on):
                entry = replace(entry, derives_from=derives, depends_on=depends)
                self._entries[ident] = entry
            self._live[ident] = entry

    def entries(self) -> tuple[_Entry, ...]:
        return tuple(sorted(self._live.values(), key=lambda e: _sort_key(e.id)))


# -- the manifest's slices, as storage.Manifest reads them ---------------------------------------------


class _Manifest:
    def __init__(self, slices: Mapping[str, set[_Id]]) -> None:
        self.slices = dict(slices)

    @staticmethod
    def of(record: ProjectRecord) -> _Manifest:
        raw = thaw_value(record.doc.get("slices", {}))
        slices: dict[str, set[_Id]] = {}
        if isinstance(raw, dict):
            for name, body in raw.items():
                members = body.get("members", []) if isinstance(body, dict) else []
                slices[name] = {i for i in (_parse(m) for m in members or ()) if i is not None}
        return _Manifest(slices)

    def slice_of(self, identifier: _Id) -> str | None:
        for name, members in self.slices.items():
            if identifier in members:
                return name
        return None

    def dependency_graph(self, graph: _Graph) -> dict[str, tuple[str, ...]]:
        edges: dict[str, set[str]] = {name: set() for name in self.slices}
        for entry in graph.entries():
            owner = self.slice_of(entry.id)
            if owner is None:
                continue
            for target in entry.depends_on:
                other = self.slice_of(target)
                if other is not None and other != owner:
                    edges.setdefault(owner, set()).add(other)
        return {name: tuple(sorted(deps)) for name, deps in sorted(edges.items())}


# -- slice gates and waves, as slice_gates.slice_gates and waves.schedule give them --------------------


def _reaches(edges: Mapping[str, tuple[str, ...]], start: str) -> set[str]:
    seen: set[str] = set()
    queue = list(edges.get(start, ()))
    while queue:
        current = queue.pop()
        if current in seen:
            continue
        seen.add(current)
        queue.extend(edges.get(current, ()))
    return seen


def _cycles(edges: Mapping[str, tuple[str, ...]]) -> list[list[str]]:
    reach = {name: _reaches(edges, name) for name in edges}
    grouped: set[str] = set()
    found: list[list[str]] = []
    for name in sorted(edges):
        if name in grouped:
            continue
        group = sorted(other for other in reach[name] if other != name and name in reach.get(other, set()))
        if not group:
            continue
        members = sorted([name, *group])
        grouped.update(members)
        found.append(members)
    return found


def _route(edges: Mapping[str, tuple[str, ...]], members: list[str]) -> str:
    inside = set(members)
    start = members[0]
    route = [start]
    current = start
    while True:
        nxt = next((d for d in sorted(edges.get(current, ())) if d in inside), None)
        if nxt is None:
            break
        route.append(nxt)
        if nxt == start:
            break
        if route.count(nxt) > 1:
            break
        current = nxt
    return " -> ".join(route)


def _slice_findings(manifest: _Manifest, graph: _Graph) -> list[dict]:
    edges = manifest.dependency_graph(graph)
    findings: list[tuple[str, str, str]] = []
    owners: dict[str, list[str]] = {}
    for name, ids in sorted(manifest.slices.items()):
        for i in ids:
            owners.setdefault(_text(i), []).append(name)
    for member, names in sorted(owners.items()):
        if len(names) > 1:
            findings.append((
                "overlapping_membership",
                names[0],
                (f"{member} is a member of {', '.join(names)}. An entry belongs to exactly one slice -- "
                 "slices define write ownership, and two owners is no owner"),
            ))
    for group in _cycles(edges):
        findings.append((
            "dependency_cycle",
            group[0],
            (f"{_route(edges, group)} -- these slices need each other, so none of them can be derived "
             "first. The cut is wrong: pull the shared part out into a slice they both depend on"),
        ))
    return [{"kind": k, "slice": s, "detail": d} for k, s, d in sorted(findings, key=lambda f: (f[0], f[1]))]


def _schedule(edges: Mapping[str, tuple[str, ...]]) -> tuple[tuple[tuple[str, ...], ...], tuple[str, ...]]:
    """waves.schedule_edges: (waves, unschedulable)."""
    assigned: dict[str, int] = {}
    pending = set(edges)
    while pending:
        ready = {name for name in pending if all(dep in assigned for dep in edges[name])}
        if not ready:
            break
        for name in ready:
            assigned[name] = 1 + max((assigned[d] for d in edges[name]), default=-1)
        pending -= ready
    depth = max(assigned.values(), default=-1)
    waves = tuple(tuple(sorted(n for n, w in assigned.items() if w == number)) for number in range(depth + 1))
    return waves, tuple(sorted(pending))


def _structural(manifest: _Manifest, graph: _Graph) -> dict:
    rows = []
    entries = graph.entries()
    dependency = manifest.dependency_graph(graph)
    for name, members in sorted(manifest.slices.items()):
        internal = outbound = 0
        for entry in entries:
            if entry.id not in members:
                continue
            for target in entry.depends_on:
                owner = manifest.slice_of(target)
                if owner == name:
                    internal += 1
                elif owner is not None:
                    outbound += 1
        edges = internal + outbound
        inbound = sum(
            1
            for entry in entries
            if manifest.slice_of(entry.id) not in (name, None)
            for target in entry.depends_on
            if target in members
        )
        rows.append({
            "slice": name,
            "size": len(members),
            "internal_edges": internal,
            "outbound_edges": outbound,
            "inbound_edges": inbound,
            "cohesion": round(internal / edges, 2) if edges else None,
            "depends_on": list(dependency.get(name, ())),
        })
    return {"slices": rows}


# -- the inbox, as inbox.Inbox.list gives one project's messages --------------------------------------


@dataclass(frozen=True)
class _Message:
    id: object
    type: object
    produced: tuple[object, ...]


def _messages(inbox: Inbox | None, project: str, kind: str | None = None) -> list[_Message]:
    """Each message's current state (its last line), in first-seen order, of project and of kind."""
    held = EMPTY_INBOX if inbox is None else inbox
    latest: dict[object, tuple[object, Mapping]] = {}
    for line in held.lines:
        doc = thaw_value(line.doc)
        if not isinstance(doc, dict) or "id" not in doc or "type" not in doc:
            continue
        try:
            latest[doc["id"]] = (doc["id"], doc)
        except TypeError:
            continue
    out = []
    for ident, doc in latest.values():
        if doc.get("project") != project or (kind and doc["type"] != kind):
            continue
        resolution = doc.get("resolution")
        produced = resolution.get("produced", []) if isinstance(resolution, dict) else []
        out.append(_Message(ident, doc["type"], tuple(produced) if isinstance(produced, list) else ()))
    return out


# -- the measures --------------------------------------------------------------------------------------


def candidates(record: ProjectRecord, layer: str = "B") -> object:
    """slicing.candidates: shared parentage and spread of the entries at layer."""
    entries = [e for e in _Graph(record).entries() if e.id[0] == layer]

    by_parent: dict[str, list[str]] = {}
    for entry in entries:
        for up in entry.derives_from:
            by_parent.setdefault(_text(up), []).append(_text(entry.id))

    pairs: list[dict] = []
    for parent, children in by_parent.items():
        for i, a in enumerate(sorted(children)):
            for b in sorted(children)[i + 1:]:
                existing = next((p for p in pairs if p["pair"] == [a, b]), None)
                if existing:
                    existing["shared_parents"].append(parent)
                else:
                    pairs.append({"pair": [a, b], "shared_parents": [parent]})

    return {
        "layer": layer,
        "entries": [
            {"id": _text(e.id), "title": e.display_title, "derives_from": [_text(d) for d in e.derives_from]}
            for e in entries
        ],
        "parents": [
            {"id": parent, "children": sorted(children), "fan_out": len(children)}
            for parent, children in sorted(by_parent.items())
        ],
        "shared_parentage": sorted(pairs, key=lambda p: (-len(p["shared_parents"]), p["pair"])),
        "note": "grouping by shared nouns is the reading agent's job -- this is the graph half only",
    }


def score(record: ProjectRecord, proposal: Mapping[str, Sequence[str]]) -> object:
    """slicing.score: every slice check and structural metric against a partition not yet made."""
    graph = _Graph(record)
    prospective = _Manifest({
        name: {i for i in (_parse(str(raw)) for raw in ids) if i is not None}
        for name, ids in proposal.items()
    })

    findings = _slice_findings(prospective, graph)
    waves, unschedulable = _schedule(prospective.dependency_graph(graph))
    chain = len(waves) > 1 and all(len(w) == 1 for w in waves)
    metrics = _structural(prospective, graph)
    unassigned = [
        _text(e.id) for e in graph.entries() if e.id[0] not in _UNSLICED and prospective.slice_of(e.id) is None
    ]

    warnings = []
    for row in metrics["slices"]:
        if row["size"] == 1:
            warnings.append(f"{row['slice']}: one entry — probably not a slice of its own")
        if row["cohesion"] == 0.0 and row["outbound_edges"]:
            warnings.append(
                f"{row['slice']}: every dependency points outward — a layer of "
                "indirection with a box drawn around it, not a slice"
            )
    if chain:
        warnings.append(
            "every wave is one slice wide — nothing can be worked in "
            "parallel, so the slices are probably too coupled"
        )
    if unassigned:
        warnings.append(f"{len(unassigned)} entries are in no slice — they would have nowhere to live")

    return {
        "legal": not findings,
        "slice_findings": findings,
        **metrics,
        "waves": [{"wave": n, "slices": list(w), "width": len(w)} for n, w in enumerate(waves)],
        "unschedulable": list(unschedulable),
        "chain": chain,
        "unassigned": sorted(unassigned, key=lambda s: _sort_key(_parse(s))),  # type: ignore[arg-type]
        "warnings": warnings,
        "note": "legal is computed; good is not. These are inputs to a "
        "judgement, and nothing here gates or refuses anything",
    }


def change_locality(record: ProjectRecord, inbox: Inbox | None = None) -> object:
    """metrics.change_locality: how many slices each change recorded in the inbox had to touch."""
    manifest = _Manifest.of(record)
    changes: list[dict] = []
    for message in _messages(inbox, record.name):
        slices = set()
        for raw in message.produced:
            identifier = _parse(str(raw))
            if identifier is None:
                continue
            owner = manifest.slice_of(identifier)
            if owner is not None:
                slices.add(owner)
        if slices:
            changes.append({"message": message.id, "type": message.type, "slices": sorted(slices), "count": len(slices)})

    counts: list[int] = [c["count"] for c in changes]
    distribution: dict[str, int] = {}
    for n in counts:
        distribution[str(n)] = distribution.get(str(n), 0) + 1

    return {
        "changes": len(changes),
        "single_slice": sum(1 for n in counts if n == 1),
        "mean": round(sum(counts) / len(counts), 2) if counts else None,
        "distribution": dict(sorted(distribution.items())),
        "worst": sorted(changes, key=lambda c: -c["count"])[:5],
    }


def corrections_by_layer(record: ProjectRecord, inbox: Inbox | None = None) -> object:
    """metrics.corrections_by_layer: the layer of the topmost entry each correction produced."""
    by_layer: dict[str, int] = {}
    total = 0
    for message in _messages(inbox, record.name, kind="correction"):
        depths = [i for i in (_parse(str(raw)) for raw in message.produced) if i is not None]
        if not depths:
            continue
        topmost = _LAYER_NAMES[min(depths, key=_depth)[0]]
        by_layer[topmost] = by_layer.get(topmost, 0) + 1
        total += 1

    return {
        "corrections": total,
        "by_layer": dict(sorted(by_layer.items())),
        "reading": (
            "clustered at intent means the interview was too shallow to "
            "derive from; clustered lower means the derivation prompting is "
            "weak. A distribution, not a threshold -- nothing here gates."
        ),
    }


def structural(record: ProjectRecord) -> object:
    """metrics.structural: cohesion and coupling per slice, from the edges that exist."""
    return _structural(_Manifest.of(record), _Graph(record))
