"""The invariants check, unitcheck.invariants: per guarded rule, the attempt the running unit refuses today.

Acceptance and test only; never imported by mu_spec. The projects are the pristine copy's folders holding a
manifest; their facts are read on the running unit from four declared sources (the spine read, the entry read
per spine id, the issue read and the store-wide request read) in two unit runs over fresh
copies of the pristine store. From those facts one builder per attempt forms a registered tool call; the
attempts are built once, before any judged run, and the same bytes go to both units, each in one unit run of
its own, every attempt bracketed by the project's reads. Seven attempts over the six guarded rules, a repeated
slice member through proposing and scoring alike, are each judged on its rule's catalogued refusal (meets), a
byte-for-byte refusal, unchanged reads and store files and matching records. Renumbering and removing an
amendment have no attempt and are named in every report as held by the tool list.
"""

from __future__ import annotations

import json
import re
import string
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

from mu_spec.codec import record_path
from mu_spec.declarations import TOOLS
from mu_spec.order import by_id, id_key, names_sorted
from mu_spec.outside import PROJECTS_SUBDIR
from mu_spec.refusals import CATALOGUE, REASON_KEYS
from shipcheck.standin import Script
from startcheck.runner import UnitCommand
from unitcheck.masks import mask
from unitcheck.replay import FURTHER_PARAMS, param_values, project_reads
from unitcheck.runs import (
    Call,
    CallResult,
    ReplayHistory,
    RunSetting,
    UnitRun,
    confirm,
    outbound_faults,
    unit_run,
)
from unitcheck.session import open_session

ENTRY_SLICE_KEY = "slice_depends_on"  # an entry-level key no tool takes
NEW_SLICE = "invariants-check-new"  # a slice name no stored project holds
ATTEMPTS: tuple[tuple[str, str, str, str, Mapping[str, object]], ...] = (  # (rule, attempt, tool, refusal, fixed): 7; fixed: the template fields the refusal must render so
    ("id_never_reused", "entry_id", "submit_amendment", "ENTRY_UNKNOWN_FIELDS", {"fields": ["id"]}),
    ("amendment_append_only", "second_successor", "submit_amendment", "AMENDMENT_BROKEN_EDGE", {}),
    ("slice_split_never_merge", "split_into_existing", "split_slice", "SLICE_EXISTS", {}),
    ("no_cross_slice_write", "split_foreign_member", "split_slice", "SPLIT_NOT_MEMBERS", {}),
    ("slice_dependency_projected", "entry_slice_key", "submit_amendment", "ENTRY_UNKNOWN_FIELDS",
     {"fields": [ENTRY_SLICE_KEY]}),
    ("membership_is_set", "repeated_member_proposal", "submit_proposal", "TWO_OWNERS", {}),
    ("membership_is_set", "repeated_member_score", "score_slicing", "SCORE_TWO_SLICES", {}))
RULES = tuple(dict.fromkeys(a[0] for a in ATTEMPTS))  # 6; set(RULES) == set(INVARIANT_RULES)
HELD_BY_TOOL_LIST = "no registered tool offers it; held by the tool list staying identical"
NO_ATTEMPT_RULES = (("no_renumbering", HELD_BY_TOOL_LIST), ("no_amendment_removal", HELD_BY_TOOL_LIST))  # 2
INVARIANTS_SCRIPT = Script(issues=(), links=(), next_number=1, next_id=1, user=None, push=None,
                           refuse={}, unanswered=frozenset(), hold=None)  # no attempt reaches GitHub
JUDGED_LABEL = "invariants"
ACTOR = "invariants-check"

FACT_KEYS = ("spine", "detail", "issues", "requests")  # 4
SHAPES = ("list", "one")  # a JSON list of objects; the value is one object
ELEMENT_FIELDS: Mapping[str, tuple[str, ...]] = {
    "spine": ("id", "title", "derives_from", "depends_on", "slice"),
    "detail": ("id", "superseded_by"),
    "issues": ("id", "open"),
    "requests": ("id", "project")}
