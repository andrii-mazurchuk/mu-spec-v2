"""The counts reads: stats_metrics for /stats and structure_metrics for /stats/structure (S-763).

Store-wide totals over what the store holds, computed as the running unit's unit_metrics and
unit_structure compute them. Nothing here reads the disk, a clock or the environment: whether a file
could be read is what the store recorded at start-up. A malformed stored file is refused with the
running unit's text and a vanished project with its 404; every other failure closes the connection.
Both exceptions are mu_spec.contract's own classes, so its answer catches exactly what is raised here.
Nothing here writes, and mu_spec.measure is never read.
"""

from __future__ import annotations

import re
from collections.abc import Mapping

from mu_spec.codec import ISSUE_ID_KEY, Inbox, IssueLog, ProjectRecord, RecordUnreadable
from mu_spec.contract import CountsRead, CountsRefused, CountsUnavailable
from mu_spec.order import names_sorted
from mu_spec.outside import Config, resolved_root
from mu_spec.registry import Runtime
from mu_spec.rules.graph import gate_report, live_ids, view_of, waves
from mu_spec.store import Store

LAYER_NAMES = {"I": "intent", "B": "behaviour", "A": "architecture", "S": "spec", "T": "test"}
LAYER_ORDER = ("I", "B", "A", "S", "T")   # topmost first, for corrections_by_layer
STATS_KEYS = ("projects", "entries", "entries_by_layer", "slices", "modules", "unimplemented_spec", "open_issues",
              "semantic_issues", "change_locality_mean", "corrections_by_layer", "store_root", "git_sha")
STRUCTURE_KEYS = ("projects", "projects_sound", "projects_complete", "max_wave_depth", "chain_projects")
VANISHED = {"error": "unknown project ''"}   # 404, the running unit's text, its empty quotes included
MEAN_PLACES = 2
PATH_HOLDERS_UNREAD = ("root", "state_dir", "prompts_dir", "directory")   # attribute names this module never accesses

_SPEC = "S"
_CORRECTION = "correction"
_OPEN = "open"
_SEMANTIC = "semantic"
# the fields the running unit's Message.from_json and Issue.from_json index rather than default,
# the id first: the last line under it is the current state
_MESSAGE_FIELDS = ("id", "type")
_ISSUE_FIELDS = (ISSUE_ID_KEY, "project", "target")
# the running unit's ProjectStore.load_all order: intent, tests, then each sliced layer's files by name
_FLAT_FILES = ("intent.jsonl", "tests.jsonl")
_LAYER_DIRS = ("behaviour", "architecture", "spec")
# the running unit's storage.parse_entries text for a line that is not JSON
_ENTRY_LINE_NOT_JSON = "line {n}: not valid JSON: {detail}"
# the running unit's identifiers.parse: either separator read, a known layer, a number from 1
_ID_PATTERN = re.compile(r"^([IBAST])[-·]([0-9]+)$")


def _identifier(raw: object) -> tuple[str, int] | None:
    """(layer, number) of the identifier str(raw) spells; None where the running unit's parse refuses."""
    match = _ID_PATTERN.match(str(raw).strip())
    if match is None or int(match.group(2)) < 1:
        return None
    return match.group(1), int(match.group(2))


def _entry_files(record: ProjectRecord) -> list[str]:
    order = [name for name in _FLAT_FILES if name in record.files]
    for layer_dir in _LAYER_DIRS:
        order += names_sorted(
            p for p in record.files if p.startswith(layer_dir + "/") and p.count("/") == 1 and p.endswith(".jsonl")
        )
    return order


def _check_lines(lines: object, text: str | None = None) -> None:
    """The first line whose doc is None refused 400 with the running unit's text for it."""
    for line in lines:  # type: ignore[attr-defined]
        if line.doc is None:
            error = line.detail if text is None else text.format(n=line.n, detail=line.detail)
            raise CountsRefused(400, {"error": error})


def _listed(store: Store) -> list[str]:
    if store.projects_unreadable():
        raise CountsUnavailable()
    return names_sorted(store.project_names())


def _records(store: Store, names: list[str]) -> list[tuple[str, ProjectRecord]]:
    """Every listed project's (name, record), in names_sorted order, refused or closed as the running
    unit does."""
    records = []
    for name in names:
        try:
            record = store.read(name)
        except RecordUnreadable as exc:
            raise CountsRefused(400, {"error": exc.reason}) from exc
        if record is None:
            raise CountsRefused(404, VANISHED)
        if isinstance(record, ProjectRecord):
            for relpath in _entry_files(record):
                _check_lines(record.files[relpath].lines, _ENTRY_LINE_NOT_JSON)
        records.append((name, record))
    return records


def _latest(lines: object, required: tuple[str, ...]) -> list[Mapping]:
    """The last line under each id, in first-seen order: the running unit's current states. A line
    missing a field the running unit's from_json requires fails as it does there."""
    latest: dict[object, Mapping] = {}
    for line in lines:  # type: ignore[attr-defined]
        for key in required:
            line.doc[key]
        latest[line.doc[required[0]]] = line.doc
    return list(latest.values())


def _produced(message: Mapping) -> list[tuple[str, int]]:
    """The identifiers a message's resolution produced, refs that are not identifiers ignored."""
    resolution = message.get("resolution") or {}
    found = (_identifier(raw) for raw in resolution.get("produced", []))
    return [i for i in found if i is not None]


