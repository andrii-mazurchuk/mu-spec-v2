"""The one port of the running unit's graph, gate, slice-structure and wave engine (S-635).

Pure functions over a GraphView: the project's stored entries in the running unit's load order, its
slices and its declared modules, taken from a committed ProjectRecord (view_of) or a candidate built
from one (with_entries, split_view). Each answers what the running unit's graph, gates, body,
slice_gates and waves modules, its live-identifier listing and retired map, and its storage write's
module repointing, answer for the same stored
facts at 5556b7f: the same fields, finding kinds, detail texts and order. Findings are returned as
data and never raised; the handler that reads them refuses at its place in its CheckOrder. Nothing
here reads a clock, the environment, a file or a log, and no mu_spec module is imported but
mu_spec.codec and mu_spec.order.
"""

from __future__ import annotations

import abc
import argparse
import asyncio
import bisect
import collections
import collections.abc
import contextlib
import copy
import csv
import dataclasses
import datetime
import decimal
import enum
import fractions
import functools
import hashlib
import heapq
import inspect
import io
import itertools
import json
import keyword
import logging
import math
import numbers
import operator
import os
import queue
import random
import re
import socket
import sqlite3
import statistics
import string
import struct
import threading
import time
import tomllib
import traceback
import types
import typing
import uuid
import warnings
import weakref
from collections.abc import Mapping, Sequence

from mu_spec.codec import FrozenDoc, ProjectRecord, freeze
from mu_spec.order import names_sorted

# -- identifiers (the running unit's identifiers module) ------------------------------------------

_INTENT, _BEHAVIOUR, _ARCHITECTURE, _SPEC, _TEST = "I", "B", "A", "S", "T"
_LAYERS = (_INTENT, _BEHAVIOUR, _ARCHITECTURE, _SPEC)
_ALL_LAYERS = _LAYERS + (_TEST,)
# either spelling of the separator is read; the hyphen is the one written
_SEPARATOR_CLASS = "[" + re.escape("-·") + "]"
_ID_PATTERN = re.compile(rf"^([A-Z]){_SEPARATOR_CLASS}([0-9]+)$")


@dataclasses.dataclass(frozen=True)
class _Id:
    layer: str
    number: int

    def __str__(self) -> str:
        return f"{self.layer}-{self.number:02d}"

    @property
    def depth(self) -> int:
        if self.layer == _TEST:
            return len(_LAYERS)
        return _LAYERS.index(self.layer)


def _parse(text: object) -> _Id | None:
    """The identifier text spells; None where the running unit raises InvalidIdentifier."""
    match = _ID_PATTERN.match(text.strip() if isinstance(text, str) else "")
    if match is None or match.group(1) not in _ALL_LAYERS or int(match.group(2)) < 1:
        return None
    return _Id(match.group(1), int(match.group(2)))


def _sort_key(identifier: _Id) -> tuple[int, int]:
    """Layer depth, then number numerically: the running unit's spine order."""
    return (identifier.depth, identifier.number)


def _derives_legally(source: _Id, target: _Id) -> bool:
    return target.depth == source.depth - 1


# -- entries, as the running unit's storage.parse_entries reads a stored line -----------------------


@dataclasses.dataclass(frozen=True)
class _Entry:
    id: _Id
    derives_from: tuple[_Id, ...] = ()
    depends_on: tuple[_Id, ...] = ()
    title: str = ""
    purpose: str = ""
    body: str = ""
    supersedes: _Id | None = None
    preserves_interface: bool = False


def _ids(raw: object) -> tuple[_Id, ...]:
    if not isinstance(raw, (list, tuple)):
        return ()
    return tuple(i for i in (_parse(str(x)) for x in raw) if i is not None)


def _entry_of(raw: object) -> _Entry | None:
    if not isinstance(raw, Mapping) or "id" not in raw:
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
        purpose=str(raw.get("purpose", "")),
        body=str(raw.get("body", "")),
        supersedes=_parse(str(supersedes)) if supersedes is not None else None,
        preserves_interface=bool(raw.get("preserves_interface", False)),
    )


def _entries_of(raws: Sequence[object]) -> list[_Entry]:
    return [e for e in (_entry_of(r) for r in raws) if e is not None]


def _display_title(entry: _Entry) -> str:
    if entry.title.strip():
        return entry.title.strip()
    first = entry.body.strip().splitlines()[0] if entry.body.strip() else ""
    return first.lstrip("#").strip()


# -- the view -----------------------------------------------------------------------------------------

# the running unit's ProjectStore.load_all: intent, tests, then each sliced layer's files by name
_FLAT_FILES = ("intent.jsonl", "tests.jsonl")
_LAYER_DIRS = ("behaviour", "architecture", "spec")


@dataclasses.dataclass(frozen=True)
class GraphView:
    entries: tuple[Mapping[str, object], ...]
    slices: Mapping[str, tuple[str, ...]]
    modules: tuple[Mapping[str, object], ...]


def view_of(record: ProjectRecord) -> GraphView:
    """The project's graph as the running unit loads it from its manifest and entry files."""
    files = record.files
    order = [name for name in _FLAT_FILES if name in files]
    for layer_dir in _LAYER_DIRS:
        order += names_sorted(
            p for p in files if p.startswith(layer_dir + "/") and p.count("/") == 1 and p.endswith(".jsonl")
        )
    entries = tuple(line.doc for p in order for line in files[p].lines if isinstance(line.doc, Mapping))
    doc = record.doc
    raw_slices = doc.get("slices")
    raw_modules = doc.get("modules")
    slices = {
        name: tuple(body.get("members") or ()) if isinstance(body, Mapping) else ()
        for name, body in (raw_slices.items() if isinstance(raw_slices, Mapping) else ())
    }
    modules = tuple(
        FrozenDoc({"path": path, "implements": tuple(ids) if isinstance(ids, (list, tuple)) else ()})
        for path, ids in (raw_modules.items() if isinstance(raw_modules, Mapping) else ())
    )
    return GraphView(entries, FrozenDoc(slices), modules)


class _Manifest:
    """The slices and modules of a view as the running unit's Manifest holds them: sets of ids."""

    def __init__(self, slices: Mapping[str, set[_Id]], modules: Mapping[str, set[_Id]]) -> None:
        self.slices = dict(slices)
        self.modules = dict(modules)
        # slice_of answers the first slice in stored order holding the id
        self._owner: dict[_Id, str] = {}
        for name, members in self.slices.items():
            for member in members:
                self._owner.setdefault(member, name)

    def slice_of(self, identifier: _Id) -> str | None:
        return self._owner.get(identifier)

    def dependency_graph(self, graph: Graph) -> dict[str, tuple[str, ...]]:
        edges: dict[str, set[str]] = {name: set() for name in self.slices}
        for entry in graph._entries():
            owner = self.slice_of(entry.id)
            if owner is None:
                continue
            for target in entry.depends_on:
                other = self.slice_of(target)
                if other is not None and other != owner:
                    edges.setdefault(owner, set()).add(other)
        return {name: tuple(sorted(deps)) for name, deps in sorted(edges.items())}


def _manifest_of(view: GraphView) -> _Manifest:
    slices = {name: set(_ids(members)) for name, members in view.slices.items()}
    modules: dict[str, set[_Id]] = {}
    for module in view.modules:
        modules[str(module.get("path"))] = set(_ids(module.get("implements")))
    return _Manifest(slices, modules)


def _normalised(entries: tuple, slices: Mapping[str, set[_Id]], modules: Mapping[str, set[_Id]]) -> GraphView:
    """A view whose manifest is as the running unit's Manifest.to_json stores it after a write:
    slices by name, members and module ids as sorted canonical strings, modules by path."""
    return GraphView(
        entries,
        FrozenDoc({name: tuple(names_sorted(str(m) for m in slices[name])) for name in names_sorted(slices)}),
        tuple(
            FrozenDoc({"path": path, "implements": tuple(names_sorted(str(i) for i in modules[path]))})
            for path in names_sorted(modules)
        ),
    )