LIST_FIELDS = ("derives_from", "depends_on", "superseded_by")  # read as a tuple of str


@dataclass(frozen=True)
class FactSource:
    tool: str  # a TOOLS name, method GET
    path: tuple[str, ...]  # key path from the answer's top level to the value holding the elements
    shape: str  # a SHAPES member
    keys: Mapping[str, str]  # ELEMENT_FIELDS name -> the key holding it in each element


# Copied from the running unit's answers at 5556b7f: get_spine {"project", "spine": [{id, title, derives_from,
# depends_on, slice}]}, live entries only; get_entry the entry's view with superseded_by, a retired entry
# included, never supersedes; list_issues {"issues": [{id, status, ...}]}; list_requests {"messages": [{id,
# project, ...}]}.
FACT_SOURCES: Mapping[str, FactSource] = {
    "spine": FactSource("get_spine", ("spine",), "list",
                        {n: n for n in ELEMENT_FIELDS["spine"]}),
    "detail": FactSource("get_entry", (), "one", {n: n for n in ELEMENT_FIELDS["detail"]}),
    "issues": FactSource("list_issues", ("issues",), "list", {"id": "id", "open": "status"}),
    "requests": FactSource("list_requests", ("messages",), "list", {"id": "id", "project": "project"})}
PROJECT_FACTS = ("spine", "issues")  # tools in PROJECT_READS with no further parameter
DETAIL_FACT = "detail"  # its tool takes {project} and {id}
STORE_FACT = "requests"  # its tool's path holds no '{'
FACT_READS = tuple(dict.fromkeys(FACT_SOURCES[f].tool for f in PROJECT_FACTS))
OPEN_VALUES: tuple[object, ...] = ("open",)  # the issue statuses that mark it open, as the running unit answers
PLAIN_ID = re.compile(r"^([A-Z])-([0-9]+)$")  # a layer letter and a number: the ids gap_ids reasons over
ID_PAD = 2  # the digits a gap id is written with, zero-padded on the left

_TOOL_SPECS = {t.name: t for t in TOOLS}


@dataclass(frozen=True)
class Facts:
    project: str
    entries: tuple[Mapping, ...]  # spine entries, identifier order: id, layer, title, derives_from, depends_on, slice
    live: tuple[Mapping, ...]  # == entries: get_spine lists live entries only
    slices: tuple[str, ...]  # names_sorted of the distinct str slice values among entries
    members: Mapping[str, tuple[str, ...]]  # slice -> ids of the entries whose slice it is, identifier order
    successions: tuple[tuple[str, str], ...]  # (s, e): retired s whose superseded_by names live e
    cite: str | None  # the first open issue id, else the first request id of this project; None when neither


@dataclass(frozen=True)
class InvariantAttempt:
    project: str
    rule: str
    attempt: str
    call: Call | None  # None: not formed on this project
    why_not: str | None


@dataclass(frozen=True)
class AttemptVerdict:
    project: str
    rule: str
    attempt: str
    running: tuple[int | None, bytes]  # status and body as each unit answered
    rebuilt: tuple[int | None, bytes]
    own_rule: bool  # meets(the attempt's refusal, its fixed, running status, running body)
    faults: tuple[str, ...]  # empty: passed
    after_landed: bool  # an earlier attempt of the same run changed a store file


@dataclass(frozen=True)
class InvariantsReport:
    attempts: tuple[InvariantAttempt, ...]  # every project and attempt, formed or not
    verdicts: tuple[AttemptVerdict, ...]
    other_rule: tuple[str, ...]  # 'project/attempt' refused by another rule; reported, never a failure
    unreached: tuple[str, ...]  # ATTEMPTS names reaching their own rule on no project; each fails
    no_attempt: tuple[tuple[str, str], ...]  # always NO_ATTEMPT_RULES; never part of passed
    outbound: tuple[str, ...]
    passed: bool  # unreached, outbound and every faults empty


# --- the projects and their facts ----------------------------------------------------------------------------


