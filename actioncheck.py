"""The differential action check, actioncheck: every person-only action on both units (S-680).

Acceptance and test only; never imported by mu_spec. Every case acts on one project, CASE_PROJECT, the
Ship check's SCENARIO_PROJECT; the unknown_project cases press a name no prepared copy holds. Each case
runs on each unit in turn, the running unit first: restore the pristine copies, prepare the case's named
store preparation, reset the Ship check's stand-in to an empty repository, launch the unit through the
Ship check's launch, POST the action route for case_project(case) with the case's body, read the
stand-in's log, stop, then read back every stored file of that project. The running unit's answer and record are the truth; the rebuilt unit is judged
against them with only the Ship check's masks applied. No case here may start a run, so the stand-in's
log, IDENTITY_REQUEST removed, must be empty on both units. Successful Ship and every rollback press
belong to the Ship check (SHIP_CHECK_CASES), which this check never runs.
"""

from __future__ import annotations

import dataclasses
import json
import os
import pathlib
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field

from mu_spec.actions import ACTION_OWNERS
from mu_spec.codec import (
    PROPOSAL_NAME,
    ProjectRecord,
    encode_record,
    encode_stored_file,
    record_path,
)
from mu_spec.declarations import ACTIONS
from mu_spec.outside import PROJECTS_SUBDIR
from shipcheck import judge
from shipcheck.judge import SCENARIO_PROJECT, SCENARIOS, mask, scenario
from shipcheck.launch import launch
from shipcheck.standin import IDENTITY_REQUEST, Recorded, StandIn
from startcheck.runner import REACH_HOST, UnitCommand, restore, stop
from startcheck.variants import HEALTHY_PORT, STORE

CASE_PROJECT = SCENARIO_PROJECT   # the project every case but unknown_project presses, every preparation writes
PRE_RUN_REFUSALS = ("build_mismatch", "dead_end", "unit_cycle")   # the person's Ship refusals before any run
PRE_RUN_PAIRS = (("build_mismatch", "dead_end"), ("build_mismatch", "unit_cycle"), ("dead_end", "unit_cycle"))
CASES: Mapping[str, tuple[str, ...]] = {    # the cases this check runs, every one of them; 39 in all
    "cut_units": ("ok", "unknown_project", "unsound", "no_modules"),
    "ratify": ("ok", "unknown_project", "no_proposal", "members_not_list", "unreadable_id", "not_an_entry",
               "two_owners", "breaks_structure"),
    "reject": ("ok", "unknown_project", "no_proposal"),
    "set_repo": ("ok", "repo_required", "repo_not_string", "unknown_project", "not_a_repository"),
    "set_labels": ("ok", "labels_required", "unknown_project", "labels_not_list", "label_empty", "label_too_long",
                   "pickup_not_list", "pickup_empty", "pickup_too_long"),
    "set_delegation": ("ok", "delegation_not_bool", "unknown_project"),
    "emit_tickets": (*PRE_RUN_REFUSALS, *("+".join(pair) for pair in PRE_RUN_PAIRS), "unknown_project"),
}
SHIP_CHECK_CASES: Mapping[str, tuple[str, ...]] = {   # action -> the Ship check scenarios that drive it; never run here
    "emit_tickets": ("empty_repo",),
    "rollback_tickets": ("rollback_foreign_close", "rollback_pickup", "rollback_read_fails", "rollback_close_refused",
                         "rollback_unknown_project", "rollback_no_repo", "rollback_no_token", "rollback_no_cut",
                         "rollback_bad_seq", "rollback_nothing"),
}
EMPTY_LOG_ACTIONS = ("cut_units", "ratify", "reject", "set_repo", "set_labels", "set_delegation")
SHIP_PREP_SCENARIOS = ("empty_repo",)   # SHIP_CHECK_CASES['emit_tickets']: their store_prep prepare also applies
PROPOSAL_ACTIONS = ("ratify", "reject")   # cases, unknown_project apart, must find PROPOSAL_NAME among the files

UNKNOWN_PROJECT = judge.UNKNOWN_PROJECT  # a project with no directory on either unit
UNKNOWN_CASE = "unknown_project"

