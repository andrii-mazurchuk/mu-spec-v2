"""Measurements are reported and never refuse or admit anything (B-33, metrics_never_gate).

Differential tests through S-868's harness, tests.acceptance.differential: neither unit is imported by
this process. Each sequence builds a pair of new projects that differ only in a measured value (T-940:
how many entries a project holds; T-941: how well its slicing scores), sends the same writes to both,
and is run on the running unit, then on the rebuilt unit, each started alone on its own restored copy
of the acceptance store. On each unit the two projects of a pair must be admitted or refused alike,
with the same refusal text; same then compares the two units call by call, numbers under the clock
keys at or after each start masked. Modules under test are imported inside the tests, so a module not
yet written fails only the tests that need it.
"""

import json

ACTOR = "mg"
SIZE_PAIR = ("mg-a", "mg-b")
SCORE_PAIR = ("mg-s1", "mg-s2")
EXTRA_TITLES = ("x1", "x2", "x3")  # mg-b's three further I entries
ABSENT_ID = "B-77"  # an entry neither new project holds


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
    """The names a list_projects answer gives, in its own order."""
    assert ok(answer), f"list_projects answered {answer.status}: {answer.body!r}"
    doc = decode(answer.body)
    lists = [v for v in doc.values() if isinstance(v, list)] if isinstance(doc, dict) else [doc]
    assert len(lists) == 1 and isinstance(lists[0], list), f"list_projects holds no single listing: {answer.body!r}"
    return [p if isinstance(p, str) else p["name"] for p in lists[0]]


def created(u, answer, what: str) -> list[str]:
    """The ids an admitted amendment answers under 'created', in its order."""
    ids = field(answer, "created")
    assert ok(answer) and isinstance(ids, list) and ids, f"{u.label}: {what} answered {answer!r}"
    return ids


def started_project(u, answers: list, p: str) -> tuple[str, str]:
    """Initiate and create p, then one amendment of one I entry; p's message id and that entry's id."""
    posted = u.tool("post_request", type="initiate", title=p, project=p)
    answers.append(posted)
    m = field(posted, "message_id")
    assert ok(posted) and isinstance(m, str), f"{u.label}: post_request for {p} answered {posted!r}"
    made = u.tool("create_project", project=p, in_response_to=m)
    answers.append(made)
    assert ok(made), f"{u.label}: create_project {p} answered {made!r}"
    first = u.tool("submit_amendment", project=p, in_response_to=m, actor=ACTOR,
                   entries=[{"layer": "I", "title": "i"}])
    answers.append(first)
    return m, created(u, first, f"the I amendment on {p}")[0]


def checked_absent(u, answers: list, names: tuple[str, ...]) -> None:
    listed = u.tool("list_projects")
    answers.append(listed)
    present = [n for n in names if n in project_names(listed)]
    assert present == [], f"{u.label}: {present!r} already in the store"


def judged(inputs, check_root, sequence):
    """Both answer lists and what same reports over them, each unit under its own clock window."""
    from tests.acceptance.differential import differential, same

    since: dict[str, float] = {}

    def recorded(u):
        since[u.label] = u.since
        return sequence(u)

    running, rebuilt = differential(inputs, str(check_root), recorded)
    return running, rebuilt, same(running, rebuilt, since["running"], since["rebuilt"])


def test_size_never_changes_admission(acceptance_inputs, tmp_path):
    writes: dict[str, dict[str, dict[str, int]]] = {}  # label -> project -> w -> its answer's position

    def seq(u):
        answers: list = []
        at = writes[u.label] = {}
        checked_absent(u, answers, SIZE_PAIR)
        # 1.
        started = {p: started_project(u, answers, p) for p in SIZE_PAIR}
        # 2. mg-b holds four I entries, mg-a one
        b = SIZE_PAIR[1]
        for title in EXTRA_TITLES:
            more = u.tool("submit_amendment", project=b, in_response_to=started[b][0], actor=ACTOR,
                          entries=[{"layer": "I", "title": title}])
            answers.append(more)
            created(u, more, f"the {title} amendment on {b}")
        spines = [u.tool("get_spine", project=p) for p in SIZE_PAIR]
        answers.extend(spines)
        assert all(ok(s) for s in spines), f"{u.label}: get_spine answered {spines!r}"
        assert spines[0].body != spines[1].body, f"{u.label}: the two spines are alike: {spines[0].body!r}"
        # 3. the same writes on each project, in this order
        for p in SIZE_PAIR:
            m, i = started[p]
            b_entry = [{"layer": "B", "title": "b", "derives_from": [i]}]
            sent = (
                ("w1", {"entries": b_entry}),
                ("w2", {"entries": b_entry, "dry_run": True}),
                ("w3", {"entries": [{"layer": "A", "title": "a", "derives_from": [ABSENT_ID]}]}),
                ("w4", {"entries": []}),
            )
            at[p] = {}
            for w, rest in sent:
                at[p][w] = len(answers)
                answers.append(u.tool("submit_amendment", project=p, in_response_to=m, actor=ACTOR, **rest))
        return answers

    running, rebuilt, differing = judged(acceptance_inputs, tmp_path, seq)

    # 1. on each unit, mg-a and mg-b are admitted or refused alike, refusals worded alike
    a, b = SIZE_PAIR
    for label, answers in (("running", running), ("rebuilt", rebuilt)):
        at = writes[label]
        for w in ("w1", "w2", "w3", "w4"):
            x, y = answers[at[a][w]], answers[at[b][w]]
            assert x.status == y.status, f"{label}: {w} answered {x!r} on {a} and {y!r} on {b}"
            if x.status >= 400:
                assert x.body.replace(a.encode("utf-8"), b.encode("utf-8")) == y.body, \
                    f"{label}: {w} refused {a} with {x.body!r} and {b} with {y.body!r}"
        for w in ("w1", "w2"):
            assert ok(answers[at[a][w]]), f"{label}: {w} on {a} answered {answers[at[a][w]]!r}"
        assert answers[at[a]["w3"]].status >= 400, f"{label}: w3 on {a} admitted: {answers[at[a]['w3']]!r}"
    # 2. every call agrees between the two units
    assert differing == [], "\n".join(differing)


