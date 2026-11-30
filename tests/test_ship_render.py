"""mu_spec.ship.render: a work unit's ticket, its fingerprint and its contract digest (T-539, T-540, T-562).

Every ticket is rendered from a small get_work_unit payload built by P. No length,
count or digest is worked by hand: each is computed here from the module's declared
constants and the test's own inputs, and every fingerprint is recomputed with the
stated hashlib and json call.
"""

import copy
import hashlib
import json
import re

import pytest

HEX64 = re.compile(r"^[0-9a-f]{64}$")


def P(key, anchor, write_set, slices=None, follows=None, merge_after=None):
    """A get_work_unit answer for one unit with one entry, the anchor's."""
    return {
        "issued": True,
        "unit": {"key": key, "anchor": anchor, "slices": ["beta", "alpha"] if slices is None else slices},
        "entries": [{"id": anchor, "title": "Render", "purpose": "why", "body": "Body text."}],
        "write_set": write_set,
        "audit": {},
        "follows": [] if follows is None else follows,
        "follows_was": [],
        "merge_after": [] if merge_after is None else merge_after,
        "overlap": [],
        "file_scope": {},
        "justification": [],
        "read_set": [],
        "tests": [],
        "tests_pending": [],
    }


def R(payload, cut_seq=3, extra_labels=("team",), batch=5, completed=frozenset()):
    from mu_spec.ship.render import render_ticket

    return render_ticket(payload, "p", "o/r", cut_seq, extra_labels, batch, completed, None)


def stated_fingerprint(title, out, stable, labels, **dumps):
    """The stated fingerprint text and digest; dumps overrides the json.dumps arguments for a variant."""
    options = {"ensure_ascii": False, "sort_keys": True, **dumps}
    text = json.dumps([title, out, stable, labels], **options)
    return text, hashlib.sha256(text.encode("utf-8")).hexdigest()


