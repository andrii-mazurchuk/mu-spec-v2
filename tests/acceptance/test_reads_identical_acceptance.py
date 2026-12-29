"""Every read answers the same as the running unit, for every project (B-55, reads_identical).

A differential test through S-868's harness, tests.acceptance.differential: neither unit is imported
by this process. differential starts the running unit, then the rebuilt unit, each alone on its own
restored copy of the acceptance store, runs the same call sequence on each and returns both answer
lists; same compares them call by call, numbers under the clock keys at or after each start masked.
Every read is found in the unit's own GET /tools discovery, never written here. Modules under test
are imported inside the tests, so a module not yet written fails only the tests that need it.
"""

import itertools
import json
import re
from pathlib import Path

PLACEHOLDER = re.compile(r"\{([^{}]+)\}")
VALUES_PER_PLACEHOLDER = 3
FIXED_PATHS = ("/health", "/tools", "/actions")
OWN_METRICS = ("store_root", "git_sha")  # this session's or this install's own values, never compared
REFUSED_IDS = ("S-1-T", "Q-1", "B-0", "B-999999")
WORK_UNIT_KEY = "B-01"
ABSENT_PROJECT = "no-such-project-zz"


def decode(raw: bytes) -> object:
    try:
        return json.loads(raw)
    except ValueError:
        return None


def get_tools(raw: bytes) -> list[dict]:
    """The GET tools of a GET /tools answer, in listed order."""
    doc = decode(raw)
    assert isinstance(doc, dict) and isinstance(doc.get("tools"), list), f"GET /tools answered no tool list: {raw!r}"
    return [t for t in doc["tools"] if str(t.get("method", "")).upper() == "GET"]


def placeholders(path: str) -> list[str]:
    return PLACEHOLDER.findall(path)


def project_names(answer) -> list[str]:
    """The project names of a list_projects answer, in code point order."""
    assert answer.status == 200, f"list_projects answered {answer.status}: {answer.body!r}"
    doc = decode(answer.body)
    lists = [v for v in doc.values() if isinstance(v, list)] if isinstance(doc, dict) else [doc]
    assert len(lists) == 1 and isinstance(lists[0], list), f"list_projects holds no single listing: {answer.body!r}"
    return sorted(p if isinstance(p, str) else p["name"] for p in lists[0])


def own_stats(u, answer):
    """The /stats answer with OWN_METRICS dropped from its metrics, and whether its store_root is u's own."""
    doc = decode(answer.body)
    metrics = doc.get("metrics") if isinstance(doc, dict) else None
    if not isinstance(metrics, dict):
        return answer, False
    root = metrics.get("store_root")
    own = isinstance(root, str) and Path(root).resolve() == Path(u.store_root).resolve()
    kept = {k: v for k, v in metrics.items() if k not in OWN_METRICS}
    body = json.dumps({**doc, "metrics": kept}, ensure_ascii=False).encode("utf-8")
    return type(answer)(answer.status, body), own


def strings_under(doc: object, key: str):
    """Every string under key, anywhere in a decoded answer, in document order."""
    if isinstance(doc, dict):
        for k, v in doc.items():
            if k == key and isinstance(v, str):
                yield v
            yield from strings_under(v, key)
    elif isinstance(doc, list):
        for v in doc:
            yield from strings_under(v, key)


def found_values(answers, key: str) -> list[str]:
    """Up to VALUES_PER_PLACEHOLDER distinct strings under key across answers, in the order found."""
    found: list[str] = []
    for a in answers:
        for v in strings_under(decode(a.body), key):
            if v not in found:
                found.append(v)
                if len(found) == VALUES_PER_PLACEHOLDER:
                    return found
    return found


