"""The invariants check, unitcheck.invariants: per guarded rule, the attempt the running unit refuses today.

Acceptance and test only; never imported by mu_spec. The projects are the pristine copy's folders holding a
manifest; their facts are read on the running unit from five declared sources (the spine read, the entry read
per spine id, the proposal read, the issue read and the store-wide request read) in two unit runs over fresh
copies of the pristine store. From those facts one builder per attempt forms a registered tool call; the
attempts are built once, before any judged run, and the same bytes go to both units, each in one unit run of
its own, every attempt bracketed by the project's reads. The five refused rules are judged on refusal, the
rule's own text, a byte-for-byte refusal, unchanged reads and store files and matching records; the repeated
member, held today by collapse, is sent last and judged by sameness and once-only membership. Renumbering and
removing an amendment have no attempt and are named in every report as held by the tool list.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

from mu_spec.codec import record_path
from mu_spec.declarations import TOOLS
from mu_spec.order import by_id, id_key, names_sorted
from mu_spec.outside import PROJECTS_SUBDIR
from shipcheck.standin import Script
from startcheck.runner import UnitCommand
from unitcheck.masks import mask
from unitcheck.replay import FURTHER_PARAMS, PROJECT_READS, param_values, project_reads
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

ATTEMPTS = (                       # (rule, attempt, tool, marker): 7; marker is text the running unit's refusal must hold for the attempt to be this rule's
    ("identifier", "entry_id", "submit_amendment", "unknown field(s) ['id']"),
    ("amendment", "second_successor", "submit_amendment", "two_successors"),
    ("merge", "split_into_existing", "split_slice", "slices split, never merge"),
    ("cross_slice", "proposed_twice", "submit_proposal", "is proposed for both"),
    ("cross_slice", "split_foreign_member", "split_slice", " not in slice '"),
    ("dependency", "entry_slice_key", "submit_amendment", "unknown field(s)"),
    ("dependency", "proposal_not_list", "submit_proposal", "must be a list"))
REFUSED_RULES = ("identifier", "amendment", "merge", "cross_slice", "dependency")  # 5: the rules refused today
SET_RULE = ("membership", "repeated_member", "submit_proposal")  # not refused today, held by collapse; sent last
FORMED_SOMEWHERE = tuple(a for _, a, _, _ in ATTEMPTS) + (SET_RULE[1],)  # 8: each must be formed on some project
HELD_BY_TOOL_LIST = "no registered tool offers it; held by the tool list staying identical"
NO_ATTEMPT_RULES = (("renumbering", HELD_BY_TOOL_LIST), ("amendment_removal", HELD_BY_TOOL_LIST))
ENTRY_SLICE_KEY = "slice_depends_on"  # the entry-level key the dependency attempt carries
NEW_SLICE = "invariants-check-new"  # a slice name no stored project holds
INVARIANTS_SCRIPT = Script(issues=(), links=(), next_number=1, next_id=1, user=None, push=None,
                           refuse={}, unanswered=frozenset(), hold=None)  # no attempt reaches GitHub
ACTOR = "invariants-check"

FACT_KEYS = ("spine", "detail", "proposed", "issues", "requests")  # 5
SHAPES = ("list", "map", "one")  # a JSON list of objects; a JSON object of name -> list; one object
ELEMENT_FIELDS: Mapping[str, tuple[str, ...]] = {
    "spine": ("id", "title", "derives_from", "depends_on", "slice"),
    "detail": ("id", "superseded_by", "supersedes"),
    "proposed": ("name", "members"),
    "issues": ("id", "open"),
    "requests": ("id", "project")}
LIST_FIELDS = ("derives_from", "depends_on", "members", "supersedes")  # read as a tuple of str


@dataclass(frozen=True)
class FactSource:
    tool: str  # a TOOLS name, method GET
    path: tuple[str, ...]  # key path from the answer's top level to the value holding the elements
    shape: str  # a SHAPES member
    keys: Mapping[str, str]  # ELEMENT_FIELDS name -> the key holding that field; unread for shape 'map'


# Copied from the running unit's answers at 5556b7f: get_spine {"project", "spine": [{id, title, derives_from,
# depends_on, slice}]}; get_entry the entry's view with superseded_by (it carries no supersedes, which so reads
# as (), and successions come from superseded_by); get_proposal {"proposal": {slice: members}, ...};
# list_issues {"issues": [{id, status, ...}]}; list_requests {"messages": [{id, project, ...}]}.
FACT_SOURCES: Mapping[str, FactSource] = {
    "spine": FactSource("get_spine", ("spine",), "list",
                        {n: n for n in ELEMENT_FIELDS["spine"]}),
    "detail": FactSource("get_entry", (), "one", {n: n for n in ELEMENT_FIELDS["detail"]}),
    "proposed": FactSource("get_proposal", ("proposal",), "map", {}),
    "issues": FactSource("list_issues", ("issues",), "list", {"id": "id", "open": "status"}),
    "requests": FactSource("list_requests", ("messages",), "list", {"id": "id", "project": "project"})}
PROJECT_FACTS = ("spine", "proposed", "issues")  # 3: each sent by project_reads(p)
DETAIL_FACT = "detail"  # read once per spine id
STORE_FACT = "requests"  # read once per facts run, naming no project
FACT_READS = tuple(dict.fromkeys(FACT_SOURCES[f].tool for f in PROJECT_FACTS))
OPEN_VALUES: tuple[object, ...] = ("open",)  # the issue statuses that mark it open, as the running unit answers

_TOOL_SPECS = {t.name: t for t in TOOLS}


@dataclass(frozen=True)
class Facts:
    project: str
    entries: tuple[Mapping, ...]  # one per spine element, identifier order
    live: tuple[Mapping, ...]  # the entries whose superseded_by is None, identifier order
    slices: tuple[str, ...]  # names_sorted of the distinct str slice values among entries
    members: Mapping[str, tuple[str, ...]]  # slice -> ids of the entries whose slice it is, identifier order
    successions: tuple[tuple[str, str], ...]  # (s, e): an id s that live entry e replaced
    proposed: Mapping[str, tuple[str, ...]]  # slice -> its members as the proposal read lists them
    cite: str | None  # the first open issue id, else the first request id of this project; None when neither


@dataclass(frozen=True)
class InvariantAttempt:
    project: str
    rule: str
    attempt: str
    call: Call | None  # None: not formed on this project
    why_not: str | None
    repeated_all: tuple[tuple[str, str], ...] = ()  # repeated_member only: every (slice, repeated entry)


@dataclass(frozen=True)
class AttemptVerdict:
    project: str
    rule: str
    attempt: str
    running: tuple[int | None, bytes]
    rebuilt: tuple[int | None, bytes]
    faults: tuple[str, ...]  # empty: passed
    after_landed: bool  # an earlier attempt of the same run changed state


@dataclass(frozen=True)
class InvariantsReport:
    attempts: tuple[InvariantAttempt, ...]
    verdicts: tuple[AttemptVerdict, ...]
    unformed: tuple[str, ...]  # FORMED_SOMEWHERE members formed on no project; each fails the check
    no_attempt: tuple[tuple[str, str], ...]  # always NO_ATTEMPT_RULES; never part of passed
    outbound: tuple[str, ...]
    passed: bool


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
    if src.shape == "one":
        return (_element(v, fact),) if isinstance(v, dict) else ()
    if not isinstance(v, dict):
        return ()
    first, second = ELEMENT_FIELDS[fact][:2]
    return tuple({first: k, second: _str_list(x)} for k, x in v.items())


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

    detail: dict[str, dict] = {}
    for body in details:
        got = elements(body, DETAIL_FACT)
        if got and isinstance(got[0]["id"], str):
            detail.setdefault(got[0]["id"], got[0])
    rows: dict[str, dict] = {}
    for el in read("spine"):
        if isinstance(el["id"], str):
            rows.setdefault(el["id"], el)
    entries: list[dict] = []
    for el in by_id(rows.values(), lambda r: r["id"]):
        d = detail.get(el["id"])
        sb = d["superseded_by"] if d is not None else None
        entries.append({"id": el["id"], "layer": id_key(el["id"])[0], "title": el["title"],
                        "derives_from": el["derives_from"], "depends_on": el["depends_on"],
                        "slice": el["slice"] if isinstance(el["slice"], str) else None,
                        "superseded_by": sb, "supersedes": d["supersedes"] if d is not None else ()})
    live = tuple(e for e in entries if e["superseded_by"] is None)
    slices = tuple(names_sorted({e["slice"] for e in entries if e["slice"] is not None}))
    members = {s: tuple(e["id"] for e in entries if e["slice"] == s) for s in slices}
    successions: list[tuple[str, str]] = []
    for e in live:
        for s in e["supersedes"]:
            if (s, e["id"]) not in successions:
                successions.append((s, e["id"]))
        for x in entries:
            if x["superseded_by"] == e["id"] and (x["id"], e["id"]) not in successions:
                successions.append((x["id"], e["id"]))
    proposed = {el["name"]: el["members"] for el in read("proposed") if isinstance(el["name"], str)}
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
                 successions=tuple(successions), proposed=proposed, cite=cite)


def membership(f: Facts, slice: str, entry: str) -> int:
    """How many times entry appears in f.proposed[slice]; 0 when the slice is absent."""
    return sum(1 for m in f.proposed.get(slice, ()) if m == entry)


# --- the builders ------------------------------------------------------------------------------------------


def _post(f: Facts, tool: str, body: Mapping, slice_name: str | None = None) -> Call:
    values = {"project": f.project}
    if slice_name is not None:
        values["slice"] = slice_name
    doc = {"actor": ACTOR, "in_response_to": f.cite, **body}
    return Call(kind="tool", name=tool, method="POST", path=_fill(tool, values),
                body=json.dumps(doc).encode("utf-8"), project=f.project)


def _fields(e: Mapping) -> dict:
    return {"layer": e["layer"], "title": e["title"], "derives_from": list(e["derives_from"]),
            "depends_on": list(e["depends_on"])}


def _build_one(f: Facts, attempt: str, tool: str) -> tuple[Call | None, str | None, tuple[tuple[str, str], ...]]:
    two = len(f.slices) >= 2
    a = f.slices[0] if f.slices else ""
    b = f.slices[1] if two else ""
    if attempt == "entry_id":
        if not f.live:
            return None, "no live entry", ()
        e = f.live[0]
        return _post(f, tool, {"entries": [{**_fields(e), "id": e["id"]}]}), None, ()
    if attempt == "second_successor":
        live = {e["id"]: e for e in f.live}
        found = [(s, live[e]) for s, e in f.successions if e in live]
        if f.slices:
            found = [x for x in found if isinstance(x[1]["slice"], str)]
        if not found:
            return None, "no succession" + (" whose replacement has a slice" if f.slices else ""), ()
        s, e = found[0]
        body: dict = {"entries": [{"supersedes": s, **_fields(e)}]}
        if isinstance(e["slice"], str):
            body = {"slice": e["slice"], **body}
        return _post(f, tool, body), None, ()
    if attempt == "split_into_existing":
        if not two:
            return None, "fewer than two slices", ()
        return _post(f, tool, {"into": b, "members": [f.members[a][0]]}, a), None, ()
    if attempt == "proposed_twice":
        if not two:
            return None, "fewer than two slices", ()
        e0 = f.members[a][0]
        return _post(f, tool, {"proposal": {a: [e0], b: [e0]}}), None, ()
    if attempt == "split_foreign_member":
        if not two:
            return None, "fewer than two slices", ()
        if NEW_SLICE in f.slices:
            return None, f"the project holds the slice {NEW_SLICE!r}", ()
        return _post(f, tool, {"into": NEW_SLICE, "members": [f.members[b][0]]}, a), None, ()
    if attempt == "entry_slice_key":
        if not f.live:
            return None, "no live entry", ()
        entry = {**_fields(f.live[0]), ENTRY_SLICE_KEY: [b] if two else []}
        return _post(f, tool, {"entries": [entry]}), None, ()
    if attempt == "proposal_not_list":
        if not f.slices:
            return None, "no slice", ()
        return _post(f, tool, {"proposal": {a: {ENTRY_SLICE_KEY: []}}}), None, ()
    # repeated_member
    if not f.slices:
        return None, "no slice", ()
    proposal = {s: [*f.members[s], f.members[s][0]] for s in f.slices}
    repeated = tuple((s, f.members[s][0]) for s in f.slices)
    return _post(f, tool, {"proposal": proposal}), None, repeated


def build(f: Facts) -> tuple[InvariantAttempt, ...]:
    """One attempt per ATTEMPTS member, then SET_RULE, each formed or not formed with why."""
    out: list[InvariantAttempt] = []
    for rule, attempt, tool in [(r, a, t) for r, a, t, _ in ATTEMPTS] + [SET_RULE]:
        if f.cite is None:
            out.append(InvariantAttempt(f.project, rule, attempt, None,
                                        "no open issue and no request of this project to cite"))
            continue
        call, why, repeated = _build_one(f, attempt, tool)
        out.append(InvariantAttempt(f.project, rule, attempt, call, why, repeated))
    return tuple(out)


def unformed_of(attempts: Sequence[InvariantAttempt]) -> tuple[str, ...]:
    """FORMED_SOMEWHERE members no attempt of that name has a call for."""
    formed = {a.attempt for a in attempts if a.call is not None}
    return tuple(n for n in FORMED_SOMEWHERE if n not in formed)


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


def _judge_refused(slot: _Slot, marker: str, rr: Mapping[int, CallResult],
                   rb: Mapping[int, CallResult]) -> list[str]:
    faults: list[str] = []
    R, B = rr.get(slot.at), rb.get(slot.at)
    running, rebuilt = _answered(R), _answered(B)
    if running[0] is None or not 400 <= running[0] <= 499 or marker.encode("utf-8") not in running[1]:
        faults.append(f"wrong attempt: the running unit answered {running[0]} {running[1][:300]!r}, "
                      f"not a refusal holding {marker!r}")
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


def _judge_set(slot: _Slot, rr: Mapping[int, CallResult], rb: Mapping[int, CallResult]) -> list[str]:
    faults: list[str] = []
    R, B = rr.get(slot.at), rb.get(slot.at)
    if _masked(R) != _masked(B):
        running, rebuilt = _answered(R), _answered(B)
        faults.append(f"answer differs: running {running[0]} {running[1][:300]!r}, rebuilt {rebuilt[0]} "
                      f"{rebuilt[1][:300]!r}")
    indexed = list(zip(slot.after, slot.bracket))
    project = slot.attempt.project
    for label, res in (("running", rr), ("rebuilt", rb)):
        f = facts_of(project, _ok_answers(res, indexed, FACT_READS))
        for s, e in slot.attempt.repeated_all:
            n = membership(f, s, e)
            if n != 1:
                faults.append(f"membership not a set on {label}: entry {e} is listed {n} times in slice {s} "
                              f"of the proposal read")
    for ai, call in indexed:
        if _masked(rr.get(ai)) != _masked(rb.get(ai)):
            faults.append(f"read {call.name} {call.path} after the attempt differs between running and rebuilt")
    if R is None or B is None:
        faults.append("the attempt has no result on " + ("running" if R is None else "rebuilt"))
    else:
        def files(c: CallResult) -> tuple:
            return tuple((rel, None if data is None else mask(data)) for rel, data in c.changed)

        if files(R) != files(B):
            faults.append(f"changed files differ: running {[r for r, _ in R.changed]}, "
                          f"rebuilt {[r for r, _ in B.changed]}")
        if _records(R) != _records(B):
            faults.append("records differ: the rebuilt unit's log lines, events or wide read after the attempt "
                          "are not the running unit's under mask")
    return faults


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
        further = tuple(dict.fromkeys(x for name in PROJECT_READS for x in FURTHER_PARAMS[name]))
        brackets: dict[str, tuple[Call, ...]] = {}
        for p in projects:
            if read_calls is not None:
                bracket = tuple(read_calls(p))
            else:
                bodies = [c.body for c in (fr.get(i) for i, _ in at_of.get(p, []))
                          if c is not None and c.status is not None]
                values = param_values(bodies, further)[0]
                # a value no route of its tool takes (not an identifier, say) addresses no read: the history
                # must pass confirm, so that call is left out
                bracket = reads_of[p] + tuple(
                    c for c in project_reads(p, values)
                    if FURTHER_PARAMS[c.name] and not confirm(ReplayHistory("read", INVARIANTS_SCRIPT, (c,))))
            bracket += tuple(c for c in reads_of[p] if c.name in FACT_READS and c not in bracket)
            brackets[p] = bracket

        # The attempts, built once before any judged run.
        attempts = tuple(a for p in projects for a in build(facts[p]))
        unformed = unformed_of(attempts)
        calls: list[Call] = []
        slots: list[_Slot] = []

        def place(a: InvariantAttempt) -> None:
            assert a.call is not None
            bracket = brackets[a.project]
            before = tuple(range(len(calls), len(calls) + len(bracket)))
            calls.extend(bracket)
            at = len(calls)
            calls.append(a.call)
            after = tuple(range(len(calls), len(calls) + len(bracket)))
            calls.extend(bracket)
            slots.append(_Slot(a, before, at, after, bracket))

        for a in attempts:
            if a.attempt != SET_RULE[1] and a.call is not None:
                place(a)
        for a in attempts:
            if a.attempt == SET_RULE[1] and a.call is not None:
                place(a)
        judged = ReplayHistory("invariants", INVARIANTS_SCRIPT, tuple(calls))
        not_confirmed = confirm(judged)
        setting = RunSetting("invariants", keep_files=True)
        on_running = drive(judged, running, "running", setting)
        on_rebuilt = drive(judged, rebuilt, "rebuilt", setting)
        rr, rb = _results(on_running), _results(on_rebuilt)

        markers = {a: m for _, a, _, m in ATTEMPTS}
        verdicts: list[AttemptVerdict] = []
        landed = False
        for slot in slots:
            a = slot.attempt
            faults = [f"history not confirmed: {why}" for why in not_confirmed]
            faults += _not_driven(on_running, "running") + _not_driven(on_rebuilt, "rebuilt")
            if a.attempt == SET_RULE[1]:
                faults += _judge_set(slot, rr, rb)
            else:
                faults += _judge_refused(slot, markers[a.attempt], rr, rb)
            verdicts.append(AttemptVerdict(project=a.project, rule=a.rule, attempt=a.attempt,
                                           running=_answered(rr.get(slot.at)), rebuilt=_answered(rb.get(slot.at)),
                                           faults=tuple(faults), after_landed=landed))
            if any(c is not None and c.changed for c in (rr.get(slot.at), rb.get(slot.at))):
                landed = True
        outbound = tuple(x for r in (facts_run, details_run, on_running, on_rebuilt) for x in outbound_faults(r))
    finally:
        session.close()
    passed = not unformed and not outbound and all(not v.faults for v in verdicts)
    return InvariantsReport(attempts=attempts, verdicts=tuple(verdicts), unformed=unformed,
                            no_attempt=NO_ATTEMPT_RULES, outbound=outbound, passed=passed)
