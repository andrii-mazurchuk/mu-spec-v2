"""The ticket a work unit's issue carries, rendered as the running unit renders it.

A pure function of seven inputs: the unit's get_work_unit answer, the repo, the cut's seq, the
project's extra labels, the Ship number, the unit keys closed as completed and the retired-id map.
No clock, no store, no GitHub. The title, labels, body, machine block and fingerprint equal the
running unit's for the same stored state, so fingerprints recorded today keep matching after the
swap. A body over BODY_LIMIT renders again one level higher, up to MAX_LEVEL: level 1 lists the
other contracts a file serves by title, level 2 lists each once, and from level 3 one DROP_ORDER
section goes per level. contract_of is the '5:' digest of a body's contract section, applied alike
to a body rendered here and to an issue's body as GitHub returns it.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

BODY_LIMIT = 64512          # 65536 - 1024: a body longer than this renders again one level higher
MAX_LEVEL = 7               # levels run 0..MAX_LEVEL
DROP_ORDER = ("tests_pending", "read_set", "justification", "tests", "file_scope")   # dropped from level 3, one more per level; 5
TITLE_LIMIT = 120
TEST_SUFFIX = "-T"
DASH = " — "           # ' — '
ARROW = " → "          # ' → ', between lineage ids
ELLIPSIS = "…"
PART_JOIN = "\n\n"
LIST_JOIN = "\n"
NOT_ISSUED = "this work unit was not issued, so there is nothing to render: {reason}"
NO_REASON = "no reason given"
NO_UNIT = "a work unit payload must carry its `unit`"
LINEAGE_LINE = "> Unit `{key}`, live entry `{anchor}`. Lineage: {chain}."   # chain: '`a`' items joined by ARROW
CONTRACT_HEADING = "## Contract"
ENTRY_HEADING = "### {id} — {title}"
WHY_LINE = "*Why this case:* {purpose}"
FILES_HEADING = "## Files you may write"
PATH_LINE = "- `{path}`"
NO_FILES = "*Nothing is declared yet.* No module claims this contract, so there is no write set -- declare one before building."
RULE_LINE = "> {rule}"
BLOCKED_HEADING = "## Blocked by"
KEY_LINE = "- `{key}`"
MERGE_LINE = "- `{key}` — merge order: it merges first so main stays green; not a dependency"
MUTEX_HEADING = "## Must not run at the same time as"
MUTEX_NOTE = "These units write files this one writes. This is **not** an order: neither waits for the other, and nothing here says which goes first. They must simply not be in progress together."
SCOPE_HEADING = "## Other contracts these files must also serve"
SCOPE_NOTE = "A unit is one contract; a file is not. Whichever unit reaches a file while it is still empty decides its shape for all of them, so design for these too."
SCOPE_TITLES_ONLY = " Listed by title only to fit the tracker: read each in full with mu-spec `get_entry`."   # appended to SCOPE_NOTE from level 2
SCOPE_PATH = "**`{path}`**"
SCOPE_ENTRY = "#### {id} — {title}"
TITLE_LINE = "- `{id}` — {title}"
SCOPE_LINE = "- `{id}` — {title} — `{path}`"   # level 2 to 6, then MORE when the entry is under more paths
MORE = " (+{n} more)"
WHY_HEADING = "## Why this exists"
WHY_NOTE = "The derivation chain above this contract, nearest last. One chain: every entry in a unit shares an anchor and so an ancestry."
READ_HEADING = "## Read-only context"
READ_NOTE = "Contracts this one depends on, owned by other units. Read them; do not change them."
TESTS_HEADING = "## Scenarios that judge this"
TESTS_NOTE = "These exist as files and are expected to pass when you are done."
PENDING_HEADING = "## Specified but not yet implemented"
PENDING_NOTE = "Written as scenarios, not yet built, and **not** expected to pass. They order nothing."
OMITTED_LINE = "*Omitted to fit the tracker:* {headings}. Read them with mu-spec `get_work_unit`."   # headings joined by ', '
MACHINE_HEADING = "## Machine-readable"
MACHINE_NOTE = "The same facts as above, for a consumer that should not parse prose. A heading can be reworded; these field names are a contract."
FENCE = "```json\n{json}\n```"   # json = json.dumps(machine, indent=2, ensure_ascii=False)
MACHINE_FIELDS = ("key", "anchor", "project", "kind", "repo", "cut_seq", "batch", "slices", "write_set",
                  "blocked_by", "blocked_by_was", "mutex", "file_scope", "context_ids")   # in this order, then ORDER_FIELD only when there are merge-only blockers; 14
ORDER_FIELD = "order"       # {key: 'merge'} per merge-only blocker
FINGERPRINT_EXCLUDES = ("cut_seq", "batch")   # left out of 'stable'; 2
FINGERPRINT_LEN = 64
KEY_LABEL_PREFIX = "mu-spec:"
KIND_LABELS = ("kind:implementation", "kind:test")
SLICE_LABEL = "slice:{name}"
CONTRACT_PREFIX = "5:"
WAS_FORM = "{new} (was {old})"

# The running unit's patterns, copied: its layers are I, B, A, S and T, its separator '-', and the
# legacy separator '·' is still read. A different mask would move every stored digest.
_LAYERS = "IBAST"
_SEPARATOR = "-"
_LEGACY_SEPARATOR = "·"
_SEPARATOR_CLASS = "[" + re.escape(_SEPARATOR + _LEGACY_SEPARATOR) + "]"
ID_PATTERN = re.compile(rf"\b[{_LAYERS}]{_SEPARATOR_CLASS}\d+(?:{re.escape(TEST_SUFFIX)})?\b")
PROVENANCE_LINE = re.compile(
    r"\n*^[ \t]*([*_]?)\((?:Supersedes\b|Raised as iss-\d+)[^\n]*\)\1[ \t]*$", re.MULTILINE
)
LEGACY_ID = re.compile(rf"([A-Z]){re.escape(_LEGACY_SEPARATOR)}([0-9])")

# A cited id as prose writes it, either spelling; one written 'was X' and the front of a '-T' key
# are names, never citations.
_MENTION = re.compile(rf"(?<![A-Za-z0-9])[{_LAYERS}]{_SEPARATOR_CLASS}[0-9]+(?![0-9])")
_CITED = re.compile(rf"(?<!was ){_MENTION.pattern}(?!{re.escape(TEST_SUFFIX)}\b)")
_CANONICAL = re.compile(rf"^([A-Z]){_SEPARATOR_CLASS}([0-9]+)$")
_PAD = 2

# contract_of's reading of a body: a rewritten citation reads as its new id, entries split at their
# headings, the write set read up to the next section.
_WAS = re.compile(rf"({ID_PATTERN.pattern}) \(was {ID_PATTERN.pattern}\)")
_ENTRY_HEAD = re.compile(rf"^### ([{_LAYERS}]{_SEPARATOR_CLASS}\d+) — ", re.MULTILINE)
_AFTER_CONTRACT = "\n" + FILES_HEADING
_WRITE_PATH = re.compile(r"^- `([^`]+)`$", re.MULTILINE)


class RenderRefused(Exception):
    def __init__(self, text: str) -> None:
        super().__init__(text)
        self.text = text      # NOT_ISSUED filled, or NO_UNIT


@dataclass(frozen=True)
class Ticket:
    title: str
    labels: tuple[str, ...]
    body: str                 # the non-blank parts and the fence, joined by PART_JOIN
    machine: dict             # MACHINE_FIELDS in order, ORDER_FIELD last when present
    fingerprint: str          # FINGERPRINT_LEN lower-case hex
    level: int                # the level whose body is kept
    omitted: tuple[str, ...]  # the headings named in OMITTED_LINE, () when none


def key_anchor(key: str) -> str:
    """The key without a trailing TEST_SUFFIX."""
    return key.removesuffix(TEST_SUFFIX)


def _is_test(key: str) -> bool:
    return key.endswith(TEST_SUFFIX)


def respell(text: str) -> str:
    """Every LEGACY_ID match outside ``` fences in today's separator."""
    pieces = text.split("```")
    return "```".join(
        piece if index % 2 else LEGACY_ID.sub(lambda m: m[1] + _SEPARATOR + m[2], piece)
        for index, piece in enumerate(pieces)
    )


