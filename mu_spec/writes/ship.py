"""The Ship part's two write handlers, both lines turns, and the ending's records (S-564).

DelegatedCutHandler is delegated Ship's first turn: every condition evaluated against committed state
and the run registry, reported in CONDITIONS order, then the cut taken through take_cut as the one
cut-log line; a failing condition answers DELEGATED_REFUSED, a refused cut DELEGATED_CUT_REFUSED,
the conditions answer with the cut's whole refusal body last. OutcomeHandler is a run's end: it
stamps the run's Ship-log lines with 'at' and appends them, changing no manifest key. The ending's
one event is formed by outcome_records or failed_records, and never a change line: the press's
change line is written when the press is answered. Constructed only by mu_spec.ship.part.
"""

from __future__ import annotations

import datetime

from mu_spec.codec import (
    SHIP_LOG_NAME,
    LogRecord,
    ProjectRecord,
    new_log_record,
    thaw_value,
)
from mu_spec.refusals import Refused, refuse
from mu_spec.ship.runs import COUNTER_FIELDS, Run, RunRegistry
from mu_spec.writer import Built, IdAllocator, WriteCall
from mu_spec.writes.reasonform import answer_body

CONDITIONS = ("delegation", "ready", "gates", "st_only", "shipped", "tests_assigned")   # evaluated all, reported in this order
CONDITION_FIELDS = {"delegation": ("granted_by",), "ready": ("repo", "token", "idle"),
                    "gates": ("sound", "modules", "dead_ends", "cycle", "dead_blockers"),
                    "st_only": (), "shipped": (), "tests_assigned": ()}
# the events a run's end may record, at most one per run; run_id among the facts of the first two
EVENT_KINDS = ("tickets_emitted", "ship_failed", "tickets_rolled_back")

_ROLLBACK = "rollback"


# -- delegated Ship's conditions and cut -----------------------------------------------------------

def _condition(ok: object, **fields: object) -> dict:
    return {"ok": bool(ok), **fields}


def _flag(value: object) -> dict:
    """A condition the facts answer: a bool, or an object already holding its own 'ok'."""
    value = thaw_value(value)
    if isinstance(value, dict) and "ok" in value:
        return {"ok": bool(value["ok"]), **{k: v for k, v in value.items() if k != "ok"}}
    return _condition(value)


def _seq_of(cut: object) -> int | None:
    cut = thaw_value(cut)
    if cut is None:
        return None
    if isinstance(cut, dict):
        return cut.get("seq")  # type: ignore[return-value]
    return getattr(cut, "seq", None)


def _count(value: object) -> int:
    return len(value) if isinstance(value, (list, tuple)) else 0


class DelegatedCutHandler:
    """A lines turn on the cut log: one fresh instance per auto_ship call."""

    check_order = ()
    refused: Refused | None = None

    def __init__(self, facts: object, runs: RunRegistry, token_held: bool) -> None:
        self._facts = facts
        self._runs = runs
        self._token_held = token_held
        self._check: dict | None = None

    def _conditions(self, state: ProjectRecord) -> dict:
        facts = self._facts
        delegation = thaw_value(facts.delegation(state))  # type: ignore[attr-defined]
        if not isinstance(delegation, dict):
            delegation = {}
        # the running unit names the granter by the grant's actor
        granted_by = delegation["actor"] if "actor" in delegation else delegation.get("granted_by")
        repo = thaw_value(facts.settings(state)).get("repo")  # type: ignore[attr-defined]
        idle = self._runs.in_flight(state.name) is None
        gates: dict = thaw_value(facts.gate_conditions(state))  # type: ignore[attr-defined,assignment]
        return {
            "delegation": _condition(delegation.get("enabled") is True, granted_by=granted_by),
            "ready": _condition(bool(repo) and self._token_held and idle,
                                repo=repo, token=self._token_held, idle=idle),
            "gates": {"ok": bool(gates["ok"]), **{k: gates[k] for k in CONDITION_FIELDS["gates"]}},
            "st_only": _flag(facts.st_only(state)),  # type: ignore[attr-defined]
            "shipped": _flag(facts.shipped(state)),  # type: ignore[attr-defined]
            "tests_assigned": _flag(facts.tests_assigned(state)),  # type: ignore[attr-defined]
        }

    def build(self, state: ProjectRecord, call: WriteCall, doc: dict, ids: IdAllocator,
              at: datetime.datetime) -> Built:
        conditions = self._conditions(state)
        failed = [name for name in CONDITIONS if not conditions[name]["ok"]]
        base_cut = _seq_of(self._facts.latest_cut(state))  # type: ignore[attr-defined]
        check = {"project": state.name, "allowed": not failed, "failed": failed,
                 "base_cut": base_cut, "conditions": conditions}
        self._check = check
        if failed:
            try:
                refuse("DELEGATED_REFUSED", extra={**check, "reason": None}, names=", ".join(failed))
            except Refused as r:
                self.refused = r
                raise
        try:
            return self._facts.take_cut(state, at, call.args.get("note"))  # type: ignore[attr-defined,no-any-return]
        except Refused as c:
            try:
                refuse("DELEGATED_CUT_REFUSED", extra={**check, "cut": answer_body(c)})
            except Refused as r:
                self.refused = r
                raise r from c

    def log_records(self, call: WriteCall, built: Built, at: datetime.datetime) -> tuple[LogRecord, ...]:
        # the running unit's cut_units work_units event, then auto_ship_cut's auto_ship event
        body = built.body
        check = self._check or {}
        project = body.get("project", check.get("project"))
        note = call.args.get("note")
        note = note if isinstance(note, str) else ""
        work_units = {"seq": body.get("seq"), "units": _count(body.get("units")),
                      "unimplemented": _count(body.get("unimplemented")), "note": body.get("note", note)}
        auto_ship = {"actor": call.actor, "note": note, "cut_seq": body.get("seq"),
                     "base_cut": check.get("base_cut"), "conditions": check.get("conditions")}
        return (new_log_record("work_units", project, [], work_units, at),  # type: ignore[arg-type]
                new_log_record("auto_ship", project, [], auto_ship, at))  # type: ignore[arg-type]


