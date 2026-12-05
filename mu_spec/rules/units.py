"""The one port of the running unit's work-unit engine (S-651).

Pure functions over a committed ProjectRecord: the live work-unit projection, the resolved cut, unit
waves, drift, the retired identifiers a cut's tickets cite, the get_work_unit answer, the line a cut
appends, the unit-cycle check and the SHIP_DEAD_END body. Each answers what the running unit's units
module, and the parts of its service, render and emit modules that compute work-unit facts, answer for
the same stored state at 5556b7f: the same fields, values and order. Every graph, gate and supersession
fact is read from mu_spec.rules.graph over view_of(state); the cut log and the Ship log are read as the
codec holds them. Nothing here reads a clock, the environment or a file, and nothing is written: the
cut's line is formed here and appended by the writer. The cut log's refusals and the cut's two are
raised by name at the rule that detects them; nothing else is raised by this module's own code.
"""

from __future__ import annotations

import copy
import dataclasses
import datetime
import json
import re
import weakref
from collections.abc import Callable, Mapping, Sequence

from mu_spec.codec import (
    CUT_LOG_NAME,
    SHIP_LOG_NAME,
    ProjectLog,
    ProjectRecord,
    format_time,
)
from mu_spec.order import names_sorted
from mu_spec.refusals import DEAD_END_CITATION, DEAD_END_JOIN, Refused, refuse

# beside the public names, the graph engine's own identifier, entry, body and cycle helpers, so an id,
# a body or a loop is read here exactly as the graph engine reads it
from mu_spec.rules.graph import (
    _ID,
    Graph,
    GraphView,
    _body_facts,
    _cycle_path,
    _cycles,
    _display_title,
    _Id,
    _manifest_of,
    _parse,
    _schedule_edges,
    _sort_key,
    _strip_provenance,
    gate_report,
    live_ids,
    retired_map,
    view_of,
)

_SPEC, _TEST = "S", "T"
_LAYER_NAMES = {"I": "intent", "B": "behaviour", "A": "architecture", "S": "spec", "T": "test"}

# a test unit's key is its anchor's plus '-T'; a cut taken before that change holds ':T', read, never written
_TEST_SUFFIX = "-T"
_LEGACY_TEST_SUFFIX = ":T"

# the Ship log's marker of lineage keys, and its rollback lines
_LINEAGE = "lineage"
_ROLLBACK = "rollback"


# -- unit keys ------------------------------------------------------------------------------------


def _anchor_of(key: str) -> str:
    for suffix in (_TEST_SUFFIX, _LEGACY_TEST_SUFFIX):
        if key.endswith(suffix):
            return key[: -len(suffix)]
    return key


def _canonical_key(key: object) -> str:
    """A unit key in today's spelling, whatever spelling it was stored in; one not identifier-shaped
    is returned as given."""
    text = str(key)
    tests = _is_test_key(text)
    parsed = _parse(_anchor_of(text))
    if parsed is None:
        return text
    return str(parsed) + (_TEST_SUFFIX if tests else "")


def _canonical_id(text: object) -> str:
    parsed = _parse(str(text))
    return str(parsed) if parsed is not None else str(text)


def _unit_key(anchor: object, tests: bool) -> str:
    return f"{anchor}{_TEST_SUFFIX if tests else ''}"


def _is_test_key(key: str) -> bool:
    return key.endswith((_TEST_SUFFIX, _LEGACY_TEST_SUFFIX))


# -- a unit ---------------------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class _Unit:
    key: str
    anchor: str
    entries: tuple[str, ...]
    modules: tuple[str, ...]
    slices: tuple[str, ...] = ()
    body_bytes: int = 0

    @property
    def tests(self) -> bool:
        first = _parse(self.entries[0]) if self.entries else None
        return first is not None and first.layer == _TEST

    def json(self) -> dict:
        return {
            "key": self.key,
            "anchor": self.anchor,
            "entries": list(self.entries),
            "modules": list(self.modules),
            "slices": list(self.slices),
            "tests": self.tests,
            "size": {"entries": len(self.entries), "modules": len(self.modules), "body_bytes": self.body_bytes},
        }

    def body(self) -> dict:
        return {
            "anchor": self.anchor,
            "entries": list(self.entries),
            "modules": list(self.modules),
            "slices": list(self.slices),
            "body_bytes": self.body_bytes,
        }


def _json_body(unit: Mapping) -> dict:
    """A unit of a cut, as its caller holds it, in the form a stored unit body takes."""
    size = unit.get("size")
    return {
        "anchor": unit.get("anchor"),
        "entries": list(unit.get("entries") or ()),
        "modules": list(unit.get("modules") or ()),
        "slices": list(unit.get("slices") or ()),
        "body_bytes": size.get("body_bytes", 0) if isinstance(size, Mapping) else 0,
    }


# -- the project as the running unit loads it -----------------------------------------------------


class _World:
    """One record's graph, manifest and key scheme, read once per call."""

    def __init__(self, state: ProjectRecord) -> None:
        self.state = state
        self.view: GraphView = view_of(state)
        self.graph = Graph(self.view)
        self.manifest = _manifest_of(self.view)
        self.lineage = _keyed_by_lineage(state)
        repo = state.doc.get("repo")
        self.repo: str | None = repo if isinstance(repo, str) and repo else None
        self._projection: _Projection | None = None
        self._gates: Mapping[str, object] | None = None

    def projection(self) -> _Projection:
        if self._projection is None:
            self._projection = _project(self)
        return self._projection

    def gates(self) -> Mapping[str, object]:
        if self._gates is None:
            self._gates = gate_report(self.view)
        return self._gates


# One computation per committed record, as the running unit computes once per loaded graph: a record
# is deeply immutable, so what is derived from it stays true for as long as it is held.
_WORLDS: dict[int, tuple[weakref.ref, _World]] = {}
_WORLDS_HELD = 16