def _canonical(text: str) -> str | None:
    match = _CANONICAL.match(text.strip())
    if match is None or int(match.group(2)) < 1:
        return None
    return f"{match.group(1)}{_SEPARATOR}{int(match.group(2)):0{_PAD}d}"


def rewrite_citations(text: str, retired: Mapping[str, str] | None) -> str:
    """Each retired id with a live successor as WAS_FORM; retired None changes nothing."""
    if not retired:
        return text

    def swap(match: re.Match) -> str:
        written = match.group(0)
        if retired.get(written):
            return WAS_FORM.format(new=retired[written], old=written)
        old = _canonical(written)
        new = retired.get(old) if old else None
        return WAS_FORM.format(new=new, old=old) if new else written

    return _CITED.sub(swap, text)


def _strip_provenance(body: str) -> str:
    out = PROVENANCE_LINE.sub("", body)
    return out.lstrip("\n") if out != body else body


def entry_text(body: str, retired: Mapping[str, str] | None) -> str:
    """A stored body as a ticket shows it: provenance lines out, legacy ids re-spelled, citations
    rewritten."""
    body = body if isinstance(body, str) else ""
    return rewrite_citations(respell(_strip_provenance(body)), retired)


def _name(unit: Mapping) -> str:
    key = unit["key"]
    anchor = key_anchor(str(unit.get("anchor") or ""))
    if anchor and key_anchor(key) != anchor:
        return f"{anchor}{key[len(key_anchor(key)):]} (rev of {key})"
    return key