# -- a run's end ----------------------------------------------------------------------------------

def _stamped(line: dict, at: float) -> dict:
    """line with 'at' placed right after 'seq', its other keys in their order."""
    out: dict = {}
    for key, value in line.items():
        if key == "at":
            continue
        out[key] = value
        if key == "seq":
            out["at"] = at
    if "at" not in out:
        out["at"] = at
    return out


class OutcomeHandler:
    """A lines turn on the Ship log: one fresh instance per ended run that has Ship-log lines."""

    check_order = ()
    refused: Refused | None = None

    def __init__(self, run: Run, runs: RunRegistry, result: dict, lines: tuple[dict, ...]) -> None:
        if not lines:
            raise ValueError("an outcome turn needs at least one Ship-log line")
        self._run = run
        self._runs = runs
        self._result = result
        self._lines = tuple(lines)
        self._appended: tuple[dict, ...] = ()

    def build(self, state: ProjectRecord, call: WriteCall, doc: dict, ids: IdAllocator,
              at: datetime.datetime) -> Built:
        stamp = at.timestamp()
        self._appended = tuple(_stamped(dict(line), stamp) for line in self._lines)
        return Built(self._result, 200, appends={SHIP_LOG_NAME: self._appended})

    def log_records(self, call: WriteCall, built: Built, at: datetime.datetime) -> tuple[LogRecord, ...]:
        self._runs.note_commit(self._run)
        return outcome_records(self._run, self._result, at)

    def appended(self) -> tuple[dict, ...]:
        return self._appended


def ending_kind(run: Run, result: dict | None) -> str | None:
    """The EVENT_KINDS member a run's end records, None when it records no event."""
    if result is None:
        return "ship_failed"
    if run.kind == _ROLLBACK:
        return "tickets_rolled_back" if result.get("rolled_back") is True else None
    return "tickets_emitted" if result.get("emitted") is True else "ship_failed"


def _press_cut_seq(run: Run) -> int | None:
    """The cut the press read, the running unit's fallback when the result names none."""
    inputs = run.inputs
    if run.kind == _ROLLBACK:
        given = getattr(inputs, "cut_seq", None)
        return given if given is not None else getattr(inputs, "latest_cut_seq", None)  # type: ignore[no-any-return]
    return _seq_of(getattr(inputs, "cut", None))


def _run_counts(run: Run, result: dict) -> dict:
    """The result's counts, else how far the run got by its own counters (record_ship_finish)."""
    counts = result.get("counts")
    if counts:
        return dict(counts)
    return {k: run.counters[k] for k in COUNTER_FIELDS if run.counters.get(k) is not None}


def _failed_facts(run: Run, result: dict, error: str | None) -> dict:
    outcome = {"error": error} if error else {"reason": result.get("reason")}
    return {"run_id": run.run_id, "cut_seq": result.get("cut_seq", _press_cut_seq(run)),
            **_run_counts(run, result), **outcome}


def outcome_records(run: Run, result: dict | None, at: datetime.datetime) -> tuple[LogRecord, ...]:
    """() or the ending's one event; never a change line."""
    kind = ending_kind(run, result)
    if kind is None:
        return ()
    if kind == "tickets_rolled_back":
        assert result is not None
        facts = {"repo": result["repo"], "cut_seq": result["cut_seq"], **result["counts"]}
    elif kind == "tickets_emitted":
        assert result is not None
        facts = {"repo": result.get("repo"), "cut_seq": result.get("cut_seq", _press_cut_seq(run)),
                 "run_id": run.run_id, **result.get("counts", {})}
    else:
        facts = _failed_facts(run, result or {}, None if result is not None else run.error)
    return (new_log_record(kind, run.project, [], facts, at),)


def failed_records(run: Run, error: str, at: datetime.datetime) -> tuple[LogRecord]:
    """The ship_failed event alone, for a run whose Ship-log append raised."""
    return (new_log_record("ship_failed", run.project, [], _failed_facts(run, {}, error), at),)
