"""The one port of the running unit's amendment-preview contract check (S-653).

Read-only functions over a committed or candidate ProjectRecord: the shipped units the Ship log holds
standing or closed completed, their keying by the live unit keys, a unit's preview ticket and the
contract text of a ticket, and would_ship between a before and an after record. Each answers what the
running unit's preview of an amendment computes at 5556b7f (its emission standing and completed facts,
its contract inputs and contracts, its ticket rendering and contract_of) for the same stored state. Work
units come from mu_spec.rules.units and graph facts from mu_spec.rules.graph; nothing here computes a
work unit, a cut or a gate of its own. Nothing reads a clock, the environment or a file, nothing is
written, and nothing is raised by this module's own code. The Ship part keeps its own ticket_of,
render_ticket and contract_of; the names here never collide with them, and nothing under mu_spec.ship
is imported.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence

from mu_spec.codec import ProjectRecord
from mu_spec.order import names_sorted

# the graph engine's identifier and body readers, so an id is read here exactly as the graph engine
# reads it
from mu_spec.rules.graph import (
    _body_facts,
    _parse,
    _strip_provenance,
    gate_report,
    view_of,
)

# beside the public names, the work-unit engine's own Ship-log, key and ticket-text helpers, so the
# Ship log and a ticket's text are read here exactly as the work-unit engine reads them
from mu_spec.rules.units import (
    _BODY_LIMIT,
    _CITED,
    _DROP_ORDER,
    _FOLLOW_UP_ROOM,
    _LAST_LEVEL,
    _MACHINE_FENCE,
    _MACHINE_HEADING,
    _ROLLBACK,
    _anchor_of,
    _emission_issues,
    _is_test_key,
    _respell,
    _retired_all,
    _ship_docs,
    _text,
    _world,
    live_units,
    work_unit_answer,
)

_EDIT, _FOLLOW_UP = "edit", "follow_up"
_COMPLETED = "completed"

# -- the Ship log's standing, as the running unit's emit module reads it ------------------------------


def _repo(state: ProjectRecord) -> str | None:
    repo = state.doc.get("repo")
    return repo if isinstance(repo, str) else None


def _standing(state: ProjectRecord) -> tuple[dict[str, Mapping], frozenset[str]]:
    """(unit key -> issue, live on the project's repo across every Ship line, withdrawals subtracted by
    issue number and one key per issue; the keys among them settled closed completed). Nothing when the
    project has no Ship log, and nothing when a line cannot be read (the running unit's EmissionError)."""
    docs = _ship_docs(state)
    if not docs:
        return {}, frozenset()
    repo = _repo(state) or ""
    try:
        emissions: list[dict[str, Mapping]] = []
        closed: set[int] = set()
        for raw in docs:
            if raw.get("kind") == _ROLLBACK:
                int(raw["seq"])
                float(raw["at"])
                int(raw["cut_seq"])
                rolled = str(raw["repo"])
                tuple(int(u) for u in raw.get("undone") or ())
                numbers = [int(v) for v in (raw.get("closed") or {}).values()]
                tuple(raw.get("failed") or ())
                if rolled == repo:
                    closed.update(numbers)
            else:
                issues = _emission_issues(raw)
                for pair in raw.get("wired") or ():
                    pair.partition("<-")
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
        known = {key: issue for key, issue in known.items()
                 if issue.get("number") is None or int(issue["number"]) not in closed}
        done = frozenset(key for key, issue in known.items()
                         if (issue.get("settled") or {}).get("state_reason") == _COMPLETED)
    except (KeyError, TypeError, ValueError, AttributeError):
        return {}, frozenset()
    return known, done


# -- a ticket, as the running unit's render module renders it -------------------------------------------

_MAX_TITLE = 120
_LABEL_NAMESPACE = "mu-spec"
_IMPLEMENTATION, _TEST = "implementation", "test"
_TICKET_FIELDS = ("key", "title", "body", "labels", "blocked_by", "fingerprint", "cites", "rewritten")


def _title(name: str, write_set: list[str]) -> str:
    if not write_set:
        return name
    head = f"{name} — {write_set[0]}"
    if len(write_set) == 1:
        return head if len(head) <= _MAX_TITLE else head[: _MAX_TITLE - 1] + "…"
    joined = f"{name} — {', '.join(write_set)}"
    if len(joined) <= _MAX_TITLE:
        return joined
    return f"{head} (+{len(write_set) - 1} more)"


def _labels(unit: Mapping) -> tuple[str, ...]:
    kind = _TEST if _is_test_key(unit["key"]) else _IMPLEMENTATION
    labels = [f"{_LABEL_NAMESPACE}:{unit['anchor']}", f"kind:{kind}"]
    labels += [f"slice:{name}" for name in unit.get("slices", [])]
    return tuple(labels)


def _merge_only(payload: Mapping) -> list[str]:
    follows = set(payload.get("follows") or ())
    return [k for k in payload.get("merge_after") or () if k not in follows]


def _blocked_by(payload: Mapping) -> list[str]:
    return list(payload.get("follows") or ()) + _merge_only(payload)


def _machine(payload: Mapping, unit: Mapping, write_set: list[str], repo: str | None,
             context_ids: list[str]) -> dict:
    scope = {path: [other.get("id") for other in others]
             for path, others in (payload.get("file_scope") or {}).items() if others}
    merge = _merge_only(payload)
    block: dict[str, object] = {
        "key": unit["key"],
        "anchor": unit.get("anchor"),
        "project": payload.get("project"),
        "kind": _TEST if _is_test_key(unit["key"]) else _IMPLEMENTATION,
        "repo": repo,
        "cut_seq": None,
        "batch": None,
        "slices": list(unit.get("slices") or ()),
        "write_set": write_set,
        "blocked_by": _blocked_by(payload),
        "blocked_by_was": {k: list(v) for k, v in (payload.get("follows_was") or {}).items()},
        "mutex": list(payload.get("overlap") or ()),
        "file_scope": scope,
        "context_ids": list(context_ids),
    }
    if merge:
        block["order"] = {key: "merge" for key in merge}
    return block


def _render(payload: Mapping, repo: str | None, existing: frozenset[str],
            retired: Mapping[str, str | None], level: int, strict: bool) -> dict:
    """The ticket at one level of the running unit's degradation; ValueError where its renderer raises
    one (an unissued payload, no unit, and, when strict, a malformed cited identifier, which otherwise
    stays as written)."""
    inline = level == 0
    dropped = {name for name, _ in _DROP_ORDER[:max(0, level - 2)]}
    omitted = [heading for name, heading in _DROP_ORDER if name in dropped and payload.get(name)]
    payload = {k: v for k, v in payload.items() if k not in dropped or k == "file_scope"}
    if not payload.get("issued"):
        raise ValueError("this work unit was not issued, so there is nothing to render: "
                         + str(payload.get("reason", "no reason given")))
    unit = payload.get("unit")
    if not unit or not unit.get("key"):
        raise ValueError("a work unit payload must carry its `unit`")

    write_set = list(payload.get("write_set") or ())
    out: list[str] = []
    cites: dict[tuple[str, str], None] = {}
    rewritten: dict[tuple[str, str, str], None] = {}

    key = unit["key"]
    anchor = _anchor_of(str(unit.get("anchor") or ""))
    name = key
    if anchor and _anchor_of(key) != anchor:
        name = f"{anchor}{key[len(_anchor_of(key)):]} (rev of {key})"
        chain = list(payload.get("lineage") or ()) or [_anchor_of(key), anchor]
        out.append(f"> Unit `{key}`, live entry `{anchor}`. Lineage: " + " → ".join(f"`{i}`" for i in chain) + ".")

    def cite(entry: Mapping, text: str) -> str:
        own = str(entry.get("id"))
        for found in _body_facts(f"{own} {text}", "").id_mentions:
            cites[(found, own)] = None

        def swap(match: re.Match) -> str:
            parsed = _parse(match.group(0))
            if parsed is None:
                if strict:
                    raise ValueError(f"malformed identifier: {match.group(0)!r}")
                return match.group(0)
            old = str(parsed)
            new = retired.get(old)
            if not new:
                return match.group(0)
            rewritten[(old, new, own)] = None
            return f"{new} (was {old})"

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

    if _blocked_by(payload):
        out.append("## Blocked by")
        out.append("\n".join([f"- `{k}`" for k in payload.get("follows") or ()]
                             + [f"- `{k}` — merge order: it merges first so main stays "
                                "green; not a dependency" for k in _merge_only(payload)]))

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
    machine = _machine(payload, unit, write_set, repo, context_ids)
    title = _title(name, write_set)
    labels = _labels(unit)
    stable = {k: v for k, v in machine.items() if k not in ("cut_seq", "batch")}
    fingerprint = hashlib.sha256(json.dumps(
        [title, out, stable, sorted(labels)], ensure_ascii=False, sort_keys=True,
    ).encode("utf-8")).hexdigest()
    out.append(_MACHINE_FENCE + "\n" + json.dumps(machine, indent=2, ensure_ascii=False) + "\n```")

    return dict(zip(_TICKET_FIELDS, (
        unit["key"],
        title,
        "\n\n".join(part for part in out if str(part).strip()),
        labels,
        tuple(_blocked_by(payload)),
        fingerprint,
        tuple(cites),
        tuple(rewritten),
    )))


# -- a ticket's contract, as the running unit's emit module reads it -----------------------------------

_CONTRACT_PREFIX = "5:"
_IDENT = re.compile(r"\b[IBAST][·\-]\d+(?:-T)?\b")
_WAS = re.compile(rf"({_IDENT.pattern}) \(was {_IDENT.pattern}\)")
_ENTRY_HEAD = re.compile(r"^### ([IBAST][\-·]\d+) — ", re.MULTILINE)
_AFTER_CONTRACT = "\n## Files you may write"
_WRITE_PATH = re.compile(r"^- `([^`]+)`$", re.MULTILINE)


def _digest(section: str) -> str:
    section = _WAS.sub(r"\1", section)
    return hashlib.sha256(" ".join(_IDENT.sub("#", section).split()).encode()).hexdigest()


def _entry_digests(body: str) -> list[str]:
    """What precedes the contract's first entry, then each entry's masked digest, sorted."""
    text = (body or "").replace("\r\n", "\n")
    _, found, rest = text.partition("## Contract")
    section = _strip_provenance(rest.split(_AFTER_CONTRACT, 1)[0]) if found else ""
    parts = _ENTRY_HEAD.split(section)
    return [_digest(parts[0])] + sorted(_digest(parts[i + 1]) for i in range(1, len(parts) - 1, 2))


def _write_paths(body: str) -> list[str]:
    text = (body or "").replace("\r\n", "\n")
    _, found, rest = text.partition(_AFTER_CONTRACT)
    return sorted(_WRITE_PATH.findall(rest.split("\n## ", 1)[0])) if found else []


# -- the preview's contracts --------------------------------------------------------------------------


def _sound(state: ProjectRecord) -> bool:
    return bool(gate_report(view_of(state))["sound"])


def _ticket(answer: Mapping, repo: str | None, done: frozenset[str], retired: Mapping[str, str | None],
            strict: bool) -> dict:
    """The ticket at the first level whose body fits, as the running unit renders it."""
    level = 0
    while True:
        ticket = _render(answer, repo, done, retired, level, strict)
        if len(ticket["body"]) <= _BODY_LIMIT - _FOLLOW_UP_ROOM or level == _LAST_LEVEL:
            return ticket
        level += 1


def _contracts_of(state: ProjectRecord, keys: Sequence[str], strict: bool) -> dict[str, str]:
    """Each of keys -> its contract on a sound state, in keys' order; a key with no work-unit answer or
    no ticket is left out. Strict, a key whose ticket cites a malformed identifier is left out too, as
    the running unit's preview leaves out a unit its renderer refuses."""
    retired = _retired_all(_world(state))
    _, done = _standing(state)
    repo = _repo(state)
    out: dict[str, str] = {}
    for key in keys:
        try:
            ticket = _ticket(work_unit_answer(state, None, key), repo, done, retired, strict)
        except (ValueError, KeyError):
            continue
        out[key] = preview_contract(ticket)
    return out


# -- the public functions -----------------------------------------------------------------------------


def shipped_units(state: ProjectRecord) -> tuple[Mapping[str, object], ...]:
    """Every unit whose shipped issue stands on the project's repo, {key, number, ship}, ship 'follow_up'
    when it was closed completed and 'edit' otherwise, in the Ship log's order; () when there is no Ship
    log, nothing stands or the log cannot be read."""
    known, done = _standing(state)
    return tuple({"key": key, "number": issue.get("number"), "ship": _FOLLOW_UP if key in done else _EDIT}
                 for key, issue in known.items())


def keyed_by_lineage(state: ProjectRecord, shipped: Sequence[Mapping[str, object]]) -> Mapping[str, Mapping[str, object]]:
    """Each shipped unit under the live unit key it stands for, in shipped's order: a unit key is its
    lineage root, so a shipped unit's stored key is the live key its lineage leads to; one no live unit
    holds is left out, as the running unit compares by key."""
    live = {str(u["key"]) for u in live_units(state)}
    return {str(item["key"]): item for item in shipped if str(item["key"]) in live}


def preview_ticket(state: ProjectRecord, answer: Mapping[str, object]) -> Mapping[str, object]:
    """The ticket answer renders into for the preview, {key, title, body, labels, blocked_by,
    fingerprint, cites, rewritten}: the project's repo, no cut or press, the units closed completed and
    every superseded id's live end; the first level whose body fits, as the running unit renders it. A
    malformed cited identifier, where the running unit's renderer gives up on the whole ticket, stays as
    written, so every live unit has a ticket; ValueError for an answer that was not issued."""
    _, done = _standing(state)
    return _ticket(answer, _repo(state), done, _retired_all(_world(state)), strict=False)


def preview_contract(ticket: Mapping[str, object]) -> str:
    """The fingerprint of what ticket asks to be built: its contract's entries as a set, provenance out,
    identifiers masked and whitespace collapsed, then its sorted write paths."""
    body = str(ticket.get("body") or "")
    return _CONTRACT_PREFIX + hashlib.sha256(
        "\n".join(_entry_digests(body) + _write_paths(body)).encode()).hexdigest()


def contracts(state: ProjectRecord) -> Mapping[str, str] | None:
    """Live unit key -> its preview contract, for every live unit, in the projection's order; None when
    the graph is unsound."""
    if not _sound(state):
        return None
    return _contracts_of(state, [str(u["key"]) for u in live_units(state)], strict=False)


def would_ship(before: ProjectRecord, after: ProjectRecord) -> list[dict] | None:
    """{key, number, ship} per shipped unit of before whose contract after differs from its contract
    before, in key order; [] when nothing of before has shipped, sound or not, no contract computed;
    otherwise None when either graph is unsound, as the running unit's preview answers."""
    shipped = shipped_units(before)
    if not shipped:
        return []
    if not _sound(after) or not _sound(before):
        return None
    keyed = keyed_by_lineage(before, shipped)
    if not keyed:
        return []
    keys = list(keyed)
    was, now = _contracts_of(before, keys, strict=True), _contracts_of(after, keys, strict=True)
    return [
        {"key": key, "number": keyed[key]["number"], "ship": keyed[key]["ship"]}
        for key in names_sorted(was)
        if key in now and now[key] != was[key]
    ]


SHIP_KINDS: tuple[str, ...] = (_EDIT, _FOLLOW_UP)
WOULD_SHIP_FIELDS: tuple[str, ...] = ('key', 'number', 'ship')
SHIP_PART_NAMES: tuple[str, ...] = ('ticket_of', 'render_ticket', 'contract_of')

CONTRACTS_NAMES: tuple[str, ...] = (
    'shipped_units', 'keyed_by_lineage', 'preview_ticket', 'preview_contract', 'contracts', 'would_ship',
)
CONTRACTS_CALLERS: tuple[str, ...] = ('mu_spec.writes.amendments',)
