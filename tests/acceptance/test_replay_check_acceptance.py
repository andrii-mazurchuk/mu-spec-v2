"""The replay check's cases: a fork meets its source at the fork line, and stored gates and waves hold (B-99, replay_check).

Differential tests through S-868's harness, tests.acceptance.differential: neither unit is imported by
this process. Each sequence runs on the running unit, then on the rebuilt unit, each started alone on
its own restored copy of the acceptance store; same compares the two answer lists call for call, so
every refusal keeps its status and full message text byte for byte and only a number that is the time
of the call may differ. Each project read is found in the unit's own GET /tools discovery, never
written here. T-946 forks a project in the middle of its history and reads both after every write;
T-947 compares every stored project's gates and waves before and after a new project's history.
Modules under test are imported inside the tests, so a module not yet written fails only the tests
that need it.
"""

import json
import re

PLACEHOLDER = re.compile(r"\{([^{}]+)\}")
SRC = "rc-src"
FORK = "rc-fork"
NEW = "rc-new"
ACTOR = "rc"
UNKNOWN = "B-77"  # an id rc-new never holds: an A entry deriving from it is refused


def decode(raw: bytes) -> object:
    try:
        return json.loads(raw)
    except ValueError:
        return None


def ok(answer) -> bool:
    return 200 <= answer.status < 300


def field(answer, name: str) -> object:
    doc = decode(answer.body)
    return doc.get(name) if isinstance(doc, dict) else None


def project_names(answer) -> list[str]:
    """The names a list_projects answer gives, in code point order."""
    assert ok(answer), f"list_projects answered {answer.status}: {answer.body!r}"
    doc = decode(answer.body)
    lists = [v for v in doc.values() if isinstance(v, list)] if isinstance(doc, dict) else [doc]
    assert len(lists) == 1 and isinstance(lists[0], list), f"list_projects holds no single listing: {answer.body!r}"
    return sorted(p if isinstance(p, str) else p["name"] for p in lists[0])


def project_reads(u) -> tuple[object, list[str]]:
    """GET /tools and the names of the GET tools whose path holds '{project}' as its only placeholder, in listed order."""
    answer = u.request("GET", "/tools")
    doc = decode(answer.body)
    assert answer.status == 200 and isinstance(doc, dict) and isinstance(doc.get("tools"), list), \
        f"{u.label}: GET /tools answered {answer!r}"
    names = [t["name"] for t in doc["tools"]
             if isinstance(t, dict) and str(t.get("method", "")).upper() == "GET"
             and PLACEHOLDER.findall(str(t.get("path", ""))) == ["project"]]
    return answer, names


def reads(u, names: list[str], project: str) -> list:
    """Every project-only read of project, in discovery order."""
    return [u.tool(n, project=project) for n in names]


def absent(u, *projects: str):
    """list_projects, after checking none of projects is in the store."""
    listed = u.tool("list_projects")
    held = project_names(listed)
    for p in projects:
        assert p not in held, f"{u.label}: {p} is already in the store"
    return listed


def initiated(u, title: str, project: str) -> tuple[object, str]:
    posted = u.tool("post_request", type="initiate", title=title, project=project)
    m = field(posted, "message_id")
    assert ok(posted) and isinstance(m, str), f"{u.label}: post_request {project} {posted!r}"
    return posted, m


def first_created(u, step: str, answer) -> str:
    ids = field(answer, "created")
    assert ok(answer) and isinstance(ids, list) and ids, f"{u.label}: {step} {answer!r}"
    return ids[0]


def judged(inputs, check_root, sequence):
    """Both answer lists, what same reports over them, and each unit's start time by label."""
    from tests.acceptance.differential import differential, same

    since: dict[str, float] = {}

    def recorded(u):
        since[u.label] = u.since
        return sequence(u)

    running, rebuilt = differential(inputs, str(check_root), recorded)
    return running, rebuilt, same(running, rebuilt, since["running"], since["rebuilt"]), since