def _repointed(modules: Mapping[str, set[_Id]], moved: Mapping[_Id, _Id]) -> tuple[dict[str, set[_Id]], list[dict]]:
    """The running unit's ProjectStore.append repointing: each module implementing a retired id moved
    onto its successor, and the [{module, was, now}] it answers, by module path."""
    out = {path: set(ids) for path, ids in modules.items()}
    repointed = []
    for module, ids in sorted(modules.items()):
        if ids & moved.keys():
            now = {moved.get(i, i) for i in ids}
            repointed.append({
                "module": module,
                "was": [str(i) for i in sorted(ids, key=_sort_key)],
                "now": [str(i) for i in sorted(now, key=_sort_key)],
            })
            out[module] = now
    return out, repointed


def with_entries(view: GraphView, created: Sequence[Mapping[str, object]], slice: str | None) -> GraphView:
    """The candidate graph an admitted amendment would leave: the created entries added, a sliced
    write's non-test entries made members (a repeated member collapsed to one), modules on a retired
    id repointed, the manifest as the write stores it."""
    if not created:
        return view
    added = tuple(freeze(c) for c in created)
    new = _entries_of(added)
    manifest = _manifest_of(view)
    slices = {name: set(members) for name, members in manifest.slices.items()}
    if slice:
        slices.setdefault(slice, set()).update(e.id for e in new if e.id.layer != _TEST)
    moved = {e.supersedes: e.id for e in new if e.supersedes is not None}
    modules, _ = _repointed(manifest.modules, moved)
    return _normalised(tuple(view.entries) + added, slices, modules)  # type: ignore[arg-type]


def split_view(view: GraphView, source: str, into: str, members: Sequence[str]) -> GraphView:
    """The candidate graph a split would leave: members moved out of source into the new slice into."""
    manifest = _manifest_of(view)
    moving = set(_ids(tuple(members)))
    slices = {name: set(held) for name, held in manifest.slices.items()}
    if source in slices:
        slices[source] -= moving
    slices[into] = set(moving)
    return _normalised(tuple(view.entries), slices, manifest.modules)


def repoint_modules(
    modules: Sequence[Mapping[str, object]], replaced: Mapping[str, str]
) -> tuple[tuple[Mapping[str, object], ...], list[dict]]:
    """Every module implementing a retired identifier pointed to its replacement, as the running unit's
    write repoints it; second member the repointed_modules list [{module, was, now}]."""
    moved = {}
    for old, new in replaced.items():
        was, now = _parse(str(old)), _parse(str(new))
        if was is not None and now is not None:
            moved[was] = now
    held = {str(m.get("path")): set(_ids(m.get("implements"))) for m in modules}
    now_held, repointed = _repointed(held, moved)
    hit = {r["module"] for r in repointed}
    out = tuple(
        FrozenDoc({**m, "implements": tuple(names_sorted(str(i) for i in now_held[str(m.get("path"))]))})
        if str(m.get("path")) in hit else m
        for m in modules
    )
    return out, repointed


# -- the graph (the running unit's graph module) ----------------------------------------------------


class Graph:
    """Port of the running unit's graph.Graph over a view's entries."""

    def __init__(self, view: GraphView) -> None:
        self._build(_entries_of(view.entries))

    @classmethod
    def _of(cls, entries: list[_Entry]) -> Graph:
        graph = cls.__new__(cls)
        graph._build(entries)
        return graph

    def _build(self, entries: list[_Entry]) -> None:
        self._all: dict[_Id, _Entry] = {}
        for entry in entries:
            # the running unit refuses to load a project holding an id twice; the first is kept here
            self._all.setdefault(entry.id, entry)

        self._claims: dict[_Id, list[_Id]] = {}
        for entry in self._all.values():
            if entry.supersedes is not None:
                self._claims.setdefault(entry.supersedes, []).append(entry.id)
        self._superseded: dict[_Id, _Id] = {old: new[-1] for old, new in self._claims.items()}
        self._live: dict[_Id, _Entry] = {i: e for i, e in self._all.items() if i not in self._superseded}

        # an edge into an entry retired by an interface-preserving supersession reads as an edge into
        # its successor, one preserving hop at a time
        def carried(target: _Id) -> _Id:
            seen = {target}
            while target in self._superseded:
                successor = self._superseded[target]
                if not self._all[successor].preserves_interface or successor in seen:
                    break
                seen.add(successor)
                target = successor
            return target

        for ident, entry in list(self._live.items()):
            edges = {name: tuple(carried(t) for t in getattr(entry, name)) for name in ("derives_from", "depends_on")}
            if any(edges[n] != getattr(entry, n) for n in edges):
                entry = dataclasses.replace(entry, derives_from=edges["derives_from"], depends_on=edges["depends_on"])
                self._live[ident] = entry
                self._all[ident] = entry

        self._kids: dict[_Id, list[_Id]] = {}
        self._needed_by: dict[_Id, list[_Id]] = {}
        for entry in self._live.values():
            for parent in entry.derives_from:
                self._kids.setdefault(parent, []).append(entry.id)
            for needed in entry.depends_on:
                self._needed_by.setdefault(needed, []).append(entry.id)

    def __contains__(self, identifier: object) -> bool:
        return identifier in self._live

    def superseded_by(self, identifier: str) -> object:
        """The id that superseded identifier, or None."""
        parsed = _parse(str(identifier))
        successor = self._superseded.get(parsed) if parsed is not None else None
        return str(successor) if successor is not None else None

    def blast_radius(self, identifiers: Sequence[str]) -> list[str]:
        """Every live entry deriving, at any distance, from one of identifiers, excluding them, in spine order."""
        changed = [i for i in (_parse(str(x)) for x in identifiers) if i is not None]
        return [str(i) for i in self._blast(changed)]

    # -- the running unit's Graph methods, kept private --------------------------------------------

    def _entries(self) -> tuple[_Entry, ...]:
        return tuple(sorted(self._live.values(), key=lambda e: _sort_key(e.id)))

    def _get(self, identifier: _Id) -> _Entry | None:
        return self._all.get(identifier)

    def _superseded_by(self, identifier: _Id) -> _Id | None:
        return self._superseded.get(identifier)

    def _contested(self) -> dict[_Id, tuple[_Id, ...]]:
        return {old: tuple(sorted(new, key=_sort_key)) for old, new in self._claims.items() if len(new) > 1}

    def _parents(self, identifier: _Id) -> tuple[_Id, ...]:
        entry = self._live.get(identifier)
        return entry.derives_from if entry else ()

    def _children(self, identifier: _Id) -> tuple[_Id, ...]:
        return tuple(sorted(self._kids.get(identifier, ()), key=_sort_key))

    def _dependents(self, identifier: _Id) -> tuple[_Id, ...]:
        return tuple(sorted(self._needed_by.get(identifier, ()), key=_sort_key))

    def _consumers(self, changed: list[_Id]) -> tuple[_Id, ...]:
        return self._walk(changed, self._dependents, exclude=set(changed))

    def _blast(self, changed: list[_Id]) -> tuple[_Id, ...]:
        return self._walk(changed, self._children, exclude=set(changed))

    def _walk(self, start: list[_Id], step, exclude: set[_Id] | None = None) -> tuple[_Id, ...]:
        seen: set[_Id] = set()
        pending = list(start)
        while pending:
            current = pending.pop(0)
            for nxt in step(current):
                if nxt not in seen and nxt in self._live:
                    seen.add(nxt)
                    pending.append(nxt)
        if exclude:
            seen -= exclude
        return tuple(sorted(seen, key=_sort_key))


def _tests_of_dependents(graph: Graph, changed: list[_Id]) -> list[str]:
    tests = {str(c) for d in graph._consumers(changed) for c in graph._children(d) if c.layer == _TEST}
    return sorted(tests, key=lambda i: _sort_key(_parse(i)))  # type: ignore[arg-type]


def tests_of_dependents(graph: Graph, retired: Sequence[str]) -> list[str]:
    """The tests of every entry depending, at any distance, on a retired identifier, in spine order."""
    return _tests_of_dependents(graph, [i for i in (_parse(str(x)) for x in retired) if i is not None])