def stored_projects(pristine_store: str) -> tuple[str, ...]:
    """names_sorted of every folder directly under the copy's projects folder that holds a manifest."""
    root = Path(pristine_store) / PROJECTS_SUBDIR
    if not root.is_dir():
        return ()
    return tuple(names_sorted(d.name for d in root.iterdir()
                              if d.is_dir() and Path(record_path(root, d.name)).is_file()))


def _str_list(value: object) -> tuple[str, ...]:
    if isinstance(value, list):
        return tuple(x for x in value if isinstance(x, str))
    if isinstance(value, str):
        return (value,)
    return ()


def _element(raw: Mapping, fact: str) -> dict:
    keys = FACT_SOURCES[fact].keys
    out: dict = {}
    for name in ELEMENT_FIELDS[fact]:
        value = raw.get(keys[name])
        out[name] = _str_list(value) if name in LIST_FIELDS else value
    return out


def elements(answer: bytes, fact: str) -> tuple[dict, ...]:
    """The elements of fact in answer as FACT_SOURCES[fact] lays them out; () for anything that does not fit."""
    src = FACT_SOURCES[fact]
    try:
        v = json.loads(answer)
    except (ValueError, UnicodeDecodeError, TypeError):
        return ()
    for step in src.path:
        if not isinstance(v, dict) or step not in v:
            return ()
        v = v[step]
    if src.shape == "list":
        if not isinstance(v, list):
            return ()
        return tuple(_element(x, fact) for x in v if isinstance(x, dict))
    return (_element(v, fact),) if isinstance(v, dict) else ()


def gap_ids(spine_answer: bytes) -> tuple[str, ...]:
    """The plain ids below each layer's largest that the spine leaves out, padded to ID_PAD: a retired id lies
    there, since an id is allocated once and its successor later."""
    ids = [el["id"] for el in elements(spine_answer, "spine") if isinstance(el["id"], str)]
    held = {id_key(x)[:2] for x in ids}
    largest: dict[str, int] = {}
    for x in ids:
        m = PLAIN_ID.match(x)
        if m is not None:
            largest[m.group(1)] = max(largest.get(m.group(1), 0), int(m.group(2)))
    out: list[str] = []
    for layer in names_sorted(largest):
        for n in range(1, largest[layer] + 1):
            gap = layer + "-" + str(n).zfill(ID_PAD)
            if id_key(gap)[:2] not in held:
                out.append(gap)
    return tuple(out)


def _fill(tool: str, values: Mapping[str, str]) -> str:
    path = _TOOL_SPECS[tool].path
    for name, value in values.items():
        path = path.replace("{" + name + "}", quote(value, safe=""))
    return path


def detail_call(project: str, entry: str) -> Call:
    """The DETAIL_FACT read of one id."""
    tool = FACT_SOURCES[DETAIL_FACT].tool
    return Call(kind="tool", name=tool, method="GET", path=_fill(tool, {"project": project, "id": entry}),
                body=None, project=project)


def store_call() -> Call:
    """The STORE_FACT read."""
    tool = FACT_SOURCES[STORE_FACT].tool
    return Call(kind="tool", name=tool, method="GET", path=_TOOL_SPECS[tool].path, body=None, project=None)


