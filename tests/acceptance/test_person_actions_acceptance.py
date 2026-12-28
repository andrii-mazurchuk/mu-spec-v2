"""Every store-only person action answers as the running unit does, and none of them is a tool (B-105, person_actions_unchanged).

Differential tests through S-868's harness, tests.acceptance.differential: neither unit is imported by
this process. Each sequence runs on the running unit, then on the rebuilt unit, each started alone on
its own restored copy of the acceptance store; same compares the two answer lists call for call, so
every refusal keeps its status and full message text byte for byte. Each person action is reached by
the method and path the unit's own GET /actions declares, its inputs as a JSON body, as the page sends
it; each read is found in the unit's own GET /tools discovery, never written here. T-966 drives ratify,
reject, cut units, set repo, set labels and grant delegation; T-967 checks no tool performs an action
and that delegated Ship without a grant is refused and stores nothing. A Ship toward GitHub belongs to
the ship_check world (test_person_actions_unchanged_acceptance). Modules under test are imported inside
the tests, so a module not yet written fails only the tests that need it.
"""

import json
import re

PLACEHOLDER = re.compile(r"\{([^{}]+)\}")
EVENTS_READ = "list_events"  # a refused call adds one mutation line to the events
ACTION_COUNT = 8  # ratify, reject, cut units, set repo, set labels, Ship, roll back a Ship, grant delegation
DELEGATED_SHIP = "auto_ship"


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


def listed(u, path: str, key: str) -> tuple[object, list[dict]]:
    """The answer to GET path and the members of its list under key."""
    answer = u.request("GET", path)
    doc = decode(answer.body)
    assert answer.status == 200 and isinstance(doc, dict) and isinstance(doc.get(key), list), \
        f"{u.label}: GET {path} answered {answer!r}"
    return answer, [m for m in doc[key] if isinstance(m, dict)]


def project_reads(tools: list[dict]) -> list[str]:
    """The names of the GET tools whose path takes the project alone, list_events left out, in listed order."""
    return [t["name"] for t in tools
            if str(t.get("method", "")).upper() == "GET"
            and PLACEHOLDER.findall(t["path"]) == ["project"] and t["name"] != EVENTS_READ]


def snap(u, project: str, names: list[str]) -> list:
    """Every project-only read of project, in discovery order."""
    return [u.tool(n, project=project) for n in names]


def actor(acts: list[dict], u, project: str):
    """act(name, body): the action name sent by its declared method at its declared path, project filled in."""

    def act(name: str, body: dict):
        found = [a for a in acts if a.get("name") == name]
        assert len(found) == 1, f"{u.label}: GET /actions declares no single action {name!r}: {acts!r}"
        a = found[0]
        return u.request(a["method"], "/" + a["path"].replace("{project}", project), body)

    return act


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


def test_store_actions_agree_and_refusals_byte_for_byte(acceptance_inputs, tmp_path):
    """T-966: ratify, reject, cut units, set repo, set labels and grant delegation answer and store alike."""
    project = "pa-a"
    seen: dict[str, dict] = {}

    def seq(u):
        tools_answer, tools = listed(u, "/tools", "tools")
        names = project_reads(tools)
        acts_answer, acts = listed(u, "/actions", "actions")
        act = actor(acts, u, project)
        # 1.
        m = created_project(u, project, "pa")
        # 2.
        (i,) = created(u, "step 2 I", u.tool("submit_amendment", project=project, in_response_to=m, actor="pa",
                                              entries=[{"layer": "I", "title": "i"}]))
        b0, b1 = created(u, "step 2 B", u.tool("submit_amendment", project=project, in_response_to=m, actor="pa",
                                                entries=[{"layer": "B", "title": "b0", "derives_from": [i]},
                                                         {"layer": "B", "title": "b1", "derives_from": [i]}]))
        # 3. nothing pending
        r1 = act("ratify", {})
        r2 = act("reject", {"note": "n"})
        # 4.
        p1 = u.tool("submit_proposal", project=project, actor="pa", note="p1", proposal={"x": [b0, b1]})
        r3 = act("reject", {"note": "no"})
        s1 = snap(u, project, names)
        # 5.
        p2 = u.tool("submit_proposal", project=project, actor="pa", note="p2", proposal={"x": [b0], "y": [b1]})
        r4 = act("ratify", {})
        s2 = snap(u, project, names)
        # 6.
        settings = [
            act("set_repo", {"repo": "o/r"}),
            act("set_labels", {"labels": ["l"], "pickup": ["p"]}),
            act("set_delegation", {"enabled": True, "note": "d"}),
            act("cut_units", {"note": "c"}),
        ]
        s3 = snap(u, project, names)
        # 7.
        cleared = act("set_repo", {"repo": None})
        s4 = snap(u, project, names)
        seen[u.label] = {"r": (r1, r2, r3, r4), "acts": acts}
        return [tools_answer, acts_answer, r1, r2, p1, r3, *s1, p2, r4, *s2, *settings, *s3, cleared, *s4]

    _, _, differing, _ = judged(acceptance_inputs, tmp_path, seq)

    # 1. every answer, status, message text and snap read agrees, under the clock rule only
    assert differing == [], "\n".join(differing)
    for label in ("running", "rebuilt"):
        r1, r2, r3, r4 = seen[label]["r"]
        # 2. ratify and reject with nothing pending are refused; the reject and the ratify of a proposal admitted
        assert r1.status >= 400, f"{label}: ratify with nothing pending answered {r1!r}"
        assert r2.status >= 400, f"{label}: reject with nothing pending answered {r2!r}"
        assert ok(r3), f"{label}: reject of p1 answered {r3!r}"
        assert ok(r4), f"{label}: ratify of p2 answered {r4!r}"
    # 3. the rebuilt unit declares the eight person actions, each once
    acts = seen["rebuilt"]["acts"]
    action_names = [a.get("name") for a in acts]
    assert len(acts) == ACTION_COUNT and len(set(action_names)) == ACTION_COUNT, action_names


