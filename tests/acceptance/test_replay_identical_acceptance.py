"""Replaying a history of calls gives the same outputs and refusals call for call (B-56, replay_identical).

Differential tests through S-868's differential harness: neither unit is imported by this process.
Each sequence runs on the running unit, then on the rebuilt unit, each started alone on its own
restored copy of the acceptance store, and every answer is compared call for call by the harness's
same, where only a number that is the time of the call may differ; a refusal keeps its status and
its full message text byte for byte. Modules under test are imported inside the tests, so a module
not yet written fails only the tests that need it.
"""

import json

ACTOR = "rp"
NEW = "rp-a"
STORED = 3  # how many stored projects T-945 writes to, the first in code point order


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


def judged(inputs, check_root, sequence):
    """Both answer lists and what same reports over them, each unit under its own clock window."""
    from tests.acceptance.differential import differential, same

    since: dict[str, float] = {}

    def recorded(u):
        since[u.label] = u.since
        return sequence(u)

    running, rebuilt = differential(inputs, str(check_root), recorded)
    return running, rebuilt, same(running, rebuilt, since["running"], since["rebuilt"])


def test_mixed_history_agrees_call_for_call(acceptance_inputs, tmp_path):
    def seq(u):
        listed = u.tool("list_projects")
        assert NEW not in project_names(listed), f"{u.label}: {NEW} is already in the store"
        answers = [listed]  # answers[k] is step k
        # 1.
        posted = u.tool("post_request", type="initiate", title="rp", project=NEW)
        answers.append(posted)
        m = field(posted, "message_id")
        assert ok(posted) and isinstance(m, str), f"{u.label}: post_request {posted!r}"
        # 2. 3.
        answers.append(u.tool("create_project", project=NEW, in_response_to=m))
        answers.append(u.tool("create_project", project=NEW, in_response_to=m))
        # 4. 5. 6.
        keyed = {"project": NEW, "in_response_to": m, "actor": ACTOR, "idempotency_key": "k1"}
        first = u.tool("submit_amendment", **keyed, entries=[{"layer": "I", "title": "i"}])
        answers.append(first)
        created = field(first, "created")
        assert ok(first) and isinstance(created, list) and created, f"{u.label}: step 4 {first!r}"
        i = created[0]
        answers.append(u.tool("submit_amendment", **keyed, entries=[{"layer": "I", "title": "i"}]))
        answers.append(u.tool("submit_amendment", **keyed, entries=[{"layer": "I", "title": "other"}]))
        # 7.
        bs = u.tool("submit_amendment", project=NEW, in_response_to=m, actor=ACTOR,
                    entries=[{"layer": "B", "title": "b0", "derives_from": [i]},
                             {"layer": "B", "title": "b1", "derives_from": [i], "depends_on": ["#0"]}])
        answers.append(bs)
        created = field(bs, "created")
        assert ok(bs) and isinstance(created, list) and created, f"{u.label}: step 7 {bs!r}"
        b0 = created[0]
        # 8. 9.
        a = {"project": NEW, "in_response_to": m, "actor": ACTOR,
             "entries": [{"layer": "A", "title": "a", "derives_from": [b0]}]}
        answers.append(u.tool("submit_amendment", **a, dry_run=True))
        answers.append(u.tool("submit_amendment", **a))
        # 10.
        answers.append(u.tool("raise_issue", project=NEW, target=b0, kind="additive", claim="c",
                              raised_by=ACTOR, actor=ACTOR))
        # 11.
        answers.append(u.request("POST", f"/projects/{NEW}/no-such-route", {}))
        return answers

    running, rebuilt, differing = judged(acceptance_inputs, tmp_path, seq)

    # 1. every call agrees, refusals byte for byte
    assert differing == [], "\n".join(differing)
    # 2. the refusals are refusals and the keyed repeat a replay, on both units
    for label, answers in (("running", running), ("rebuilt", rebuilt)):
        for step in (3, 6, 11):
            assert answers[step].status >= 400, f"{label}: step {step} admitted: {answers[step]!r}"
        assert ok(answers[5]) and field(answers[5], "replayed") is True, f"{label}: step 5 {answers[5]!r}"
        assert field(answers[4], "created") == field(answers[5], "created"), \
            f"{label}: step 4 {answers[4]!r} step 5 {answers[5]!r}"


def test_writes_on_stored_projects_agree(acceptance_inputs, tmp_path):
    def seq(u):
        listed = u.tool("list_projects")
        answers = [listed]
        names = sorted(project_names(listed))[:STORED]
        assert names, f"{u.label}: the store lists no project"
        for p in names:
            # 1.
            posted = u.tool("post_request", type="feature", title="rp", project=p)
            answers.append(posted)
            m_id = field(posted, "message_id") if ok(posted) else None
            # 2.
            answers.append(u.tool("submit_amendment", project=p, in_response_to=m_id, actor=ACTOR, dry_run=True,
                                  entries=[{"layer": "B", "title": "rp-b", "derives_from": ["I-01"]}]))
            # 3.
            answers.append(u.tool("submit_amendment", project=p, in_response_to=m_id, actor=ACTOR,
                                  entries=[{"layer": "I", "title": "rp-i"}]))
            # 4.
            answers.append(u.tool("check_gates", project=p))
            answers.append(u.tool("get_waves", project=p))
        return answers

    running, rebuilt, differing = judged(acceptance_inputs, tmp_path, seq)

    assert len(running) == len(rebuilt), (len(running), len(rebuilt))
    assert differing == [], "\n".join(differing)
