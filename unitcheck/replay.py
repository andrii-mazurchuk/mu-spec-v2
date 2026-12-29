"""The replay check, unitcheck.replay: the histories every other check replays, and their judgement.

Acceptance and test only; never imported by mu_spec. Run first in an acceptance run. The mutation records of
the pristine copy's own log become calls in log order, each sent as POST to the address it records. A cut
line that changed no state (a dry run or a keyed repeat) is left out and never completed; every other cut
admitted line is completed from what its own recorded result names and the stored values those ids name, or,
when it cannot be, ends its project's replay (or the no-project history). Projects whose log reaches their
creation are replayed from a start store that is the copy less exactly them; every other project is compared
at its stored state. The running unit replays the sequence twice and the rebuilt unit once, then each runs
on the store the other left; every answer and every read is compared under the one mask. The start store
and the histories, as driven, are handed to the events, recording-failure and independence checks.
"""

from __future__ import annotations

import dataclasses
import http.client
import json
import os
import re
import shutil
import socket
import struct
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from itertools import product
from pathlib import Path
from urllib.parse import quote

from mu_spec.codec import (
    FILE_LINES,
    ISSUE_ID_KEY,
    KEY_LOG_NAME,
    MUTATION_KIND,
    decode_inbox,
    decode_issues,
    decode_log_line,
    decode_project_log,
    decode_stored_file,
    inbox_path,
    issues_path,
    log_path,
    record_path,
    split_log,
    stored_form,
    thaw_value,
)
from mu_spec.declarations import TOOLS, find_action, find_tool
from mu_spec.keys import KEY_LINE_FIELDS
from mu_spec.order import names_sorted
from mu_spec.outside import PROJECTS_SUBDIR
from mu_spec.tools.schemas import BY_NAME
from shipcheck.standin import Script
from startcheck.runner import REACH_HOST, UnitCommand, restore, stop
from startcheck.variants import HEALTHY_PORT, STORE
from unitcheck.launch import Control, Interposed, launch
from unitcheck.masks import declared, mask, varying
from unitcheck.runs import CLIENT_TIMEOUT_S, Call, ReplayHistory, confirm
from unitcheck.session import attempt_faults, open_session

CREATE_TOOL = "create_project"  # the tool that creates a project empty
FORK_TOOL = "fork_project"  # the tool that forks one; its source is the {project} of its address
# The body input naming the project each tool's line makes: the running unit's create_project reads body
# 'project', its fork_project body 'name'.
MADE_NAME_INPUT: Mapping[str, str] = {CREATE_TOOL: "project", FORK_TOOL: "name"}
LOGGED_METHOD = "POST"  # the method of every mutation record: the running unit logs POST requests only
LINE_KEYS = ("route", "path", "actor", "status", "body", "result", "was")  # a mutation record's facts; no method
LEFT_OUT = (("action", "emit_tickets"), ("action", "rollback_tickets"), ("tool", "auto_ship"))
LEFT_OUT_REASONS = ("ship", "cut_refused", "cut_dry_run", "cut_keyed_repeat")
CLIP_AT = 2048  # the running unit's server.LOG_CLIP
CLIP_MARK = "..."
BODY_SEPARATORS = (", ", ": ")  # json.dumps's default separators, which the running unit's _clip uses
ENSURE_ASCII: bool = False  # the running unit's _clip: json.dumps(value, ensure_ascii=False, default=str)
RESULT_IDS = {"submit_amendment": "created", "raise_issue": "id", "post_request": "message_id"}
DRY_RUN_INPUT = "dry_run"
KEY_INPUT = "idempotency_key"
DRY_RESULT: tuple[str, object] = ("dry_run", True)  # the running unit's preview answer opens {"dry_run": True, ...}
REPLAYED_RESULT = ("replayed", True)
MESSAGE_ID_KEY: str = "id"  # the running unit's Message.to_json
# The running unit's storing rule per completable tool. An amendment's entries are stored by
# storage.render_entries, which keeps no layer (the id carries it) and omits a defaulted field; nothing of the
# amendment's own top-level inputs is stored by key. An issue is Issue.to_json, a message Message.to_json.
STORED_INPUTS: Mapping[str, Mapping[str, str]] = {
    "submit_amendment": {
        "entries": "entries",
        "entries.title": "title",
        "entries.body": "body",
        "entries.purpose": "purpose",
        "entries.derives_from": "derives_from",
        "entries.depends_on": "depends_on",
        "entries.supersedes": "supersedes",
        "entries.preserves_interface": "preserves_interface",
    },
    "raise_issue": {
        "project": "project",
        "target": "target",
        "kind": "kind",
        "claim": "claim",
        "assumption": "assumption",
        "raised_by": "raised_by",
        "round": "round",
    },
    "post_request": {
        "type": "type",
        "project": "project",
        "title": "title",
        "body": "body",
        "targets": "targets",
        "origin": "origin",
    },
}
POSITION_INPUT = "entries"
POSITION = re.compile(r"^#(0|[1-9][0-9]*)$")
GATE_READS = ("check_gates", "get_waves")
REPLAY_SCRIPT = Script(issues=(), links=(), next_number=1, next_id=1, user={"login": "replay", "type": "User"},
                       push=None, refuse={}, unanswered=frozenset(), hold=None)
INCOMPLETE = "history incomplete: compared at stored state only"
NO_PROJECT = ""
DECLARATION_GAP_S = 2.0
PROJECT_PARAM = "project"
READ_VALUES_MAX = 3
PROJECT_READS = tuple(t.name for t in TOOLS if t.method == "GET" and "{project}" in t.path)
_PATH_PARAM = re.compile(r"\{([^}]+)\}")
_TOOL_PATHS: Mapping[str, str] = {t.name: t.path for t in TOOLS}
FURTHER_PARAMS: Mapping[str, tuple[str, ...]] = {
    name: tuple(x for x in _PATH_PARAM.findall(_TOOL_PATHS[name]) if x != PROJECT_PARAM) for name in PROJECT_READS
}