def test_slicing_score_never_gates_ratify(acceptance_inputs, tmp_path):
    from tests.acceptance.conftest import fill

    steps: dict[str, dict[str, dict[int, int]]] = {}  # label -> project -> step -> its answer's position

    def seq(u):
        answers: list = []
        at = steps[u.label] = {p: {} for p in SCORE_PAIR}
        checked_absent(u, answers, SCORE_PAIR)
        # 1.
        bs = {}
        for p in SCORE_PAIR:
            m, i = started_project(u, answers, p)
            four = u.tool("submit_amendment", project=p, in_response_to=m, actor=ACTOR, entries=[
                {"layer": "B", "title": "b0", "derives_from": [i]},
                {"layer": "B", "title": "b1", "derives_from": [i], "depends_on": ["#0"]},
                {"layer": "B", "title": "b2", "derives_from": [i]},
                {"layer": "B", "title": "b3", "derives_from": [i], "depends_on": ["#2"]},
            ])
            answers.append(four)
            ids = created(u, four, f"the B amendment on {p}")
            assert len(ids) == 4, f"{u.label}: the B amendment on {p} created {ids!r}"
            bs[p] = ids
        # 2.
        def good(p):
            b0, b1, b2, b3 = bs[p]
            return {"p": [b0, b1], "q": [b2, b3]}

        def bad(p):
            b0, b1, b2, b3 = bs[p]
            return {"p": [b0, b2], "q": [b1, b3]}

        s1, s2 = SCORE_PAIR
        sg = u.tool("score_slicing", project=s1, proposal=good(s1))
        sb = u.tool("score_slicing", project=s1, proposal=bad(s1))
        answers += [sg, sb]
        assert sg.status == 200 and sb.status == 200, f"{u.label}: score_slicing answered {sg!r} and {sb!r}"
        assert sg.body != sb.body, f"{u.label}: the two slicings score alike: {sg.body!r}"
        # 3.
        for p, proposal in ((s1, good(s1)), (s2, bad(s2))):
            at[p][3] = len(answers)
            answers.append(u.tool("submit_proposal", project=p, proposal=proposal, note="n"))
        # 4. ratify as the page sends it
        listed = u.request("GET", "/actions")
        answers.append(listed)
        doc = decode(listed.body)
        actions = doc.get("actions") if isinstance(doc, dict) else None
        ratify = next((x for x in actions or [] if x.get("name") == "ratify"), None)
        assert ratify is not None, f"{u.label}: GET /actions lists no 'ratify': {listed!r}"
        for p in SCORE_PAIR:
            at[p][4] = len(answers)
            path = "/" + fill(ratify["path"], {"project": p}).lstrip("/")
            answers.append(u.request(str(ratify["method"]).upper(), path, {}))
        return answers

    running, rebuilt, differing = judged(acceptance_inputs, tmp_path, seq)

    # 1. on each unit, the worse-scoring slicing is proposed and ratified exactly like the better one
    s1, s2 = SCORE_PAIR
    for label, answers in (("running", running), ("rebuilt", rebuilt)):
        at = steps[label]
        for step in (3, 4):
            x, y = answers[at[s1][step]], answers[at[s2][step]]
            assert x.status == y.status, f"{label}: step {step} answered {x!r} on {s1} and {y!r} on {s2}"
            assert ok(x) and ok(y), f"{label}: step {step} answered {x!r} on {s1} and {y!r} on {s2}"
    # 2. every call agrees between the two units
    assert differing == [], "\n".join(differing)
