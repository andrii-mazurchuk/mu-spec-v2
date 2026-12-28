"""Each guarded invariant a caller can attempt is refused as today and leaves the store as it was (B-104, invariants_refused).

Differential tests through S-868's harness, tests.acceptance.differential: neither unit is imported by
this process. Each sequence runs on the running unit, then on the rebuilt unit, each started alone on
its own restored copy of the acceptance store; same compares the two answer lists call for call, so
every refusal keeps its status and full message text byte for byte. On each unit the project's reads
taken before the attempts are compared, clocks masked, with the same reads taken after them. The reads
are found in the unit's own GET /tools discovery, never written here. Modules under test are imported
inside the tests, so a module not yet written fails only the tests that need it.
"""

import json
import re

ACTOR = "iv"
PLACEHOLDER = re.compile(r"\{([^{}]+)\}")
EVENTS_READ = "list_events"  # a refused call adds one mutation line to the events
RATIFY_BODY: dict = {}  # what the running unit's page sends for its ratify action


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


def project_reads(u) -> list[str]:
    """The names of the GET tools whose path takes the project alone, list_events left out, in listed order."""
    answer = u.request("GET", "/tools")
    doc = decode(answer.body)
    assert answer.status == 200 and isinstance(doc, dict), f"{u.label}: GET /tools answered {answer!r}"
    return [t["name"] for t in doc["tools"]
            if str(t.get("method", "")).upper() == "GET"
            and PLACEHOLDER.findall(t["path"]) == ["project"] and t["name"] != EVENTS_READ]


def action_path(u, name: str) -> tuple[str, str]:
    """The method and the path pattern u's GET /actions declares for the action name."""
    answer = u.request("GET", "/actions")
    doc = decode(answer.body)
    assert answer.status == 200 and isinstance(doc, dict), f"{u.label}: GET /actions answered {answer!r}"
    found = [a for a in doc.get("actions") or () if isinstance(a, dict) and a.get("name") == name]
    assert len(found) == 1, f"{u.label}: GET /actions declares no single action {name!r}: {answer.body!r}"
    return str(found[0]["method"]).upper(), "/" + str(found[0]["path"]).lstrip("/")


def snap(u, project: str, names: list[str], listing: bool) -> list:
    """list_projects when listing, then every project-only read of project, in discovery order."""
    answers = [u.tool("list_projects")] if listing else []
    return answers + [u.tool(n, project=project) for n in names]


def created_project(u, project: str, title: str) -> str:
    """project initiated and created after it is checked absent; the initiate request's message id."""
    assert project not in project_names(u.tool("list_projects")), f"{u.label}: {project} is already in the store"
    posted = u.tool("post_request", type="initiate", title=title, project=project)
    m = field(posted, "message_id")
    assert ok(posted) and isinstance(m, str), f"{u.label}: post_request {posted!r}"
    made = u.tool("create_project", project=project, in_response_to=m)
    assert ok(made), f"{u.label}: create_project {made!r}"
    return m


def created(u, step: str, answer) -> list[str]:
    ids = field(answer, "created")
    assert ok(answer) and isinstance(ids, list) and ids, f"{u.label}: {step} {answer!r}"
    return ids


def judged(inputs, check_root, sequence):
    """Both answer lists, what same reports over them, and each unit's start time by label."""
    from tests.acceptance.differential import differential, same

    since: dict[str, float] = {}

    def recorded(u):
        since[u.label] = u.since
        return sequence(u)

    running, rebuilt = differential(inputs, str(check_root), recorded)
    return running, rebuilt, same(running, rebuilt, since["running"], since["rebuilt"]), since


def unchanged(label: str, before: list, after: list, since: float) -> None:
    from tests.acceptance.differential import masked

    assert len(before) == len(after), f"{label}: {len(before)} reads before, {len(after)} after"
    for k, (b, a) in enumerate(zip(before, after)):
        assert masked(b, since) == masked(a, since), f"{label}: read {k} changed: {b!r} -> {a!r}"


def test_identifier_reuse_and_amendment_edit_refused(acceptance_inputs, tmp_path):
    project = "iv-a"
    seen: dict[str, dict] = {}

    def seq(u):
        listed = u.tool("list_projects")
        stored = project_names(listed)
        assert stored, f"{u.label}: the store lists no project"
        y = stored[0]
        names = project_reads(u)
        # 1.
        m = created_project(u, project, "iv")
        keyed = {"project": project, "in_response_to": m, "actor": ACTOR, "idempotency_key": "iv1"}
        created(u, "step 1 amendment", u.tool("submit_amendment", **keyed, entries=[{"layer": "I", "title": "i"}]))
        # 2.
        posted = u.tool("post_request", type="initiate", title="iv2", project=y)
        m2 = field(posted, "message_id")
        assert ok(posted) and isinstance(m2, str), f"{u.label}: step 2 post_request {posted!r}"
        # 3.
        before = snap(u, project, names, listing=True)
        # 4.
        attempts = [
            u.tool("create_project", project=project, in_response_to=m),
            u.tool("fork_project", project=project, name=y, in_response_to=m2),
            u.tool("submit_amendment", **keyed, entries=[{"layer": "I", "title": "edited"}]),
        ]
        # 5.
        after = snap(u, project, names, listing=True)
        seen[u.label] = {"before": before, "attempts": attempts, "after": after}
        return [listed, *before, *attempts, *after]

    _, _, differing, since = judged(acceptance_inputs, tmp_path, seq)

    # 1. every call agrees, refusals byte for byte
    assert differing == [], "\n".join(differing)
    for label in ("running", "rebuilt"):
        # 2. the reused project name, the fork onto a stored name and the edited amendment are refused
        for k, answer in zip("abc", seen[label]["attempts"]):
            assert answer.status >= 400, f"{label}: attempt {k} admitted: {answer!r}"
        # 3. nothing stored changed
        unchanged(label, seen[label]["before"], seen[label]["after"], since[label])