def test_title_labels_machine():
    from mu_spec.ship.render import (
        DASH,
        ELLIPSIS,
        LIST_JOIN,
        MACHINE_FIELDS,
        PART_JOIN,
        TITLE_LIMIT,
        RenderRefused,
        labels_of,
        rewrite_citations,
        title_of,
    )

    # 1. Refusals, with their exact texts.
    with pytest.raises(RenderRefused) as raised:
        R({"issued": False})
    assert raised.value.text == "this work unit was not issued, so there is nothing to render: no reason given"
    with pytest.raises(RenderRefused) as raised:
        R({"issued": False, "reason": "gone"})
    assert raised.value.text == "this work unit was not issued, so there is nothing to render: gone"
    with pytest.raises(RenderRefused) as raised:
        R({"issued": True, "unit": {}})
    assert raised.value.text == "a work unit payload must carry its `unit`"

    # 2. Titles.
    assert DASH == " — "
    name = "S-4"

    one = P("S-4", "S-4", ["a.py"])
    assert R(one).title == "S-4 — a.py"
    assert title_of(one) == R(one).title

    none = P("S-4", "S-4", [])
    assert R(none).title == "S-4"
    assert title_of(none) == R(none).title

    p200 = "d/" + "x" * 198
    assert len(p200) == 200
    assert len(name + DASH + p200) > TITLE_LIMIT
    long_one = P("S-4", "S-4", [p200])
    title = R(long_one).title
    assert title == ("S-4 — " + p200)[: TITLE_LIMIT - 1] + ELLIPSIS
    assert len(title) == TITLE_LIMIT
    assert title_of(long_one) == title

    pa = "a" * 57 + ".py"
    pb = "b" * 57 + ".py"
    assert len(name + DASH + f"{pa}, {pb}") > TITLE_LIMIT
    two_long = P("S-4", "S-4", [pa, pb])
    assert R(two_long).title == "S-4 — " + pa + " (+1 more)"
    assert title_of(two_long) == R(two_long).title

    two_short = P("S-4", "S-4", ["a.py", "b.py"])
    assert R(two_short).title == "S-4 — a.py, b.py"
    assert title_of(two_short) == R(two_short).title

    # 3. A revised test unit, and a plain implementation unit.
    revised = P("S-4-T", "S-9", ["t.py"])
    t = R(revised)
    assert t.title == "S-9-T (rev of S-4-T) — t.py"
    assert t.labels == ("mu-spec:S-9", "kind:test", "slice:beta", "slice:alpha", "team")
    assert t.body.split(PART_JOIN)[0] == "> Unit `S-4-T`, live entry `S-9`. Lineage: `S-4` → `S-9`."
    assert labels_of(revised, ("team",)) == t.labels

    plain = P("S-4", "S-4", ["a.py"])
    u = R(plain)
    assert u.labels == ("mu-spec:S-4", "kind:implementation", "slice:beta", "slice:alpha", "team")
    assert u.body.startswith("## Contract")
    assert labels_of(plain, ("team",)) == u.labels

    # 4. The machine block, with a merge-only blocker.
    ticket = R(P("S-4", "S-4", ["a.py"], follows=["S-1"], merge_after=["S-1", "S-2"]))
    m = ticket.machine
    assert list(m) == list(MACHINE_FIELDS) + ["order"]
    assert m["key"] == "S-4"
    assert m["anchor"] == "S-4"
    assert m["project"] == "p"
    assert m["kind"] == "implementation"
    assert m["repo"] == "o/r"
    assert m["cut_seq"] == 3
    assert m["batch"] == 5
    assert m["slices"] == ["beta", "alpha"]
    assert m["write_set"] == ["a.py"]
    assert m["blocked_by"] == ["S-1", "S-2"]
    assert m["order"] == {"S-2": "merge"}

    parts = ticket.body.split(PART_JOIN)
    assert "## Blocked by" in parts
    merge_line = "- `S-2` — merge order: it merges first so main stays green; not a dependency"
    assert any("- `S-1`" in part.split(LIST_JOIN) and merge_line in part.split(LIST_JOIN) for part in parts)
    fence_at = next(i for i, part in enumerate(parts) if part.startswith("```json"))
    fence = "```json\n" + json.dumps(m, indent=2, ensure_ascii=False) + "\n```"
    assert PART_JOIN.join(parts[fence_at:]) == fence
    assert ticket.body.endswith("\n```")

    followed = R(P("S-4", "S-4", ["a.py"], follows=["S-1"], merge_after=["S-1"]))
    assert list(followed.machine) == list(MACHINE_FIELDS)
    assert "order" not in followed.machine
    assert "merge order" not in followed.body

    tm = R(P("S-4-T", "S-9", ["t.py"])).machine
    assert tm["kind"] == "test"
    assert tm["key"] == "S-4-T"
    assert tm["anchor"] == "S-9"

    # 5. Citations of retired ids.
    assert rewrite_citations("see S-3.", {"S-3": "S-8"}) == "see S-8 (was S-3)."
    assert rewrite_citations("see S-3-T.", {"S-3": "S-8"}) == "see S-3-T."
    assert rewrite_citations("see S-8 (was S-3).", {"S-3": "S-8"}) == "see S-8 (was S-3)."
    assert rewrite_citations("see S-3.", None) == "see S-3."