def _world(state: ProjectRecord) -> _World:
    held = _WORLDS.get(id(state))
    if held is not None and held[0]() is state:
        return held[1]
    w = _World(state)
    while len(_WORLDS) >= _WORLDS_HELD:
        del _WORLDS[next(iter(_WORLDS))]
    _WORLDS[id(state)] = (weakref.ref(state), w)
    return w


def _dependencies(graph: Graph, identifier: _Id) -> tuple[_Id, ...]:
    entry = graph._live.get(identifier)
    return entry.depends_on if entry else ()


def _ancestors(graph: Graph, identifier: _Id) -> tuple[_Id, ...]:
    return graph._walk([identifier], graph._parents)


def _was(graph: Graph, identifier: _Id) -> list[str]:
    """The ids identifier superseded, nearest first."""
    chain: list[_Id] = []
    entry = graph._get(identifier)
    previous = entry.supersedes if entry is not None else None
    while previous is not None and previous not in chain:
        chain.append(previous)
        old = graph._get(previous)
        previous = old.supersedes if old is not None else None
    return [str(p) for p in chain]


def _lineage_root(graph: Graph, identifier: _Id) -> _Id:
    """The first id of identifier's supersession chain."""
    seen = {identifier}
    entry = graph._get(identifier)
    while entry is not None and entry.supersedes is not None and entry.supersedes not in seen:
        identifier = entry.supersedes
        seen.add(identifier)
        entry = graph._get(identifier)
    return identifier


def _retired_all(w: _World) -> dict[str, str | None]:
    """Every superseded id -> the live end of its chain, None for a dead end."""
    live_end = retired_map(w.view)
    return {str(old): live_end.get(str(old)) for old in sorted(w.graph._superseded, key=_sort_key)}


def _marks(graph: Graph) -> dict[str, int]:
    out: dict[str, int] = {}
    for entry in graph._entries():
        out[entry.id.layer] = max(out.get(entry.id.layer, 0), entry.id.number)
    return out


# -- the Ship log, as the running unit's emit module reads it ---------------------------------------


def _ship_docs(state: ProjectRecord) -> list[Mapping] | None:
    """Every Ship-log line's doc; None when a line is not a JSON object (the running unit's EmissionError)."""
    log = state.logs.get(SHIP_LOG_NAME)
    if log is None:
        return []
    out = []
    for line in log.lines:
        if line.detail is not None or not isinstance(line.doc, Mapping):
            return None
        out.append(line.doc)
    return out


def _emission_issues(raw: Mapping) -> dict[str, Mapping]:
    int(raw["seq"])
    float(raw["at"])
    int(raw["cut_seq"])
    str(raw["repo"])
    return {_canonical_key(k): v for k, v in (raw.get("issues") or {}).items()}


def _keyed_by_lineage(state: ProjectRecord) -> bool:
    """Whether the project's units are keyed by lineage root: every emission line says so (true when
    there is none); an unreadable log reads as the live-anchor scheme."""
    docs = _ship_docs(state)
    if docs is None:
        return False
    try:
        for raw in docs:
            if raw.get("kind") == _ROLLBACK:
                continue
            _emission_issues(raw)
            if raw.get("keys") != _LINEAGE:
                return False
    except (KeyError, TypeError, ValueError, AttributeError):
        return False
    return True


def _completed(state: ProjectRecord, repo: str) -> frozenset[str]:
    """The unit keys the Ship log holds live on repo and settled closed 'completed'; none when it cannot
    be read."""
    docs = _ship_docs(state)
    if docs is None:
        return frozenset()
    try:
        emissions, closed = [], set()
        for raw in docs:
            if raw.get("kind") == _ROLLBACK:
                int(raw["seq"])
                float(raw["at"])
                int(raw["cut_seq"])
                rolled = str(raw["repo"])
                numbers = [int(v) for v in (raw.get("closed") or {}).values()]
                if rolled == repo:
                    closed.update(numbers)
            else:
                issues = _emission_issues(raw)
                if str(raw["repo"]) == repo:
                    emissions.append(issues)
        known: dict[str, Mapping] = {}
        holder: dict[int, str] = {}
        for issues in emissions:
            for key, issue in issues.items():
                number = issue.get("number")
                if number is not None:
                    previous = holder.get(int(number))
                    if previous is not None and previous != key:
                        known.pop(previous, None)
                    holder[int(number)] = key
                known[key] = issue
        return frozenset(
            key for key, issue in known.items()
            if (issue.get("number") is None or int(issue["number"]) not in closed)
            and (issue.get("settled") or {}).get("state_reason") == "completed"
        )
    except (KeyError, TypeError, ValueError, AttributeError):
        return frozenset()


# -- the live projection ----------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class _Projection:
    units: tuple[_Unit, ...]
    edges: dict[str, tuple[str, ...]]
    overlap: dict[str, tuple[str, ...]]
    unimplemented: tuple[str, ...]
    stale_modules: tuple[str, ...]
    dangling: tuple[str, ...]
    untested: tuple[str, ...]
    unimplemented_tests: tuple[str, ...]
    unfollowed_tests: tuple[str, ...]

    def by_key(self) -> dict[str, _Unit]:
        return {u.key: u for u in self.units}

    def unit_of(self) -> dict[str, str]:
        return {e: u.key for u in self.units for e in u.entries}


def _entry_slices(w: _World) -> dict[_Id, str]:
    """Each live entry's slice; a test entry takes the slice of the spec entry it judges."""
    out: dict[_Id, str] = {}
    for name, members in w.manifest.slices.items():
        for identifier in members:
            out[identifier] = name
    for entry in w.graph._entries():
        if entry.id.layer != _TEST:
            continue
        for parent in entry.derives_from:
            if parent in out:
                out[entry.id] = out[parent]
                break
    return out