def test_slice_rules_refused(acceptance_inputs, tmp_path):
    from tests.acceptance.conftest import fill

    project = "iv-s"
    seen: dict[str, dict] = {}

    def seq(u):
        names = project_reads(u)
        # 1.
        m = created_project(u, project, "iv")
        (i,) = created(u, "step 1 I", u.tool("submit_amendment", project=project, in_response_to=m, actor=ACTOR,
                                              entries=[{"layer": "I", "title": "i"}]))
        y0, x0, x1 = created(u, "step 1 B", u.tool(
            "submit_amendment", project=project, in_response_to=m, actor=ACTOR,
            entries=[{"layer": "B", "title": "y0", "derives_from": [i]},
                     {"layer": "B", "title": "x0", "derives_from": [i], "depends_on": ["#0"]},
                     {"layer": "B", "title": "x1", "derives_from": [i]}]))
        # 2. slice x depends on slice y
        proposed = u.tool("submit_proposal", project=project, proposal={"x": [x0, x1], "y": [y0]}, note="n")
        method, pattern = action_path(u, "ratify")
        ratified = u.request(method, fill(pattern, {"project": project}), RATIFY_BODY)
        assert ok(proposed) and ok(ratified), f"{u.label}: precondition: propose {proposed!r} ratify {ratified!r}"
        # 3.
        before = snap(u, project, names, listing=True)
        # 4.
        attempts = [
            u.tool("split_slice", project=project, slice="x", into="y", members=[x1], note="m"),
            u.tool("submit_amendment", project=project, slice="y", in_response_to=m, actor=ACTOR,
                   entries=[{"layer": "B", "title": "yb", "derives_from": [i], "depends_on": [x1]}]),
            u.tool("submit_amendment", project=project, slice="y", in_response_to=m, actor=ACTOR,
                   entries=[{"supersedes": x1, "title": "x1-from-y"}]),
        ]
        # 5.
        after = snap(u, project, names, listing=True)
        seen[u.label] = {"before": before, "attempts": attempts, "after": after}
        return [proposed, ratified, *before, *attempts, *after]

    _, _, differing, since = judged(acceptance_inputs, tmp_path, seq)

    assert differing == [], "\n".join(differing)
    for label in ("running", "rebuilt"):
        # a split into an existing slice, a dependency from y into x, a write from y into x: all refused
        for k, answer in zip("abc", seen[label]["attempts"]):
            assert answer.status >= 400, f"{label}: attempt {k} admitted: {answer!r}"
        unchanged(label, seen[label]["before"], seen[label]["after"], since[label])


def test_repeated_member_refused(acceptance_inputs, tmp_path):
    project = "iv-r"
    seen: dict[str, dict] = {}

    def seq(u):
        names = project_reads(u)
        m = created_project(u, project, "iv")
        (i,) = created(u, "I", u.tool("submit_amendment", project=project, in_response_to=m, actor=ACTOR,
                                       entries=[{"layer": "I", "title": "i"}]))
        b0, b1 = created(u, "B", u.tool("submit_amendment", project=project, in_response_to=m, actor=ACTOR,
                                         entries=[{"layer": "B", "title": "b0", "derives_from": [i]},
                                                  {"layer": "B", "title": "b1", "derives_from": [i]}]))
        before = snap(u, project, names, listing=False)
        attempts = [
            u.tool("submit_proposal", project=project, proposal={"p": [b0, b0], "q": [b1]}, note="n"),
            u.tool("submit_proposal", project=project, proposal={"p": [b0, b1], "q": [b0]}, note="n"),
            u.tool("score_slicing", project=project, proposal={"p": [b0, b0], "q": [b1]}),
        ]
        after = snap(u, project, names, listing=False)
        seen[u.label] = {"before": before, "attempts": attempts, "after": after, "b0": b0}
        return [*before, *attempts, *after]

    _, _, differing, since = judged(acceptance_inputs, tmp_path, seq)

    # 1. every call agrees, refusals byte for byte
    assert differing == [], "\n".join(differing)
    for label in ("running", "rebuilt"):
        a, b, c = seen[label]["attempts"]
        b0 = seen[label]["b0"]
        # 2. a member listed twice, in one slice or across two, is refused by name; scoring refuses it too
        for k, answer in (("a", a), ("b", b)):
            assert answer.status == 400, f"{label}: attempt {k} answered {answer!r}"
            assert b0.encode("utf-8") in answer.body, f"{label}: attempt {k} does not name {b0}: {answer.body!r}"
        assert c.status >= 400, f"{label}: score_slicing admitted a repeated member: {c!r}"
        # 3. no proposal is pending and nothing else changed
        unchanged(label, seen[label]["before"], seen[label]["after"], since[label])
