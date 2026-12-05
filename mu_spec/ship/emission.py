"""The emission read's derived values, each a pure function over stored data.

test_uses links a test unit to the implementation units owning what its entries name; the
'shipped' selection and its preview say which units a 'shipped' press creates; unassigned_tests
and undeclared_test_paths list the live T entries no module declares and the rooted paths their
bodies name that no module declares; emission_summaries summarises each Ship line of the Ship log.
Each answers as the running unit at 5556b7f computes it. Text is read exactly as stored: nothing
is respelled, provenance lines are kept and backticks are ordinary boundaries.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping, Sequence
from typing import cast

from mu_spec.codec import ProjectLog
from mu_spec.order import by_id
from mu_spec.refusals import refuse
from mu_spec.ship.render import TEST_SUFFIX

EXERCISES_MARK = "Exercises:"     # a body line starting with it (leading whitespace allowed) names exercised entry ids
EXERCISES_SEP = ","               # the only separator between its items
EXERCISES_ID = re.compile(r"([A-Z])[-·](\d+)")   # fullmatch on one trimmed item: one id in today's or the legacy spelling
PATH_PATTERN = re.compile(r"(?<![\w./-])((?:[\w.-]+/)+(?:[\w-]+(?:\.[\w-]+)*\.\w+)?)(?![\w/-])")   # a path: segments each ending '/', then nothing or a file name with an extension
DOTTED_PATTERN = re.compile(r"\b[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+\b")   # a dotted name: two or more identifier parts joined by '.', a whole word
NEGATIONS = ("no", "not", "never", "without")   # 4
NEGATION_WINDOW = 16              # characters before a path appearance that are checked
NEGATION_PATTERN = re.compile(r"(?i)\b(?:no|not|never|without)\b")   # NEGATIONS as whole words, any case
TEXT_FIELDS = ("title", "purpose", "body")   # the per-entry texts test_uses reads, in this order; 3
SUMMARY_FIELDS = ("seq", "at", "cut_seq", "repo", "issues", "wired")   # one emission summary, in this order; 6
PREVIEW_FIELDS = ("create", "held")   # the shipped preview, in this order; 2
ROLLBACK_KIND = "rollback"


def is_test_key(key: str) -> bool:
    return key.endswith(TEST_SUFFIX)


def body_paths(body: str) -> list[tuple[str, int]]:
    return [(m.group(1), m.start(1)) for m in PATH_PATTERN.finditer(body)]


def dotted_tries(name: str) -> list[str]:
    parts = name.split(".")
    return ["/".join(parts[:k]) for k in range(len(parts), 0, -1)]


def exercised_ids(body: str) -> list[tuple[str, int]]:
    for line in body.splitlines():
        text = line.lstrip()
        if not text.startswith(EXERCISES_MARK):
            continue
        out = []
        for item in text[len(EXERCISES_MARK):].split(EXERCISES_SEP):
            m = EXERCISES_ID.fullmatch(item.strip())
            if m is not None:
                out.append((m.group(1), int(m.group(2))))
        return out
    return []


def negated(body: str, start: int) -> bool:
    return NEGATION_PATTERN.search(body[max(0, start - NEGATION_WINDOW):start]) is not None


def _id_of(identifier: str) -> tuple[str, int] | None:
    m = EXERCISES_ID.fullmatch(identifier.strip())
    return (m.group(1), int(m.group(2))) if m is not None else None


def test_uses(units: Mapping[str, Mapping], texts: Mapping[str, Sequence[str]]) -> dict[str, tuple[str, ...]]:
    """Test unit key -> the implementation units its entries name, sorted in str order."""
    by_path: dict[str, set[str]] = {}
    by_entry: dict[tuple[str, int], set[str]] = {}
    for key, unit in units.items():
        if is_test_key(key):
            continue
        for path in unit.get("modules") or ():
            by_path.setdefault(path, set()).add(key)
        for identifier in unit.get("entries") or ():
            ident = _id_of(identifier)
            if ident is not None:
                by_entry.setdefault(ident, set()).add(key)
    width = len(TEXT_FIELDS)
    out: dict[str, tuple[str, ...]] = {}
    for key in units:
        if not is_test_key(key):
            continue
        found: set[str] = set()
        held = list(texts.get(key) or ())
        for i in range(0, len(held), width):
            title, purpose, body = (list(held[i:i + width]) + [""] * width)[:width]
            title, purpose, body = title or "", purpose or "", body or ""
            for path, _ in body_paths(body):
                found |= by_path.get(path, set())
            for text in (title, purpose, body):
                for dotted in DOTTED_PATTERN.findall(text):
                    for stem in dotted_tries(dotted):
                        found |= by_path.get(stem + ".py", set()) | by_path.get(stem + "/__init__.py", set())
            for ident in exercised_ids(body):
                found |= by_entry.get(ident, set())
        if found:
            out[key] = tuple(sorted(found))
    return out


def shipped_selection(cut: Mapping, live: Collection[str], uses: Mapping[str, Sequence[str]]) -> tuple[str, ...]:
    """The units with no live issue a 'shipped' press creates, sorted in str order."""
    if not live:
        return ()
    order = list(cut.get("members") or ())
    edges = cut.get("edges") or {}
    missing = [k for k in order if k not in live]
    mates = [k for k in missing if not is_test_key(k) and k + TEST_SUFFIX in live]
    mates += [u for t, owners in sorted(uses.items()) if t in live
              for u in owners if u in missing and u not in mates]
    allowed, stack = set(mates), [k for k in order if k in live] + mates
    while stack:
        for blocker in edges.get(stack.pop(), ()) or ():
            if blocker not in allowed:
                allowed.add(blocker)
                stack.append(blocker)
    waited: dict[str, set[str]] = {}
    for key in order:
        for blocker in edges.get(key, ()) or ():
            waited.setdefault(blocker, set()).add(key)
    out = {k for k in missing if k in allowed}
    for leaf in missing:
        if leaf in waited or leaf in out:
            continue
        group = {leaf}
        mate = leaf + TEST_SUFFIX
        if not is_test_key(leaf) and mate in missing and waited.get(mate) == {leaf}:
            group.add(mate)
        if all(b in live or b in out or b in group
               for m in group for b in edges.get(m, ()) or ()):
            out |= group
    return tuple(sorted(out))


def shipped_preview(cut: Mapping, live: Collection[str], uses: Mapping[str, Sequence[str]]) -> dict:
    create = list(shipped_selection(cut, live, uses))
    chosen = set(create)
    held = sum(1 for k in cut.get("members") or () if k not in live and k not in chosen)
    return {"create": create, "held": held}


def unassigned_tests(live_tests: Sequence[str], modules: Mapping[str, Sequence[str]]) -> list[str]:
    declared = {i for ids in modules.values() for i in ids}
    return by_id([t for t in live_tests if t not in declared], lambda t: t)


def undeclared_test_paths(tests: Sequence[tuple[str, str]], modules: Mapping[str, Sequence[str]]) -> list[dict]:
    """{t, path} per rooted, undeclared path a live T body names with one appearance not negated."""
    tops = {path.split("/", 1)[0] for path in modules}

    def declared(path: str) -> bool:
        if path.endswith("/"):
            return any(key.startswith(path) for key in modules)
        return path in modules

    out = []
    for t, body in by_id(tests, lambda pair: pair[0]):
        starts: dict[str, list[int]] = {}
        for path, start in body_paths(body):
            starts.setdefault(path, []).append(start)
        for path, at in starts.items():
            if path.split("/", 1)[0] not in tops or declared(path):
                continue
            if all(negated(body, start) for start in at):
                continue
            out.append({"t": t, "path": path})
    return out


def emission_summaries(ship_log: ProjectLog | None) -> list[dict]:
    """One summary per Ship line of any repository, in stored order; a line that does not parse refuses."""
    if ship_log is None:
        return []
    out = []
    for line in ship_log.lines:
        if line.doc is None:
            refuse("EMISSION_LOG_BAD", location=ship_log.location, n=line.n, detail=line.detail)
        doc = cast(Mapping, line.doc)
        if doc.get("kind") == ROLLBACK_KIND:
            continue
        out.append({"seq": doc["seq"], "at": doc["at"], "cut_seq": doc["cut_seq"], "repo": doc["repo"],
                    "issues": len(doc["issues"]), "wired": len(doc["wired"])})
    return out