def _build(entry_modules: dict[_Id, list[str]], entry_slice: dict[_Id, str], graph: Graph,
           lineage: bool) -> list[_Unit]:
    """One unit per implemented spec entry, plus one per spec entry with built scenarios, tests first."""
    tests_of: dict[_Id, list[_Id]] = {}
    for identifier in entry_modules:
        if identifier.layer != _TEST:
            continue
        for parent in graph._parents(identifier):
            tests_of.setdefault(parent, []).append(identifier)

    def sized(entries: tuple[_Id, ...]) -> int:
        total = 0
        for identifier in entries:
            entry = graph._get(identifier)
            if entry is not None:
                total += len(entry.body.encode("utf-8"))
        return total

    anchors = sorted({i for i in entry_modules if i.layer == _SPEC} | set(tests_of), key=_sort_key)
    units: list[_Unit] = []
    named: set[_Id] = set()
    for anchor in anchors:
        base = _lineage_root(graph, anchor) if lineage else anchor
        if base in named:
            base = anchor
        named.add(base)
        for tests in (True, False):
            if tests:
                held = tuple(sorted(tests_of.get(anchor, ()), key=_sort_key))
            else:
                held = (anchor,) if anchor in entry_modules else ()
            if not held:
                continue
            units.append(_Unit(
                key=_unit_key(base, tests),
                anchor=str(anchor),
                entries=tuple(str(e) for e in held),
                modules=tuple(names_sorted({m for e in held for m in entry_modules[e]})),
                slices=tuple(names_sorted({entry_slice[e] for e in held if e in entry_slice})),
                body_bytes=sized(held),
            ))
    return units


def _overlap(units: Sequence[_Unit]) -> dict[str, tuple[str, ...]]:
    by_module: dict[str, list[str]] = {}
    for unit in units:
        for path in unit.modules:
            by_module.setdefault(path, []).append(unit.key)
    out: dict[str, set[str]] = {u.key: set() for u in units}
    for sharers in by_module.values():
        if len(sharers) < 2:
            continue
        for key in sharers:
            out[key].update(k for k in sharers if k != key)
    return {k: tuple(names_sorted(v)) for k, v in out.items()}


def _edges(units: Sequence[_Unit], graph: Graph) -> tuple[dict[str, tuple[str, ...]], list[_Id]]:
    """A unit follows another when one of its entries depends on one of the other's; an implementation
    unit follows its own test unit."""
    of = {e: u.key for u in units for e in u.entries}
    out: dict[str, set[str]] = {u.key: set() for u in units}
    dangling: set[_Id] = set()
    for unit in units:
        for entry in unit.entries:
            identifier = _parse(entry)
            if identifier is None:
                continue
            for target in _dependencies(graph, identifier):
                other = of.get(str(target))
                if other is None:
                    dangling.add(target)
                elif other != unit.key:
                    out[unit.key].add(other)
    for unit in units:
        if unit.tests:
            continue
        mate = unit.key + _TEST_SUFFIX
        if mate in out:
            out[unit.key].add(mate)
    return {k: tuple(names_sorted(v)) for k, v in out.items()}, sorted(dangling, key=_sort_key)


def _project(w: _World) -> _Projection:
    graph = w.graph
    entry_modules: dict[_Id, list[str]] = {}
    stale: list[str] = []
    for path, claimed in w.manifest.modules.items():
        live = [i for i in claimed if i in graph]
        if claimed and not live:
            stale.append(path)
            continue
        if len(live) != len(claimed):
            stale.append(path)
        for identifier in live:
            entry_modules.setdefault(identifier, []).append(path)
    for paths in entry_modules.values():
        paths.sort()
    units = _build(entry_modules, _entry_slices(w), graph, w.lineage)
    edges, dangling = _edges(units, graph)
    entries = sorted(graph._entries(), key=lambda e: _sort_key(e.id))
    followed = {k for targets in edges.values() for k in targets}
    return _Projection(
        units=tuple(units),
        edges=edges,
        overlap=_overlap(units),
        unimplemented=tuple(str(e.id) for e in entries if e.id.layer == _SPEC and e.id not in entry_modules),
        stale_modules=tuple(names_sorted(set(stale))),
        dangling=tuple(str(i) for i in dangling),
        untested=tuple(
            str(e.id) for e in entries
            if e.id.layer == _SPEC and not any(c.layer == _TEST for c in graph._children(e.id))
        ),
        unimplemented_tests=tuple(str(e.id) for e in entries if e.id.layer == _TEST and e.id not in entry_modules),
        unfollowed_tests=tuple(names_sorted(u.key for u in units if u.tests and u.key not in followed)),
    )


# -- waves ----------------------------------------------------------------------------------------


def _wave_view(units: Sequence[tuple[str, bool]], edges: Mapping[str, Sequence[str]]
               ) -> tuple[tuple[tuple[str, ...], ...], tuple[str, ...]]:
    """(waves, unschedulable) with each test unit shown just before the earliest unit following it."""
    base = _schedule_edges({k: tuple(v) for k, v in edges.items()})
    depth = base.wave_of()
    if not depth:
        return base.waves, base.unschedulable
    followers: dict[str, list[str]] = {}
    for key, deps in edges.items():
        for dep in deps:
            followers.setdefault(dep, []).append(key)
    moved = dict(depth)
    for key, tests in units:
        after = [depth[f] for f in followers.get(key, ()) if f in depth]
        if tests and after and key in moved:
            moved[key] = min(after) - 1
    floor = min(moved.values())
    moved = {k: v - floor for k, v in moved.items()}
    top = max(moved.values())
    waves = tuple(tuple(names_sorted(k for k, v in moved.items() if v == number)) for number in range(top + 1))
    return waves, base.unschedulable


def _projection_waves(units: Sequence[_Unit], edges: Mapping[str, Sequence[str]]):
    return _wave_view([(u.key, u.tests) for u in units], edges)