def test_fingerprint_and_contract():
    from mu_spec.ship.render import contract_of, fingerprint_of, render_ticket

    # 1. fingerprint_of against the stated call, and three variants that must differ.
    title = "S-4 — a.py"
    out = ["## Contract", " "]
    stable = {"key": "S-4", "slices": ["core"]}
    labels = ["team", "mu-spec:S-4"]
    assert labels != sorted(labels)
    assert any(ord(c) > 0x7F for c in title)
    text, expected = stated_fingerprint(title, out, stable, sorted(labels))
    got = fingerprint_of(title, out, stable, labels)
    assert got == expected
    assert HEX64.match(got)

    compact, compact_digest = stated_fingerprint(title, out, stable, sorted(labels), separators=(",", ":"))
    assert compact != text
    assert compact_digest != got
    unsorted, unsorted_digest = stated_fingerprint(title, out, stable, labels)
    assert unsorted != text
    assert unsorted_digest != got
    ascii_text, ascii_digest = stated_fingerprint(title, out, stable, sorted(labels), ensure_ascii=True)
    assert ascii_text != text
    assert ascii_digest != got

    # 2. cut_seq and batch move the body and the machine block, never the fingerprint.
    base = P("S-4", "S-4", ["a.py"], slices=["core"])
    a = render_ticket(base, "p", "o/r", 3, ("team",), 5, frozenset(), None)
    b = render_ticket(base, "p", "o/r", 4, ("team",), 6, frozenset(), None)
    assert a.body != b.body
    assert a.fingerprint == b.fingerprint
    assert list(a.machine) == list(b.machine)
    assert {k for k in a.machine if a.machine[k] != b.machine[k]} == {"cut_seq", "batch"}

    # 3. Every one-change variant moves the fingerprint.
    def variant(change):
        payload = copy.deepcopy(base)
        change(payload)
        return payload

    variants = [
        (variant(lambda p: p["unit"].update(slices=["core", "x"])), ("team",)),
        (variant(lambda p: p.update(write_set=["b.py"])), ("team",)),
        (variant(lambda p: p["entries"][0].update(title="Render 2")), ("team",)),
        (variant(lambda p: p["entries"][0].update(purpose="why not")), ("team",)),
        (base, ("team", "later")),
    ]
    for payload, extra in variants:
        assert render_ticket(payload, "p", "o/r", 3, extra, 5, frozenset(), None).fingerprint != a.fingerprint

    # 4. A blank body and no body render alike but fingerprint apart.
    blank = variant(lambda p: p["entries"][0].update(body=" "))
    bodiless = variant(lambda p: p["entries"][0].pop("body"))
    blank_ticket = render_ticket(blank, "p", "o/r", 3, ("team",), 5, frozenset(), None)
    bodiless_ticket = render_ticket(bodiless, "p", "o/r", 3, ("team",), 5, frozenset(), None)
    assert blank_ticket.body == bodiless_ticket.body
    assert blank_ticket.fingerprint != bodiless_ticket.fingerprint

    # 5. contract_of.
    c = contract_of(a.body)
    assert c.startswith("5:")
    assert len(c) == len("5:") + 64
    assert HEX64.match(c[2:])
    assert contract_of(a.body.replace("\n", "\r\n")) == c

    def render(payload):
        return render_ticket(payload, "p", "o/r", 3, ("team",), 5, frozenset(), None).body

    two = copy.deepcopy(base)
    two["entries"] = [
        {"id": "S-4", "title": "Render", "purpose": "why", "body": "Body text."},
        {"id": "S-5", "title": "More", "purpose": "also", "body": "Second body."},
    ]
    rev = copy.deepcopy(two)
    rev["entries"].reverse()
    renumber = {"S-4": "S-14", "S-5": "S-15"}
    ren = copy.deepcopy(two)
    for entry in ren["entries"]:
        entry["id"] = renumber[entry["id"]]
    ren["unit"]["key"] = renumber[ren["unit"]["key"]]
    ren["unit"]["anchor"] = renumber[ren["unit"]["anchor"]]

    two_body, rev_body, ren_body = render(two), render(rev), render(ren)
    assert rev_body != two_body
    assert contract_of(two_body) == contract_of(rev_body) == contract_of(ren_body)

    assert contract_of(render(variant(lambda p: p.update(write_set=["b.py"])))) != c
    assert contract_of(render(variant(lambda p: p["entries"][0].update(body="Body text, changed.")))) != c
    assert contract_of(a.body) == contract_of(b.body)


