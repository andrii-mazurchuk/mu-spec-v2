"""The Ship check's judge, shipcheck.judge: its scenarios, the masks, and the check itself.

Acceptance and test only; never imported by mu_spec. Each scenario runs on each unit in turn, the
running unit first: restore the pristine copies, apply the scenario's store preparation, reset the
stand-in to its Script, start the unit, drive the steps, read back, stop. Every start is start_unit:
through the runner's start with the Launcher the caller supplies, or through the stand-in's own
launch when none is supplied. The running unit's request log and answers are the truth; the rebuilt
unit is judged against them request for request, answer for answer and record for record, with only
time values and run ids masked.
"""

from __future__ import annotations

import dataclasses
import json
import os
import pathlib
import re
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from mu_spec.codec import (
    CUT_LOG_NAME,
    SHIP_LOG_NAME,
    ProjectRecord,
    encode_project_line,
    encode_record,
    record_path,
)
from mu_spec.outside import PROJECTS_SUBDIR
from mu_spec.ship.plan import RUN_REASONS
from mu_spec.ship.render import (
    KEY_LABEL_PREFIX,
    KIND_LABELS,
    MACHINE_HEADING,
    SLICE_LABEL,
)
from shipcheck.launch import LaunchError, foreign_names, launch
from shipcheck.standin import IDENTITY_REQUEST, Recorded, Script, StandIn
from startcheck.runner import (
    POLL_S,
    REACH_HOST,
    START_ALLOWANCE_S,
    Launcher,
    Started,
    UnitCommand,
    restore,
    start,
    stop,
)
from startcheck.variants import HEALTHY_PORT, STORE

RUN_ID = re.compile(r"^[0-9a-f]{12}$")
RUN_ID_MARK = "<run>"          # every run id, in answers, the busy message, views and events (iss-1944)
TIME_MARK = "<time>"
TIME_FIELDS = ("started_at", "finished_at", "at")   # wherever they occur in a run view, an emissions line, a record or an event
END_ALLOWANCE_S = 300.0        # longest wait for a run's end; past it the scenario fails, never passes
SCENARIO_PROJECT = "ship-check"   # the one project every scenario's store_prep writes and every scenario but rollback_unknown_project presses
SHIP_VARIANT = "hhhhhh"        # every S-311 value healthy, reached on HEALTHY_PORT
TOKENLESS_VARIANT = "hhhhhm"   # as SHIP_VARIANT with MU_SPEC_GITHUB_TOKEN (VALUE_NAMES index 5) missing
DELEGATED_CONDITIONS = ("delegation", "ready", "gates", "st_only", "shipped", "tests_assigned")   # reported order; 6
RUN_STATE_CONDITIONS = ("ready",)   # no store preparation fails these alone (token from configuration, idle from run state)
PREP_CONDITIONS = tuple(c for c in DELEGATED_CONDITIONS if c not in RUN_STATE_CONDITIONS)   # one store_prep each; 5
SCENARIOS: tuple[str, ...] = (
    "empty_repo", "adopt_open", "already_recorded", "edit_followup_withdraw",
    "create_refused_first", "create_refused_middle", "create_refused_last",
    "order_refused", "order_unanswered", "order_write_timed_out", "order_already_taken", "stale_removal_refused",
    "dropped_removal_refused",
    "no_repo", "no_token", "ship_no_cut", "ship_drift", "ship_bad_waves", "ship_bad_unit", "ship_retired",
    "ship_no_push", "ship_empty_cut", "ship_not_in_cut",
    "rollback_foreign_close", "rollback_pickup", "rollback_read_fails", "rollback_close_refused",
    "rollback_unknown_project",
    "rollback_no_repo", "rollback_no_token", "rollback_no_cut", "rollback_bad_seq", "rollback_nothing",
    "access_dead_token", "access_no_push",
    "busy_second_press", "restart_in_flight",
    "delegated_each_condition_alone", "delegated_conditions_together", "delegated_while_person_run",
    "delegated_creates_none")   # 41 names
RUN_REASON_SCENARIOS = {        # every RUN_REASONS key -> the scenario that drives it; 15 keys, one scenario each
    "no_repo": "no_repo", "no_token": "no_token", "no_cut": "ship_no_cut", "drift": "ship_drift",
    "bad_waves": "ship_bad_waves", "bad_unit": "ship_bad_unit", "retired": "ship_retired", "no_push": "ship_no_push",
    "empty_cut": "ship_empty_cut", "not_in_cut": "ship_not_in_cut",
    "rb_no_repo": "rollback_no_repo", "rb_no_token": "rollback_no_token", "rb_no_cut": "rollback_no_cut",
    "rb_bad_seq": "rollback_bad_seq", "rb_nothing": "rollback_nothing"}
TOKENLESS = ("no_token", "rollback_no_token")   # the scenarios whose units start without the token

assert set(RUN_REASON_SCENARIOS) == set(RUN_REASONS)

_CALL_TIMEOUT_S = 60.0   # one press or read; a unit answers presses at once and runs the work behind them