_DECODER = json.JSONDecoder()
_SPACE = re.compile(r"[ \t\n\r]*")


@dataclass(frozen=True)
class LogLine:
    position: int
    project: str | None
    call: Call
    admitted: bool
    cut: bool
    result: str | None


@dataclass(frozen=True)
class ClippedWhole:
    inputs: Mapping[str, object]
    cut_input: str | None
    elements: tuple[object, ...]
    end: int


@dataclass(frozen=True)
class Completion:
    position: int
    no_state: str | None
    ids: tuple[str, ...]
    body: bytes | None
    why_not: str | None


@dataclass(frozen=True)
class Classified:
    replayed: tuple[str, ...]
    stored_state: tuple[str, ...]
    source: Mapping[str, str]
    ending: Mapping[str, int]
    no_project_ending: int | None


@dataclass(frozen=True)
class ReplayOutput:
    start_store: str
    histories: tuple[ReplayHistory, ...]


@dataclass(frozen=True)
class ReplayTally:
    sent: int
    completed: int
    left_out: tuple[tuple[int, str], ...]


@dataclass(frozen=True)
class ReplayReport:
    replayed: Mapping[str, ReplayTally]
    stored_state: Mapping[str, int]
    ending: Mapping[str, int]
    no_project_ending: int | None
    no_project_not_sent: int
    unrouted: tuple[int, ...]
    failures: tuple[str, ...]
    outbound: tuple[str, ...]
    passed: bool
    uncovered: tuple[tuple[str, str], ...] = ()


# --- the reads compared ------------------------------------------------------------------------------------


def _fill(path: str, project: str, values: Mapping[str, str] | None = None) -> str:
    out = path.replace("{" + PROJECT_PARAM + "}", quote(project, safe=""))
    for x, v in (values or {}).items():
        out = out.replace("{" + x + "}", quote(v, safe=""))
    return out


def project_reads(project: str, values: Mapping[str, Sequence[str]] | None = None) -> tuple[Call, ...]:
    """Every PROJECT_READS call on project, a read with further parameters once per combination of values."""
    out = [Call("tool", name, "GET", _fill(_TOOL_PATHS[name], project), None, project)
           for name in PROJECT_READS if not FURTHER_PARAMS[name]]
    for name in PROJECT_READS:
        further = FURTHER_PARAMS[name]
        if not further:
            continue
        if values is None or any(not values.get(x) for x in further):
            continue
        for combo in product(*(values[x] for x in further)):
            path = _fill(_TOOL_PATHS[name], project, dict(zip(further, combo)))
            out.append(Call("tool", name, "GET", path, None, project))
    return tuple(out)


def _collect(value: object, name: str, found: list[str]) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            if key == name and len(found) < READ_VALUES_MAX:
                if isinstance(item, str):
                    text: str | None = item
                elif isinstance(item, int) and not isinstance(item, bool):
                    text = str(item)
                else:
                    text = None
                if text is not None and text not in found:
                    found.append(text)
            _collect(item, name, found)
    elif isinstance(value, list):
        for item in value:
            _collect(item, name, found)


def param_values(answers: Sequence[bytes], names: Sequence[str]) -> tuple[dict[str, tuple[str, ...]], tuple[str, ...]]:
    """Per name, the first READ_VALUES_MAX distinct values held under it in the answers; the names with none."""
    docs = []
    for answer in answers:
        try:
            docs.append(json.loads(answer))
        except (ValueError, UnicodeDecodeError):
            continue
    values: dict[str, tuple[str, ...]] = {}
    none: list[str] = []
    for name in names:
        found: list[str] = []
        for doc in docs:
            _collect(doc, name, found)
        if found:
            values[name] = tuple(found)
        else:
            none.append(name)
    return values, tuple(none)


# --- the lines -----------------------------------------------------------------------------------------------