def facts_of(project: str, answers: Mapping[str, bytes], details: Sequence[bytes] = (),
             requests: bytes | None = None) -> Facts:
    """The facts of one project from the answers of its fact reads; an absent read gives its facts nothing."""
    def read(fact: str) -> tuple[dict, ...]:
        body = answers.get(FACT_SOURCES[fact].tool)
        return () if body is None else elements(body, fact)

    rows: dict[str, dict] = {}
    for el in read("spine"):
        if isinstance(el["id"], str):
            rows.setdefault(el["id"], el)
    entries: list[dict] = []
    for el in by_id(rows.values(), lambda r: r["id"]):
        entries.append({"id": el["id"], "layer": id_key(el["id"])[0], "title": el["title"],
                        "derives_from": el["derives_from"], "depends_on": el["depends_on"],
                        "slice": el["slice"] if isinstance(el["slice"], str) else None})
    live = tuple(entries)
    live_ids = {e["id"] for e in live}
    slices = tuple(names_sorted({e["slice"] for e in entries if e["slice"] is not None}))
    members = {s: tuple(e["id"] for e in entries if e["slice"] == s) for s in slices}
    retired = by_id((x for body in details for x in elements(body, DETAIL_FACT)
                     if isinstance(x["id"], str) and x["id"] not in live_ids), lambda x: x["id"])
    successions: list[tuple[str, str]] = []
    for e in live:
        for x in retired:
            if e["id"] in x["superseded_by"] and (x["id"], e["id"]) not in successions:
                successions.append((x["id"], e["id"]))
    cite = None
    for el in read("issues"):
        if el["open"] in OPEN_VALUES and isinstance(el["id"], str):
            cite = el["id"]
            break
    if cite is None and requests is not None:
        for el in elements(requests, STORE_FACT):
            if el["project"] == project and isinstance(el["id"], str):
                cite = el["id"]
                break
    return Facts(project=project, entries=tuple(entries), live=live, slices=slices, members=members,
                 successions=tuple(successions), cite=cite)


# --- the builders ------------------------------------------------------------------------------------------


def _post(f: Facts, tool: str, body: Mapping, slice_name: str | None = None) -> Call:
    """A POST of tool's route; the source slice at '{slice}' when the path has one, else as body 'slice'."""
    spec = _TOOL_SPECS[tool]
    takes: Mapping[str, object] = spec.input_schema.get("properties", {})  # type: ignore[assignment]
    values = {"project": f.project}
    doc: dict = {}
    if slice_name is not None:
        if "{slice}" in spec.path:
            values["slice"] = slice_name
        else:
            doc["slice"] = slice_name
    if "actor" in takes:
        doc["actor"] = ACTOR
    if "in_response_to" in takes:
        doc["in_response_to"] = f.cite
    doc.update(body)
    return Call(kind="tool", name=tool, method="POST", path=_fill(tool, values),
                body=json.dumps(doc).encode("utf-8"), project=f.project)


def _fields(e: Mapping) -> dict:
    return {"layer": e["layer"], "title": e["title"], "derives_from": list(e["derives_from"]),
            "depends_on": list(e["depends_on"])}


def _build_one(f: Facts, attempt: str, tool: str) -> tuple[Call | None, str | None]:
    two = len(f.slices) >= 2
    a = f.slices[0] if f.slices else ""
    b = f.slices[1] if two else ""
    if attempt in ("entry_id", "entry_slice_key"):
        if not f.live:
            return None, "no live entry"
        e = f.live[0]
        if attempt == "entry_id":
            return _post(f, tool, {"entries": [{**_fields(e), "id": e["id"]}]}), None
        return _post(f, tool, {"entries": [{**_fields(e), ENTRY_SLICE_KEY: [b] if two else []}]}), None
    if attempt == "second_successor":
        live = {e["id"]: e for e in f.live}
        found = [(s, live[e]) for s, e in f.successions if e in live]
        if not found:
            return None, "no succession"
        s, e = next((x for x in found if isinstance(x[1]["slice"], str)), found[0])
        body: dict = {"entries": [{"supersedes": s, **_fields(e)}]}
        if isinstance(e["slice"], str):
            body = {"slice": e["slice"], **body}
        return _post(f, tool, body), None
    if attempt == "split_into_existing":
        if not two:
            return None, "fewer than two slices"
        return _post(f, tool, {"into": b, "members": [f.members[a][0]]}, a), None
    if attempt == "split_foreign_member":
        if not two:
            return None, "fewer than two slices"
        if NEW_SLICE in f.slices:
            return None, f"the project holds the slice {NEW_SLICE!r}"
        return _post(f, tool, {"into": NEW_SLICE, "members": [f.members[b][0]]}, a), None
    # repeated_member_proposal, repeated_member_score
    if f.slices:
        return _post(f, tool, {"proposal": {a: [*f.members[a], f.members[a][0]]}}), None
    if f.live:
        x = f.live[0]["id"]
        return _post(f, tool, {"proposal": {NEW_SLICE: [x, x]}}), None
    return None, "no slice and no live entry"