def test_no_tool_acts_and_delegated_ship_needs_a_grant(acceptance_inputs, tmp_path):
    """T-967: no tool performs a person action, and auto_ship without a grant is refused and stores nothing."""
    from tests.acceptance.differential import masked

    project = "pa-d"
    seen: dict[str, dict] = {}

    def seq(u):
        # 1.
        tools_answer, tools = listed(u, "/tools", "tools")
        acts_answer, acts = listed(u, "/actions", "actions")
        names = project_reads(tools)
        # 2.
        m = created_project(u, project, "pd")
        amended = u.tool("submit_amendment", project=project, in_response_to=m, actor="pd",
                         entries=[{"layer": "I", "title": "i"}])
        created(u, "step 2 I", amended)
        # 3.
        before = snap(u, project, names)
        # 4. no delegation granted
        d = u.tool(DELEGATED_SHIP, project=project, actor="pd", note="n")
        # 5.
        after = snap(u, project, names)
        seen[u.label] = {"tools": tools, "acts": acts, "d": d, "before": before, "after": after, "since": u.since}
        return [tools_answer, acts_answer, amended, *before, d, *after]

    _, _, differing, _ = judged(acceptance_inputs, tmp_path, seq)

    # 1. every call agrees, the refusal byte for byte
    assert differing == [], "\n".join(differing)
    for label in ("running", "rebuilt"):
        s = seen[label]
        d = s["d"]
        # 2. refused for want of a grant
        failed = field(d, "failed")
        assert d.status == 409, f"{label}: delegated Ship without a grant answered {d!r}"
        assert isinstance(failed, (list, dict)) and "delegation" in failed, f"{label}: {d.body!r}"
        # 3. nothing stored: no cut, no Ship record, no delegation
        assert len(s["before"]) == len(s["after"]), (label, len(s["before"]), len(s["after"]))
        for k, (b, a) in enumerate(zip(s["before"], s["after"])):
            assert masked(b, s["since"]) == masked(a, s["since"]), f"{label}: read {k} changed: {b!r} -> {a!r}"

    # 4. on the rebuilt unit no tool is an action, by name or by route, and auto_ship is the one tool that ships
    tools, acts = seen["rebuilt"]["tools"], seen["rebuilt"]["acts"]
    tool_names = {t["name"] for t in tools}
    action_names = {a.get("name") for a in acts}
    assert tool_names.isdisjoint(action_names), sorted(tool_names & action_names)
    tool_routes = {(str(t["method"]).upper(), str(t["path"]).lstrip("/")): t["name"] for t in tools}
    action_routes = {(str(a["method"]).upper(), str(a["path"]).lstrip("/")) for a in acts}
    shared = sorted((r, tool_routes[r]) for r in set(tool_routes) & action_routes)
    assert shared == [], shared
    # a tool that ships is a write whose name or route names Ship ('ship', 'emit'); reads and checks do not ship
    shipping = sorted(t["name"] for t in tools
                      if str(t["method"]).upper() != "GET"
                      and any(w in (t["name"] + " " + t["path"]).lower() for w in ("ship", "emit")))
    assert shipping == [DELEGATED_SHIP], shipping