def _text(value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value
    return json.dumps(thaw_value(value), separators=BODY_SEPARATORS, ensure_ascii=ENSURE_ASCII)


def _clipped(text: str | None) -> bool:
    """The running unit's clipped form: the kept characters and CLIP_MARK, which no whole JSON text is."""
    if text is None or not text.endswith(CLIP_MARK) or len(text) != CLIP_AT + len(CLIP_MARK):
        return False
    try:
        json.loads(text)
    except ValueError:
        return True
    return False


def _kept(text: str) -> str:
    """The text a reader takes: less CLIP_MARK when clipped."""
    return text[:-len(CLIP_MARK)] if _clipped(text) else text


def read_lines(pristine_store: str) -> tuple[LogLine, ...]:
    """Every mutation record of the pristine copy's log, in log order, as a POST call to its recorded address."""
    path = log_path(Path(pristine_store) / PROJECTS_SUBDIR)
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return ()
    whole, _ = split_log(data)
    out: list[LogLine] = []
    for raw in whole:
        record = decode_log_line(raw)
        if record.doc.get("kind") != MUTATION_KIND:
            continue
        facts = record.doc.get("facts")
        facts = facts if isinstance(facts, Mapping) else {}
        given = {k: facts.get(k) for k in LINE_KEYS}
        address = given["path"] if isinstance(given["path"], str) else ""
        tool = find_tool(LOGGED_METHOD, address)
        action = find_action(LOGGED_METHOD, address) if tool is None else None
        if tool is not None:
            kind, name = "tool", tool[0].name
        elif action is not None:
            kind, name = "action", action[0].name
        else:
            kind, name = "unrouted", ""
        body = _text(given["body"])
        project = record.doc.get("project")
        project = project if isinstance(project, str) else None
        status = given["status"]
        out.append(LogLine(
            position=len(out), project=project,
            call=Call(kind, name, LOGGED_METHOD, address, None if body is None else body.encode("utf-8"), project),
            admitted=isinstance(status, int) and not isinstance(status, bool) and 200 <= status <= 299,
            cut=_clipped(body), result=_text(given["result"])))
    return tuple(out)


def _whole_value(text: str, at: int) -> tuple[object, int] | None:
    """The JSON value starting at at and its end, when it is whole: a number running to the cut is not."""
    try:
        value, end = _DECODER.raw_decode(text, at)
    except ValueError:
        return None
    if end >= len(text) and isinstance(value, (int, float)) and not isinstance(value, bool):
        return None
    return value, end


def _skip(text: str, at: int) -> int:
    return _SPACE.match(text, at).end()  # type: ignore[union-attr]


def whole_of(text: str) -> ClippedWhole:
    """Each member whole before the cut and, of a list member the cut falls in, each element whole before it."""
    inputs: dict[str, object] = {}
    cut_input: str | None = None
    elements: list[object] = []
    at = _skip(text, 0)
    if not text.startswith("{", at):
        return ClippedWhole(inputs, None, (), 0)
    at += 1
    end = at
    while True:
        at = _skip(text, at)
        if text.startswith("}", at) or at >= len(text):
            break
        key = _whole_value(text, at)
        if key is None or not isinstance(key[0], str):
            break
        at = _skip(text, key[1])
        if not text.startswith(":", at):
            break
        at = _skip(text, at + 1)
        value = _whole_value(text, at)
        if value is None:
            if text.startswith("[", at):
                cut_input = key[0]
                at += 1
                end = at
                while True:
                    at = _skip(text, at)
                    element = _whole_value(text, at)
                    if element is None:
                        break
                    elements.append(element[0])
                    end = element[1]
                    at = _skip(text, end)
                    if not text.startswith(",", at):
                        break
                    at += 1
            break
        inputs[key[0]] = value[0]
        end = value[1]
        at = _skip(text, end)
        if not text.startswith(",", at):
            break
        at += 1
    return ClippedWhole(inputs, cut_input, tuple(elements), end)


def _body_text(line: LogLine) -> str | None:
    if line.call.body is None:
        return None
    return line.call.body.decode("utf-8")


def _body_whole(line: LogLine) -> ClippedWhole:
    text = _body_text(line)
    return whole_of(_kept(text)) if text is not None else ClippedWhole({}, None, (), 0)


def _result_whole(line: LogLine) -> ClippedWhole:
    return whole_of(_kept(line.result)) if line.result is not None else ClippedWhole({}, None, (), 0)


def result_ids(line: LogLine) -> tuple[str, ...] | None:
    """The identifiers the line's whole result names under its tool's RESULT_IDS key; None otherwise."""
    if line.call.kind != "tool" or line.call.name not in RESULT_IDS:
        return None
    k = RESULT_IDS[line.call.name]
    value = _result_whole(line).inputs.get(k)
    if line.call.name == "submit_amendment":
        if isinstance(value, list) and all(isinstance(v, str) for v in value):
            return tuple(value)
        return None
    return (value,) if isinstance(value, str) else None


def line_key(line: LogLine) -> str | None:
    value = _body_whole(line).inputs.get(KEY_INPUT)
    return value if isinstance(value, str) else None


def _is(value: object, want: object) -> bool:
    return type(value) is type(want) and value == want


def is_dry(line: LogLine) -> bool:
    members = list(_result_whole(line).inputs.items())
    if members and members[0][0] == DRY_RESULT[0] and _is(members[0][1], DRY_RESULT[1]):
        return True
    return _is(_body_whole(line).inputs.get(DRY_RUN_INPUT, None), True)


def is_repeat(line: LogLine) -> bool:
    inputs = _result_whole(line).inputs
    return REPLAYED_RESULT[0] in inputs and _is(inputs[REPLAYED_RESULT[0]], REPLAYED_RESULT[1])


def no_state(lines: tuple[LogLine, ...], i: int) -> str | None:
    """'cut_dry_run' or 'cut_keyed_repeat' for a cut admitted line that changed no state; None otherwise."""
    line = lines[i]
    if is_dry(line):
        return "cut_dry_run"
    if is_repeat(line):
        return "cut_keyed_repeat"
    key = line_key(line)
    if key is not None:
        for earlier in lines[:i]:
            if (earlier.admitted and earlier.project == line.project and line_key(earlier) == key
                    and not is_dry(earlier) and not is_repeat(earlier)):
                return "cut_keyed_repeat"
    return None


# --- stored values -------------------------------------------------------------------------------------------


def _key_matches(result: object, tool: str, ids: Sequence[str]) -> bool:
    if not isinstance(result, Mapping) or RESULT_IDS[tool] not in result:
        return False
    value = result[RESULT_IDS[tool]]
    if tool == "submit_amendment":
        return isinstance(value, (list, tuple)) and list(value) == list(ids)
    return isinstance(value, str) and len(ids) == 1 and value == ids[0]


def _key_of(projects: Path, project: str | None, tool: str, ids: Sequence[str]) -> str | None:
    """The key of the first line of the project's key log whose result names ids; None when none does."""
    if project is None:
        return None
    path = record_path(projects, project).parent / KEY_LOG_NAME
    try:
        data = path.read_bytes()
    except (FileNotFoundError, NotADirectoryError):
        return None
    for line in decode_project_log(str(path), data).lines:
        doc = line.doc
        if isinstance(doc, Mapping) and _key_matches(doc.get(KEY_LINE_FIELDS[3]), tool, ids):
            key = doc.get(KEY_LINE_FIELDS[0])
            return key if isinstance(key, str) else None
    return None


def _first_line(lines, id_key: str, ident: str) -> Mapping | None:
    for line in lines:
        if isinstance(line.doc, Mapping) and line.doc.get(id_key) == ident:
            return line.doc
    return None


def _entries_by_id(folder: Path) -> dict[str, Mapping]:
    out: dict[str, Mapping] = {}
    if not folder.is_dir():
        return out
    paths = sorted(p for p in folder.rglob("*") if p.is_file())
    for path in paths:
        rel = path.relative_to(folder).as_posix()
        if stored_form(rel) != FILE_LINES:
            continue
        for line in decode_stored_file(rel, str(path), path.read_bytes()).lines:
            doc = line.doc
            if isinstance(doc, Mapping) and isinstance(doc.get("id"), str):
                out.setdefault(doc["id"], doc)
    return out


def _top(listing: Mapping[str, str], doc: Mapping) -> dict[str, object]:
    return {name: thaw_value(doc[key]) for name, key in listing.items()
            if "." not in name and name != POSITION_INPUT and key in doc}


def stored_inputs(pristine_store: str, line: LogLine, ids: Sequence[str]) -> Mapping[str, object] | None:
    """The call's inputs as the stored values its ids name give them, under STORED_INPUTS; None when one is not stored."""
    tool = line.call.name
    listing = STORED_INPUTS.get(tool)
    if listing is None or not ids:
        return None
    projects = Path(pristine_store) / PROJECTS_SUBDIR
    out: dict[str, object]
    if tool == "submit_amendment":
        if line.project is None:
            return None
        stored = _entries_by_id(record_path(projects, line.project).parent)
        docs = [stored.get(i) for i in ids]
        if any(d is None for d in docs):
            return None
        prefix = POSITION_INPUT + "."
        elements = []
        for doc in docs:
            element: dict[str, object] = {"id": doc["id"]}  # type: ignore[index]
            for name, key in listing.items():
                if name.startswith(prefix) and key in doc:  # type: ignore[operator]
                    element[name[len(prefix):]] = thaw_value(doc[key])  # type: ignore[index]
            elements.append(element)
        out = _top(listing, docs[0])  # type: ignore[arg-type]
        out[POSITION_INPUT] = elements
    elif tool == "raise_issue":
        path = issues_path(projects)
        if not path.exists():
            return None
        doc = _first_line(decode_issues(path.read_bytes()).lines, ISSUE_ID_KEY, ids[0])
        if doc is None:
            return None
        out = _top(listing, doc)
    elif tool == "post_request":
        path = inbox_path(projects)
        if not path.exists():
            return None
        doc = _first_line(decode_inbox(path.read_bytes()).lines, MESSAGE_ID_KEY, ids[0])
        if doc is None:
            return None
        return _top(listing, doc)
    else:
        return None
    sent_key = _key_of(projects, line.project, tool, ids)
    if sent_key is not None:
        out[KEY_INPUT] = sent_key
    return out


# --- agreement and completion --------------------------------------------------------------------------------


def same(given: object, stored: object, ids: Sequence[str] | None) -> bool:
    """Whether a given value agrees with a stored one, by value; '#N' with ids[N] when ids is given."""
    if isinstance(given, str) and ids is not None and POSITION.match(given):
        n = int(given[1:])
        return n < len(ids) and stored == ids[n]
    if isinstance(given, bool):
        return isinstance(stored, bool) and given == stored
    if isinstance(given, (int, float)):
        return isinstance(stored, (int, float)) and not isinstance(stored, bool) and given == stored
    if given is None or isinstance(given, str):
        return type(stored) is type(given) and given == stored
    if isinstance(given, (list, tuple)):
        return (isinstance(stored, (list, tuple)) and len(given) == len(stored)
                and all(same(g, s, ids) for g, s in zip(given, stored)))
    if isinstance(given, Mapping):
        return isinstance(stored, Mapping) and all(k in stored and same(v, stored[k], ids) for k, v in given.items())
    return False


def _properties(decl: object) -> Mapping:
    props = decl.get("properties") if isinstance(decl, Mapping) else None
    return props if isinstance(props, Mapping) else {}


def _items(decl: object) -> Mapping:
    items = decl.get("items") if isinstance(decl, Mapping) else None
    return items if isinstance(items, Mapping) else {}


def _left_out_agrees(given: object, decl: object) -> bool:
    """A key the stored values leave out: it agrees exactly when given is the default decl declares."""
    return isinstance(decl, Mapping) and "default" in decl and same(given, decl["default"], None)


def _element_agrees(given: object, stored: object, listing: Mapping[str, str], name: str, items: Mapping,
                    ids: Sequence[str] | None) -> bool:
    """A list element: of an object, only the keys the listing names under name are compared, key by key."""
    if isinstance(given, Mapping):
        if not isinstance(stored, Mapping):
            return False
        props = _properties(items)
        for k, v in given.items():
            if f"{name}.{k}" not in listing:
                continue
            if k in stored:
                if not same(v, stored[k], ids):
                    return False
            elif not _left_out_agrees(v, props.get(k)):
                return False
        return True
    return same(given, stored, ids)


def agrees(w: ClippedWhole, tool: str, stored: Mapping, ids: Sequence[str]) -> bool:
    """Whether every whole input and element the listing names agrees with the stored values."""
    listing = STORED_INPUTS.get(tool, {})
    props = _properties(BY_NAME[tool].input_schema) if tool in BY_NAME else {}
    for name, given in w.inputs.items():
        if name not in listing:
            continue
        if name not in stored:
            if not _left_out_agrees(given, props.get(name)):
                return False
            continue
        at = ids if name == POSITION_INPUT else None
        held = stored[name]
        if isinstance(given, list):
            if not isinstance(held, (list, tuple)) or len(held) != len(given):
                return False
            items = _items(props.get(name))
            if not all(_element_agrees(g, s, listing, name, items, at) for g, s in zip(given, held)):
                return False
        elif not same(given, held, at):
            return False
    if w.cut_input is not None:
        held = stored.get(w.cut_input)
        if not isinstance(held, (list, tuple)) or len(held) < len(w.elements):
            return False
        at = ids if w.cut_input == POSITION_INPUT else None
        items = _items(props.get(w.cut_input))
        if not all(_element_agrees(g, s, listing, w.cut_input, items, at) for g, s in zip(w.elements, held)):
            return False
    return True


def _equal(a: object, b: object) -> bool:
    return same(a, b, None) and same(b, a, None)


def _positions(value: object, ids: Sequence[str]) -> object:
    if isinstance(value, str):
        return f"#{list(ids).index(value)}" if value in ids else value
    if isinstance(value, Mapping):
        return {k: _positions(v, ids) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_positions(v, ids) for v in value]
    return value


def _dumps(value: object) -> str:
    return json.dumps(value, separators=BODY_SEPARATORS, ensure_ascii=ENSURE_ASCII)


def _element(value: object, items: Mapping, positional: bool, ids: Sequence[str]) -> object:
    if not isinstance(value, Mapping):
        return value
    props = items.get("properties") if isinstance(items, Mapping) else None
    props = props if isinstance(props, Mapping) else {}
    out = {}
    for k, v in value.items():
        if k == "id":
            continue
        decl = props.get(k)
        if isinstance(decl, Mapping) and "default" in decl and _equal(v, decl["default"]):
            continue
        out[k] = v
    return _positions(out, ids) if positional else out


def complete(clipped: str, w: ClippedWhole, tool: str, stored: Mapping, ids: Sequence[str]) -> str:
    """The clipped text to w.end, unchanged, finished from the stored values in the input shape's order."""
    shape = BY_NAME[tool].input_schema
    declared_props = shape.get("properties")
    props: Mapping = declared_props if isinstance(declared_props, Mapping) else {}
    item_sep, key_sep = BODY_SEPARATORS
    out = clipped[:w.end]

    def items_of(name: str) -> Mapping:
        decl = props.get(name)
        items = decl.get("items") if isinstance(decl, Mapping) else None
        return items if isinstance(items, Mapping) else {}

    if w.cut_input is not None:
        held = stored.get(w.cut_input)
        rest = list(held)[len(w.elements):] if isinstance(held, (list, tuple)) else []
        positional = w.cut_input == POSITION_INPUT
        texts = [_dumps(_element(e, items_of(w.cut_input), positional, ids)) for e in rest]
        if texts:
            out += (item_sep if w.elements else "") + item_sep.join(texts)
        out += "]"
    member = bool(w.inputs) or w.cut_input is not None
    for name, decl in props.items():
        if name not in stored or name in w.inputs or name == w.cut_input:
            continue
        value = stored[name]
        if isinstance(decl, Mapping) and "default" in decl and _equal(value, decl["default"]):
            continue
        if name == POSITION_INPUT and isinstance(value, (list, tuple)):
            value = [_element(e, items_of(name), True, ids) for e in value]
        out += (item_sep if member else "") + _dumps(name) + key_sep + _dumps(value)
        member = True
    return out + "}"


def completion(pristine_store: str, lines: tuple[LogLine, ...], i: int) -> Completion:
    """lines[i], a cut admitted line: left out for changing no state, completed, or why it cannot be."""
    line = lines[i]
    reason = no_state(lines, i)
    if reason is not None:
        return Completion(line.position, reason, (), None, None)
    tool = line.call.name
    if line.call.kind != "tool" or tool not in RESULT_IDS:
        return Completion(line.position, None, (), None, f"{tool or line.call.path!r} names nothing it produced")
    ids = result_ids(line)
    if ids is None:
        return Completion(line.position, None, (), None,
                          f"the result's {RESULT_IDS[tool]!r} is not whole in the kept text")
    stored = stored_inputs(pristine_store, line, ids)
    if stored is None:
        return Completion(line.position, None, ids, None, f"an identifier of {list(ids)} is not stored")
    clipped = _kept(_body_text(line) or "")
    w = whole_of(clipped)
    if not agrees(w, tool, stored, ids):
        return Completion(line.position, None, ids, None, "a whole input disagrees with the stored values")
    return Completion(line.position, None, ids, complete(clipped, w, tool, stored, ids).encode("utf-8"), None)


# --- classification, start store and histories ---------------------------------------------------------------


def made_project(line: LogLine) -> str | None:
    """The project an admitted create or fork line makes, read whole from its own tool's made-name input."""
    if not line.admitted or line.call.kind != "tool" or line.call.name not in MADE_NAME_INPUT:
        return None
    name = _body_whole(line).inputs.get(MADE_NAME_INPUT[line.call.name])
    return name if isinstance(name, str) else None


def line_project(line: LogLine) -> str | None:
    made = made_project(line)
    return made if made is not None else line.project


def _stuck(completions: Mapping[int, Completion]) -> set[int]:
    return {p for p, c in completions.items() if c.no_state is None and c.body is None}


def classify(lines: tuple[LogLine, ...], completions: Mapping[int, Completion], stored: tuple[str, ...]) -> Classified:
    stuck = _stuck(completions)
    ending: dict[str, int] = {}
    no_project_ending: int | None = None
    for line in lines:
        if line.position not in stuck:
            continue
        p = line_project(line)
        if p is None:
            if no_project_ending is None:
                no_project_ending = line.position
        else:
            ending.setdefault(p, line.position)
    replayed: list[str] = []
    source: dict[str, str] = {}
    named: set[str] = set(stored)
    for line in lines:
        made = made_project(line)
        if made is not None and made not in replayed and made not in ending:
            if line.call.name == CREATE_TOOL:
                replayed.append(made)
            elif line.project is not None and line.project in replayed:
                replayed.append(made)
                source[made] = line.project
        for p in (made, line.project):
            if p is not None:
                named.add(p)
    return Classified(replayed=tuple(replayed), stored_state=tuple(names_sorted(named - set(replayed))),
                      source=source, ending=ending, no_project_ending=no_project_ending)


def build_start_store(pristine_store: str, replayed: tuple[str, ...], out: str) -> None:
    """The pristine copy whole, less each replayed project's folder and nothing else."""
    shutil.copytree(pristine_store, out)
    projects = Path(out) / PROJECTS_SUBDIR
    for p in replayed:
        folder = record_path(projects, p).parent
        if p in ("", ".", "..") or folder.parent != projects:
            continue
        if folder.is_dir():
            shutil.rmtree(folder)


@dataclass(frozen=True)
class _Step:
    line: LogLine
    project: str | None  # line_project
    call: Call  # as sent: a completed line with its completed body


def _sequence(lines, c: Classified, completions: Mapping[int, Completion]):
    """The lines sent, the tallies, the stored-state counts and the no-project lines not sent."""
    replayed = set(c.replayed)
    sent: list[_Step] = []
    tallies: dict[str, dict] = {p: {"sent": 0, "completed": 0, "left_out": []} for p in (*c.replayed, NO_PROJECT)}
    not_sent: dict[str, int] = {p: 0 for p in c.stored_state}
    no_project_not_sent = 0
    for line in lines:
        p = line_project(line)
        if p is None:
            if c.no_project_ending is not None and line.position >= c.no_project_ending:
                no_project_not_sent += 1
                continue
        elif p not in replayed:
            not_sent[p] = not_sent.get(p, 0) + 1
            continue
        tally = tallies[NO_PROJECT if p is None else p]
        done = completions.get(line.position)
        if (line.call.kind, line.call.name) in LEFT_OUT:
            tally["left_out"].append((line.position, "ship"))
            continue
        if line.cut and not line.admitted:
            tally["left_out"].append((line.position, "cut_refused"))
            continue
        call = line.call
        if line.cut:
            if done is not None and done.no_state is not None:
                tally["left_out"].append((line.position, done.no_state))
                continue
            if done is None or done.body is None:  # never: such a line ends its project or the no-project history
                continue
            call = dataclasses.replace(call, body=done.body)
            tally["completed"] += 1
        tally["sent"] += 1
        sent.append(_Step(line, p, call))
    out = {p: ReplayTally(t["sent"], t["completed"], tuple(t["left_out"])) for p, t in tallies.items()}
    return sent, out, not_sent, no_project_not_sent


def histories(lines, c: Classified, completions: Mapping[int, Completion]) -> tuple[ReplayHistory, ...]:
    steps = _sequence(lines, c, completions)[0]
    fork_at = {line_project(line): line.position for line in lines
               if made_project(line) is not None and line.call.name == FORK_TOOL and line_project(line) in c.source}
    own: dict[str | None, list[_Step]] = {}
    for step in steps:
        own.setdefault(step.project, []).append(step)

    def of(p: str) -> list[_Step]:
        held = list(own.get(p, []))
        if p in c.source:
            held += [s for s in of(c.source[p]) if s.line.position < fork_at[p]]
        return sorted(held, key=lambda s: s.line.position)

    out = [ReplayHistory(p, REPLAY_SCRIPT, tuple(s.call for s in of(p))) for p in c.replayed]
    out.append(ReplayHistory(NO_PROJECT, REPLAY_SCRIPT, tuple(s.call for s in own.get(None, []))))
    return tuple(out)


# --- the runs ------------------------------------------------------------------------------------------------


_CLOSE_WAIT_S = 1.0  # how long a closing answer's end is awaited before the connection is let go plainly
_PORT_FREE_S = 75.0  # how long the run waits, at its end, for HEALTHY_PORT to bind plainly (TIME_WAIT is 60 s)
_PORT_POLL_S = 0.5


def _await_port_free() -> None:
    """Wait until HEALTHY_PORT binds without SO_REUSEADDR, bounded by _PORT_FREE_S: every answer the unit closes
    first, the start's health probes among them, leaves a TIME_WAIT socket on the unit's port that holds it
    against a later plain bind after the run."""
    deadline = time.monotonic() + _PORT_FREE_S
    while True:
        with socket.socket() as probe:
            try:
                probe.bind((REACH_HOST, HEALTHY_PORT))
                return
            except OSError:
                pass
        if time.monotonic() >= deadline:
            return
        time.sleep(_PORT_POLL_S)


def _let_go(held: socket.socket) -> None:
    """Close a connection the unit closes first once its end has arrived, by reset, so the unit's port keeps no
    TIME_WAIT socket after the run (one would hold HEALTHY_PORT against a later bind without SO_REUSEADDR)."""
    try:
        held.settimeout(_CLOSE_WAIT_S)
        while held.recv(4096):
            pass
        held.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
    except OSError:
        pass
    finally:
        held.close()


def _send(call: Call) -> tuple[int | None, bytes]:
    headers = {"Content-Type": "application/json"} if call.body is not None else {}
    conn = http.client.HTTPConnection(REACH_HOST, HEALTHY_PORT, timeout=CLIENT_TIMEOUT_S)
    held: socket.socket | None = None
    try:
        conn.request(call.method, call.path, body=call.body, headers=headers)
        held = conn.sock.dup() if conn.sock is not None else None
        resp = conn.getresponse()
        status, body = resp.status, resp.read()
        if held is not None and resp.will_close:
            conn.close()
            _let_go(held)
            held = None
        return status, body
    except (http.client.HTTPException, OSError):
        return None, b""
    finally:
        conn.close()
        if held is not None:
            held.close()


def _stored_projects(pristine_store: str) -> tuple[str, ...]:
    projects = Path(pristine_store) / PROJECTS_SUBDIR
    if not projects.is_dir():
        return ()
    return tuple(names_sorted(p.name for p in projects.iterdir() if record_path(projects, p.name).is_file()))


def _what(call: Call) -> str:
    return f"call {call.name or 'unrouted'} {call.method} {call.path}"


def _first_difference(a: bytes, b: bytes) -> str:
    at = next((k for k, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
    return f"first difference at byte {at}: {a[at:at + 60]!r} against {b[at:at + 60]!r}"


@dataclass(frozen=True)
class _Seen:
    where: str
    status: int | None
    body: bytes


class _Run:
    """One unit run: its answers in order, the calls each read point sent, and what failed in it."""

    def __init__(self, label: str) -> None:
        self.label = label
        self.seen: list[_Seen] = []
        self.points: dict[tuple, tuple[Call, ...]] = {}
        self.answers: dict[tuple, _Seen] = {}  # (read point, path) -> its answer
        self.failures: list[str] = []
        self.complete = True


def _gate_calls(project: str) -> tuple[Call, ...]:
    out = []
    for name in GATE_READS:
        path = _fill(_TOOL_PATHS[name], project)
        if "{" not in path:
            out.append(Call("tool", name, "GET", path, None, project))
    return tuple(out)


def _walk(value: object, path: tuple) -> object:
    for step in path:
        held = (isinstance(value, dict) and step in value
                or isinstance(value, list) and isinstance(step, int) and step < len(value))
        if not held:
            return None
        value = value[step]  # type: ignore[index]
    return value


def _decoded(data: bytes) -> tuple[bool, object]:
    try:
        return True, json.loads(data)
    except (ValueError, UnicodeDecodeError):
        return False, None


def _against(first: _Run, other: _Run, what: str) -> list[str]:
    """Every answer of other differing from first's under the mask: status and body."""
    out: list[str] = []
    for a, b in zip(first.seen, other.seen):
        if a.status != b.status or mask(a.body) != mask(b.body):
            out.append(f"{a.where}: {what} answered {b.status} {b.body[:200]!r}, {first.label} {a.status} "
                       f"{a.body[:200]!r}; {_first_difference(mask(a.body), mask(b.body))}")
    if len(first.seen) != len(other.seen):
        out.append(f"{what} made {len(other.seen)} calls, {first.label} {len(first.seen)}")
    return out


def _declaration(r1: _Run, r2: _Run) -> list[str]:
    """Every path differing between two runs of the running unit that is not declared a time or a run id."""
    out: list[str] = []
    for a, b in zip(r1.seen, r2.seen):
        if a.status != b.status:
            out.append(f"{a.where}: status {a.status} in r1 and {b.status} in r2")
            continue
        ok_a, va = _decoded(a.body)
        ok_b, vb = _decoded(b.body)
        if not (ok_a and ok_b):
            if mask(a.body) != mask(b.body):
                out.append(f"{a.where}: the answer differs between r1 and r2; {_first_difference(a.body, b.body)}")
            continue
        for path in varying(va, vb):
            if not declared(path, _walk(va, path), _walk(vb, path)):
                out.append(f"{a.where}: field {list(path)} differs between r1 and r2 and is not declared a time "
                           f"or a run id: {_walk(va, path)!r} against {_walk(vb, path)!r}")
    if len(r1.seen) != len(r2.seen):
        out.append(f"r2 made {len(r2.seen)} calls, r1 {len(r1.seen)}")
    return out


def run(running: UnitCommand, rebuilt: UnitCommand, check_root, pristine_store, pristine_prompts, own_env,
        read_calls: Callable[[str], tuple[Call, ...]] | None = None,
        work: str | None = None) -> tuple[ReplayReport, ReplayOutput | None]:
    """The replay check: classify, build the start store, replay on both units, compare, report and hand off."""
    check_root, pristine_store, pristine_prompts = str(check_root), str(pristine_store), str(pristine_prompts)
    # Under check_root by default, beside the fixed locations restore resets, so no environment variable is read.
    work = work if work is not None else os.path.join(check_root, "replay")
    os.makedirs(work, exist_ok=True)
    session = open_session(own_env)
    controls: list[Control] = []
    try:
        lines = read_lines(pristine_store)
        completions = {line.position: completion(pristine_store, lines, i)
                       for i, line in enumerate(lines) if line.admitted and line.cut}
        stored = _stored_projects(pristine_store)
        c = classify(lines, completions, stored)
        start = os.path.join(work, "start")
        if os.path.isdir(start):
            shutil.rmtree(start)
        build_start_store(pristine_store, c.replayed, start)
        steps, tallies, not_sent, no_project_not_sent = _sequence(lines, c, completions)
        hs = histories(lines, c, completions)
        failures: list[str] = []
        for h in hs:
            failures.extend(f"history {h.name!r}: {why}" for why in confirm(h))
        everyone = tuple(dict.fromkeys((*c.replayed, *stored, *c.stored_state)))
        uncovered: list[tuple[str, str]] = []
        last_point: dict[str, tuple] = {p: ("end", p) for p in c.stored_state}
        for step in steps:
            if step.project is not None:
                last_point[step.project] = ("after", step.line.position)
        further = tuple(dict.fromkeys(x for name in PROJECT_READS for x in FURTHER_PARAMS[name]))

        def read_where(call: Call, p: str, point: tuple) -> str:
            return f"read {call.name} {call.path} of {p} at {point[0]} {point[1]}"

        def reads(r: _Run, point: tuple, p: str, given: _Run | None) -> None:
            if read_calls is not None or given is not None:
                calls = tuple(read_calls(p)) if read_calls is not None else given.points.get(point, ())  # type: ignore[union-attr]
                for call in calls:
                    ask(r, call, read_where(call, p, point), (point, call.path))
                r.points[point] = calls
                return
            first = project_reads(p)
            answers = [ask(r, call, read_where(call, p, point), (point, call.path)) for call in first]
            values, none = param_values([a for a in answers if a is not None], further)
            for name in PROJECT_READS:
                for x in FURTHER_PARAMS[name]:
                    if x in none and (name, x) not in uncovered:
                        uncovered.append((name, x))
            more = tuple(call for call in project_reads(p, values) if FURTHER_PARAMS[call.name])
            for call in more:
                ask(r, call, read_where(call, p, point), (point, call.path))
            r.points[point] = first + more

        def ask(r: _Run, call: Call, where: str, key: tuple | None = None) -> bytes | None:
            status, body = _send(call)
            seen = _Seen(where, status, body)
            r.seen.append(seen)
            if key is not None:
                r.answers[key] = seen
            if status is None:
                r.failures.append(f"{r.label}: {where}: no answer within {CLIENT_TIMEOUT_S} s")
                return None
            return body

        reached: list[str] = []  # what reached the neighbour in each run before the last, which outbound reads

        def launched(cmd: UnitCommand, source: str) -> Interposed:
            restore(check_root, source, pristine_prompts)
            if controls:
                reached.extend(f"the neighbour was reached over {r.transport} at {r.at:.3f}: {r.data[:200]!r}"
                               for r in session.neighbour.reached())
            # Set before every launch, as unit_run does: the preflight's probes leave their own records.
            session.neighbour.set("present")
            session.standin.reset(REPLAY_SCRIPT)
            interposed = launch(cmd, check_root, own_env, session.standin, session.neighbour)
            controls.append(interposed.control)
            return interposed

        stopped = [0.0]

        def replay(label: str, cmd: UnitCommand, given: _Run | None, gap_after: float | None) -> _Run:
            r = _Run(label)
            if gap_after is not None:
                wait = gap_after + DECLARATION_GAP_S - time.monotonic()
                if wait > 0:
                    time.sleep(wait)
            interposed = launched(cmd, start)
            try:
                for p in c.stored_state:
                    reads(r, ("before", p), p, given)
                for step in steps:
                    where = (f"project {step.project if step.project is not None else '(none)'} position "
                             f"{step.line.position} {_what(step.call)}")
                    if ask(r, step.call, where) is None:
                        r.complete = False
                        break
                    if step.project is not None:
                        reads(r, ("after", step.line.position), step.project, given)
                if r.complete:
                    for p in c.stored_state:
                        reads(r, ("end", p), p, given)
                    for p in everyone:
                        for call in _gate_calls(p):
                            ask(r, call, read_where(call, p, ("gates", "after the last line")),
                                (("gates", p), call.path))
            finally:
                stop(interposed.started)
                stopped[0] = time.monotonic()
            copy = os.path.join(work, label)
            if os.path.isdir(copy):
                shutil.rmtree(copy)
            shutil.copytree(os.path.join(check_root, STORE), copy)
            return r

        def final(r: _Run) -> list[tuple[tuple, Call]]:
            """Per project, the calls r sent at its last read point and its gate reads, each with its key."""
            out: list[tuple[tuple, Call]] = []
            for p in everyone:
                point = last_point.get(p)
                if point is not None:
                    out.extend(((point, call.path), call) for call in r.points.get(point, ()))
                out.extend(((("gates", p), call.path), call) for call in _gate_calls(p))
            return out

        def swapped(label: str, cmd: UnitCommand, source: str, asked: list[tuple[tuple, Call]]) -> _Run:
            r = _Run(label)
            interposed = launched(cmd, source)
            try:
                for key, call in asked:
                    ask(r, call, f"swap: {read_where(call, call.project or '', key[0])}", key)
            finally:
                stop(interposed.started)
            return r

        def finals_of(r: _Run, asked: list[tuple[tuple, Call]]) -> _Run:
            """r's own answers at the reads the swap repeats, in the swap's order."""
            out = _Run(r.label)
            for key, call in asked:
                out.seen.append(r.answers.get(key) or _Seen(read_where(call, call.project or "", key[0]), None, b""))
            return out

        r1 = replay("r1", running, None, None)
        r2 = replay("r2", running, r1, stopped[0])
        b = replay("b", rebuilt, r1, None)
        for r in (r1, r2, b):
            failures.extend(r.failures)
        failures.extend(_against(r1, b, "rebuilt"))
        failures.extend(_declaration(r1, r2))
        asked = final(r1)
        swap_running = swapped("running on the rebuilt store", running, os.path.join(work, "b"), asked)
        swap_rebuilt = swapped("rebuilt on the running store", rebuilt, os.path.join(work, "r1"), asked)
        failures.extend(swap_running.failures + swap_rebuilt.failures)
        failures.extend(_against(finals_of(r1, asked), swap_running, "running on the rebuilt unit's store"))
        failures.extend(_against(finals_of(b, asked), swap_rebuilt, "rebuilt on the running unit's store"))
        standin = (REACH_HOST, session.standin.port)
        outbound = reached + list(session.outbound())
        for control in controls:
            outbound.extend(attempt_faults(control.attempts(), standin))
    finally:
        session.close()
        if controls:
            _await_port_free()
    passed = not failures and not outbound
    report = ReplayReport(
        replayed=tallies, stored_state=not_sent, ending=dict(c.ending), no_project_ending=c.no_project_ending,
        no_project_not_sent=no_project_not_sent,
        unrouted=tuple(line.position for line in lines if line.call.kind == "unrouted"),
        failures=tuple(failures), outbound=tuple(outbound), passed=passed,
        uncovered=tuple(uncovered) if read_calls is None else ())
    return report, (ReplayOutput(start, hs) if passed else None)