def test_levels():
    from mu_spec.ship.render import (
        BODY_LIMIT,
        DROP_ORDER,
        LIST_JOIN,
        MAX_LEVEL,
        PENDING_HEADING,
        SCOPE_HEADING,
        SCOPE_LINE,
        SCOPE_NOTE,
        TITLE_LINE,
        entry_text,
    )

    assert BODY_LIMIT == 64512
    assert MAX_LEVEL == 7
    assert DROP_ORDER == ("tests_pending", "read_set", "justification", "tests", "file_scope")

    def with_(tests_pending, file_scope=None):
        payload = P("S-4", "S-4", ["a.py"])
        payload["tests_pending"] = tests_pending
        if file_scope is not None:
            payload["file_scope"] = file_scope
        return payload

    # 1. Small: level 0, nothing omitted.
    t = R(with_(["T-1"]))
    assert t.level == 0
    assert t.omitted == ()
    assert PENDING_HEADING in t.body
    assert "- `T-1`" in t.body
    assert "*Omitted to fit the tracker:*" not in t.body

    # 2. A pending list too large for levels 0..2 is dropped at level 3, and named.
    pending = [f"T-{n}" for n in range(10000, 18000)]
    assert len(LIST_JOIN.join(f"- `{p}`" for p in pending)) > BODY_LIMIT
    t = R(with_(pending))
    assert t.level == 3
    assert len(t.body) <= BODY_LIMIT
    assert "T-10000" not in t.body
    assert "*Omitted to fit the tracker:*" in t.body
    assert len(t.omitted) == 1
    assert "Specified but not yet implemented" in t.omitted[0]

    def C(id, title, body=None):
        contract = {"id": id, "title": title, "unit": id}
        if body is not None:
            contract["body"] = body
        return contract

    # 3. An other contract too large to write out is listed by title from level 1.
    big = "x" * 70000
    small = "x" * 10
    assert len(big) > BODY_LIMIT
    assert entry_text(big, None) == big
    assert entry_text(small, None) == small

    t = R(with_(["T-1"], {"a.py": [C("S-7", "Other", big)]}))
    assert t.level == 1
    assert "x" * 100 not in t.body
    assert "- `S-7` — Other" in t.body
    assert "- `T-1`" in t.body
    assert t.omitted == ()
    assert t.machine["file_scope"] == {"a.py": ["S-7"]}
    assert t.machine["context_ids"] == ["S-7"]

    # 4. Level 0: one written out, one listed for having no body; context_ids stays [].
    t = R(with_([], {"a.py": [C("S-7", "Other", small), C("S-8", "Bare")]}))
    assert t.level == 0
    assert "#### S-7 — Other" in t.body
    assert "- `S-8` — Bare" in t.body
    assert t.machine["file_scope"] == {"a.py": ["S-7", "S-8"]}
    assert t.machine["context_ids"] == []

    # 5. The same with the written-out body too large: level 1 lists both, and names both.
    t = R(with_([], {"a.py": [C("S-7", "Other", big), C("S-8", "Bare")]}))
    assert t.level == 1
    assert "- `S-7` — Other" in t.body
    assert "- `S-8` — Bare" in t.body
    assert "x" * 100 not in t.body
    assert sorted(t.machine["context_ids"]) == ["S-7", "S-8"]

    # 6. A contract whose file is already on main is listed by title, at level 0.
    t = R(with_(["T-1"], {"a.py": [C("S-7", "Other", big)]}), completed=frozenset({"S-7"}))
    assert t.level == 0
    assert "- `S-7` — Other" in t.body
    assert "x" * 100 not in t.body
    assert t.machine["context_ids"] == []

    # 7. Level 7: the scope section leaves the body and is named; its machine fields stay as at level 2.
    ids = [f"S-{n}" for n in range(10000, 10600)]
    long_title = "x" * 100
    assert entry_text(long_title, None) == long_title
    assert len(LIST_JOIN.join(TITLE_LINE.format(id=i, title=long_title) for i in ids)) > BODY_LIMIT
    assert len(LIST_JOIN.join(SCOPE_LINE.format(id=i, title=long_title, path="a.py") for i in ids)) > BODY_LIMIT
    t = R(with_([], {"a.py": [C(i, long_title) for i in ids]}))
    assert t.level == 7
    assert SCOPE_HEADING not in t.body
    assert SCOPE_NOTE not in t.body
    assert "`S-10000`" not in t.body.split("```json")[0]
    assert "*Omitted to fit the tracker:*" in t.body
    assert any(SCOPE_HEADING.removeprefix("## ") in heading for heading in t.omitted)
    assert t.machine["file_scope"] == {"a.py": ids}
    assert sorted(t.machine["context_ids"]) == sorted(ids)