def build(f: Facts) -> tuple[InvariantAttempt, ...]:
    """One attempt per ATTEMPTS member, in order, each formed or not formed with why."""
    out: list[InvariantAttempt] = []
    for rule, attempt, tool, _, _ in ATTEMPTS:
        if f.cite is None:
            out.append(InvariantAttempt(f.project, rule, attempt, None,
                                        "no open issue and no request of this project to cite"))
            continue
        call, why = _build_one(f, attempt, tool)
        out.append(InvariantAttempt(f.project, rule, attempt, call, why))
    return tuple(out)


# --- the recogniser ----------------------------------------------------------------------------------------


def _rendered(value: object, conversion: str | None, spec: str) -> str:
    if conversion == "r":
        value = repr(value)
    elif conversion == "a":
        value = ascii(value)
    elif conversion == "s":
        value = str(value)
    return format(value, spec)


def template_pattern(refusal: str, fixed: Mapping[str, object]) -> re.Pattern:
    """CATALOGUE[refusal].template as a pattern: literals escaped, fixed fields as rendered, any other '.*'."""
    parts: list[str] = []
    for literal, field, spec, conversion in string.Formatter().parse(CATALOGUE[refusal].template):
        parts.append(re.escape(literal))
        if field is None:
            continue
        if field in fixed:
            parts.append(re.escape(_rendered(fixed[field], conversion, spec or "")))
        else:
            parts.append(".*")
    return re.compile("".join(parts), re.DOTALL)


def meets(refusal: str, fixed: Mapping[str, object], status: int | None, body: bytes) -> bool:
    """True when status is the refusal's and the body's 'reason' or 'error' text fullmatches its template."""
    if status != CATALOGUE[refusal].status:
        return False
    try:
        doc = json.loads(body)
    except (ValueError, UnicodeDecodeError, TypeError):
        return False
    if not isinstance(doc, dict):
        return False
    text = doc.get("reason" if refusal in REASON_KEYS else "error")
    return isinstance(text, str) and template_pattern(refusal, fixed).fullmatch(text) is not None


# --- the run -----------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Slot:
    attempt: InvariantAttempt
    before: tuple[int, ...]
    at: int
    after: tuple[int, ...]
    bracket: tuple[Call, ...]


def _results(r: UnitRun) -> dict[int, CallResult]:
    return {c.index: c for c in r.calls}


def _answered(c: CallResult | None) -> tuple[int | None, bytes]:
    return (None, b"") if c is None else (c.status, c.body)


def _masked(c: CallResult | None) -> tuple[int | None, bytes] | None:
    return None if c is None else (c.status, mask(c.body))


def _records(c: CallResult) -> tuple:
    return (tuple(mask(line) for line in c.log_lines), (c.events[0], mask(c.events[1])),
            (c.wide[0], mask(c.wide[1])))


def _first_difference(a: bytes, b: bytes) -> str:
    for i, (x, y) in enumerate(zip(a, b)):
        if x != y:
            return f"first difference at byte {i}"
    return f"lengths {len(a)} and {len(b)}"


def _ok_answers(results: Mapping[int, CallResult], indexed: Sequence[tuple[int, Call]],
                tools: Sequence[str]) -> dict[str, bytes]:
    """tool -> body of the first of its reads among indexed answered 200, for each tool in tools."""
    out: dict[str, bytes] = {}
    for i, call in indexed:
        c = results.get(i)
        if call.name in tools and call.name not in out and c is not None and c.status == 200:
            out[call.name] = c.body
    return out


def _not_driven(r: UnitRun, label: str) -> list[str]:
    return [f"{label}: history not driven: {why}" for why in r.not_driven]


