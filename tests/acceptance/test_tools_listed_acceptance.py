"""Both units list the same 41 tools, none of them a person-only action (B-54, T-933).

same_store_same_tools through the differential harness (S-868): the running unit and the rebuilt unit
are each started alone on their own copy of the acceptance store and asked for GET /tools and
GET /actions. Outside tests/acceptance/inprocess: it starts units and imports no mu_spec module itself.

The harness is imported inside the test, so while it is absent only this test fails, and fails, never
skips.
"""

import json

TOOL_COUNT = 41


def listed_names(raw: bytes, field: str) -> list:
    """The 'name' of every member of the answer's field list, in listed order."""
    doc = json.loads(raw)
    assert isinstance(doc, dict) and isinstance(doc.get(field), list), f"the answer holds no '{field}' list: {raw[:300]!r}"
    return [m.get("name") if isinstance(m, dict) else m for m in doc[field]]


def test_same_41_tools_and_no_action_listed(acceptance_inputs, tmp_path):
    from tests.acceptance.differential import differential, same

    since: dict[str, float] = {}

    def seq(u):
        since[u.label] = u.since
        return [u.request("GET", "/tools"), u.request("GET", "/actions")]

    running, rebuilt = differential(acceptance_inputs, str(tmp_path), seq)

    # 1. Both bodies equal byte for byte after the clock rule.
    assert same(running, rebuilt, since["running"], since["rebuilt"]) == []
    # 2. Both statuses are 200.
    assert [a.status for a in rebuilt] == [200, 200], [(a.status, a.body[:300]) for a in rebuilt]
    # 3. The rebuilt /tools lists 41 tools with 41 distinct string names.
    tools = listed_names(rebuilt[0].body, "tools")
    assert len(tools) == TOOL_COUNT, tools
    assert all(isinstance(n, str) for n in tools), tools
    assert len(set(tools)) == TOOL_COUNT, sorted(n for n in tools if tools.count(n) > 1)
    # 4. No tool is named as an action the rebuilt /actions declares.
    actions = listed_names(rebuilt[1].body, "actions")
    assert sorted(set(tools) & set(actions)) == [], actions