# -- the cut log ----------------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class _Cut:
    seq: object
    at: object
    note: object
    units: tuple[_Unit, ...]
    edges: dict[str, tuple[str, ...]]
    unimplemented: tuple[str, ...] = ()
    stale_modules: tuple[str, ...] = ()
    untested: tuple[str, ...] = ()
    unimplemented_tests: tuple[str, ...] = ()
    unfollowed_tests: tuple[str, ...] = ()
    dangling: tuple[str, ...] = ()

    def json(self) -> dict:
        waves, unschedulable = _projection_waves(self.units, self.edges)
        overlap = _overlap(self.units)
        return {
            CUT_SEQ_FIELD: self.seq,
            "at": self.at,
            "note": self.note,
            "units": [u.json() for u in self.units],
            "edges": {k: list(self.edges[k]) for k in names_sorted(self.edges)},
            "overlap": {k: list(overlap[k]) for k in names_sorted(overlap)},
            "waves": [{"wave": n, "units": list(w), "width": len(w)} for n, w in enumerate(waves)],
            "unschedulable": list(unschedulable),
            "unimplemented": list(self.unimplemented),
            "stale_modules": list(self.stale_modules),
            "untested": list(self.untested),
            "unimplemented_tests": list(self.unimplemented_tests),
            "unfollowed_tests": list(self.unfollowed_tests),
            "dangling": list(self.dangling),
        }


def _seq_list(raw: Mapping, name: str, canon: Callable[[object], str]) -> tuple[str, ...]:
    return tuple(canon(i) for i in raw.get(name, ()))


def _unit_from_body(key: str, body: object) -> _Unit:
    held = body if isinstance(body, Mapping) else {}
    entries = tuple(_canonical_id(i) for i in held.get("entries", ()))
    stored = held.get("anchor")
    if stored is None and not entries:
        refuse("UNIT_NO_WRITE_SET", key=key)
    return _Unit(
        key=_canonical_key(key),
        anchor=_canonical_id(stored) if stored else entries[0],
        entries=entries,
        modules=tuple(held.get("modules", ())),
        slices=tuple(held.get("slices", ())),
        body_bytes=int(held.get("body_bytes", 0)),
    )


def _read_cuts(state: ProjectRecord) -> list[_Cut]:
    """Every cut, oldest first, each unit named by key only filled in from the earlier line carrying
    its contents; a line stored without 'seq' numbered by its 1-based position, blank lines counted."""
    log: ProjectLog | None = state.logs.get(CUT_LOG_NAME)
    if log is None:
        return []
    bodies: dict[str, object] = {}
    out: list[_Cut] = []
    for line in log.lines:
        if line.detail is not None:
            refuse("CUT_LOG_NOT_JSON", location=log.location, n=line.n, detail=line.detail)
        raw: Mapping = line.doc if isinstance(line.doc, Mapping) else {}
        units = raw.get("units")
        if isinstance(units, Mapping):
            bodies.update({_canonical_key(k): v for k, v in units.items()})
        members = [_canonical_key(k) for k in raw.get("members") or ()]
        missing = [k for k in members if k not in bodies]
        if missing:
            refuse("CUT_LOG_UNSEEN_UNITS", location=log.location, n=line.n,
                   unit_word="units" if len(missing) > 1 else "unit", keys=", ".join(missing))
        edges = raw.get("edges")
        out.append(_Cut(
            seq=raw.get("seq", line.n),
            at=raw.get("at", 0.0),
            note=raw.get("note", ""),
            units=tuple(_unit_from_body(k, bodies[k]) for k in members),
            edges={
                _canonical_key(k): tuple(_canonical_key(x) for x in v)
                for k, v in (edges.items() if isinstance(edges, Mapping) else ())
            },
            unimplemented=_seq_list(raw, "unimplemented", _canonical_id),
            stale_modules=tuple(raw.get("stale_modules", ())),
            untested=_seq_list(raw, "untested", _canonical_id),
            unimplemented_tests=_seq_list(raw, "unimplemented_tests", _canonical_id),
            unfollowed_tests=_seq_list(raw, "unfollowed_tests", _canonical_key),
            dangling=_seq_list(raw, "dangling", _canonical_id),
        ))
    return out


# -- drift ----------------------------------------------------------------------------------------


class _Find:
    """Union-find over strings, grouping a cut's units with the live units sharing an entry."""

    def __init__(self) -> None:
        self._parent: dict[str, str] = {}

    def add(self, item: str) -> None:
        self._parent.setdefault(item, item)

    def find(self, item: str) -> str:
        top = item
        while self._parent[top] != top:
            top = self._parent[top]
        while self._parent[item] != top:
            self._parent[item], item = top, self._parent[item]
        return top

    def union(self, a: str, b: str) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self._parent[max(ra, rb)] = min(ra, rb)

    def groups(self) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        for item in self._parent:
            out.setdefault(self.find(item), []).append(item)
        return out


def _drift(was: Mapping[str, dict], was_edges: Mapping[str, Sequence[str]], live: _Projection) -> dict:
    """was: unit key -> stored unit body."""
    now = {k: u.body() for k, u in live.by_key().items()}
    find = _Find()
    for key in was:
        find.add("was:" + key)
    for key in now:
        find.add("now:" + key)
    holder: dict[str, list[str]] = {}
    for key, body in was.items():
        for entry in body["entries"]:
            holder.setdefault(entry, []).append("was:" + key)
    for key, body in now.items():
        for entry in body["entries"]:
            holder.setdefault(entry, []).append("now:" + key)
    for sides in holder.values():
        for other in sides[1:]:
            find.union(sides[0], other)
    unchanged: list[str] = []
    groups: list[dict] = []
    for members in find.groups().values():
        before = names_sorted(m[4:] for m in members if m.startswith("was:"))
        after = names_sorted(m[4:] for m in members if m.startswith("now:"))
        if len(before) == 1 and after == before and was[before[0]] == now[after[0]]:
            unchanged.append(before[0])
            continue
        groups.append({"was": before, "now": after})
    groups.sort(key=lambda g: (g["was"], g["now"]))
    return {
        "unchanged": names_sorted(unchanged),
        "changed": groups,
        "edges_changed": {k: tuple(v) for k, v in was_edges.items()} != live.edges,
    }