def _judge(slot: _Slot, rr: Mapping[int, CallResult], rb: Mapping[int, CallResult]) -> list[str]:
    """Every fault of one formed attempt but its rule: a refusal of another rule is reported, never a fault."""
    faults: list[str] = []
    R, B = rr.get(slot.at), rb.get(slot.at)
    running, rebuilt = _answered(R), _answered(B)
    if running[0] is None or not 400 <= running[0] <= 499:
        faults.append(f"wrong attempt: the running unit answered {running[0]} {running[1][:300]!r}, "
                      f"not a refusal")
    if rebuilt != running:
        faults.append(f"refusal differs: running {running[0]} {running[1][:300]!r}, rebuilt {rebuilt[0]} "
                      f"{rebuilt[1][:300]!r}: {_first_difference(running[1], rebuilt[1])}")
    for label, res in (("running", rr), ("rebuilt", rb)):
        for bi, ai, call in zip(slot.before, slot.after, slot.bracket):
            before, after = _masked(res.get(bi)), _masked(res.get(ai))
            if before is None or after is None:
                faults.append(f"{label}: read {call.name} {call.path} has no result")
            elif before != after:
                faults.append(f"{label}: read {call.name} {call.path} after the attempt differs from before: "
                              f"{_first_difference(before[1], after[1])}")
        c = res.get(slot.at)
        if c is None:
            faults.append(f"{label}: the attempt has no result")
        elif c.changed:
            faults.append(f"{label}: the attempt changed store files {[rel for rel, _ in c.changed]}")
    if R is not None and B is not None and _records(R) != _records(B):
        faults.append("records differ: the rebuilt unit's log lines, events or wide read after the attempt "
                      "are not the running unit's under mask")
    return faults


def bracket(project: str, facts_answers: Sequence[CallResult],
            read_calls: Callable[[str], tuple[Call, ...]] | None) -> tuple[Call, ...]:
    """The reads sent before and after each attempt on project: read_calls(project) when given; else
    project_reads(project), then its reads with further parameters, the values taken from facts_answers, the
    facts run's answers to project_reads(project)."""
    if read_calls is not None:
        return tuple(read_calls(project))
    names = tuple(dict.fromkeys(x for further in FURTHER_PARAMS.values() for x in further))
    values = param_values([c.body for c in facts_answers], names)[0]
    return project_reads(project) + tuple(c for c in project_reads(project, values) if FURTHER_PARAMS[c.name])