def _title(name: str, write_set: Sequence[str]) -> str:
    if not write_set:
        return name
    head = name + DASH + write_set[0]
    if len(write_set) == 1:
        return head if len(head) <= TITLE_LIMIT else head[: TITLE_LIMIT - 1] + ELLIPSIS
    joined = name + DASH + ", ".join(write_set)
    if len(joined) <= TITLE_LIMIT:
        return joined
    return head + MORE.format(n=len(write_set) - 1)


def title_of(payload: Mapping) -> str:
    return _title(_name(payload.get("unit") or {}), list(payload.get("write_set") or ()))


def labels_of(payload: Mapping, extra_labels: Sequence[str]) -> tuple[str, ...]:
    unit = payload.get("unit") or {}
    labels = [KEY_LABEL_PREFIX + str(unit.get("anchor")),
              KIND_LABELS[1] if _is_test(unit["key"]) else KIND_LABELS[0]]
    labels += [SLICE_LABEL.format(name=name) for name in unit.get("slices") or ()]
    return tuple(labels) + tuple(extra_labels)


def fingerprint_of(title: str, out: Sequence[str], stable: Mapping, labels: Sequence[str]) -> str:
    return hashlib.sha256(json.dumps(
        [title, out, stable, sorted(labels)], ensure_ascii=False, sort_keys=True,
    ).encode("utf-8")).hexdigest()


def _merge_only(payload: Mapping) -> list[str]:
    follows = set(payload.get("follows") or ())
    return [k for k in payload.get("merge_after") or () if k not in follows]


def _blocked_by(payload: Mapping) -> list[str]:
    return list(payload.get("follows") or ()) + _merge_only(payload)


def render_ticket(payload: Mapping, project: str, repo: str, cut_seq: int, extra_labels: Sequence[str],
                  batch: int, completed: frozenset[str], retired: Mapping[str, str] | None) -> Ticket:
    if not payload.get("issued"):
        raise RenderRefused(NOT_ISSUED.format(reason=payload.get("reason") or NO_REASON))
    unit = payload.get("unit")
    if not unit or not unit.get("key"):
        raise RenderRefused(NO_UNIT)
    level = 0
    while True:
        ticket = _render(payload, project, repo, cut_seq, extra_labels, batch, completed, retired, level)
        if len(ticket.body) <= BODY_LIMIT or level == MAX_LEVEL:
            return ticket
        level += 1


