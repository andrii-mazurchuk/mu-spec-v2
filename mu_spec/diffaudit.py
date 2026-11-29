"""The diff audit: touched paths matched to the stored module declarations as text only (S-528).

The paths come from the call and the declarations from the project record, read without changing
it; nothing else is read. No path is opened, stat'ed, resolved or listed, and no process is
started, so whether a path exists, what it holds and whether a git repository is around it cannot
change the answer.

The running unit's audit takes each touched path as given: it keeps a string that is not blank once
stripped and compares it, unchanged, with the declared paths. Declared paths are the record's
modules that implement a spec entry, which is the write set its plan derives from the whole spec
layer when the call names neither 'editable_paths' nor 'since'.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from mu_spec.codec import ProjectRecord
from mu_spec.order import names_sorted

SPEC = "S"
SEPARATORS = ("-", "·")

CLEAN_DETAIL = "every touched file was declared"
UNDECLARED_DETAIL = (
    "files were touched that no changed spec entry accounts for: "
    "either the planner missed a dependency or the executor freelanced"
)


def normalise(path: str) -> str:
    # the running unit compares a touched path as it was given: no separator, case or '..' rewrite
    return path


def _is_spec(identifier: object) -> bool:
    """A stored identifier at spec with a number above 0, the whole spec layer's diff from mark 0."""
    if not isinstance(identifier, str):
        return False
    text = identifier.strip()
    if len(text) < 3 or text[0] != SPEC or text[1] not in SEPARATORS:
        return False
    digits = text[2:]
    return all("0" <= ch <= "9" for ch in digits) and int(digits, 10) > 0


def _editable(record: ProjectRecord) -> list[str]:
    modules = record.doc.get("modules")
    if not isinstance(modules, Mapping):
        return []
    return names_sorted(
        path for path, ids in modules.items()
        if isinstance(ids, Sequence) and not isinstance(ids, str) and any(_is_spec(i) for i in ids)
    )


def match(record: ProjectRecord, paths: Sequence[str]) -> Mapping[str, object]:
    touched = list(dict.fromkeys(normalise(p) for p in paths if isinstance(p, str) and p.strip()))
    editable = _editable(record)
    declared = set(editable)
    undeclared = names_sorted(p for p in touched if p not in declared)
    seen = set(touched)
    return {
        "project": record.name,
        "clean": not undeclared,
        "undeclared": undeclared,
        "declared_untouched": [p for p in editable if p not in seen],
        "detail": CLEAN_DETAIL if not undeclared else UNDECLARED_DETAIL,
    }