def test_every_read_of_every_project_agrees(acceptance_inputs, tmp_path):
    from tests.acceptance.conftest import fill
    from tests.acceptance.differential import differential, same

    since: dict[str, float] = {}
    own_root: dict[str, bool] = {}
    uncovered: dict[str, list[tuple[str, str]]] = {}

    def seq(u) -> list:
        since[u.label] = u.since
        missed = uncovered[u.label] = []
        answers = [u.request("GET", p) for p in FIXED_PATHS]
        stats, own_root[u.label] = own_stats(u, u.request("GET", "/stats"))
        answers.append(stats)
        reads = get_tools(answers[1].body)
        project_only = [t for t in reads if placeholders(t["path"]) == ["project"]]
        further = [t for t in reads if "project" in placeholders(t["path"]) and placeholders(t["path"]) != ["project"]]
        listed = u.tool("list_projects")
        answers.append(listed)
        for n in project_names(listed):
            step2 = [u.tool(t["name"], project=n) for t in project_only]
            answers.extend(step2)
            for t in further:
                xs = [x for x in placeholders(t["path"]) if x != "project"]
                values = {x: found_values(step2, x) for x in xs}
                empty = [x for x in xs if not values[x]]
                if empty:
                    for x in empty:
                        missed.append((t["name"], x))
                        print(f"uncovered on {u.label}, project {n!r}: {t['name']} has no value for {x!r}")
                    continue
                for combo in itertools.product(*(values[x] for x in xs)):
                    filled = fill(t["path"], {"project": n, **dict(zip(xs, combo))})
                    answers.append(u.request("GET", filled))
        return answers

    running, rebuilt = differential(acceptance_inputs, str(tmp_path), seq)

    # 1. every call agrees on status, fields, values and order, clocks of the run masked
    assert same(running, rebuilt, since["running"], since["rebuilt"]) == []
    # 2. each unit's /stats names its own working copy of the store
    assert own_root == {"running": True, "rebuilt": True}, own_root
    # 3. the same number of calls on both, so the uncovered placeholders agree
    assert len(running) == len(rebuilt), (len(running), len(rebuilt))
    assert uncovered["running"] == uncovered["rebuilt"], uncovered


def test_refused_reads_agree_byte_for_byte(acceptance_inputs, tmp_path):
    from tests.acceptance.conftest import fill
    from tests.acceptance.differential import differential, same

    since: dict[str, float] = {}

    def seq(u) -> list:
        since[u.label] = u.since
        names = project_names(u.tool("list_projects"))
        assert names, "list_projects lists no project"
        assert ABSENT_PROJECT not in names, f"{ABSENT_PROJECT!r} is a stored project"
        x = names[0]
        reads = get_tools(u.request("GET", "/tools").body)
        answers = [u.tool("get_entry", project=x, id=i) for i in REFUSED_IDS]
        work_unit = next((t for t in reads if t["name"] == "get_work_unit"), None)
        assert work_unit is not None, "GET /tools lists no GET get_work_unit"
        others = [p for p in placeholders(work_unit["path"]) if p != "project"]
        assert len(others) == 1, f"get_work_unit's path holds no single further placeholder: {work_unit['path']!r}"
        answers.append(u.request("GET", fill(work_unit["path"], {"project": x, others[0]: WORK_UNIT_KEY})))
        answers.extend(
            u.tool(t["name"], project=ABSENT_PROJECT) for t in reads if placeholders(t["path"]) == ["project"]
        )
        return answers

    running, rebuilt = differential(acceptance_inputs, str(tmp_path), seq)

    # 1. the same status and the same full body bytes, call by call
    assert same(running, rebuilt, since["running"], since["rebuilt"]) == []
    assert len(running) == len(rebuilt), (len(running), len(rebuilt))
    differing = [i for i, (a, b) in enumerate(zip(running, rebuilt)) if (a.status, a.body) != (b.status, b.body)]
    assert differing == [], [(i, running[i], rebuilt[i]) for i in differing]
    # 2. every get_entry and get_work_unit call is refused on both units
    refused = len(REFUSED_IDS) + 1
    for label, answers in (("running", running), ("rebuilt", rebuilt)):
        statuses = [a.status for a in answers[:refused]]
        assert all(s >= 400 for s in statuses), f"{label}: a refused read answered {statuses!r}"