# -- the work-unit answer -------------------------------------------------------------------------

_AUDIT_RULE = (
    "any file touched outside editable_paths is a write this unit never declared, and is almost always "
    "a dependency nobody declared. Files inside it may be shared with the units named in `overlap`, "
    "which is why those must not be worked at the same time -- but each of them declares the file too, "
    "so a write here is still within this unit's own write set"
)
_UNSOUND_REASON = "graph is unsound -- it contains orphaned entries"


def _entry_view(entry, full: bool) -> dict:
    view: dict[str, object] = {
        "id": str(entry.id),
        "layer": _LAYER_NAMES[entry.id.layer],
        "title": _display_title(entry),
        "derives_from": [str(d) for d in entry.derives_from],
        "depends_on": [str(d) for d in entry.depends_on],
    }
    if entry.purpose:
        view["purpose"] = entry.purpose
    if entry.preserves_interface:
        view["preserves_interface"] = True
    if full:
        view["body"] = entry.body
    return view


def _renamed(graph: Graph) -> dict[str, tuple[str, ...]]:
    """Unit key -> the unit keys its anchor superseded, nearest first (a project keyed by live anchor)."""
    out: dict[str, tuple[str, ...]] = {}
    for entry in graph._entries():
        chain = _was(graph, entry.id)
        for tests in (False, True):
            if chain:
                out[_unit_key(entry.id, tests)] = tuple(_unit_key(p, tests) for p in chain)
    return out


def _payloads(w: _World, gates: Mapping[str, object] | None = None) -> Callable[[str], dict | None]:
    """get_work_unit over one load of the graph: unit key or member entry -> its answer body; None where
    the running unit refuses the route (a malformed id, an entry in no unit)."""
    report = w.gates() if gates is None else gates
    if not report[GATE_SOUND_FIELD]:
        name = w.state.name
        return lambda entry: {"project": name, "issued": False, "reason": _UNSOUND_REASON, "gates": copy.deepcopy(report)}
    projection = w.projection()
    renamed = {} if w.lineage else _renamed(w.graph)
    by_key = projection.by_key()
    unit_of = projection.unit_of()
    return lambda entry: _work_unit(w, projection, renamed, by_key, unit_of, entry)


def _work_unit(w: _World, projection: _Projection, renamed: Mapping[str, tuple[str, ...]],
               by_key: Mapping[str, _Unit], unit_of: Mapping[str, str], entry: str) -> dict | None:
    graph, manifest = w.graph, w.manifest
    if entry in by_key:
        key = entry
    else:
        identifier = _parse(entry)
        if identifier is None:
            return None
        found_key = unit_of.get(str(identifier))
        if found_key is None:
            return None
        key = found_key
    unit = by_key[key]
    own = set(unit.entries)
    ids = [i for i in (_parse(e) for e in unit.entries) if i is not None]

    representative = min(ids, key=_sort_key)
    first = graph._get(representative)
    direct = set(first.derives_from) if first is not None else set()
    justification = [
        _entry_view(found, full=ancestor in direct)
        for ancestor in _ancestors(graph, representative)
        if (found := graph._get(ancestor)) is not None
    ]

    read_set = []
    for identifier in ids:
        for target in _dependencies(graph, identifier):
            if str(target) in own:
                continue
            found = graph._get(target)
            if found is None:
                continue
            view = _entry_view(found, full=False)
            view["slice"] = manifest.slice_of(target)
            view["unit"] = unit_of.get(str(target))
            read_set.append(view)

    file_scope: dict[str, list[dict]] = {}
    for path in unit.modules:
        others = []
        for identifier in manifest.modules.get(path, ()):
            if str(identifier) in own or identifier not in graph:
                continue
            found = graph._get(identifier)
            if found is None:
                continue
            view = _entry_view(found, full=True)
            view["slice"] = manifest.slice_of(identifier)
            view["unit"] = unit_of.get(str(identifier))
            others.append((identifier, view))
        if others:
            file_scope[path] = [v for _, v in sorted(others, key=lambda p: _sort_key(p[0]))]

    entries = []
    for identifier in ids:
        found = graph._get(identifier)
        was = _was(graph, identifier)
        entries.append({**_entry_view(found, full=True), **({"was": was} if was else {})})

    follows = projection.edges.get(key, ())
    anchor = _parse(unit.anchor)
    return {
        "project": w.state.name,
        "issued": True,
        "unit": unit.json(),
        "lineage": [*reversed(_was(graph, anchor) if anchor is not None else []), unit.anchor],
        "write_set": list(unit.modules),
        "entries": entries,
        "justification": justification,
        "read_set": sorted(read_set, key=lambda v: v["id"]),
        "file_scope": file_scope,
        "follows": list(follows),
        "follows_was": {blocker: list(renamed[blocker]) for blocker in follows if blocker in renamed},
        "followed_by": names_sorted(other for other, targets in projection.edges.items() if key in targets),
        "overlap": list(projection.overlap.get(key, ())),
        **_verification(w, projection, unit, ids),
        "audit": {"editable_paths": list(unit.modules), "rule": _AUDIT_RULE},
    }