def run(running: UnitCommand, rebuilt: UnitCommand, check_root, pristine_store, pristine_prompts, own_env,
        read_calls: Callable[[str], tuple[Call, ...]] | None = None) -> InvariantsReport:
    """The invariants check: read the facts, build the attempts, run both units over them and judge."""
    check_root, pristine_store, pristine_prompts = str(check_root), str(pristine_store), str(pristine_prompts)
    session = open_session(own_env)
    try:
        def drive(history: ReplayHistory, cmd: UnitCommand, unit: str, setting: RunSetting) -> UnitRun:
            return unit_run(history, cmd, unit, setting, check_root, pristine_store, pristine_prompts, own_env,
                            session.standin, session.neighbour)

        projects = stored_projects(pristine_store)
        # The facts: the project reads of every stored project then the store read, then the detail reads.
        reads_of = {p: project_reads(p) for p in projects}
        facts_calls: list[Call] = []
        at_of: dict[str, list[tuple[int, Call]]] = {}
        for p in projects:
            for call in reads_of[p]:
                at_of.setdefault(p, []).append((len(facts_calls), call))
                facts_calls.append(call)
        store_at = len(facts_calls)
        facts_calls.append(store_call())
        facts_run = drive(ReplayHistory("invariants facts", INVARIANTS_SCRIPT, tuple(facts_calls)),
                          running, "running", RunSetting("facts"))
        fr = _results(facts_run)
        answers = {p: _ok_answers(fr, at_of.get(p, []), FACT_READS) for p in projects}
        store = fr.get(store_at)
        requests = store.body if store is not None and store.status == 200 else None
        detail_calls: list[Call] = []
        details_at: dict[str, list[int]] = {}
        spine_tool = FACT_SOURCES["spine"].tool
        for p in projects:
            spine = answers[p].get(spine_tool)
            ids = {el["id"] for el in elements(spine, "spine") if isinstance(el["id"], str)} \
                if spine is not None else set()
            for x in by_id(ids, lambda i: i):
                details_at.setdefault(p, []).append(len(detail_calls))
                detail_calls.append(detail_call(p, x))
        details_run = drive(ReplayHistory("invariants details", INVARIANTS_SCRIPT, tuple(detail_calls)),
                            running, "running", RunSetting("details"))
        dr = _results(details_run)
        facts: dict[str, Facts] = {}
        for p in projects:
            bodies = [c.body for c in (dr.get(i) for i in details_at.get(p, [])) if c is not None and c.status == 200]
            facts[p] = facts_of(p, answers[p], bodies, requests)

        # The bracket reads, fixed once from the pristine state.
        brackets = {p: bracket(p, [c for c in (fr.get(i) for i, _ in at_of.get(p, [])) if c is not None],
                               read_calls)
                    for p in projects}

        # The attempts, built once before any judged run.
        attempts = tuple(a for p in projects for a in build(facts[p]))
        calls: list[Call] = []
        slots: list[_Slot] = []

        def place(a: InvariantAttempt) -> None:
            assert a.call is not None
            reads = brackets[a.project]
            before = tuple(range(len(calls), len(calls) + len(reads)))
            calls.extend(reads)
            at = len(calls)
            calls.append(a.call)
            after = tuple(range(len(calls), len(calls) + len(reads)))
            calls.extend(reads)
            slots.append(_Slot(a, before, at, after, reads))

        for a in attempts:
            if a.call is not None:
                place(a)
        judged = ReplayHistory("invariants", INVARIANTS_SCRIPT, tuple(calls))
        not_confirmed = confirm(judged)
        setting = RunSetting(JUDGED_LABEL, keep_files=True)
        on_running = drive(judged, running, "running", setting)
        on_rebuilt = drive(judged, rebuilt, "rebuilt", setting)
        rr, rb = _results(on_running), _results(on_rebuilt)

        expected = {a: (r, fixed) for _, a, _, r, fixed in ATTEMPTS}
        verdicts: list[AttemptVerdict] = []
        other_rule: list[str] = []
        landed = False
        for slot in slots:
            a = slot.attempt
            running_answer = _answered(rr.get(slot.at))
            own = meets(*expected[a.attempt], *running_answer)
            if not own and running_answer[0] is not None and 400 <= running_answer[0] <= 499:
                other_rule.append(f"{a.project}/{a.attempt}")
            faults = [f"history not confirmed: {why}" for why in not_confirmed]
            faults += _not_driven(on_running, "running") + _not_driven(on_rebuilt, "rebuilt")
            faults += _judge(slot, rr, rb)
            verdicts.append(AttemptVerdict(project=a.project, rule=a.rule, attempt=a.attempt,
                                           running=running_answer, rebuilt=_answered(rb.get(slot.at)),
                                           own_rule=own, faults=tuple(faults), after_landed=landed))
            if any(c is not None and c.changed for c in (rr.get(slot.at), rb.get(slot.at))):
                landed = True
        reached = {v.attempt for v in verdicts if v.own_rule}
        unreached = tuple(n for _, n, _, _, _ in ATTEMPTS if n not in reached)
        outbound = tuple(x for r in (facts_run, details_run, on_running, on_rebuilt) for x in outbound_faults(r))
    finally:
        session.close()
    passed = not unreached and not outbound and all(not v.faults for v in verdicts)
    return InvariantsReport(attempts=attempts, verdicts=tuple(verdicts), other_rule=tuple(other_rule),
                            unreached=unreached, no_attempt=NO_ATTEMPT_RULES, outbound=outbound, passed=passed)
