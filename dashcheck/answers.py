"""The recorded action answers the page's forms are held to, dashcheck.answers (S-227).

Acceptance and test only; never imported by mu_spec. from_verdicts takes both units' answers to every
action check case, from_forward the rebuilt unit's answers the forwarding stand-in read; answer_faults
holds each success to its action's confirmation keys and each other answer to one of its action's
refusal forms, over the tables read_tables prints. Nothing is raised: every failure is a fault string.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from actioncheck import ActionVerdict
from dashcheck.forward import Forwarded

SKIPPED_ACTION = "rollback_tickets"   # its presses are left wholly to the Ship check
UNITS = ("running", "rebuilt")


@dataclass(frozen=True)
class AnswerRecord:
    unit: str            # 'running' or 'rebuilt'
    action: str          # an ACTION_NAMES member
    status: int
    body: bytes          # as the unit sent it
    source: str          # 'case:<action>/<case>' for an action check case, 'forward:<n>' for a stand-in log entry


def from_verdicts(verdicts: Sequence[ActionVerdict]) -> tuple[AnswerRecord, ...]:
    """Per verdict whose action is not rollback_tickets, one record from each unit's own answer."""
    records = []
    for v in verdicts:
        if v.action == SKIPPED_ACTION:
            continue
        source = f"case:{v.action}/{v.case}"
        for unit, (status, body) in (("running", v.running_answer), ("rebuilt", v.rebuilt_answer)):
            records.append(AnswerRecord(unit, v.action, status, body, source))
    return tuple(records)


def from_forward(log: Sequence[Forwarded]) -> tuple[AnswerRecord, ...]:
    """Per entry of kind 'action' whose unit_answer is not None, one 'rebuilt' record from it."""
    return tuple(
        AnswerRecord("rebuilt", e.action, e.unit_answer[0], e.unit_answer[1], f"forward:{e.n}")
        for e in log
        if e.kind == "action" and e.action is not None and e.unit_answer is not None
    )


def _json_object(body: bytes) -> dict[str, Any] | None:
    try:
        decoded = json.loads(body)
    except ValueError:   # undecodable bytes or not JSON
        return None
    return decoded if isinstance(decoded, dict) else None


def _takes(member: Any, status: int, decoded: dict[str, Any]) -> bool:
    if not isinstance(member, dict) or member.get("status") != status:
        return False
    field, pattern = member.get("field"), member.get("pattern")
    text = decoded.get(field) if isinstance(field, str) else None
    return isinstance(text, str) and isinstance(pattern, str) and re.fullmatch(pattern, text) is not None


def _record_fault(tables: dict[str, Any], r: AnswerRecord) -> str | None:
    where = f"{r.unit} {r.action} {r.source}"
    decoded = _json_object(r.body)
    if 200 <= r.status <= 299:
        if decoded is None:
            return f"{where}: {r.status} body is not a JSON object"
        missing = [k for k in tables["confirm_keys"].get(r.action, []) if k not in decoded]
        if missing:
            return f"{where}: {r.status} body lacks confirm keys {missing}"
        return None
    if decoded is not None and any(_takes(m, r.status, decoded) for m in tables["refusal_forms"].get(r.action, [])):
        return None
    return f"{where}: {r.status} answer {r.body[:200]!r} matches no refusal form of the action"


def answer_faults(tables: dict, records: Sequence[AnswerRecord]) -> list[str]:
    """One fault per failure, each naming unit, action and source; an action with no record from a unit is 'no answers'."""
    faults: list[str] = []
    for action in tables["action_names"]:
        for unit in UNITS:
            if not any(r.unit == unit and r.action == action for r in records):
                faults.append(f"{unit} {action}: no answers")
    for r in records:
        fault = _record_fault(tables, r)
        if fault is not None:
            faults.append(fault)
    return faults