def _render(payload, project, repo, cut_seq, extra_labels, batch, completed, retired, level) -> Ticket:
    headings = dict(zip(DROP_ORDER, (PENDING_HEADING, READ_HEADING, WHY_HEADING, TESTS_HEADING,
                                     SCOPE_HEADING)))
    dropped = set(DROP_ORDER[:max(0, level - 2)])
    omitted = tuple(headings[field].removeprefix("## ") for field in DROP_ORDER
                    if field in dropped and payload.get(field))
    unit = payload["unit"]
    key = unit["key"]
    write_set = list(payload.get("write_set") or ())
    out: list[str] = []

    anchor = key_anchor(str(unit.get("anchor") or ""))
    if anchor and key_anchor(key) != anchor:
        chain = list(payload.get("lineage") or ()) or [key_anchor(key), anchor]
        out.append(LINEAGE_LINE.format(key=key, anchor=anchor, chain=ARROW.join(f"`{i}`" for i in chain)))

    def line(entry: Mapping) -> str:
        return TITLE_LINE.format(id=entry.get("id"),
                                 title=rewrite_citations(respell(entry.get("title", "")), retired))

    out.append(CONTRACT_HEADING)
    for entry in payload.get("entries") or ():
        out.append(ENTRY_HEADING.format(id=entry.get("id"),
                                        title=rewrite_citations(entry.get("title", ""), retired)))
        if entry.get("purpose"):
            out.append(WHY_LINE.format(purpose=rewrite_citations(entry["purpose"], retired)))
        if entry.get("body"):
            out.append(entry_text(entry["body"], retired))

    out.append(FILES_HEADING)
    out.append(LIST_JOIN.join(PATH_LINE.format(path=path) for path in write_set) if write_set else NO_FILES)
    rule = (payload.get("audit") or {}).get("rule")
    if rule:
        out.append(RULE_LINE.format(rule=rule))

    if _blocked_by(payload):
        out.append(BLOCKED_HEADING)
        out.append(LIST_JOIN.join([KEY_LINE.format(key=k) for k in payload.get("follows") or ()]
                                  + [MERGE_LINE.format(key=k) for k in _merge_only(payload)]))

    if payload.get("overlap"):
        out.append(MUTEX_HEADING)
        out.append(MUTEX_NOTE)
        out.append(LIST_JOIN.join(KEY_LINE.format(key=k) for k in payload["overlap"]))

    scope = {path: others for path, others in (payload.get("file_scope") or {}).items() if others}
    context_ids: list[str] = []
    if scope and level >= 2:
        # One line per contract, under its first path.
        where: dict[str, list[str]] = {}
        first: dict[str, Mapping] = {}
        on_main: dict[str, bool] = {}
        for path, others in scope.items():
            exists = any(o.get("unit") in completed for o in others)
            for other in others:
                where.setdefault(other.get("id"), []).append(path)
                first.setdefault(other.get("id"), other)
                on_main[other.get("id")] = on_main.get(other.get("id"), True) and exists
        context_ids = [i for i in where if not on_main[i]]
        if "file_scope" not in dropped:
            out.append(SCOPE_HEADING)
            out.append(SCOPE_NOTE + SCOPE_TITLES_ONLY)
            out.append(LIST_JOIN.join(
                SCOPE_LINE.format(id=i, title=rewrite_citations(respell(first[i].get("title", "")), retired),
                                  path=paths[0])
                + (MORE.format(n=len(paths) - 1) if len(paths) > 1 else "")
                for i, paths in where.items()))
    elif scope:
        out.append(SCOPE_HEADING)
        out.append(SCOPE_NOTE)
        written: set = set()
        for path, others in scope.items():
            out.append(SCOPE_PATH.format(path=path))
            exists = any(o.get("unit") in completed for o in others)
            for other in others:
                if exists or level >= 1 or not other.get("body") or other.get("id") in written:
                    out.append(line(other))
                    if level >= 1 and not exists and other.get("id") not in context_ids:
                        context_ids.append(other.get("id"))
                    continue
                written.add(other.get("id"))
                out.append(SCOPE_ENTRY.format(
                    id=other.get("id"), title=rewrite_citations(respell(other.get("title", "")), retired)))
                out.append(entry_text(other["body"], retired))

    if payload.get("justification") and "justification" not in dropped:
        out.append(WHY_HEADING)
        out.append(WHY_NOTE)
        # Consecutive title-only ancestors make one list; a body closes it.
        run: list[str] = []
        for ancestor in payload["justification"]:
            run.append(line(ancestor))
            if ancestor.get("body"):
                out.append(LIST_JOIN.join(run))
                run = []
                out.append(entry_text(ancestor["body"], retired))
        if run:
            out.append(LIST_JOIN.join(run))

    if payload.get("read_set") and "read_set" not in dropped:
        out.append(READ_HEADING)
        out.append(READ_NOTE)
        out.append(LIST_JOIN.join(line(entry) for entry in payload["read_set"]))

    if payload.get("tests") and "tests" not in dropped:
        out.append(TESTS_HEADING)
        out.append(TESTS_NOTE)
        out.append(LIST_JOIN.join(line(test) for test in payload["tests"]))

    if payload.get("tests_pending") and "tests_pending" not in dropped:
        out.append(PENDING_HEADING)
        out.append(PENDING_NOTE)
        out.append(LIST_JOIN.join(f"- `{identifier}`" for identifier in payload["tests_pending"]))

    if omitted:
        out.append(OMITTED_LINE.format(headings=", ".join(omitted)))

    out.append(MACHINE_HEADING)
    out.append(MACHINE_NOTE)

    merge = _merge_only(payload)
    machine = {
        "key": key,
        "anchor": unit.get("anchor"),
        "project": project,
        "kind": "test" if _is_test(key) else "implementation",
        "repo": repo,
        "cut_seq": cut_seq,
        "batch": batch,
        "slices": list(unit.get("slices") or ()),
        "write_set": write_set,
        "blocked_by": _blocked_by(payload),
        "blocked_by_was": {k: list(v) for k, v in (payload.get("follows_was") or {}).items()},
        "mutex": list(payload.get("overlap") or ()),
        "file_scope": {path: [other.get("id") for other in others] for path, others in scope.items()},
        "context_ids": context_ids,
    }
    if merge:
        machine[ORDER_FIELD] = {k: "merge" for k in merge}

    title = _title(_name(unit), write_set)
    labels = labels_of(payload, extra_labels)
    stable = {k: v for k, v in machine.items() if k not in FINGERPRINT_EXCLUDES}
    fingerprint = fingerprint_of(title, out, stable, labels)

    out.append(FENCE.format(json=json.dumps(machine, indent=2, ensure_ascii=False)))
    return Ticket(
        title=title,
        labels=labels,
        body=PART_JOIN.join(part for part in out if str(part).strip()),
        machine=machine,
        fingerprint=fingerprint,
        level=level,
        omitted=omitted,
    )


def _digest(section: str) -> str:
    section = _WAS.sub(r"\1", section)
    return hashlib.sha256(" ".join(ID_PATTERN.sub("#", section).split()).encode("utf-8")).hexdigest()


def _entry_digests(text: str) -> list[str]:
    _, found, rest = text.partition(CONTRACT_HEADING)
    section = _strip_provenance(rest.split(_AFTER_CONTRACT, 1)[0]) if found else ""
    parts = _ENTRY_HEAD.split(section)
    return [_digest(parts[0])] + sorted(_digest(parts[i + 1]) for i in range(1, len(parts) - 1, 2))


def _write_paths(text: str) -> list[str]:
    _, found, rest = text.partition(_AFTER_CONTRACT)
    return sorted(_WRITE_PATH.findall(rest.split("\n## ", 1)[0])) if found else []


def contract_of(body: str) -> str:
    """CONTRACT_PREFIX + the sha256 of the contract's masked digests, entries as a set, then its
    sorted write paths."""
    text = (body or "").replace("\r\n", "\n")
    return CONTRACT_PREFIX + hashlib.sha256(
        "\n".join(_entry_digests(text) + _write_paths(text)).encode("utf-8")).hexdigest()