assert {spec.name for spec in ACTIONS} == set(CASES) | set(SHIP_CHECK_CASES) == set(ACTION_OWNERS)
assert all(name in SCENARIOS for names in SHIP_CHECK_CASES.values() for name in names)
assert SHIP_PREP_SCENARIOS == SHIP_CHECK_CASES["emit_tickets"]

_CALL_TIMEOUT_S = 60.0   # one press; every case here answers at once and starts no run


@dataclass(frozen=True)
class ActionCase:
    action: str
    case: str
    store_prep: str                 # the named preparation that raises this case
    body: Mapping[str, object]      # the action's inputs, the project aside (it is in the route)


@dataclass(frozen=True)
class ActionVerdict:
    action: str
    case: str
    status_match: bool
    body_match: bool                       # bytes after mask
    record_match: bool                     # the project's stored files, read after stop, equal after mask
    log_empty: bool                        # the stand-in log, IDENTITY_REQUEST removed, is empty on both units
    passed: bool                           # all four True
    running_answer: tuple[int, bytes] = (0, b"")   # (status, body bytes as the running unit sent them, before mask)
    rebuilt_answer: tuple[int, bytes] = (0, b"")   # (status, body bytes as the rebuilt unit sent them, before mask)


# -- the store preparations ------------------------------------------------------------------------
#
# Every preparation is the Ship check's project (CASE_PROJECT on shipcheck.judge's REPO, one slice holding
# I-01 <- B-01 <- A-01 <- S-01, S-02, S-03, cut once), written in the same stored layout, with what one
# case needs on top: a proposal state, behaviour held unassigned, an unsound graph, no modules, a cut
# whose units loop, or a ticket citing a dead end. 'empty_repo' is the Ship check's own preparation.

_SHIP_PREP = scenario("empty_repo").store_prep
_SLICE_FILE = f"behaviour/{judge.SLICE}.jsonl"
_HELD_FILE = "behaviour/_unassigned.jsonl"
_HELD_B = judge._entry("B-02", "Issues are kept", ["I-01"])   # held unassigned until a ratify files it
_MEMBERS = ["B-01", "A-01", "S-01", "S-02", "S-03"]
_CYCLE_CUT = {**judge._cut_line(), "edges": {"S-01": ["S-03"], "S-02": ["S-01"], "S-03": ["S-02"]}}
_UNSOUND = dataclasses.replace(   # S-04 depends on S-08, which no entry is
    judge._PREPS[_SHIP_PREP],
    entries_added=((f"spec/{judge.SLICE}.jsonl", judge._entry("S-04", "A fourth module", ["A-01"], ["S-08"])),),
    modules_added=(("src/four.py", "S-04"),))
_NO_MODULES = dataclasses.replace(judge._PREPS[_SHIP_PREP], drop_modules=judge.UNITS)
_DEAD_END = judge._PREPS["retired"]   # S-03's ticket cites S-09, retired with no live successor
_UNIT_CYCLE = dataclasses.replace(judge._PREPS[_SHIP_PREP], cut=(_CYCLE_CUT,))
_DEAD_END_CYCLE = dataclasses.replace(_DEAD_END, cut=(_CYCLE_CUT,))


def _pending(proposal: Mapping[str, object]) -> dict:
    return {"status": "pending", "proposal": dict(proposal), "note": ""}