@dataclass(frozen=True)
class Step:
    kind: str          # 'press_ship', 'press_rollback', 'auto_ship', 'check_access', 'await_end', 'await_hold', 'release', 'restart', 'read'
    args: Mapping[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class Scenario:
    name: str
    store_prep: str    # the named preparation applied to the pristine store copy
    script: Script
    steps: tuple[Step, ...]
    token: bool = True  # False exactly for the TOKENLESS names


@dataclass(frozen=True)
class ScenarioVerdict:
    name: str
    requests_match: bool      # logs equal element by element after masks, IDENTITY_REQUEST removed
    answers_match: bool       # each step's status and body bytes equal after masks
    reads_match: bool         # emission read, project record read and events read back after the last step
    run_ids_well_formed: bool  # every masked id matched RUN_ID, one id per run, distinct across runs
    foreign: tuple[str, ...]  # what the foreign judge reports for either unit's starts; must be empty
    passed: bool              # all four True and foreign empty


ForeignJudge = Callable[[Started], tuple[str, ...]]   # names other than GitHub's fixed host and loopback one start's processes tried to resolve


# -- the store preparations ------------------------------------------------------------------------
#
# One project, SCENARIO_PROJECT, on REPO: one slice holding I-01 <- B-01 <- A-01 <- S-01, S-02, S-03, ids spelled
# as the running unit stores them, the spec entries chained S-01 <- S-02 <- S-03 by depends_on, each
# declared by one module. Its cut, when taken, is seq 1 with the three units in that order and waves,
# S-02 waiting on S-01 and S-03 on S-02. Every cut line is
# the live projection of its members as a cut stores it (bodies, body bytes, edges, per-layer marks),
# so a press drifts only where a preparation means it to. A preparation is a function of nothing: the
# same files on both units, written in the stored layout the Ship part reads, all of them inside the
# project's own directory.

PROJECT = SCENARIO_PROJECT   # the name the action check reads; not a second declaration
UNKNOWN_PROJECT = "ship-check-unknown"   # rollback_unknown_project's press: a name no store holds
REPO = "o/r"
OWNER, NAME = REPO.split("/")
SLICE = "core"
PICKUP = "picked"
UNITS = ("S-01", "S-02", "S-03")
EDGES = {"S-01": [], "S-02": ["S-01"], "S-03": ["S-02"]}
MODULES = {"S-01": "src/one.py", "S-02": "src/two.py", "S-03": "src/three.py"}
BODIES = {"S-01": "", "S-02": "Imports: S-01", "S-03": "Imports: S-02"}
MARKS = {"I": 1, "B": 1, "A": 1, "S": 3}   # the highest live number per layer of the base entries
DEAD_END = "S-09"     # an entry superseding itself: retired, and its chain ends in no live entry
_AT = 1764000000.0   # the time every prepared line carries


def _entry(id_: str, title: str, derives: Sequence[str] = (), depends: Sequence[str] = (), **more: object) -> dict:
    doc: dict = {"id": id_, "layer": id_[0], "title": title, "derives_from": list(derives)}
    if depends:
        doc["depends_on"] = list(depends)
    doc.update(more)
    return doc


def _base_entries() -> dict[str, list[dict]]:
    """Entry file (relative to the project folder) -> its entries, in file order."""
    return {
        "intent.jsonl": [_entry("I-01", "Ship the check's project")],
        f"behaviour/{SLICE}.jsonl": [_entry("B-01", "Issues go out", ["I-01"])],
        f"architecture/{SLICE}.jsonl": [_entry("A-01", "Three modules in a chain", ["B-01"])],
        f"spec/{SLICE}.jsonl": [
            _entry("S-01", "The first module", ["A-01"]),
            _entry("S-02", "The second module", ["A-01"], ["S-01"], body=BODIES["S-02"]),
            _entry("S-03", "The third module", ["A-01"], ["S-02"], body=BODIES["S-03"]),
        ],
    }


def _labels(key: str) -> list[str]:
    """The labels a ticket for one of UNITS carries: its key, its kind, its slice; no project labels."""
    return [KEY_LABEL_PREFIX + key, KIND_LABELS[0], SLICE_LABEL.format(name=SLICE)]


def _cut_line(seq: int = 1, members: Sequence[str] = UNITS) -> dict:
    """The cut of the base entries with members' modules declared, as the running unit stores one."""
    return {"seq": seq, "at": _AT, "note": "", "members": list(members),
            "units": {k: {"anchor": k, "entries": [k], "modules": [MODULES[k]], "slices": [SLICE],
                          "body_bytes": len(BODIES[k].encode("utf-8"))} for k in members},
            "edges": {k: [b for b in EDGES[k] if b in members] for k in members},
            "unimplemented": [k for k in UNITS if k not in members], "stale_modules": [], "untested": list(UNITS),
            "unimplemented_tests": [], "unfollowed_tests": [], "dangling": [], "marks": dict(MARKS)}


def _recorded(number: int, key: str) -> dict:
    """A recorded issue whose fingerprint matches no ticket, so a press reads and edits it."""
    return {"id": number, "number": number, "url": f"https://github.com/{REPO}/issues/{number}",
            "fingerprint": "", "contract": "", "batch": 1, "labels": _labels(key)}


def _ship_line(issues: Mapping[str, int], wired: Sequence[str], seq: int = 1) -> dict:
    return {"seq": seq, "at": _AT, "cut_seq": 1, "repo": REPO,
            "issues": {key: _recorded(number, key) for key, number in issues.items()},
            "wired": list(wired), "keys": "lineage"}


_ALL_RECORDED = {"S-01": 1, "S-02": 2, "S-03": 3}
_ALL_WIRED = ["S-02<-S-01", "S-03<-S-02"]


@dataclass(frozen=True)
class _Prep:
    repo: str | None = REPO
    cut: tuple[dict, ...] = (_cut_line(),)
    ship: tuple[dict, ...] = ()
    delegation: bool = False
    drop_modules: tuple[str, ...] = ()
    entries_added: tuple[tuple[str, dict], ...] = ()   # (entry file, entry) appended after the base entries
    modules_added: tuple[tuple[str, str], ...] = ()    # (path, entry id) declared besides MODULES
    titles: tuple[tuple[str, str], ...] = ()           # (entry id, title) replacing a base entry's title


_RECORDED = _Prep(ship=(_ship_line(_ALL_RECORDED, _ALL_WIRED),))
_DELEGATED = dataclasses.replace(_RECORDED, delegation=True)   # every delegated condition holds
_SPEC_FILE = f"spec/{SLICE}.jsonl"
_NEW_B = (f"behaviour/{SLICE}.jsonl", _entry("B-02", "Issues are kept", ["I-01"]))
_NEW_S = (_SPEC_FILE, _entry("S-04", "A fourth module", ["A-01"]))
_UNASSIGNED_T = ("tests.jsonl", _entry("T-01", "The first module answers", ["S-01"]))
_RETIRED_S = (_SPEC_FILE, _entry(DEAD_END, "A module withdrawn", ["A-01"], supersedes=DEAD_END))
# One per PREP_CONDITIONS member, failing it with every other condition holding. ready has none: a missing
# repo would fail st_only and shipped too (the running unit reads no base cut without one); it fails alone
# in delegated_while_person_run instead.
_DELEGATED_WITHOUT = {
    "delegation": dataclasses.replace(_DELEGATED, delegation=False),
    # S-02 and S-03 recorded, S-01 not: S-02's blocker has no issue, a dead blocker; nothing moved since the cut.
    "gates": dataclasses.replace(_DELEGATED, ship=(_ship_line({"S-02": 2, "S-03": 3}, ["S-03<-S-02"]),)),
    "st_only": dataclasses.replace(_DELEGATED, entries_added=(_NEW_B,)),
    "shipped": dataclasses.replace(_DELEGATED, entries_added=(_NEW_S,), modules_added=(("src/four.py", "S-04"),)),
    "tests_assigned": dataclasses.replace(_DELEGATED, entries_added=(_UNASSIGNED_T,)),
}
assert tuple(_DELEGATED_WITHOUT) == PREP_CONDITIONS

_PREPS: dict[str, _Prep] = {
    "empty_repo": _Prep(),                                    # a repo and a cut; no issue recorded
    "adopt_open": _Prep(),                                    # the same; the stand-in holds the issues
    "already_recorded": _Prep(ship=(_ship_line({"S-01": 1}, []),)),
    "edit_followup_withdraw": _Prep(                          # S-1 open, S-2 closed completed, S-3 left the cut
        cut=(_cut_line(members=UNITS), _cut_line(2, ("S-01", "S-02"))),
        ship=(_ship_line(_ALL_RECORDED, _ALL_WIRED),), drop_modules=("S-03",)),
    "recorded": _RECORDED,
    "recorded_stale_order": _RECORDED,
    "recorded_dropped_order": _Prep(ship=(_ship_line(_ALL_RECORDED, ["S-01<-S-03", *_ALL_WIRED]),)),
    "no_repo": _Prep(repo=None),
    "no_cut": _Prep(cut=()),
    "drift": _Prep(entries_added=(_NEW_S,), modules_added=(("src/four.py", "S-04"),)),
    # S-3's ticket cites DEAD_END in its title; the cut still matches the live units
    "retired": _Prep(entries_added=(_RETIRED_S,), titles=(("S-03", f"The third module, after {DEAD_END}"),)),
    "empty_cut": _Prep(cut=(_cut_line(members=()),), drop_modules=UNITS),   # no module, so no live unit either
    "delegated": _DELEGATED,
    "delegated_without_several": dataclasses.replace(
        _DELEGATED, delegation=False, entries_added=(_NEW_S, _UNASSIGNED_T),
        modules_added=(("src/four.py", "S-04"),)),
    "delegated_unissued": dataclasses.replace(_DELEGATED, ship=(_ship_line({"S-01": 1, "S-02": 2}, ["S-02<-S-01"]),)),
    **{f"delegated_without_{c}": p for c, p in _DELEGATED_WITHOUT.items()},
}


def condition_prep(condition: str) -> str:
    """The store_prep that fails that PREP_CONDITIONS member alone; KeyError for any other name, ready included."""
    if condition not in PREP_CONDITIONS:
        raise KeyError(condition)
    return f"delegated_without_{condition}"


def _write_lines(path: str, docs: Sequence[Mapping]) -> None:
    with open(path, "wb") as f:
        f.writelines(encode_project_line(doc) for doc in docs)


def _prepared(prep: _Prep) -> tuple[dict[str, list[dict]], dict[str, Any]]:
    """A preparation's entry files and project record, written by _prepare."""
    entries = _base_entries()
    for rel, added in prep.entries_added:
        entries.setdefault(rel, []).append(added)
    titles = dict(prep.titles)
    entries = {rel: [{**doc, "title": titles.get(doc["id"], doc["title"])} for doc in docs]
               for rel, docs in entries.items()}
    ids = [doc["id"] for docs in entries.values() for doc in docs]
    retired = {doc["supersedes"] for docs in entries.values() for doc in docs if doc.get("supersedes")}
    modules = {path: [key] for key, path in MODULES.items() if key not in prep.drop_modules}
    modules.update({path: [id_] for path, id_ in prep.modules_added})
    doc: dict[str, Any] = {
        "project": PROJECT,
        "slices": {SLICE: {"members": sorted(i for i in ids if i[0] in "BAS" and i not in retired)}},
        "allocation": {layer: max(int(i[2:]) for i in ids if i[0] == layer) for layer in "IBAST"
                       if any(i[0] == layer for i in ids)},
        "modules": modules,
        "repo": prep.repo,
        "labels": [],
        "pickup": [PICKUP],
    }
    if prep.delegation:
        doc["delegation"] = {"enabled": True, "actor": "ship-check", "at": _AT, "note": ""}
    return entries, doc


def _prepare(store_prep: str, check_root: str) -> None:
    """Write the named preparation's project, SCENARIO_PROJECT's directory and nothing else, into the
    restored store copy under check_root; ValueError, before anything is written, when the copy
    already holds a project of that name."""
    prep = _PREPS[store_prep]
    projects = os.path.join(check_root, STORE, PROJECTS_SUBDIR)
    folder = os.path.join(projects, PROJECT)
    if os.path.lexists(folder):
        raise ValueError(f"the restored copy already holds a project named {PROJECT!r}: {folder}")
    entries, doc = _prepared(prep)
    for rel, docs in entries.items():
        path = os.path.join(folder, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.writelines(json.dumps(entry) + "\n" for entry in docs)
    record_path(pathlib.Path(projects), PROJECT).write_bytes(encode_record(ProjectRecord.from_doc(PROJECT, doc)))
    if prep.cut:
        _write_lines(os.path.join(folder, CUT_LOG_NAME), prep.cut)
    if prep.ship:
        _write_lines(os.path.join(folder, SHIP_LOG_NAME), prep.ship)


# -- the scripts -----------------------------------------------------------------------------------
#
# Indexes count the stand-in's indexed requests (every request but IDENTITY_REQUEST), fixed from the
# plan's request sequence for the scenario's preparation. On 'empty_repo' a person's Ship sends:
#   1 GET the repo, 2 GET the open issues (one page), 3-5 POST an issue for S-1, S-2, S-3,
#   6 POST S-2's order on S-1, 7 POST S-3's order on S-2, then the sweep's and check's reads.
# On 'recorded_stale_order' (every unit recorded, open and this project's, a stale link S-1 <- #3):
#   1 GET the repo, 2 GET the open issues, 3-11 per unit GET, PATCH and GET again (every fingerprint
#   differs; the labels already match), 12 GET S-1's native orders, 13 DELETE its stale order on #3.
# On 'recorded_dropped_order' (as above, but no issue is listed as this project's, so no native read,
# and a recorded order S-1 <- S-3 the cut no longer holds):
#   1, 2, 3-11 as above, 12 DELETE S-1's dropped order on #3.
# On 'recorded' a rollback sends, highest number first: 1 GET #3, 2 PATCH #3, 3 GET #2, 4 PATCH #2, ...

FIRST_CREATE = 3
LAST_CREATE = 5
FIRST_ORDER = 6
STALE_REMOVAL = 13
DROPPED_REMOVAL = 12
REFUSAL = (403, "Resource not accessible by integration")
USER = {"login": "ship-check", "id": 1}


def _body(key: str, project: str = PROJECT) -> str:
    block = json.dumps({"key": key, "project": project}, indent=2)
    return f"{key}\n\n{MACHINE_HEADING}\n\n```json\n{block}\n```"


def _issue(number: int, key: str, state: str = "open", reason: str | None = None, ours: bool = True,
           extra_labels: Sequence[str] = ()) -> dict:
    return {"number": number, "id": number, "state": state, "state_reason": reason,
            "title": f"{key} -- {MODULES[key]}", "body": _body(key) if ours else "",
            "labels": [*_labels(key), *extra_labels]}


_OPEN = tuple(_issue(n, k) for k, n in _ALL_RECORDED.items())
_HELD_LINKS = ((2, 1), (3, 2))


def _script(issues: Sequence[Mapping] = (), links: Sequence[tuple[int, int]] = (), *, user: Mapping | None = USER,
            push: bool | None = True, refuse: Mapping[int, tuple[int, str]] | None = None,
            unanswered: Sequence[int] = (), hold: int | None = None, silent: Sequence[int] = ()) -> Script:
    following = max((int(i["number"]) for i in issues), default=0) + 1
    return Script(tuple(issues), tuple(links), following, following, user, push, dict(refuse or {}),
                  frozenset(unanswered), hold, frozenset(silent))


PRESS = Step("press_ship", {})
ROLLBACK = Step("press_rollback", {})
AUTO = Step("auto_ship", {})
END = Step("await_end", {})


_PROJECT_STEPS = ("press_ship", "press_rollback", "auto_ship", "check_access", "await_end")


def _sc(name: str, prep: str, script: Script, steps: Sequence[Step]) -> Scenario:
    """A scenario whose every press, read and await names SCENARIO_PROJECT unless the step names its own."""
    named = tuple(Step(s.kind, {"project": SCENARIO_PROJECT, **s.args}) if s.kind in _PROJECT_STEPS else s
                  for s in steps)
    return Scenario(name, prep, script, named, name not in TOKENLESS)


def _press(**args: object) -> Step:
    return Step("press_ship", args)


_TWICE = (PRESS, END, PRESS, END)


def _build() -> dict[str, tuple[Scenario, ...]]:
    empty = _script()
    recorded = _script(_OPEN, _HELD_LINKS)
    out: list[Scenario] = [
        _sc("empty_repo", "empty_repo", empty, (PRESS, END)),
        _sc("adopt_open", "adopt_open", _script(_OPEN), (PRESS, END)),
        _sc("already_recorded", "already_recorded", _script(_OPEN[:1]), (PRESS, END)),
        _sc("edit_followup_withdraw", "edit_followup_withdraw",
            _script((_OPEN[0], _issue(2, "S-02", "closed", "completed"), _OPEN[2]), _HELD_LINKS), (PRESS, END)),
        _sc("create_refused_first", "empty_repo", _script(refuse={FIRST_CREATE: (422, "Validation Failed")}),
            (PRESS, END)),
        _sc("create_refused_middle", "empty_repo", _script(refuse={FIRST_CREATE + 1: (422, "Validation Failed")}),
            (PRESS, END)),
        _sc("create_refused_last", "empty_repo", _script(refuse={LAST_CREATE: (422, "Validation Failed")}),
            (PRESS, END)),
        _sc("order_refused", "empty_repo", _script(refuse={FIRST_ORDER: REFUSAL}), _TWICE),
        _sc("order_unanswered", "empty_repo", _script(unanswered=(FIRST_ORDER,)), _TWICE),
        _sc("order_write_timed_out", "empty_repo", _script(silent=(FIRST_ORDER,)), _TWICE),
        _sc("order_already_taken", "empty_repo", _script(links=((2, 1),)), _TWICE),
        _sc("stale_removal_refused", "recorded_stale_order",
            _script(_OPEN, (*_HELD_LINKS, (1, 3)), refuse={STALE_REMOVAL: REFUSAL}), _TWICE),
        _sc("dropped_removal_refused", "recorded_dropped_order",
            _script(tuple(_issue(n, k, ours=False) for k, n in _ALL_RECORDED.items()), (*_HELD_LINKS, (1, 3)),
                    refuse={DROPPED_REMOVAL: REFUSAL}), _TWICE),
        _sc("no_repo", "no_repo", empty, (PRESS, END)),
        _sc("no_token", "empty_repo", empty, (PRESS, END)),
        _sc("ship_no_cut", "no_cut", empty, (PRESS, END)),
        _sc("ship_drift", "drift", empty, (PRESS, END)),
        _sc("ship_bad_waves", "empty_repo", empty, (_press(waves=0), END)),
        _sc("ship_bad_unit", "empty_repo", empty, (_press(unit=5), END)),
        _sc("ship_retired", "retired", empty, (PRESS, END)),
        _sc("ship_no_push", "empty_repo", _script(push=False), (PRESS, END)),
        _sc("ship_empty_cut", "empty_cut", empty, (PRESS, END)),
        _sc("ship_not_in_cut", "empty_repo", empty, (_press(unit="S-09"), END)),
        _sc("rollback_foreign_close", "recorded",
            _script((*_OPEN[:2], _issue(3, "S-03", "closed", "completed"))), (ROLLBACK, END)),
        _sc("rollback_pickup", "recorded", _script((*_OPEN[:2], _issue(3, "S-03", extra_labels=(PICKUP,)))),
            (ROLLBACK, END)),
        _sc("rollback_read_fails", "recorded", _script(_OPEN, refuse={1: (502, "Bad Gateway")}), (ROLLBACK, END)),
        _sc("rollback_close_refused", "recorded", _script(_OPEN, refuse={2: REFUSAL}), (ROLLBACK, END)),
        _sc("rollback_unknown_project", "recorded", _script(_OPEN),
            (Step("press_rollback", {"project": UNKNOWN_PROJECT}), Step("await_end", {"project": UNKNOWN_PROJECT}))),
        _sc("rollback_no_repo", "no_repo", empty, (ROLLBACK, END)),
        _sc("rollback_no_token", "recorded", _script(_OPEN), (ROLLBACK, END)),
        _sc("rollback_no_cut", "no_cut", empty, (ROLLBACK, END)),
        _sc("rollback_bad_seq", "recorded", _script(_OPEN), (Step("press_rollback", {"cut_seq": "x"}), END)),
        _sc("rollback_nothing", "empty_repo", empty, (ROLLBACK, END)),
        _sc("access_dead_token", "empty_repo", _script(user=None), (Step("check_access", {}),)),
        _sc("access_no_push", "empty_repo", _script(push=False), (Step("check_access", {}),)),
        _sc("busy_second_press", "empty_repo", _script(hold=1),
            (PRESS, Step("await_hold", {}), PRESS, Step("release", {}), END)),
        _sc("restart_in_flight", "empty_repo", _script(hold=FIRST_CREATE + 1),
            (PRESS, Step("await_hold", {}), Step("restart", {}), PRESS, END)),
    ]
    out += [_sc("delegated_each_condition_alone", condition_prep(c), recorded, (AUTO, END))
            for c in PREP_CONDITIONS]
    # ready's alone-failure: a person's press held in flight, then delegated Ship, on the store where
    # every condition holds
    held = _script(_OPEN, _HELD_LINKS, hold=1)
    out += [
        _sc("delegated_conditions_together", "delegated_without_several", recorded, (AUTO, END)),
        _sc("delegated_while_person_run", "delegated", held,
            (PRESS, Step("await_hold", {}), AUTO, Step("release", {}), END)),
        _sc("delegated_creates_none", "delegated_unissued", _script(_OPEN[:2], _HELD_LINKS[:1]), (AUTO, END)),
    ]
    table: dict[str, tuple[Scenario, ...]] = {}
    for sc in out:
        table[sc.name] = table.get(sc.name, ()) + (sc,)
    return table


_TABLE = _build()
assert tuple(_TABLE) == SCENARIOS
# the one failed name each delegated run must be refused with on the running unit, by store_prep
_ALONE = {condition_prep(c): c for c in PREP_CONDITIONS}
_ALONE_SCENARIOS = {"delegated_each_condition_alone": None, "delegated_while_person_run": "ready"}


def scenario(name: str) -> Scenario:
    """The named scenario; for delegated_each_condition_alone, its first condition's run."""
    return _TABLE[name][0]


def _runs_of(name: str) -> tuple[Scenario, ...]:
    """Every run a name stands for: one per PREP_CONDITIONS member for the each-alone name."""
    return _TABLE[name]


def variant_of(sc: Scenario) -> str:
    return SHIP_VARIANT if sc.token else TOKENLESS_VARIANT


def _alone(sc: Scenario) -> str | None:
    """The one condition sc's auto_ship answer must name as failed on the running unit, if any."""
    if sc.name not in _ALONE_SCENARIOS:
        return None
    return _ALONE_SCENARIOS[sc.name] or _ALONE[sc.store_prep]


# -- masks -----------------------------------------------------------------------------------------

_JSON_SCALAR = rb'(?:"(?:[^"\\]|\\.)*"|-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?|true|false|null)'
_TIME_VALUE = re.compile(rb'("(?:' + b"|".join(re.escape(n.encode()) for n in TIME_FIELDS) + rb')"\s*:\s*)'
                         + _JSON_SCALAR)
_RUN_ID_VALUE = re.compile(rb'("run_id"\s*:\s*)"(?:[^"\\]|\\.)*"')
_BUSY_RUN = re.compile(rb"\(run ([^)\s\"\\]*)\)")
_BUSY_TEXT = re.compile(r"\(run ([^)\s\"\\]*)\)")


def mask(data: bytes) -> bytes:
    """Every TIME_FIELDS value as TIME_MARK and every run id as RUN_ID_MARK; every other byte kept."""
    data = _mask_times(data)
    data = _RUN_ID_VALUE.sub(lambda m: m.group(1) + b'"' + RUN_ID_MARK.encode() + b'"', data)
    return _BUSY_RUN.sub(b"(run " + RUN_ID_MARK.encode() + b")", data)


def _run_ids(data: bytes) -> list[str]:
    """Every run id in one answer: run_id string values anywhere in its JSON, and busy-message ids."""
    found: list[str] = []
    try:
        doc = json.loads(data)
    except ValueError:
        doc = None

    def walk(value: object) -> None:
        if isinstance(value, dict):
            for k, v in value.items():
                if k == "run_id" and isinstance(v, str):
                    found.append(v)
                walk(v)
        elif isinstance(value, list):
            for v in value:
                walk(v)
        elif isinstance(value, str):
            found.extend(_BUSY_TEXT.findall(value))

    if doc is None:
        found.extend(m.decode("utf-8", "replace") for m in _BUSY_RUN.findall(data))
    else:
        walk(doc)
    return found


def _failed_names(data: bytes) -> object:
    """The failed list of a delegated Ship answer, wherever it sits in the body; None when absent."""
    try:
        doc = json.loads(data)
    except ValueError:
        return None
    pending = [doc]
    while pending:
        value = pending.pop(0)
        if isinstance(value, dict):
            if isinstance(value.get("failed"), list):
                return value["failed"]
            pending.extend(value.values())
        elif isinstance(value, list):
            pending.extend(value)
    return None


def _mask_times(data: bytes) -> bytes:
    """Every TIME_FIELDS value as TIME_MARK and nothing else: a request body's only mask."""
    return _TIME_VALUE.sub(lambda m: m.group(1) + b'"' + TIME_MARK.encode() + b'"', data)


def _comparable(log: Sequence[Recorded]) -> list[tuple]:
    """A log as compared: IDENTITY_REQUEST removed wherever it falls, a body's time values masked."""
    return [(r.method, r.path, r.query, tuple(r.headers), _mask_times(r.body))
            for r in log if (r.method, r.path) != IDENTITY_REQUEST]


# -- one unit's run --------------------------------------------------------------------------------

@dataclass
class _UnitRun:
    log: tuple[Recorded, ...] = ()
    answers: list[tuple[str, int, bytes]] = field(default_factory=list)
    reads: list[tuple[str, int, bytes]] = field(default_factory=list)
    runs: list[str] = field(default_factory=list)   # each accepted press's id, the run it opened, in order
    ids_ok: bool = True
    auto_failed: list[object] = field(default_factory=list)
    timed_out: bool = False
    foreign: list[str] = field(default_factory=list)

    def opened(self, ids: list[str]) -> None:
        """An accepted press: one id, well formed, distinct from every earlier run's; it opens a run."""
        if not ids:
            return
        if len(set(ids)) != 1 or not RUN_ID.match(ids[0]) or ids[0] in self.runs:
            self.ids_ok = False
        self.runs.append(ids[0])

    def current(self, ids: list[str]) -> None:
        """An answer or read reporting the latest run: every id it carries is that run's."""
        if ids and (not self.runs or any(i != self.runs[-1] for i in ids)):
            self.ids_ok = False

    def in_order(self, ids: list[str]) -> None:
        """The events read: each id some run's, the runs' events in the order the runs were opened."""
        at = 0
        for i in ids:
            if i not in self.runs[at:]:
                self.ids_ok = False
                return
            at = self.runs.index(i, at)

    def ids_well_formed(self) -> bool:
        return self.ids_ok


def _call(method: str, path: str, body: Mapping | None = None) -> tuple[int, bytes]:
    url = f"http://{REACH_HOST}:{HEALTHY_PORT}{path}"
    data = None if body is None else json.dumps(body).encode("utf-8")
    headers = {} if data is None else {"Content-Type": "application/json"}
    request = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=_CALL_TIMEOUT_S) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except (urllib.error.URLError, OSError, ValueError):
        return 0, b""


def _healthy() -> bool:
    status, _ = _call("GET", "/health")
    return status == 200


def start_unit(cmd: UnitCommand, sc: Scenario, check_root, own_env, standin: StandIn,
               launcher: Launcher | None) -> Started:
    """The only place this module starts a unit: through the runner's start with launcher, else the
    stand-in's own launch."""
    if launcher is None:
        return launch(cmd, check_root, own_env, standin, token=sc.token)
    started = start(cmd, variant_of(sc), check_root, own_env, launcher)
    if started.outcome != "listening":
        stop(started)
        raise LaunchError(f"{cmd.label} start was {started.outcome!r}, not 'listening': "
                          f"{started.stderr.decode(errors='replace')[-2000:]}")
    deadline = time.monotonic() + START_ALLOWANCE_S
    while not _healthy():
        if time.monotonic() >= deadline:
            stop(started)
            raise LaunchError(f"{cmd.label} did not answer GET /health within {START_ALLOWANCE_S} s")
        time.sleep(POLL_S)
    return started


def _judged_foreign(started: Started, launcher: Launcher | None, foreign: ForeignJudge | None) -> tuple[str, ...]:
    if launcher is not None and foreign is not None:
        return tuple(foreign(started))
    return foreign_names(started)


def _await_end(project: str) -> tuple[int, bytes, bool]:
    """Poll the emission read every POLL_S until it reports the run ended; False past END_ALLOWANCE_S."""
    deadline = time.monotonic() + END_ALLOWANCE_S
    while True:
        status, body = _call("GET", f"/projects/{project}/emit")
        try:
            view = json.loads(body)
        except ValueError:
            view = None
        if isinstance(view, dict) and view.get("running") is False:
            return status, body, True
        if time.monotonic() >= deadline:
            return status, body, False
        time.sleep(POLL_S)


def _await_hold(standin: StandIn) -> bool:
    deadline = time.monotonic() + END_ALLOWANCE_S
    while not standin.held():
        if time.monotonic() >= deadline:
            return False
        time.sleep(POLL_S)
    return True


def _press_body(args: Mapping[str, object]) -> dict:
    return {k: v for k, v in args.items() if k != "project"}


def _run_unit(cmd: UnitCommand, sc: Scenario, check_root, pristine_store, pristine_prompts, own_env,
              standin: StandIn, launcher: Launcher | None, foreign: ForeignJudge | None) -> _UnitRun:
    out = _UnitRun()
    restore(check_root, pristine_store, pristine_prompts)
    _prepare(sc.store_prep, check_root)
    standin.reset(sc.script)
    started = start_unit(cmd, sc, check_root, own_env, standin, launcher)
    try:
        for step in sc.steps:
            project = str(step.args.get("project", SCENARIO_PROJECT))
            answer: tuple[int, bytes] | None = None
            press = False
            if step.kind == "press_ship":
                answer, press = _call("POST", f"/projects/{project}/emit", _press_body(step.args)), True
            elif step.kind == "press_rollback":
                answer, press = _call("POST", f"/projects/{project}/emit/rollback", _press_body(step.args)), True
            elif step.kind == "auto_ship":
                answer, press = _call("POST", f"/projects/{project}/auto_ship", _press_body(step.args)), True
                out.auto_failed.append(_failed_names(answer[1]))
            elif step.kind == "check_access":
                answer = _call("GET", f"/projects/{project}/emit/check")
            elif step.kind == "read":
                answer = _call("GET", str(step.args["path"]))
            elif step.kind == "await_end":
                status, body, ended = _await_end(project)
                answer = (status, body)
                out.timed_out |= not ended
            elif step.kind == "await_hold":
                out.timed_out |= not _await_hold(standin)
            elif step.kind == "release":
                standin.release()
            elif step.kind == "restart":
                stop(started)
                out.foreign.extend(_judged_foreign(started, launcher, foreign))
                started = start_unit(cmd, sc, check_root, own_env, standin, launcher)
            else:
                raise ValueError(f"unknown step kind {step.kind!r} in {sc.name}")
            if answer is not None:
                status, body = answer
                ids = _run_ids(body)
                if press and 200 <= status < 300:
                    out.opened(ids)
                else:
                    out.current(ids)   # await_end, a read, a busy refusal: the run in flight or just ended
                out.answers.append((step.kind, status, mask(body)))
        events = f"/projects/{SCENARIO_PROJECT}/events"
        for path in (f"/projects/{SCENARIO_PROJECT}/emit", f"/projects/{SCENARIO_PROJECT}", events):
            status, body = _call("GET", path)
            if path == events:
                out.in_order(_run_ids(body))
            else:
                out.current(_run_ids(body))
            out.reads.append((path, status, mask(body)))
        out.log = tuple(standin.log())
    finally:
        stop(started)
    out.foreign.extend(_judged_foreign(started, launcher, foreign))
    return out


# -- the check -------------------------------------------------------------------------------------

def run_scenario(sc: Scenario, running: UnitCommand, rebuilt: UnitCommand, check_root, pristine_store, pristine_prompts,
                 own_env, standin: StandIn, launcher: Launcher | None = None,
                 foreign: ForeignJudge | None = None) -> ScenarioVerdict:
    """Run one scenario on the running unit, then the rebuilt one, and judge the rebuilt against it."""
    if launcher is not None and foreign is None:
        raise ValueError("a launcher needs a foreign judge reading its own attempts")
    if rebuilt.hash_seed != running.hash_seed:
        rebuilt = dataclasses.replace(rebuilt, hash_seed=running.hash_seed)
    truth = _run_unit(running, sc, check_root, pristine_store, pristine_prompts, own_env, standin, launcher, foreign)
    judged = _run_unit(rebuilt, sc, check_root, pristine_store, pristine_prompts, own_env, standin, launcher, foreign)
    requests_match = _comparable(truth.log) == _comparable(judged.log)
    answers_match = truth.answers == judged.answers and not truth.timed_out and not judged.timed_out
    alone = _alone(sc)
    if alone is not None and truth.auto_failed != [[alone]]:
        answers_match = False   # a preparation failing a second condition, or none, never passes under alone's name
    reads_match = truth.reads == judged.reads
    ids_ok = truth.ids_well_formed() and judged.ids_well_formed()
    found = tuple(truth.foreign) + tuple(judged.foreign)
    passed = requests_match and answers_match and reads_match and ids_ok and not found
    return ScenarioVerdict(sc.name, requests_match, answers_match, reads_match, ids_ok, found, passed)


def run(names: tuple[str, ...], running, rebuilt, check_root, pristine_store, pristine_prompts, own_env, *,
        standin: StandIn | None = None, launcher: Launcher | None = None,
        foreign: ForeignJudge | None = None) -> tuple[ScenarioVerdict, ...]:
    """Every named scenario in turn, each name's every run; one StandIn of its own when none is given."""
    if launcher is not None and (foreign is None or standin is None):
        raise ValueError("a launcher needs a foreign judge and the standin it is bound to")
    own = standin is None
    used = StandIn() if standin is None else standin
    try:
        return tuple(run_scenario(sc, running, rebuilt, check_root, pristine_store, pristine_prompts, own_env, used,
                                  launcher=launcher, foreign=foreign)
                     for name in names for sc in _runs_of(name))
    finally:
        if own:
            used.close()