def _verification(w: _World, projection: _Projection, unit: _Unit, ids: Sequence[_Id]) -> dict:
    """The tests judging the unit, split by whether a module implements them yet."""
    graph = w.graph
    of = projection.unit_of()
    by_key = projection.by_key()
    ready: list[dict] = []
    pending: list[str] = []
    for identifier in ids:
        if identifier.layer != _SPEC:
            continue
        for child in graph._children(identifier):
            if child.layer != _TEST:
                continue
            found = graph._get(child)
            if found is None:
                continue
            holder = of.get(str(child))
            if holder is None:
                pending.append(str(child))
                continue
            view = _entry_view(found, full=True)
            view["judges"] = str(identifier)
            view["modules"] = list(by_key[holder].modules)
            view["unit"] = holder
            ready.append(view)
    return {"tests": sorted(ready, key=lambda v: v["id"]), "tests_pending": names_sorted(set(pending))}


# -- what a rendered ticket cites (the running unit's render module) --------------------------------

_BODY_LIMIT = 65536
_FOLLOW_UP_ROOM = 1024
_DROP_ORDER = (
    ("tests_pending", "Specified but not yet implemented"),
    ("read_set", "Read-only context"),
    ("justification", "Why this exists"),
    ("tests", "Scenarios that judge this"),
    ("file_scope", "Other contracts these files must also serve"),
)
_LAST_LEVEL = 2 + len(_DROP_ORDER)
_LEGACY_REF = re.compile(r"([A-Z])" + re.escape("·") + r"([0-9])")
_CITED = re.compile(rf"(?<!was ){_ID.pattern}(?!{re.escape(_TEST_SUFFIX)}\b)")
_MACHINE_HEADING = "## Machine-readable"
_MACHINE_FENCE = "```json"


def _respell(text: str) -> str:
    parts = text.split("```")
    return "```".join(
        piece if index % 2 else _LEGACY_REF.sub(lambda m: m[1] + "-" + m[2], piece)
        for index, piece in enumerate(parts)
    )


def _text(body: str) -> str:
    return _respell(_strip_provenance(body))


def _ticket_cites(payload: Mapping, existing: frozenset[str], retired: Mapping[str, str | None]
                  ) -> list[tuple[str, str]]:
    """(cited id, the entry citing it) of the ticket the running unit renders from payload, at the
    first level whose body fits; ValueError where its renderer raises one."""
    level = 0
    while True:
        body, cites = _ticket(payload, existing, retired, level)
        if len(body) <= _BODY_LIMIT - _FOLLOW_UP_ROOM or level == _LAST_LEVEL:
            return cites
        level += 1


