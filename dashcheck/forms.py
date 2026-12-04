"""The page's action tables against the unit's refusal catalogue, dashcheck.forms (S-473).

Acceptance and test only; never imported by mu_spec. read_tables prints ACTION_NAMES, CONFIRM_KEYS,
REFUSAL_FORMS and CONTROL_VIEWS from the page source with bun; table_faults holds every
REFUSAL_FORMS member's status, field and pattern to CATALOGUE through REFUSAL_PATTERN_RULE applied
here in Python, and every table's key set to ACTION_NAMES.
"""

from __future__ import annotations

import json
import shutil
import string
import subprocess
from typing import Any

from mu_spec.refusals import CATALOGUE, REASON_KEYS

PRINT_SOURCE = "check/printtables.ts"
PRINT_COMMAND = ("bun", "run", PRINT_SOURCE)
TABLE_NAMES = ("action_names", "confirm_keys", "refusal_forms", "control_views")
PATTERN_SPECIALS = "\\^$.*+?()[]{}|/"
FIELD_PATTERN = "[\\s\\S]*?"


class TablesUnreadable(Exception):
    """The print command exited non-zero or printed no JSON object; it halts the run."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def read_tables(source_root: str) -> dict[str, Any]:
    """The tables printed by PRINT_COMMAND run in source_root; keys exactly TABLE_NAMES."""
    runner, *args = PRINT_COMMAND
    command = [shutil.which(runner) or runner, *args]   # bun may be a .cmd shim on Windows
    try:
        done = subprocess.run(command, cwd=source_root, capture_output=True, check=False)
    except OSError as exc:
        raise TablesUnreadable(f"{' '.join(PRINT_COMMAND)} did not start: {exc}") from exc
    if done.returncode != 0:
        err = done.stderr.decode("utf-8", "replace").strip()
        raise TablesUnreadable(f"{' '.join(PRINT_COMMAND)} exited {done.returncode}: {err}")
    out = done.stdout.decode("utf-8", "replace")
    try:
        tables = json.loads(out)
    except ValueError as exc:
        raise TablesUnreadable(f"{' '.join(PRINT_COMMAND)} printed no JSON: {exc}") from exc
    if not isinstance(tables, dict):
        raise TablesUnreadable(f"{' '.join(PRINT_COMMAND)} printed JSON that is not an object")
    if set(tables) != set(TABLE_NAMES):
        raise TablesUnreadable(f"printed keys {sorted(tables)} are not {list(TABLE_NAMES)}")
    return tables


def _escaped(literal: str) -> str:
    return "".join("\\" + c if c in PATTERN_SPECIALS else c for c in literal)


def pattern_of(template: str) -> str:
    """S-217's REFUSAL_PATTERN_RULE: literals with PATTERN_SPECIALS escaped, fields FIELD_PATTERN."""
    out = []
    for literal, field_name, _, _ in string.Formatter().parse(template):
        out.append(_escaped(literal))
        if field_name is not None:
            out.append(FIELD_PATTERN)
    return "^" + "".join(out) + "$"


def _member_faults(action: str, member: Any) -> list[str]:
    if not isinstance(member, dict):
        return [f"{action}: refusal_forms member {member!r} is not an object"]
    name = member.get("name")
    if not isinstance(name, str) or name not in CATALOGUE:
        return [f"{action}: refusal_forms member {name!r} is not a CATALOGUE key"]
    refusal = CATALOGUE[name]
    faults = []
    if member.get("status") != refusal.status:
        faults.append(f"{action}: {name} status {member.get('status')!r}, catalogue {refusal.status}")
    field = "reason" if name in REASON_KEYS else "error"
    if member.get("field") != field:
        faults.append(f"{action}: {name} field {member.get('field')!r}, expected {field!r}")
    pattern = pattern_of(refusal.template)
    if member.get("pattern") != pattern:
        faults.append(f"{action}: {name} pattern {member.get('pattern')!r}, expected {pattern!r}")
    return faults


def table_faults(tables: dict[str, Any]) -> list[str]:
    """One fault per failure, each naming the action and, for a refusal form, the member."""
    faults: list[str] = []
    actions = set(tables["action_names"])
    for table in ("confirm_keys", "refusal_forms", "control_views"):
        keys = set(tables[table])
        for action in sorted(actions - keys):
            faults.append(f"{action}: missing from {table}")
        for action in sorted(keys - actions):
            faults.append(f"{action}: in {table} but not an action name")
    for action, keys in tables["confirm_keys"].items():
        if len(keys) < 1:
            faults.append(f"{action}: no confirm_keys key")
    for action, members in tables["refusal_forms"].items():
        if len(members) < 1:
            faults.append(f"{action}: no refusal_forms member")
        for member in members:
            faults.extend(_member_faults(action, member))
    return faults