# -- bodies, read as facts (the running unit's body module) -----------------------------------------

_NAME = re.compile(r"[A-Za-z_]\w*$")
_DOTTED_NAME = re.compile(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*$")
_MODULE = re.compile(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+$")
_ID = re.compile(rf"(?<![A-Za-z0-9])[{''.join(_ALL_LAYERS)}]{_SEPARATOR_CLASS}[0-9]+(?![0-9])")
_PATH = re.compile(r"(?<![\w./-])(?:[\w.-]+/)+(?:[\w-]+(?:\.[\w-]+)*\.[A-Za-z0-9]+)?(?![\w/])")
_TOP_LEVEL = re.compile(r"^(?:(?:async\s+)?def\s+(\w+)|class\s+(\w+)|([A-Z][A-Z0-9_]*)\s*(?::|=(?!=)))")
_PYTHON_FENCES = ("", "python", "py", "python3")
_IMPORTS = "Imports:"
_ERRORS = "Errors:"
_EXERCISES = "Exercises:"


@dataclasses.dataclass(frozen=True)
class _Import:
    target: str
    names: tuple[str, ...]


@dataclasses.dataclass(frozen=True)
class _BodyFacts:
    imports: tuple[_Import, ...] = ()
    imports_line_present: bool = False
    errors: tuple[str, ...] = ()
    exercises: tuple[str, ...] = ()
    defines: tuple[str, ...] = ()
    id_mentions: tuple[str, ...] = ()
    path_mentions: tuple[str, ...] = ()
    problems: tuple[str, ...] = ()


def _body_facts(body: str, layer: str) -> _BodyFacts:
    body = body if isinstance(body, str) else ""
    lines = body.splitlines()
    problems: list[str] = []
    imports: list[_Import] = []
    errors: tuple[str, ...] = ()
    exercises: tuple[str, ...] = ()
    present = False

    if layer == _SPEC:
        found = [line.strip() for line in lines if line.strip().startswith(_IMPORTS)]
        present = bool(found)
        if found:
            first = next(line.strip() for line in lines if line.strip())
            if not first.startswith(_IMPORTS):
                problems.append("Imports not on first line")
            if len(found) > 1:
                problems.append("more than one Imports line")
            imports = _imports_line(found[0][len(_IMPORTS):], problems)
        errors = _list_line(lines, _ERRORS, _DOTTED_NAME.match, problems)
    elif layer == _TEST:
        exercises = tuple(
            _canonical(item) for item in _list_line(lines, _EXERCISES, _canonical, problems)  # type: ignore[misc]
        )

    defines = _defines(lines, problems)
    ids = (_canonical(m.group(0)) for m in _ID.finditer(body))
    paths = [m.group(0) for m in _PATH.finditer(body)]
    paths += [i.target for i in imports if _MODULE.match(i.target)]
    return _BodyFacts(
        imports=tuple(imports),
        imports_line_present=present,
        errors=errors,
        exercises=exercises,
        defines=defines,
        id_mentions=_unique(i for i in ids if i),
        path_mentions=_unique(paths),
        problems=tuple(problems),
    )


_PROVENANCE = re.compile(r"\n*^[ \t]*([*_]?)\((?:Supersedes\b|Raised as iss-\d+)[^\n]*\)\1[ \t]*$", re.MULTILINE)


def _strip_provenance(body: str) -> str:
    body = body if isinstance(body, str) else ""
    out = _PROVENANCE.sub("", body)
    return out.lstrip("\n") if out != body else body


def _canonical(text: str) -> str | None:
    parsed = _parse(text)
    return str(parsed) if parsed is not None else None


def _unique(items) -> tuple[str, ...]:
    return tuple(dict.fromkeys(items))


def _target(text: str) -> str | None:
    return _canonical(text) or (text if _MODULE.match(text) else None)


def _imports_line(rest: str, problems: list[str]) -> list[_Import]:
    if not rest.strip():
        return []
    out = []
    for item in rest.split(";"):
        head, _, tail = item.strip().partition(" ")
        target = _target(head)
        names = tuple(n.strip() for n in tail.split(","))
        if target is None or not tail.strip() or not all(_NAME.match(n) for n in names):
            problems.append(f"malformed Imports item: {item.strip()!r}")
            continue
        out.append(_Import(target, names))
    return out


def _list_line(lines, label, valid, problems) -> tuple[str, ...]:
    line = next((li.strip() for li in lines if li.strip().startswith(label)), None)
    if line is None or not line[len(label):].strip():
        return ()
    good = []
    for item in (i.strip() for i in line[len(label):].split(",")):
        if valid(item):
            good.append(item)
        else:
            problems.append(f"malformed {label[:-1]} item: {item!r}")
    return tuple(good)


def _defines(lines, problems) -> tuple[str, ...]:
    names, fence = [], None
    for line in lines:
        if line.lstrip().startswith("```"):
            fence = None if fence is not None else line.lstrip()[3:].strip().lower()
            continue
        if fence in _PYTHON_FENCES:
            m = _TOP_LEVEL.match(line)
            if m:
                names.append(next(g for g in m.groups() if g))
    if fence is not None:
        problems.append("unclosed code fence")
    return _unique(names)


@dataclasses.dataclass(frozen=True)
class _CodeFacts:
    code: str = ""
    classes: tuple[tuple[str, tuple[str, ...], tuple[str, ...]], ...] = ()
    local: frozenset[str] = frozenset()
    references: frozenset[str] = frozenset()
    attributes: tuple[tuple[str, str], ...] = ()
    sweeps: tuple[tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]], ...] = ()