def test_fork_meets_source_at_fork_line(acceptance_inputs, tmp_path):
    """T-946: a fork made mid-history holds what its source held at the fork line, alike on both units."""
    seen: dict[str, dict] = {}

    def seq(u):
        tools_answer, names = project_reads(u)
        listed = absent(u, SRC, FORK)
        # 1.
        posted, m = initiated(u, "rc", SRC)
        made = u.tool("create_project", project=SRC, in_response_to=m)
        assert ok(made), f"{u.label}: create_project {made!r}"
        s1 = reads(u, names, SRC)
        # 2.
        a_i = u.tool("submit_amendment", project=SRC, in_response_to=m, actor=ACTOR,
                     entries=[{"layer": "I", "title": "i"}])
        i = first_created(u, "step 2 I", a_i)
        s2 = reads(u, names, SRC)
        # 3.
        a_early = u.tool("submit_amendment", project=SRC, in_response_to=m, actor=ACTOR,
                         entries=[{"layer": "B", "title": "early", "derives_from": [i]}])
        b_early = first_created(u, "step 3 B early", a_early)
        s3 = reads(u, names, SRC)
        # 4.
        posted2, m2 = initiated(u, "rcf", FORK)
        forked = u.tool("fork_project", project=SRC, name=FORK, in_response_to=m2)
        assert ok(forked), f"{u.label}: fork_project {forked!r}"
        s4 = reads(u, names, FORK)
        # 5.
        a_late = u.tool("submit_amendment", project=SRC, in_response_to=m, actor=ACTOR,
                        entries=[{"layer": "B", "title": "late", "derives_from": [i]}])
        b_late = first_created(u, "step 5 B late", a_late)
        s5 = [*reads(u, names, SRC), *reads(u, names, FORK)]
        # 6.
        e1 = u.tool("get_entry", project=FORK, id=b_early)
        e2 = u.tool("get_entry", project=FORK, id=b_late)
        seen[u.label] = {"e1": e1, "e2": e2}
        return [tools_answer, listed, posted, made, *s1, a_i, *s2, a_early, *s3,
                posted2, forked, *s4, a_late, *s5, e1, e2]

    _, _, differing, _ = judged(acceptance_inputs, tmp_path, seq)

    # 1. every write and every read after it agrees, under the clock rule only
    assert differing == [], "\n".join(differing)
    for label in ("running", "rebuilt"):
        e1, e2 = seen[label]["e1"], seen[label]["e2"]
        # 2. the fork holds the entry made before the fork line and not the one made after it
        assert ok(e1), f"{label}: the fork's b_early answered {e1!r}"
        assert e2.status >= 400, f"{label}: the fork's b_late answered {e2!r}"


def test_stored_state_gates_and_waves_agree(acceptance_inputs, tmp_path):
    """T-947: every stored project's gates and waves agree on both units and are unchanged by a new project's history."""
    from tests.acceptance.differential import masked

    seen: dict[str, dict] = {}

    def gw(u, projects: list[str]) -> list:
        answers = []
        for p in projects:
            answers.append(u.tool("check_gates", project=p))
            answers.append(u.tool("get_waves", project=p))
        return answers

    def seq(u):
        tools_answer, names = project_reads(u)
        listed = absent(u, NEW)
        stored = project_names(listed)
        assert stored, f"{u.label}: the store lists no project"
        # 1.
        g1 = gw(u, stored)
        # 2.
        posted, m = initiated(u, "rcn", NEW)
        made = u.tool("create_project", project=NEW, in_response_to=m)
        assert ok(made), f"{u.label}: create_project {made!r}"
        s1 = reads(u, names, NEW)
        a_i = u.tool("submit_amendment", project=NEW, in_response_to=m, actor=ACTOR,
                     entries=[{"layer": "I", "title": "i"}])
        first_created(u, "step 2 I", a_i)
        s2 = reads(u, names, NEW)
        a_a = u.tool("submit_amendment", project=NEW, in_response_to=m, actor=ACTOR,
                     entries=[{"layer": "A", "title": "a", "derives_from": [UNKNOWN]}])
        assert a_a.status >= 400, f"{u.label}: an A entry deriving from {UNKNOWN} was admitted: {a_a!r}"
        s3 = reads(u, names, NEW)
        # 3. the names g1 covered, in the same order
        g2 = gw(u, stored)
        seen[u.label] = {"g1": g1, "g2": g2, "since": u.since}
        return [tools_answer, listed, *g1, posted, made, *s1, a_i, *s2, a_a, *s3, *g2]

    _, _, differing, _ = judged(acceptance_inputs, tmp_path, seq)

    # 1. every gate, wave, write and read agrees between the units
    assert differing == [], "\n".join(differing)
    # 2. on each unit, the new project's history leaves every stored project's gates and waves as they were
    for label in ("running", "rebuilt"):
        s = seen[label]
        g1, g2, since = s["g1"], s["g2"], s["since"]
        assert len(g1) == len(g2), (label, len(g1), len(g2))
        for k, (before, after) in enumerate(zip(g1, g2)):
            assert masked(before, since) == masked(after, since), \
                f"{label}: g1 position {k} changed: {before!r} -> {after!r}"