def _locality_mean(view: object, messages: list[Mapping], project: str) -> float | None:
    owner: dict[tuple[str, int], str] = {}
    for name, members in view.slices.items():  # type: ignore[attr-defined]
        for member in members:
            identifier = _identifier(member)
            if identifier is not None:
                owner.setdefault(identifier, name)
    counts = []
    for message in messages:
        if message.get("project") != project:
            continue
        touched = {owner[i] for i in _produced(message) if i in owner}
        if touched:
            counts.append(len(touched))
    return round(sum(counts) / len(counts), MEAN_PLACES) if counts else None


def _corrections(messages: list[Mapping], project: str, into: dict[str, int]) -> None:
    for message in messages:
        if message.get("project") != project or message.get("type") != _CORRECTION:
            continue
        produced = _produced(message)
        if produced:
            topmost = min(produced, key=lambda i: LAYER_ORDER.index(i[0]))
            into[LAYER_NAMES[topmost[0]]] = into.get(LAYER_NAMES[topmost[0]], 0) + 1


def _stats(store: Store, config: Config) -> dict:
    # the running unit's order: the listing, the inbox, each project, then the issue log
    names = _listed(store)
    inbox: Inbox | None = store.read_inbox()
    _check_lines(inbox.lines if inbox is not None else ())
    messages = _latest(inbox.lines, _MESSAGE_FIELDS) if inbox is not None else []
    records = _records(store, names)
    issues: IssueLog | None = store.read_issues()
    _check_lines(issues.lines if issues is not None else ())
    states = _latest(issues.lines, _ISSUE_FIELDS) if issues is not None else []

    by_layer: dict[str, int] = {}
    slices = modules = unimplemented = 0
    locality: list[float] = []
    corrections: dict[str, int] = {}
    for name, record in records:
        view = view_of(record)
        for layer in LAYER_ORDER:
            n = len(live_ids(view, layer))
            if n:
                by_layer[LAYER_NAMES[layer]] = by_layer.get(LAYER_NAMES[layer], 0) + n
        slices += len(view.slices)
        modules += len(view.modules)
        implemented = {
            _identifier(i)
            for module in view.modules
            for i in module.get("implements") or ()  # type: ignore[attr-defined]
        }
        unimplemented += sum(1 for s in live_ids(view, _SPEC) if _identifier(s) not in implemented)
        mean = _locality_mean(view, messages, name)
        if mean is not None:
            locality.append(mean)
        _corrections(messages, name, corrections)

    return {
        "projects": len(records),
        "entries": sum(by_layer.values()),
        "entries_by_layer": {k: by_layer[k] for k in sorted(by_layer)},
        "slices": slices,
        "modules": modules,
        "unimplemented_spec": unimplemented,
        "open_issues": sum(1 for s in states if s.get("status", _OPEN) == _OPEN),
        "semantic_issues": sum(1 for s in states if s.get("kind") == _SEMANTIC),
        "change_locality_mean": round(sum(locality) / len(locality), MEAN_PLACES) if locality else None,
        "corrections_by_layer": {k: corrections[k] for k in sorted(corrections)},
        "store_root": resolved_root(config),   # resolved afresh on each call, as the running unit does
        "git_sha": config.git_sha,
    }


def _structure(store: Store) -> dict:
    records = _records(store, _listed(store))
    sound = complete = chains = 0
    depths: list[int] = []
    for _, record in records:
        view = view_of(record)
        report = gate_report(view)
        sound += 1 if report["sound"] else 0
        complete += 1 if report["complete"] else 0
        schedule = waves(view)
        depths.append(len(schedule["waves"]))  # type: ignore[index]
        chains += 1 if schedule["chain"] else 0  # type: ignore[index]
    return {
        "projects": len(records),
        "projects_sound": sound,
        "projects_complete": complete,
        "max_wave_depth": max(depths, default=0),
        "chain_projects": chains,
    }


def stats_metrics(store: Store, config: Config) -> dict:
    """The twelve /stats totals, keys exactly STATS_KEYS in order."""
    try:
        return _stats(store, config)
    except (CountsRefused, CountsUnavailable):
        raise
    except Exception as exc:  # any other failure closes the connection
        raise CountsUnavailable() from exc


def structure_metrics(store: Store) -> dict:
    """The five /stats/structure totals, keys exactly STRUCTURE_KEYS in order."""
    try:
        return _structure(store)
    except (CountsRefused, CountsUnavailable):
        raise
    except Exception as exc:  # any other failure closes the connection
        raise CountsUnavailable() from exc


def bind_counts(runtime: Runtime) -> CountsRead:
    return lambda: stats_metrics(runtime.store, runtime.config)


def bind_structure(runtime: Runtime) -> CountsRead:
    return lambda: structure_metrics(runtime.store)


__all__ = [
    "LAYER_NAMES", "LAYER_ORDER", "MEAN_PLACES", "PATH_HOLDERS_UNREAD", "STATS_KEYS", "STRUCTURE_KEYS", "VANISHED",
    "CountsRead", "CountsRefused", "CountsUnavailable",
    "bind_counts", "bind_structure", "stats_metrics", "structure_metrics",
]