def _write(check_root: str, prep: judge._Prep, proposal: Mapping | None = None, held: Sequence[dict] = ()) -> None:
    """prep's project as the Ship check writes it, plus a proposal state and behaviour held unassigned."""
    projects = os.path.join(check_root, STORE, PROJECTS_SUBDIR)
    folder = os.path.join(projects, CASE_PROJECT)
    entries, doc = judge._prepared(prep)
    if held:
        entries[_HELD_FILE] = list(held)
        top = max(int(e["id"][2:]) for e in held if e["id"][0] == "B")
        doc["allocation"]["B"] = max(doc["allocation"].get("B", 0), top)
    for rel, docs in entries.items():
        path = os.path.join(folder, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.writelines(json.dumps(entry) + "\n" for entry in docs)
    record_path(pathlib.Path(projects), CASE_PROJECT).write_bytes(
        encode_record(ProjectRecord.from_doc(CASE_PROJECT, doc)))
    if prep.cut:
        judge._write_lines(os.path.join(folder, judge.CUT_LOG_NAME), prep.cut)
    if prep.ship:
        judge._write_lines(os.path.join(folder, judge.SHIP_LOG_NAME), prep.ship)
    if proposal is not None:
        with open(os.path.join(folder, PROPOSAL_NAME), "wb") as f:
            f.write(encode_stored_file(PROPOSAL_NAME, proposal))


def _proposed(proposal: Mapping[str, object]) -> Callable[[str], None]:
    return lambda root: _write(root, judge._PREPS[_SHIP_PREP], _pending(proposal), (_HELD_B,))


_PREPARERS: dict[str, Callable[[str], None]] = {
    _SHIP_PREP: lambda root: judge._prepare(_SHIP_PREP, root),
    "cut_unsound": lambda root: _write(root, _UNSOUND),
    "cut_no_modules": lambda root: _write(root, _NO_MODULES),
    # ratify files the held B-02 into the slice that now owns it
    "proposal_pending": _proposed({judge.SLICE: [*_MEMBERS, "B-02"]}),
    "proposal_none": lambda root: _write(root, judge._PREPS[_SHIP_PREP], {"status": "none"}, (_HELD_B,)),
    "proposal_members_not_list": _proposed({judge.SLICE: "B-01"}),
    "proposal_unreadable_id": _proposed({judge.SLICE: ["B-01", "not-an-id"]}),
    "proposal_not_an_entry": _proposed({judge.SLICE: ["B-01", "S-99"]}),
    "proposal_two_owners": _proposed({judge.SLICE: ["B-01"], "extra": ["B-01"]}),
    "proposal_breaks_structure": _proposed({"extra": ["S-03"]}),   # S-03 then in core and in extra
    "ship_dead_end": lambda root: _write(root, _DEAD_END),
    "ship_unit_cycle": lambda root: _write(root, _UNIT_CYCLE),
    "ship_dead_end_unit_cycle": lambda root: _write(root, _DEAD_END_CYCLE),
}

_MISMATCHED_BUILD = {"build": "0000000"}   # a prefix of no commit either unit serves
_LABEL_LONG = "x" * 51
_NOTE = {"note": "action check"}
_CASE_TABLE: Mapping[tuple[str, str], tuple[str, Mapping[str, object]]] = {   # (action, case) -> (store_prep, body)
    ("cut_units", "ok"): (_SHIP_PREP, _NOTE),
    ("cut_units", "unknown_project"): (_SHIP_PREP, _NOTE),
    ("cut_units", "unsound"): ("cut_unsound", _NOTE),
    ("cut_units", "no_modules"): ("cut_no_modules", _NOTE),
    ("ratify", "ok"): ("proposal_pending", {}),
    ("ratify", "unknown_project"): ("proposal_pending", {}),
    ("ratify", "no_proposal"): ("proposal_none", {}),
    ("ratify", "members_not_list"): ("proposal_members_not_list", {}),
    ("ratify", "unreadable_id"): ("proposal_unreadable_id", {}),
    ("ratify", "not_an_entry"): ("proposal_not_an_entry", {}),
    ("ratify", "two_owners"): ("proposal_two_owners", {}),
    ("ratify", "breaks_structure"): ("proposal_breaks_structure", {}),
    ("reject", "ok"): ("proposal_pending", {"note": "not this cut"}),
    ("reject", "unknown_project"): ("proposal_pending", {"note": "not this cut"}),
    ("reject", "no_proposal"): ("proposal_none", {"note": "not this cut"}),
    ("set_repo", "ok"): (_SHIP_PREP, {"repo": "o/other"}),
    ("set_repo", "repo_required"): (_SHIP_PREP, {}),
    ("set_repo", "repo_not_string"): (_SHIP_PREP, {"repo": 5}),
    ("set_repo", "unknown_project"): (_SHIP_PREP, {"repo": "o/elsewhere"}),
    ("set_repo", "not_a_repository"): (_SHIP_PREP, {"repo": "not a repository"}),
    ("set_labels", "ok"): (_SHIP_PREP, {"labels": ["team-a"], "pickup": ["taken"]}),
    ("set_labels", "labels_required"): (_SHIP_PREP, {}),
    ("set_labels", "unknown_project"): (_SHIP_PREP, {"labels": ["team-a"]}),
    ("set_labels", "labels_not_list"): (_SHIP_PREP, {"labels": "team-a"}),
    ("set_labels", "label_empty"): (_SHIP_PREP, {"labels": ["  "]}),
    ("set_labels", "label_too_long"): (_SHIP_PREP, {"labels": [_LABEL_LONG]}),
    ("set_labels", "pickup_not_list"): (_SHIP_PREP, {"labels": ["team-a"], "pickup": "taken"}),
    ("set_labels", "pickup_empty"): (_SHIP_PREP, {"labels": ["team-a"], "pickup": [""]}),
    ("set_labels", "pickup_too_long"): (_SHIP_PREP, {"labels": ["team-a"], "pickup": [_LABEL_LONG]}),
    ("set_delegation", "ok"): (_SHIP_PREP, {"enabled": True, "note": "action check"}),
    ("set_delegation", "delegation_not_bool"): (_SHIP_PREP, {"enabled": "yes"}),
    ("set_delegation", "unknown_project"): (_SHIP_PREP, {"enabled": True}),
    ("emit_tickets", "build_mismatch"): (_SHIP_PREP, _MISMATCHED_BUILD),
    ("emit_tickets", "dead_end"): ("ship_dead_end", {}),
    ("emit_tickets", "unit_cycle"): ("ship_unit_cycle", {}),
    ("emit_tickets", "build_mismatch+dead_end"): ("ship_dead_end", _MISMATCHED_BUILD),
    ("emit_tickets", "build_mismatch+unit_cycle"): ("ship_unit_cycle", _MISMATCHED_BUILD),
    ("emit_tickets", "dead_end+unit_cycle"): ("ship_dead_end_unit_cycle", {}),
    ("emit_tickets", "unknown_project"): (_SHIP_PREP, {}),
}

assert list(_CASE_TABLE) == [(a, c) for a in CASES for c in CASES[a]]


def cases() -> tuple[ActionCase, ...]:
    """Exactly one ActionCase per CASES member, in CASES order."""
    return tuple(ActionCase(a, c, *_CASE_TABLE[(a, c)]) for a in CASES for c in CASES[a])


PREP_NAMES: frozenset[str] = frozenset(
    {c.store_prep for c in cases()} | {scenario(n).store_prep for n in SHIP_PREP_SCENARIOS})

assert PREP_NAMES == set(_PREPARERS)


def case_project(case: ActionCase) -> str:
    """CASE_PROJECT, except for an unknown_project case: a name the prepared copy holds no project of."""
    return UNKNOWN_PROJECT if case.case == UNKNOWN_CASE else CASE_PROJECT


def prepare(store_prep: str, check_root: str) -> None:
    """Apply the named preparation (a PREP_NAMES member) to the restored store copy under check_root,
    writing CASE_PROJECT's directory and nothing else; KeyError for a name outside PREP_NAMES and
    ValueError when the copy already holds CASE_PROJECT, each before anything is written."""
    if store_prep not in PREP_NAMES:
        raise KeyError(store_prep)
    folder = project_dir(check_root, CASE_PROJECT)
    if os.path.lexists(folder):
        raise ValueError(f"the restored copy already holds a project named {CASE_PROJECT!r}: {folder}")
    _PREPARERS[store_prep](check_root)


# -- the record ------------------------------------------------------------------------------------

def project_dir(check_root: str, project: str) -> str:
    """The project's directory in the unit's store copy."""
    return os.path.join(check_root, STORE, PROJECTS_SUBDIR, project)


def stored_files(check_root: str, project: str) -> dict[str, bytes] | None:
    """Relative '/'-separated path -> bytes, every regular file under project_dir; None when it is absent."""
    top = project_dir(check_root, project)
    if not os.path.isdir(top):
        return None
    out: dict[str, bytes] = {}
    for folder, _, names in os.walk(top):
        for name in names:
            path = os.path.join(folder, name)
            if os.path.isfile(path):
                with open(path, "rb") as f:
                    out[os.path.relpath(path, top).replace(os.sep, "/")] = f.read()
    return out


def _one_json(data: bytes) -> bool:
    try:
        json.loads(data)
    except ValueError:
        return False
    return True


def masked_file(data: bytes) -> bytes:
    """mask of a one-JSON-value file; otherwise each b'\\n'-separated piece that is one JSON value masked."""
    if _one_json(data):
        return mask(data)
    return b"\n".join(mask(piece) if _one_json(piece) else piece for piece in data.split(b"\n"))


def record_equal(running: dict[str, bytes] | None, rebuilt: dict[str, bytes] | None) -> bool:
    """Both None, or the same paths with every file equal after masked_file."""
    if running is None or rebuilt is None:
        return running is None and rebuilt is None
    if set(running) != set(rebuilt):
        return False
    return all(masked_file(running[p]) == masked_file(rebuilt[p]) for p in running)


# -- one unit's press ------------------------------------------------------------------------------

@dataclass
class _UnitPress:
    answer: tuple[int, bytes] = (0, b"")
    log: tuple[Recorded, ...] = ()
    files: dict[str, bytes] | None = field(default=None)


def _route(action: str, project: str) -> str:
    (spec,) = [s for s in ACTIONS if s.name == action]
    return "/" + spec.path.lstrip("/").replace("{project}", project)


def _post(path: str, body: Mapping[str, object]) -> tuple[int, bytes]:
    """(status, body bytes) as received; (0, b'') when the request was closed with no answer."""
    url = f"http://{REACH_HOST}:{HEALTHY_PORT}{path}"
    request = urllib.request.Request(url, data=json.dumps(dict(body)).encode("utf-8"), method="POST",
                                     headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=_CALL_TIMEOUT_S) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except (urllib.error.URLError, OSError, ValueError):
        return 0, b""


def _press(cmd: UnitCommand, case: ActionCase, check_root: str, pristine_store: str, pristine_prompts: str,
           own_env: Mapping[str, str], standin: StandIn) -> _UnitPress:
    out = _UnitPress()
    project = case_project(case)
    restore(check_root, pristine_store, pristine_prompts)
    prepare(case.store_prep, check_root)
    standin.reset(scenario(_SHIP_PREP).script)
    started = launch(cmd, check_root, own_env, standin)
    try:
        out.answer = _post(_route(case.action, project), case.body)
        out.log = standin.log()
    finally:
        stop(started)
    out.files = stored_files(check_root, project)
    return out


def _log_empty(log: Sequence[Recorded]) -> bool:
    return not [r for r in log if (r.method, r.path) != IDENTITY_REQUEST]


def _verdict(case: ActionCase, truth: _UnitPress, judged: _UnitPress) -> ActionVerdict:
    status_match = truth.answer[0] == judged.answer[0]
    body_match = mask(truth.answer[1]) == mask(judged.answer[1])
    record_match = record_equal(truth.files, judged.files)
    if (case.action in PROPOSAL_ACTIONS and case.case != UNKNOWN_CASE
            and (truth.files is None or PROPOSAL_NAME not in truth.files)):
        record_match = False   # the preparation left no proposal state to judge or rewrite
    log_empty = _log_empty(truth.log) and _log_empty(judged.log)
    passed = status_match and body_match and record_match and log_empty
    return ActionVerdict(case.action, case.case, status_match, body_match, record_match, log_empty, passed,
                         truth.answer, judged.answer)


# -- the check -------------------------------------------------------------------------------------

def run(running, rebuilt, check_root, pristine_store, pristine_prompts, own_env) -> tuple[ActionVerdict, ...]:
    """Every case of cases() on the running unit, then the rebuilt one, each judged against the running."""
    standin = StandIn()
    try:
        verdicts = []
        for case in cases():
            truth = _press(running, case, check_root, pristine_store, pristine_prompts, own_env, standin)
            judged = _press(rebuilt, case, check_root, pristine_store, pristine_prompts, own_env, standin)
            verdicts.append(_verdict(case, truth, judged))
        return tuple(verdicts)
    finally:
        standin.close()