def _ticket(payload: Mapping, existing: frozenset[str], retired: Mapping[str, str | None],
            level: int) -> tuple[str, list[tuple[str, str]]]:
    inline = level == 0
    dropped = {name for name, _ in _DROP_ORDER[:max(0, level - 2)]}
    omitted = [heading for name, heading in _DROP_ORDER if name in dropped and payload.get(name)]
    payload = {k: v for k, v in payload.items() if k not in dropped or k == "file_scope"}
    if not payload.get("issued"):
        raise ValueError("not issued")
    unit = payload.get("unit")
    if not unit or not unit.get("key"):
        raise ValueError("no unit")

    write_set = list(payload.get("write_set") or ())
    out: list[str] = []
    cites: dict[tuple[str, str], None] = {}

    key = unit["key"]
    anchor = _anchor_of(str(unit.get("anchor") or ""))
    if anchor and _anchor_of(key) != anchor:
        chain = list(payload.get("lineage") or ()) or [_anchor_of(key), anchor]
        out.append(f"> Unit `{key}`, live entry `{anchor}`. Lineage: " + " → ".join(f"`{i}`" for i in chain) + ".")

    def cite(entry: Mapping, text: str) -> str:
        own = str(entry.get("id"))
        for found in _body_facts(f"{own} {text}", "").id_mentions:
            cites[(found, own)] = None

        def swap(match: re.Match) -> str:
            parsed = _parse(match.group(0))
            if parsed is None:
                raise ValueError(f"malformed identifier: {match.group(0)!r}")
            new = retired.get(str(parsed))
            if not new:
                return match.group(0)
            return f"{new} (was {parsed})"

        return _CITED.sub(swap, text) if retired else text

    out.append("## Contract")
    for entry in payload.get("entries") or ():
        out.append(f"### {entry.get('id')} — {cite(entry, entry.get('title', ''))}")
        if entry.get("purpose"):
            out.append(f"*Why this case:* {cite(entry, entry['purpose'])}")
        if entry.get("body"):
            out.append(cite(entry, _text(entry["body"])))

    def line(entry: Mapping) -> str:
        return f"- `{entry.get('id')}` — {cite(entry, _respell(entry.get('title', '')))}"

    out.append("## Files you may write")
    if write_set:
        out.append("\n".join(f"- `{path}`" for path in write_set))
    else:
        out.append(
            "*Nothing is declared yet.* No module claims this contract, so "
            "there is no write set -- declare one before building."
        )
    rule = (payload.get("audit") or {}).get("rule")
    if rule:
        out.append(f"> {rule}")

    follows = list(payload.get("follows") or ())
    if follows:
        out.append("## Blocked by")
        out.append("\n".join(f"- `{k}`" for k in follows))

    if payload.get("overlap"):
        out.append("## Must not run at the same time as")
        out.append(
            "These units write files this one writes. This is **not** an "
            "order: neither waits for the other, and nothing here says which "
            "goes first. They must simply not be in progress together."
        )
        out.append("\n".join(f"- `{k}`" for k in payload["overlap"]))

    scope = {path: others for path, others in (payload.get("file_scope") or {}).items() if others}
    context_ids: list[str] = []
    if scope and level >= 2:
        where: dict[str, list[str]] = {}
        entry_of: dict[str, Mapping] = {}
        on_main: dict[str, bool] = {}
        for path, others in scope.items():
            exists = any(o.get("unit") in existing for o in others)
            for other in others:
                where.setdefault(other.get("id"), []).append(path)
                entry_of.setdefault(other.get("id"), other)
                on_main[other.get("id")] = on_main.get(other.get("id"), True) and exists
        context_ids = [i for i in where if not on_main[i]]
        if "file_scope" not in dropped:
            out.append("## Other contracts these files must also serve")
            out.append(
                "A unit is one contract; a file is not. Whichever unit reaches a "
                "file while it is still empty decides its shape for all of them, "
                "so design for these too. Listed by title only to fit the "
                "tracker: read each in full with mu-spec `get_entry`."
            )
            out.append("\n".join(
                line(entry_of[i]) + f" — `{paths[0]}`" + (f" (+{len(paths) - 1} more)" if len(paths) > 1 else "")
                for i, paths in where.items()))
    elif scope:
        out.append("## Other contracts these files must also serve")
        out.append(
            "A unit is one contract; a file is not. Whichever unit reaches a "
            "file while it is still empty decides its shape for all of them, "
            "so design for these too."
        )
        written: set = set()
        for path, others in scope.items():
            out.append(f"**`{path}`**")
            exists = any(o.get("unit") in existing for o in others)
            for other in others:
                if exists or not inline or not other.get("body") or other.get("id") in written:
                    out.append(line(other))
                    if not inline and not exists and other.get("id") not in context_ids:
                        context_ids.append(other.get("id"))
                    continue
                written.add(other.get("id"))
                out.append(f"#### {other.get('id')} — {cite(other, _respell(other.get('title', '')))}")
                out.append(cite(other, _text(other["body"])))

    if payload.get("justification"):
        out.append("## Why this exists")
        out.append(
            "The derivation chain above this contract, nearest last. One "
            "chain: every entry in a unit shares an anchor and so an ancestry."
        )
        run: list[str] = []
        for ancestor in payload["justification"]:
            run.append(line(ancestor))
            if ancestor.get("body"):
                out.append("\n".join(run))
                run = []
                out.append(cite(ancestor, _text(ancestor["body"])))
        if run:
            out.append("\n".join(run))

    context = list(payload.get("read_set") or ())
    if context:
        out.append("## Read-only context")
        out.append("Contracts this one depends on, owned by other units. Read them; do not change them.")
        out.append("\n".join(line(entry) for entry in context))

    if payload.get("tests"):
        out.append("## Scenarios that judge this")
        out.append("These exist as files and are expected to pass when you are done.")
        out.append("\n".join(line(test) for test in payload["tests"]))

    if payload.get("tests_pending"):
        out.append("## Specified but not yet implemented")
        out.append("Written as scenarios, not yet built, and **not** expected to pass. They order nothing.")
        out.append("\n".join(f"- `{identifier}`" for identifier in payload["tests_pending"]))
        for identifier in payload["tests_pending"]:
            cite({"id": identifier}, "")

    if omitted:
        out.append("*Omitted to fit the tracker:* " + ", ".join(omitted) + ". Read them with mu-spec `get_work_unit`.")

    out.append(_MACHINE_HEADING)
    out.append(
        "The same facts as above, for a consumer that should not parse prose. "
        "A heading can be reworded; these field names are a contract."
    )
    machine: dict[str, object] = {
        "key": key,
        "anchor": unit.get("anchor"),
        "project": payload.get("project"),
        "kind": "test" if _is_test_key(key) else "implementation",
        "repo": None,
        "cut_seq": None,
        "batch": None,
        "slices": list(unit.get("slices") or ()),
        "write_set": write_set,
        "blocked_by": follows,
        "blocked_by_was": {k: list(v) for k, v in (payload.get("follows_was") or {}).items()},
        "mutex": list(payload.get("overlap") or ()),
        "file_scope": {path: [other.get("id") for other in others] for path, others in scope.items()},
        "context_ids": list(context_ids),
    }
    out.append(_MACHINE_FENCE + "\n" + json.dumps(machine, indent=2, ensure_ascii=False) + "\n```")
    return "\n\n".join(part for part in out if str(part).strip()), list(cites)


def _dead_ends(w: _World, keys: Sequence[str]) -> list[dict]:
    """The dead ends the tickets of keys cite: a retired id with no live successor. A key that cannot
    be rendered is skipped, as the running unit skips it."""
    retired = _retired_all(w)
    fetch = _payloads(w)
    existing = _completed(w.state, w.repo or "")
    out: list[dict] = []
    for key in keys:
        payload = fetch(key)
        if payload is None:
            continue
        try:
            cites = _ticket_cites(payload, existing, retired)
        except (ValueError, KeyError):
            continue
        for cited, where in cites:
            if cited in retired and retired[cited] is None:
                out.append({"key": key, "retired": cited, "successor": None, "in": where})
    return out


def _cut_keys(cut: Mapping) -> list[str]:
    return [str(u.get(UNIT_KEY_FIELD)) for u in cut.get("units") or () if isinstance(u, Mapping)]


def _dead_end_reason(citations: str) -> str:
    """SHIP_DEAD_END's catalogue text holding citations."""
    try:
        refuse("SHIP_DEAD_END", citations=citations)
    except Refused as r:
        return r.message


# -- the public functions -------------------------------------------------------------------------


def live_units(state: ProjectRecord) -> tuple[Mapping[str, object], ...]:
    """The live work-unit projection's units, each with the fields UNIT_FIELDS names, in the running
    unit's order."""
    return tuple(u.json() for u in _world(state).projection().units)


def resolved_cut(state: ProjectRecord) -> Mapping[str, object] | None:
    """The cut log's last line, resolved, as get_units answers it; None when the log has no line."""
    cuts = _read_cuts(state)
    return cuts[-1].json() if cuts else None