_FENCE_SPLIT = re.compile(r"^[ \t]*```", re.MULTILINE)
_STRINGS = re.compile(r'(?s)("""|\'\'\').*?\1|"(?:[^"\\\n]|\\.)*"|\'(?:[^\'\\\n]|\\.)*\'')
_COMMENT = re.compile(r"#[^\n]*")
_CLASS = re.compile(r"^class\s+(\w+)\s*(?:\(([^)]*)\))?\s*:")
_MEMBER = re.compile(r"^(\s+)(?:(?:async\s+)?def\s+(\w+)|(\w+)\s*(?::|=(?!=)))")
_ASSIGNED = re.compile(r"^\s*([A-Za-z_]\w*)\s*(?::[^=\n]*)?=(?!=)", re.MULTILINE)
_DEF_PARAMS = re.compile(r"\bdef\s+\w+\s*\(([^)]*)\)")
_PARAM = re.compile(r"(?:^|[,(*])\s*\**([A-Za-z_]\w*)")
_ALIAS = re.compile(r"\bas\s+`?([A-Za-z_]\w*)")
_IMPORT_LINE = re.compile(r"^\s*(?:from\s+\S+\s+)?import\s+(.*)$", re.MULTILINE)
_CAMEL = re.compile(r"(?<![\w.])([A-Z][A-Za-z0-9]*[a-z][A-Za-z0-9]*)\b(?!\s*=(?!=))")
_ATTR = re.compile(r"(?<![\w.])([A-Za-z_]\w*)\.([A-Za-z_]\w*)")
_TICK = re.compile(r"`([^`\n]+)`")
_SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[A-Z*`])")
_SWEEP = re.compile(r"\bsweep(?:s|ing)?\b", re.IGNORECASE)
_BANNABLE = re.compile(r"[\w.()]+$")
_KEYWORDS = frozenset(keyword.kwlist) | {"match", "case", "type"}


def _split(body: str) -> tuple[str, str]:
    code, prose = [], []
    for n, piece in enumerate(_FENCE_SPLIT.split(body)):
        if n % 2:
            lang, _, rest = piece.partition("\n")
            if lang.strip().lower() in _PYTHON_FENCES:
                code.append(rest)
        else:
            prose.append(piece)
    return "\n".join(code), "\n".join(prose)


def _classes(code: str):
    out: dict[str, tuple[tuple[str, ...], list[str]]] = {}
    current, indent = None, None
    for line in code.splitlines():
        m = _CLASS.match(line)
        if m:
            current, indent = m.group(1), None
            bases = tuple(b.strip() for b in (m.group(2) or "").split(",") if b.strip())
            out.setdefault(current, (bases, []))
            continue
        if current is None or not line.strip():
            continue
        if not line[0].isspace():
            current = None
            continue
        mm = _MEMBER.match(line)
        if mm:
            indent = len(mm.group(1)) if indent is None else indent
            name = mm.group(2) or mm.group(3)
            if len(mm.group(1)) == indent and name not in _KEYWORDS:
                out[current][1].append(name)
    return tuple((c, b, tuple(dict.fromkeys(ms))) for c, (b, ms) in out.items())


def _sweeps(prose: str):
    found = []
    for line in prose.splitlines():
        for sentence in _SENTENCE.split(line):
            if not _SWEEP.search(sentence):
                continue
            ticks = _TICK.findall(sentence)
            scope = tuple(t for t in ticks if t.endswith("/") and not t.startswith("tests"))
            banned = tuple(
                t for t in ticks
                if "/" not in t and len(t) > 2 and _BANNABLE.match(t) and not _ID.match(t)
            )
            if scope and banned:
                files = tuple(t for t in ticks if not t.endswith("/") and t.startswith(scope))
                found.append((scope, files, banned))
    return tuple(found)


def _code_facts_of(body: str) -> _CodeFacts:
    body = body if isinstance(body, str) else ""
    code, prose = _split(body)
    bare = _COMMENT.sub("", _STRINGS.sub('""', code))
    classes = _classes(code)
    params = {p for m in _DEF_PARAMS.finditer(bare) for p in _PARAM.findall(m.group(1))}
    imported = {n for m in _IMPORT_LINE.finditer(bare) for n in re.findall(r"\w+", m.group(1))}
    local = (
        set(_defines(body.splitlines(), []))
        | {c for c, _, _ in classes}
        | set(_ASSIGNED.findall(bare))
        | params
        | set(_ALIAS.findall(body))
    )
    ticks = _TICK.findall(prose)
    return _CodeFacts(
        code=code,
        classes=classes,
        local=frozenset(local),
        references=frozenset(_CAMEL.findall(_IMPORT_LINE.sub("", bare))) - imported,
        attributes=tuple(dict.fromkeys(a for text in (bare, *ticks) for a in _ATTR.findall(text))),
        sweeps=_sweeps(prose),
    )


# Bodies are append-only, so a body's facts never change; kept per text as the running unit keeps them.
# Unbounded: a bound below the store's entry count evicts every body before a pass over all projects
# comes back to it.
_spec_facts = functools.cache(lambda text: _body_facts(text, _SPEC))
_test_facts = functools.cache(lambda text: _body_facts(text, _TEST))
_code = functools.cache(_code_facts_of)
# the identifiers a body names, its provenance line left out
_mentions = functools.cache(lambda text, layer: _body_facts(_strip_provenance(text), layer).id_mentions)


# -- the admission gates (the running unit's gates module) ------------------------------------------

_ORPHAN = "orphan"
_UNSERVED = "unserved"
_BAD_DEPENDENCY = "bad_dependency"
_UNTESTED = "untested"
_STRANDED = "stranded"
_BAD_IMPORT = "bad_import"
_NO_IMPORTS_LINE = "no_imports_line"
_TWO_SUCCESSORS = "two_successors"
_UNLINKED_MENTION = "unlinked_mention"
_RETIRED_MENTION = "retired_mention"
_UNDEFINED_NAME = "undefined_name"
_UNKNOWN_MEMBER = "unknown_member"


@dataclasses.dataclass(frozen=True)
class _Finding:
    kind: str
    id: _Id
    detail: str


_TOP_DEPTH = 0
_BOTTOM_DEPTH = len(_LAYERS) - 1


def _orphans(graph: Graph) -> list[_Finding]:
    findings: list[_Finding] = []
    for entry in graph._entries():
        if entry.id.depth == _TOP_DEPTH:
            continue
        if not entry.derives_from:
            findings.append(_Finding(_ORPHAN, entry.id, "derives from nothing"))
            continue
        problems: list[str] = []
        retired: list[str] = []
        good = 0
        if entry.id.layer == _TEST and len(entry.derives_from) != 1:
            problems.append(
                f"a test derives from exactly one spec entry; {entry.id} "
                f"names {len(entry.derives_from)}"
            )
        for parent in entry.derives_from:
            if not _derives_legally(entry.id, parent):
                problems.append(
                    f"{entry.id} must derive from the layer directly above; "
                    f"{parent} is not there"
                )
            elif graph._superseded_by(parent) is not None:
                retired.append(f"{parent} is superseded by {graph._superseded_by(parent)}")
            elif parent not in graph:
                problems.append(f"{parent} does not exist")
            else:
                good += 1
        if problems:
            findings.append(_Finding(_ORPHAN, entry.id, "; ".join(problems + retired)))
        elif retired:
            findings.append(_Finding(_STRANDED, entry.id, "; ".join(retired)))
        elif good == 0:
            findings.append(_Finding(_ORPHAN, entry.id, "derives from nothing live"))
    return findings


def _untested(graph: Graph) -> list[_Finding]:
    return [
        _Finding(_UNTESTED, entry.id, "no test entry derives from it")
        for entry in graph._entries()
        if entry.id.layer == _SPEC and not any(c.layer == _TEST for c in graph._children(entry.id))
    ]


def _unserved(graph: Graph) -> list[_Finding]:
    return [
        _Finding(_UNSERVED, entry.id, "nothing derives from it")
        for entry in graph._entries()
        if entry.id.layer != _TEST
        and entry.id.depth != _BOTTOM_DEPTH
        and not any(_derives_legally(child, entry.id) for child in graph._children(entry.id))
    ]


def _bad_dependencies(graph: Graph) -> list[_Finding]:
    findings: list[_Finding] = []
    for entry in graph._entries():
        problems: list[str] = []
        if entry.id.layer == _TEST and entry.depends_on:
            problems.append(
                "a test entry depends on nothing -- one scenario needs "
                "nothing from another, and an outbound edge is what "
                "would let a test unit sit inside a cycle"
            )
        for target in entry.depends_on:
            if target == entry.id:
                problems.append(f"{target} depends on itself")
            elif target.layer != entry.id.layer:
                problems.append(
                    f"{target} is not in the same layer -- depends_on is "
                    "horizontal, and a cross-layer edge belongs in "
                    "derives_from where the orphan gate can see it"
                )
            elif graph._superseded_by(target) is not None:
                problems.append(f"{target} is superseded by {graph._superseded_by(target)}")
            elif target not in graph:
                problems.append(f"{target} does not exist")
        if problems:
            findings.append(_Finding(_BAD_DEPENDENCY, entry.id, "; ".join(problems)))
    return findings


def _strict_imports(entry: _Entry) -> tuple[_Import, ...] | None:
    facts = _spec_facts(entry.body if isinstance(entry.body, str) else "")
    return facts.imports if facts.imports_line_present else None


def _live_successor(graph: Graph, identifier: _Id) -> _Id:
    seen = {identifier}
    while (nxt := graph._superseded_by(identifier)) is not None and nxt not in seen:
        seen.add(nxt)
        identifier = nxt
    return identifier


def _carried(graph: Graph, identifier: _Id) -> _Id:
    seen = {identifier}
    while (nxt := graph._superseded_by(identifier)) is not None and nxt not in seen:
        successor = graph._get(nxt)
        if successor is None or not successor.preserves_interface:
            break
        seen.add(nxt)
        identifier = nxt
    return identifier


def _imports(graph: Graph) -> list[_Finding]:
    findings: list[_Finding] = []
    specs = [e for e in graph._entries() if e.id.layer == _SPEC]
    read_all = {e.id: _strict_imports(e) for e in specs}
    in_use = any(v is not None for v in read_all.values())
    for entry in specs:
        items = read_all[entry.id]
        if items is None:
            if in_use:
                findings.append(_Finding(
                    _NO_IMPORTS_LINE, entry.id,
                    "no `Imports:` line -- write one as the first line, "
                    "`Imports:` alone when it imports nothing",
                ))
            continue
        problems: list[str] = []
        for item in items:
            target = _parse(item.target)
            if target is None:
                continue  # a module path
            names = ", ".join(item.names)
            if target == entry.id:
                problems.append(f"imports {names} from itself")
            elif target.layer != _SPEC:
                problems.append(
                    f"{target} is not a spec entry -- Imports names the spec "
                    "entries whose code this one imports"
                )
            elif graph._get(target) is None:
                problems.append(f"{target} does not exist")
            elif _carried(graph, target) not in graph:
                live = _live_successor(graph, target)
                if not {target, live, _carried(graph, target)} & set(entry.depends_on):
                    problems.append(
                        f"{target} is superseded by {live} -- import {names} "
                        f"from {live}, and add {live} to depends_on"
                    )
            elif (carried := _carried(graph, target)) not in entry.depends_on:
                now = "" if carried == target else f" (carried to {carried})"
                problems.append(
                    f"imports {names} from {target}{now} but does not depend on "
                    f"it -- add {carried} to depends_on"
                )
        if problems:
            findings.append(_Finding(_BAD_IMPORT, entry.id, "; ".join(problems)))
    return findings


def _two_successors(graph: Graph) -> list[_Finding]:
    return [
        _Finding(
            _TWO_SUCCESSORS,
            old,
            f"{old} has two successors, {', '.join(map(str, new))} -- an entry "
            f"is superseded once. Supersede {_live_successor(graph, new[0])} "
            "instead, so the history "
            "stays one chain",
        )
        for old, new in graph._contested().items()
    ]


def _unlinked_mentions(graph: Graph) -> list[_Finding]:
    findings: list[_Finding] = []
    for entry in graph._entries():
        linked = {str(entry.id), *map(str, entry.derives_from), *map(str, entry.depends_on)}
        if entry.supersedes is not None:
            linked.add(str(entry.supersedes))
        named = _mentions(entry.body, entry.id.layer)
        loose = [i for i in named if i.startswith(_SPEC) and i not in linked]
        if loose:
            findings.append(_Finding(_UNLINKED_MENTION, entry.id,
                                     f"names {', '.join(loose)} in its body with no edge to "
                                     f"{'it' if len(loose) == 1 else 'them'}"))
    return findings


def _retired_mentions(graph: Graph) -> list[_Finding]:
    findings: list[_Finding] = []
    for entry in graph._entries():
        named = _mentions(entry.body, entry.id.layer)
        stale = []
        for cited in named:
            old = _parse(cited)
            if old is None:
                continue
            end = _live_successor(graph, old)
            if end != old:
                stale.append(f"{old} (now {end if end in graph else 'no live successor'})")
        if stale:
            findings.append(_Finding(_RETIRED_MENTION, entry.id, f"cites retired {', '.join(stale)} in its body"))
    return findings


# The public names of the modules the running unit's gates._stdlib_names reads. The five it imports by
# name that this package may not import (builtins, pathlib, subprocess, tempfile, shutil) are spelled
# out: the names they add to the others on the interpreter both units run on.
_STDLIB_MODULES = (
    typing, collections, collections.abc, dataclasses, enum, datetime, decimal, fractions, numbers, io,
    types, functools, itertools, contextlib, abc, uuid, logging, json, re, os, math, statistics,
    threading, asyncio, hashlib, argparse, sqlite3, csv, operator, random, string, time, warnings,
    traceback, inspect, copy, heapq, bisect, socket, struct, queue, weakref, tomllib,
)
_UNIMPORTED_NAMES = """
ABOVE_NORMAL_PRIORITY_CLASS ArithmeticError AssertionError AttributeError BELOW_NORMAL_PRIORITY_CLASS
BaseException BaseExceptionGroup BrokenPipeError BufferError BytesWarning COPY_BUFSIZE
CREATE_BREAKAWAY_FROM_JOB CREATE_DEFAULT_ERROR_MODE CREATE_NEW_CONSOLE CREATE_NEW_PROCESS_GROUP
CREATE_NO_WINDOW CalledProcessError ChildProcessError CompletedProcess ConnectionAbortedError
ConnectionError ConnectionRefusedError ConnectionResetError DETACHED_PROCESS DEVNULL
DeprecationWarning DirEntryInfo E2BIG EACCES EADDRINUSE EADDRNOTAVAIL EAFNOSUPPORT EALREADY EBADMSG
EBUSY ECANCELED ECHILD ECONNABORTED ECONNREFUSED ECONNRESET EDEADLK EDEADLOCK EDESTADDRREQ EDOM
EDQUOT EEXIST EFAULT EFBIG EHOSTDOWN EHOSTUNREACH EIDRM EILSEQ EINPROGRESS EINTR EINVAL EIO EISCONN
EISDIR ELOOP EMFILE EMLINK EMSGSIZE ENAMETOOLONG ENETDOWN ENETRESET ENETUNREACH ENFILE ENOBUFS
ENODATA ENODEV ENOENT ENOEXEC ENOLCK ENOLINK ENOMEM ENOMSG ENOPROTOOPT ENOSPC ENOSR ENOSTR ENOSYS
ENOTCONN ENOTDIR ENOTEMPTY ENOTRECOVERABLE ENOTSOCK ENOTSUP ENOTTY ENXIO EOFError EOPNOTSUPP
EOVERFLOW EOWNERDEAD EPERM EPFNOSUPPORT EPIPE EPROTO EPROTONOSUPPORT EPROTOTYPE ERANGE EREMOTE EROFS
ESHUTDOWN ESOCKTNOSUPPORT ESPIPE ESRCH ESTALE ETIME ETIMEDOUT ETOOMANYREFS ETXTBSY EUSERS EXDEV
Ellipsis EncodingWarning EnvironmentError Exception ExceptionGroup False FileExistsError
FileNotFoundError FloatingPointError FutureWarning GeneratorExit HIGH_PRIORITY_CLASS
IDLE_PRIORITY_CLASS IOError ImportError ImportWarning IndentationError IndexError InterruptedError
IsADirectoryError KeyError KeyboardInterrupt LookupError MemoryError ModuleNotFoundError
NORMAL_PRIORITY_CLASS NameError NamedTemporaryFile None NotADirectoryError NotImplemented
NotImplementedError OSError OverflowError PIPE Path PathInfo PendingDeprecationWarning
PermissionError Popen PosixPath ProcessLookupError PurePath PurePosixPath PureWindowsPath
PythonFinalizationError REALTIME_PRIORITY_CLASS ReadError RecursionError ReferenceError
RegistryError ResourceWarning RuntimeError RuntimeWarning STARTF_FORCEOFFFEEDBACK
STARTF_FORCEONFEEDBACK STARTF_USESHOWWINDOW STARTF_USESTDHANDLES STARTUPINFO STDOUT STD_ERROR_HANDLE
STD_INPUT_HANDLE STD_OUTPUT_HANDLE SW_HIDE S_ISBLK S_ISCHR S_ISDIR S_ISFIFO S_ISREG S_ISSOCK
SameFileError SpecialFileError SpooledTemporaryFile StopAsyncIteration StopIteration
SubprocessError SyntaxError SyntaxWarning SystemError SystemExit TabError TemporaryDirectory
TemporaryFile TimeoutExpired True TypeError UnboundLocalError UnicodeDecodeError UnicodeEncodeError
UnicodeError UnicodeTranslateError UnicodeWarning UserWarning ValueError WSABASEERR WSAEACCES
WSAEADDRINUSE WSAEADDRNOTAVAIL WSAEAFNOSUPPORT WSAEALREADY WSAEBADF WSAECONNABORTED WSAECONNREFUSED
WSAECONNRESET WSAEDESTADDRREQ WSAEDISCON WSAEDQUOT WSAEFAULT WSAEHOSTDOWN WSAEHOSTUNREACH
WSAEINPROGRESS WSAEINTR WSAEINVAL WSAEISCONN WSAELOOP WSAEMFILE WSAEMSGSIZE WSAENAMETOOLONG
WSAENETDOWN WSAENETRESET WSAENETUNREACH WSAENOBUFS WSAENOPROTOOPT WSAENOTCONN WSAENOTEMPTY
WSAENOTSOCK WSAEOPNOTSUPP WSAEPFNOSUPPORT WSAEPROCLIM WSAEPROTONOSUPPORT WSAEPROTOTYPE WSAEREMOTE
WSAESHUTDOWN WSAESOCKTNOSUPPORT WSAESTALE WSAETIMEDOUT WSAETOOMANYREFS WSAEUSERS WSAEWOULDBLOCK
WSANOTINITIALISED WSASYSNOTREADY WSAVERNOTSUPPORTED WindowsError WindowsPath ZeroDivisionError aiter
all anext any ascii bool breakpoint bytearray bytes callable check_call check_output chown chr
classmethod complex contextlib copy2 copy_info copyfile copyfile2 copyfileobj copymode copyright
copystat copytree credits delattr dict dir disk_usage divmod ensure_different_files
ensure_distinct_paths errorcode eval exec exit fcntl filter float fnmatch format frozenset
get_archive_formats get_unpack_formats getattr getoutput getstatusoutput gettempdir gettempdirb
gettempprefix gettempprefixb globals grp hasattr hash help hex id ignore_patterns input int
isinstance issubclass iter len license list list2cmdline locale locals magic_open make_archive map
max memoryview min mkdtemp mkstemp mktemp move msvcrt next nt ntpath object oct ord posix posixpath
print pwd quit range register_archive_format register_unpack_format repr reversed rmtree round set
setattr signal slice sorted staticmethod str sum super tempdir template tuple type unpack_archive
unregister_archive_format unregister_unpack_format vars which zip
"""
_STDLIB_NAMES = frozenset(
    {n for m in _STDLIB_MODULES for n in dir(m) if not n.startswith("_")} | set(_UNIMPORTED_NAMES.split())
)


def _specs(graph: Graph) -> list[_Entry]:
    return [e for e in graph._entries() if e.id.layer == _SPEC and isinstance(e.body, str)]


def _stems(entry: _Entry) -> set[str]:
    return {p.rsplit("/", 1)[-1].split(".")[0] for p in _spec_facts(entry.body).path_mentions}


def _undefined_names(graph: Graph) -> list[_Finding]:
    specs = _specs(graph)
    defined: set[str] = set()
    for entry in specs:
        defined |= _code(entry.body).local | _stems(entry)
    findings: list[_Finding] = []
    for entry in specs:
        facts = _code(entry.body)
        items = _strict_imports(entry) or ()
        imported: list[str] = []
        from_modules: set[str] = set()
        for item in items:
            if _parse(item.target) is None:
                from_modules.update(item.names)
            else:
                imported += item.names
        used = sorted(n for n in facts.references - from_modules if len(n) > 2)
        missing = [n for n in dict.fromkeys(imported + used) if n not in defined and n not in _STDLIB_NAMES]
        if missing:
            findings.append(_Finding(
                _UNDEFINED_NAME, entry.id,
                f"uses {', '.join(f'`{n}`' for n in missing)}, which no live spec "
                "entry defines in a code block -- define it in the entry that "
                "owns it (and depend on that entry), or correct the name",
            ))
    return findings


_EXTENSIONS = frozenset({"py", "json", "jsonl", "toml", "md", "npy", "npz", "txt", "yaml", "yml", "png", "csv", "cfg", "ini", "lock"})
_PLAIN_BASES = frozenset({"Protocol", "NamedTuple", "StrEnum", "Enum", "IntEnum", "TypedDict", "object"})


def _camel(name: str) -> str:
    return "".join(p[:1].upper() + p[1:] for p in name.split("_") if p)


def _unknown_members(graph: Graph) -> list[_Finding]:
    specs = _specs(graph)
    members: dict[str, set[str]] = {}
    bases: dict[str, set[str]] = {}
    owners: dict[str, list[str]] = {}
    for entry in specs:
        for name, base, ms in _code(entry.body).classes:
            members.setdefault(name, set()).update(ms)
            bases.setdefault(name, set()).update(base)
            owners.setdefault(name, []).append(str(entry.id))
    findings: list[_Finding] = []
    for entry in specs:
        facts = _code(entry.body)
        own = {c for c, _, _ in facts.classes}
        bad: list[str] = []
        for var, attr in facts.attributes:
            cls = var if var[:1].isupper() else _camel(var)
            if (
                var == "self" or attr.startswith("__") or attr in _EXTENSIONS
                or cls in own or cls not in members or not members[cls]
                or bases[cls] - _PLAIN_BASES or attr in members[cls]
            ):
                continue
            bad.append(f"`{cls}.{attr}` ({', '.join(owners[cls])} declares {cls})")
        if bad:
            findings.append(_Finding(
                _UNKNOWN_MEMBER, entry.id,
                f"reads {'; '.join(dict.fromkeys(bad))}, but no declaration of the "
                "class has that member -- add it to the producer (an issue against "
                "it), or read what the producer does declare",
            ))
    return findings


def _admission_gates(graph: Graph) -> list[_Finding]:
    findings = (
        _orphans(graph)
        + _bad_dependencies(graph)
        + _unserved(graph)
        + _untested(graph)
        + _imports(graph)
        + _two_successors(graph)
        + _unlinked_mentions(graph)
        + _retired_mentions(graph)
        + _undefined_names(graph)
        + _unknown_members(graph)
    )
    return sorted(findings, key=lambda f: (_sort_key(f.id), f.kind))


# -- the checks that need the manifest (the running unit's slice_gates module) ----------------------

_DEPENDENCY_CYCLE = "dependency_cycle"
_OVERLAPPING_MEMBERSHIP = "overlapping_membership"
_BAD_MODULE_IMPORT = "bad_module_import"
_SPLIT_OWNERSHIP = "split_ownership"
_UNDECLARED_PATH = "undeclared_path"
_NO_MODULE = "no_module"
_SWEEP_COLLISION = "sweep_collision"
_UNDECLARED_TEST_PATH = "undeclared_test_path"


@dataclasses.dataclass(frozen=True)
class _SliceFinding:
    kind: str
    slice: str
    detail: str


def _reaches(edges: dict[str, tuple[str, ...]], start: str) -> set[str]:
    seen: set[str] = set()
    pending = list(edges.get(start, ()))
    while pending:
        current = pending.pop()
        if current in seen:
            continue
        seen.add(current)
        pending.extend(edges.get(current, ()))
    return seen


def _cycles(edges: dict[str, tuple[str, ...]]) -> list[list[str]]:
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


def _cycle_path(edges: dict[str, tuple[str, ...]], members: list[str]) -> str:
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


def _code_roots(manifest: _Manifest) -> set[str]:
    def top(layer):
        return {p.split("/")[0] for p, ids in manifest.modules.items() if "/" in p and any(i.layer == layer for i in ids)}
    return top(_SPEC) - top(_TEST)


def _module_files(dotted: str) -> tuple[str, str]:
    base = dotted.replace(".", "/")
    return f"{base}.py", f"{base}/__init__.py"


def _module_gates(manifest: _Manifest, graph: Graph) -> list[_Finding]:
    findings: list[_Finding] = []
    roots = _code_roots(manifest)
    live = {i for ids in manifest.modules.values() for i in ids if i in graph}

    def slice_of(i: _Id) -> str | None:
        if i.layer == _TEST:
            parents = graph._parents(i)
            return manifest.slice_of(parents[0]) if parents else None
        return manifest.slice_of(i)

    for path, ids in sorted(manifest.modules.items()):
        owners: dict[str, list[_Id]] = {}
        for i in sorted(ids & live, key=_sort_key):
            name = slice_of(i)
            if name is not None:
                owners.setdefault(name, []).append(i)
        if len(owners) > 1:
            who = "; ".join(f"{', '.join(map(str, members))} ({name})" for name, members in sorted(owners.items()))
            for members in owners.values():
                for i in members:
                    findings.append(_Finding(
                        _SPLIT_OWNERSHIP, i,
                        f"{path} is implemented from {len(owners)} slices: {who}. "
                        "A file has one owning slice -- split it so each slice "
                        "declares its own module, or move the entries into one "
                        "slice",
                    ))

    for entry in graph._entries():
        if entry.id.layer != _SPEC:
            continue
        problems: list[str] = []
        for item in _strict_imports(entry) or ():
            if _parse(item.target) is not None or item.target.split(".")[0] not in roots:
                continue
            files = [f for f in _module_files(item.target) if f in manifest.modules]
            names = ", ".join(item.names)
            if not files:
                problems.append(
                    f"{item.target} is not a declared module -- nothing declares "
                    f"{' or '.join(_module_files(item.target))}. Name the entry "
                    f"instead (`S-NN {names}`), or declare the module"
                )
                continue
            implementers = {i for f in files for i in manifest.modules[f]}
            reachable = implementers | {_live_successor(graph, i) for i in implementers}
            needs = set(entry.depends_on) | {_live_successor(graph, d) for d in entry.depends_on}
            if entry.id not in reachable and not reachable & needs:
                problems.append(
                    f"imports {names} from {item.target}, which "
                    f"{', '.join(sorted(map(str, implementers), key=str))} "
                    "implement, but depends on none of them -- add the one "
                    "that defines these names to depends_on"
                )
        undeclared = [
            p for p in _spec_facts(entry.body if isinstance(entry.body, str) else "").path_mentions
            if "/" in p and not p.endswith("/") and p.split("/")[0] in roots
            and p not in manifest.modules and _asserted(entry.body, p)
        ]
        if undeclared:
            findings.append(_Finding(
                _UNDECLARED_PATH, entry.id,
                f"names {', '.join(undeclared)}, which no module declares -- "
                "declare it with the spec entry that writes it, or drop the path",
            ))
        if problems:
            findings.append(_Finding(_BAD_MODULE_IMPORT, entry.id, "; ".join(problems)))

    return sorted(findings, key=lambda f: (_sort_key(f.id), f.kind))


def _t_path_gaps(manifest: _Manifest, graph: Graph) -> dict[_Id, list[str]]:
    roots = {p.split("/")[0] for p in manifest.modules if "/" in p}
    out: dict[_Id, list[str]] = {}
    for entry in graph._entries():
        if entry.id.layer != _TEST:
            continue
        text = entry.body if isinstance(entry.body, str) else ""
        missing = [
            p for p in _test_facts(text).path_mentions
            if "/" in p and p.split("/")[0] in roots and _asserted(text, p)
            and not (any(m.startswith(p) for m in manifest.modules) if p.endswith("/") else p in manifest.modules)
        ]
        if missing:
            out[entry.id] = missing
    return out


def _undeclared_test_paths(manifest: _Manifest, graph: Graph) -> list[_Finding]:
    return [
        _Finding(
            _UNDECLARED_TEST_PATH, i,
            f"names {', '.join(paths)}, which no module declares -- the test "
            "unit's write set cannot create it. Declare it with the test entry "
            "that needs it, or drop the path",
        )
        for i, paths in _t_path_gaps(manifest, graph).items()
    ]


def _no_module(manifest: _Manifest, graph: Graph) -> list[_Finding]:
    implemented = {i for ids in manifest.modules.values() for i in ids}
    if not any(i.layer == _SPEC for i in implemented):
        return []
    return [
        _Finding(
            _NO_MODULE, entry.id,
            "no module implements it, so no work unit carries it -- declare the "
            "file its code goes in (declare_module), or say which entry's file "
            "it amends and declare that file for it too",
        )
        for entry in graph._entries()
        if entry.id.layer == _SPEC and entry.id not in implemented
    ]


def _uses(text: str, token: str) -> bool:
    left = r"(?<!\w)" if re.match(r"\w", token) else ""
    right = r"(?!\w)" if re.search(r"\w$", token) else ""
    return re.search(left + re.escape(token) + right, text) is not None


def _sweep_collisions(manifest: _Manifest, graph: Graph) -> list[_Finding]:
    specs = [e for e in graph._entries() if e.id.layer == _SPEC and isinstance(e.body, str)]
    owns: dict[_Id, list[str]] = {}
    for path, ids in sorted(manifest.modules.items()):
        for i in ids:
            owns.setdefault(i, []).append(path)
    hits: dict[_Id, list[str]] = {}
    for sweeper in specs:
        for scope, allowed, banned in _code(sweeper.body).sweeps:
            bannable = [t for t in banned if t.strip(".()") not in _STDLIB_NAMES]
            for other in specs:
                if other.id == sweeper.id:
                    continue
                paths = [p for p in owns.get(other.id, ()) if p.startswith(scope) and p not in allowed]
                if not paths:
                    continue
                facts = _code(other.body)
                used = [t for t in bannable if t not in facts.local and _uses(facts.code, t)]
                if not used:
                    continue
                tokens = ", ".join(f"`{t}`" for t in used)
                hits.setdefault(sweeper.id, []).append(
                    f"its sweep of {', '.join(scope)} bans {tokens}, which {other.id}'s "
                    f"code in {paths[0]} uses")
                hits.setdefault(other.id, []).append(
                    f"its code in {paths[0]} uses {tokens}, which {sweeper.id}'s sweep "
                    f"of {', '.join(scope)} bans")
    return [
        _Finding(
            _SWEEP_COLLISION, i,
            "; ".join(dict.fromkeys(why)) + " -- one of the two has to give: allow "
            "the file in the sweep, or change the code it requires",
        )
        for i, why in hits.items()
    ]


_NEGATED = re.compile(r"\b(?:no|not|never|without)\s+`?$", re.IGNORECASE)


def _asserted(text: str, path: str) -> bool:
    return any(
        not _NEGATED.search(text[max(0, m.start() - 16):m.start()])
        for m in re.finditer(re.escape(path), text)
    )


def _slice_gates(manifest: _Manifest, graph: Graph) -> list[_SliceFinding]:
    edges = manifest.dependency_graph(graph)
    findings: list[_SliceFinding] = []
    owners: dict[str, list[str]] = {}
    for name, held in sorted(manifest.slices.items()):
        for member in held:
            owners.setdefault(str(member), []).append(name)
    for shown, names in sorted(owners.items()):
        if len(names) > 1:
            findings.append(_SliceFinding(
                _OVERLAPPING_MEMBERSHIP,
                names[0],
                f"{shown} is a member of {', '.join(names)}. An entry "
                "belongs to exactly one slice -- slices define write "
                "ownership, and two owners is no owner",
            ))
    for group in _cycles(edges):
        findings.append(_SliceFinding(
            _DEPENDENCY_CYCLE,
            group[0],
            f"{_cycle_path(edges, group)} -- these slices need each other, so "
            "none of them can be derived first. The cut is wrong: pull the "
            "shared part out into a slice they both depend on",
        ))
    return sorted(findings, key=lambda f: (f.kind, f.slice))


# -- the gate report (the running unit's service._compute_gate_report) ------------------------------

_BLOCKING = (_ORPHAN, _BAD_DEPENDENCY, _STRANDED, _BAD_IMPORT, _BAD_MODULE_IMPORT, _UNDECLARED_PATH)
_COSMETIC = (_RETIRED_MENTION, _UNLINKED_MENTION)


def _finding_rows(findings: Sequence[_Finding]) -> list[dict]:
    return [{"kind": f.kind, "id": str(f.id), "detail": f.detail} for f in findings]


def _slice_rows(findings: Sequence[_SliceFinding]) -> list[dict]:
    return [{"kind": f.kind, "slice": f.slice, "detail": f.detail} for f in findings]


def slice_findings(view: GraphView) -> list[dict]:
    """The slice-structure findings [{kind, slice, detail}] of the running unit's slice gates."""
    return _slice_rows(_slice_gates(_manifest_of(view), Graph(view)))


def gate_report(view: GraphView) -> Mapping[str, object]:
    """The running unit's gate report (sound, complete, clean, findings, cosmetic, slice_findings)."""
    graph = Graph(view)
    manifest = _manifest_of(view)
    findings = sorted(
        _admission_gates(graph)
        + _module_gates(manifest, graph)
        + _no_module(manifest, graph)
        + _sweep_collisions(manifest, graph)
        + _undeclared_test_paths(manifest, graph),
        key=lambda f: (_sort_key(f.id), f.kind),
    )
    slice_level = _slice_gates(manifest, graph)
    cosmetic = [f for f in findings if f.kind in _COSMETIC]
    findings = [f for f in findings if f.kind not in _COSMETIC]
    return {
        "sound": not any(f.kind in _BLOCKING for f in findings) and not slice_level,
        "complete": not findings,
        "clean": not findings and not slice_level,
        "findings": _finding_rows(findings),
        "cosmetic": _finding_rows(cosmetic),
        "slice_findings": _slice_rows(slice_level),
    }


def gates_delta(before: Mapping[str, object], after: Mapping[str, object]) -> Mapping[str, object]:
    """submit_amendment's gates_delta: after's sound and complete, and the findings added and resolved."""

    def keyed(report: Mapping[str, object]) -> dict:
        rows = [*report["findings"], *report["slice_findings"]]  # type: ignore[misc]
        return {(r["kind"], r.get("id") or r.get("slice"), r["detail"]): r for r in rows}

    was, now = keyed(before), keyed(after)
    return {
        "sound": after["sound"],
        "complete": after["complete"],
        "added": [now[k] for k in now if k not in was],
        "resolved": [was[k] for k in was if k not in now],
    }


# -- live and retired identifiers (the running unit's cut and Ship reads) ---------------------------


def live_ids(view: GraphView, layer: str) -> tuple[str, ...]:
    """Every live entry's id at layer, in spine order: the list CUT_NO_MODULES names as unimplemented."""
    return tuple(str(e.id) for e in Graph(view)._entries() if e.id.layer == layer)


def retired_map(view: GraphView) -> Mapping[str, str]:
    """Every superseded id -> the live end of its supersession chain, in spine order; a chain that ends
    in no live entry (a dead end) is left out."""
    graph = Graph(view)
    out: dict[str, str] = {}
    for old in sorted(graph._superseded, key=_sort_key):
        end = _live_successor(graph, old)
        if end in graph:
            out[str(old)] = str(end)
    return out


# -- an amendment's facts (the running unit's service._submit_amendment) ----------------------------


def _staged(before: GraphView, after: GraphView) -> list[_Entry]:
    known = {e.id for e in _entries_of(before.entries)}
    return [e for e in _entries_of(after.entries) if e.id not in known]


def new_edge_findings(before: GraphView, after: GraphView) -> list[dict]:
    """The blocking findings [{kind, id, detail}] after introduces over before, less what its own
    supersessions strand, and a second successor of an id it supersedes; [] admits."""
    prospective = Graph(after)
    was = {(f.kind, str(f.id)) for f in _admission_gates(Graph(before)) if f.kind in _BLOCKING}
    staged = _staged(before, after)
    retired = {str(e.supersedes) for e in staged if e.supersedes is not None}
    blocking = []
    for finding in _admission_gates(prospective):
        if finding.kind not in _BLOCKING or (finding.kind, str(finding.id)) in was:
            continue
        reasons = finding.detail.split("; ")
        if not (reasons and all(any(f"{r} is superseded by" in reason for r in retired) for reason in reasons)):
            blocking.append(finding)
    claimed = {e.supersedes for e in staged if e.supersedes is not None}
    blocking += [f for f in _two_successors(prospective) if f.id in claimed]
    return _finding_rows(blocking)


def supersession_facts(before: GraphView, after: GraphView, created: Sequence[str]) -> Mapping[str, object]:
    """blast_radius, restate_or_keep, dependents_stranded and tests_of_dependents of submit_amendment's
    answer for the entries created, read as the running unit reads them."""
    wanted = {i for i in (_parse(str(c)) for c in created) if i is not None}
    staged = [e for e in _entries_of(after.entries) if e.id in wanted]
    prospective = Graph(after)
    successors = {e.supersedes: e for e in staged if e.supersedes is not None}
    # the edges as written: the graph carries a preserving supersession's edges, which would hide these
    still_live = sorted(
        (e for e in _entries_of(before.entries) if prospective._superseded_by(e.id) is None),
        key=lambda e: _sort_key(e.id),
    )
    return {
        "blast_radius": [str(i) for i in prospective._blast([e.supersedes for e in staged if e.supersedes is not None])],
        "restate_or_keep": [
            str(e.id) for e in still_live
            if e.id.layer == _TEST and any(p in successors for p in e.derives_from)
        ],
        "dependents_stranded": [
            str(e.id) for e in still_live
            if any(t in successors and not successors[t].preserves_interface for t in e.depends_on)
        ],
        "tests_of_dependents": _tests_of_dependents(prospective, [*successors, *(e.id for e in successors.values())]),
    }


# -- waves (the running unit's waves module) --------------------------------------------------------

_SAME_WAVE_EDGE = "same_wave_edge"


@dataclasses.dataclass(frozen=True)
class _Schedule:
    waves: tuple[tuple[str, ...], ...] = ()
    unschedulable: tuple[str, ...] = ()

    def wave_of(self) -> dict[str, int]:
        return {name: number for number, wave in enumerate(self.waves) for name in wave}

    @property
    def chain(self) -> bool:
        return len(self.waves) > 1 and all(len(w) == 1 for w in self.waves)


def _schedule_edges(edges: dict[str, tuple[str, ...]]) -> _Schedule:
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
    return _Schedule(
        waves=tuple(tuple(sorted(n for n, w in assigned.items() if w == number)) for number in range(depth + 1)),
        unschedulable=tuple(sorted(pending)),
    )


def _schedule(manifest: _Manifest, graph: Graph) -> _Schedule:
    return _schedule_edges(manifest.dependency_graph(graph))


def waves(view: GraphView) -> object:
    """The running unit's wave projection, as get_waves answers it after its 'project' field."""
    schedule = _schedule(_manifest_of(view), Graph(view))
    return {
        "waves": [{"wave": number, "slices": list(wave), "width": len(wave)} for number, wave in enumerate(schedule.waves)],
        "wave_of": schedule.wave_of(),
        "unschedulable": list(schedule.unschedulable),
        "chain": schedule.chain,
    }


def same_wave_edges(before: GraphView, created: Sequence[Mapping[str, object]], slice: str | None) -> list[dict]:
    """Each created entry depending on another slice that sat in the same wave as its own in before."""
    after = with_entries(before, created, slice)
    before_graph, graph = Graph(before), Graph(after)
    manifest = _manifest_of(after)
    wave = _schedule(_manifest_of(before), before_graph).wave_of()
    findings: list[_Finding] = []
    for entry in graph._entries():
        own = manifest.slice_of(entry.id)
        if entry.id in before_graph or own is None:
            continue
        shared = []
        for target in entry.depends_on:
            other = manifest.slice_of(target)
            if other not in (None, own) and other in wave and wave.get(own, 0) == wave[other]:
                shared.append(f"{target} ({other})")
        if shared:
            findings.append(_Finding(
                _SAME_WAVE_EDGE, entry.id,
                f"{own} depends on {', '.join(shared)}, and both slices were in wave "
                f"{wave.get(own, 0)} when it was written -- worked side by side, so "
                "check the entries it read were finished, and re-read them if not",
            ))
    return _finding_rows(findings)


GRAPH_NAMES: tuple[str, ...] = (
    'GraphView', 'view_of', 'with_entries', 'split_view', 'Graph', 'tests_of_dependents', 'supersession_facts',
    'repoint_modules', 'new_edge_findings', 'slice_findings', 'gate_report', 'gates_delta', 'live_ids', 'retired_map',
    'waves', 'same_wave_edges',
)
GRAPH_CALLERS: tuple[str, ...] = (
    'mu_spec.writes.amendments', 'mu_spec.writes.slices', 'mu_spec.reads.graph', 'mu_spec.reads.units',
    'mu_spec.rules.units',
)