def unit_waves(cut: Mapping[str, object]) -> tuple[tuple[str, ...], ...]:
    """The cut's waves recomputed from its units and edges, test units pulled forward, then the units
    that fit no wave as one last group when there are any."""
    units = [(str(u.get(UNIT_KEY_FIELD)), bool(u.get("tests"))) for u in cut.get("units") or ()]  # type: ignore[attr-defined]
    edges = cut.get("edges") or {}
    waves, unschedulable = _wave_view(units, {str(k): tuple(v or ()) for k, v in edges.items()})  # type: ignore[attr-defined]
    return waves + ((tuple(unschedulable),) if unschedulable else ())


def drift(state: ProjectRecord, cut: Mapping[str, object]) -> Mapping[str, object] | None:
    """How the live projection differs from cut, as get_units answers it; None when there is no cut."""
    if cut is None:
        return None
    was = {str(u.get(UNIT_KEY_FIELD)): _json_body(u) for u in cut.get("units") or ()}  # type: ignore[attr-defined]
    edges = cut.get("edges") or {}
    return _drift(was, {str(k): tuple(v or ()) for k, v in edges.items()}, _world(state).projection())  # type: ignore[attr-defined]


def retired_citations(state: ProjectRecord, cut: Mapping[str, object]) -> tuple:
    """The dead ends the cut's tickets cite, [{key, retired, successor: None, in}], in the order Ship
    renders them: wave by wave, then the units that fit no wave."""
    if cut is None:
        return ()
    order = [k for wave in unit_waves(cut) for k in wave]
    return tuple(_dead_ends(_world(state), list(dict.fromkeys(order))))


def work_unit_answer(state: ProjectRecord, cut: Mapping[str, object] | None, key: str) -> Mapping[str, object]:
    """The get_work_unit answer body for a unit key (or a member entry) on state, read from the live
    projection as the running unit reads it; the cut is not consulted. KeyError for a key the route
    refuses, which its handler refuses first."""
    answer = _payloads(_world(state))(key)
    if answer is None:
        raise KeyError(key)
    return answer


def cut_line(state: ProjectRecord, at: datetime.datetime, note: object) -> tuple[dict, dict]:
    """(the one new cut-log line, the cut answer); CUT_UNSOUND, then CUT_NO_MODULES, as the running
    unit's cut refuses, before the cut log is read."""
    w = _world(state)
    gates = copy.deepcopy(w.gates())
    if not gates[GATE_SOUND_FIELD]:
        refuse("CUT_UNSOUND", extra={"project": state.name, "cut": False, "reason": None, "gates": gates})
    if not w.view.modules:
        refuse("CUT_NO_MODULES", extra={"project": state.name, "cut": False, "reason": None,
                                        "unimplemented": list(live_ids(w.view, _SPEC))})
    projection = w.projection()
    cuts = _read_cuts(state)
    previous = cuts[-1] if cuts else None
    latest: dict[str, dict] = {}
    for cut in cuts:
        for unit in cut.units:
            latest[unit.key] = unit.body()
    text = "" if note is None else note
    stamp = format_time(at)
    seq = previous.seq + 1 if previous is not None else 1  # type: ignore[operator]
    line = {
        CUT_SEQ_FIELD: seq,
        "at": stamp,
        "note": text,
        "members": [u.key for u in projection.units],
        "units": {u.key: u.body() for u in projection.units if latest.get(u.key) != u.body()},
        "edges": {k: list(projection.edges[k]) for k in names_sorted(projection.edges)},
        "unimplemented": list(projection.unimplemented),
        "stale_modules": list(projection.stale_modules),
        "untested": list(projection.untested),
        "unimplemented_tests": list(projection.unimplemented_tests),
        "unfollowed_tests": list(projection.unfollowed_tests),
        "dangling": list(projection.dangling),
        "marks": _marks(w.graph),
    }
    record = _Cut(seq, stamp, text, projection.units, projection.edges, projection.unimplemented,
                  projection.stale_modules, projection.untested, projection.unimplemented_tests,
                  projection.unfollowed_tests, projection.dangling)
    answer = {"project": state.name, "cut": True, **record.json()}
    answer["drift"] = (
        _drift({u.key: u.body() for u in previous.units}, previous.edges, projection) if previous is not None else None
    )
    return line, answer


def unit_cycle(cut: Mapping[str, object]) -> tuple[str, ...] | None:
    """A loop through the cut's units' own edges as a path closing on its start; None when none."""
    edges = cut.get("edges") or {}
    joined = {str(k): tuple(v or ()) for k, v in edges.items()}  # type: ignore[attr-defined]
    found = _cycles(joined)
    return tuple(_cycle_path(joined, found[0]).split(" -> ")) if found else None


def dead_end_body(state: ProjectRecord, cut: Mapping[str, object]) -> dict | None:
    """The SHIP_DEAD_END 400 body when a ticket of the cut cites a superseded entry with no live
    successor; None otherwise."""
    if cut is None:
        return None
    w = _world(state)
    refused = _dead_ends(w, _cut_keys(cut))
    if not refused:
        return None
    citations = DEAD_END_JOIN.join(
        DEAD_END_CITATION.format(key=r["key"], retired=r["retired"], where=r["in"]) for r in refused)
    return {
        "emitted": False,
        "project": state.name,
        "repo": w.repo,
        "cut_seq": cut.get(CUT_SEQ_FIELD),
        "reason": _dead_end_reason(citations),
        "refused": refused,
    }


UNIT_KEY_FIELD = 'key'
UNIT_FIELDS: tuple[str, ...] = ('key', 'anchor', 'entries', 'modules', 'slices', 'tests', 'size')
CUT_SEQ_FIELD = 'seq'
GATE_SOUND_FIELD = 'sound'

UNITS_NAMES: tuple[str, ...] = (
    'live_units', 'resolved_cut', 'unit_waves', 'drift', 'retired_citations', 'work_unit_answer', 'cut_line',
    'unit_cycle', 'dead_end_body',
)
UNITS_CALLERS: tuple[str, ...] = ('mu_spec.reads.units', 'mu_spec.ship.part')
