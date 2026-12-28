"""The same store, call and injected configuration always give the same answer (B-17, deterministic_answers).

Differential tests through S-868's harness, tests.acceptance.differential: neither unit is imported by
this process. Each test starts the rebuilt unit twice, one session after the other and never alive at
once, each on its own restored copy of the acceptance store under its own check root, and changes one
thing that is not an input between them: the working directory and hash seed, a git folder and files
beside the store, or calls on other projects first. same compares the two answer lists call by call,
numbers under the clock keys at or after each start masked. Modules under test are imported inside
the tests, so a module not yet written fails only the tests that need it.
"""

import json
import re
from pathlib import Path

PLACEHOLDER = re.compile(r"\{([^{}]+)\}")
SAMPLED_PROJECTS = 3
DET_PROJECT = "det-p"
SEEDS = (0, 4242)
OUTSIDE_FILES = ((".git/HEAD", "ref: refs/heads/main\n"), (".git/config", ""), ("notes.txt", "x"))


def decode(raw: bytes) -> object:
    try:
        return json.loads(raw)
    except ValueError:
        return None


def project_names(answer) -> list[str]:
    """The project names of a list_projects answer, in code point order."""
    assert answer.status == 200, f"list_projects answered {answer.status}: {answer.body!r}"
    doc = decode(answer.body)
    lists = [v for v in doc.values() if isinstance(v, list)] if isinstance(doc, dict) else [doc]
    assert len(lists) == 1 and isinstance(lists[0], list), f"list_projects holds no single listing: {answer.body!r}"
    return sorted(p if isinstance(p, str) else p["name"] for p in lists[0])


def project_reads(raw: bytes) -> list[str]:
    """The names of the GET tools whose path holds '{project}' as its only placeholder, in listed order."""
    doc = decode(raw)
    assert isinstance(doc, dict) and isinstance(doc.get("tools"), list), f"GET /tools answered no tool list: {raw!r}"
    return [
        t["name"]
        for t in doc["tools"]
        if str(t.get("method", "")).upper() == "GET" and PLACEHOLDER.findall(t["path"]) == ["project"]
    ]


def gates_and_waves(u, names: list[str]) -> list:
    """check_gates then get_waves for each of the first SAMPLED_PROJECTS names."""
    answers = []
    for p in names[:SAMPLED_PROJECTS]:
        answers.append(u.tool("check_gates", project=p))
        answers.append(u.tool("get_waves", project=p))
    return answers


def test_two_rebuilt_runs_agree_across_seed_and_directory(acceptance_inputs, tmp_path):
    from tests.acceptance.differential import same, unit_session

    def seq(u) -> list:
        answers = [u.request("GET", "/tools")]
        listed = u.tool("list_projects")
        answers.append(listed)
        names = project_names(listed)
        assert DET_PROJECT not in names, f"{DET_PROJECT!r} is a stored project"
        answers.extend(gates_and_waves(u, names))
        r = u.tool("post_request", type="initiate", title="det", project=DET_PROJECT)
        answers.append(r)
        doc = decode(r.body)
        assert isinstance(doc, dict) and "message_id" in doc, f"post_request gave no message_id: {r!r}"
        m = doc["message_id"]
        answers.append(u.tool("create_project", project=DET_PROJECT, in_response_to=m))
        answers.append(
            u.tool(
                "submit_amendment",
                project=DET_PROJECT,
                in_response_to=m,
                actor="det",
                entries=[{"layer": "I", "title": "det-i"}],
            )
        )
        answers.append(u.tool("get_waves", project=DET_PROJECT))
        answers.append(u.tool("check_gates", project=DET_PROJECT))
        return answers

    with unit_session(acceptance_inputs, "rebuilt", str(tmp_path / "one"), hash_seed=SEEDS[0]) as u:
        since_one, answers_one = u.since, seq(u)
    with unit_session(acceptance_inputs, "rebuilt", str(tmp_path / "two"), hash_seed=SEEDS[1]) as u:
        since_two, answers_two = u.since, seq(u)

    assert same(answers_one, answers_two, since_one, since_two) == []


def test_git_and_outside_files_change_no_answer(acceptance_inputs, tmp_path):
    from tests.acceptance.differential import same, unit_session

    def reads(u) -> list:
        answers = [u.request("GET", "/health"), u.request("GET", "/tools")]
        listed = u.tool("list_projects")
        answers.append(listed)
        answers.extend(gates_and_waves(u, project_names(listed)))
        return answers

    def dress(folder: Path) -> None:
        for rel, text in OUTSIDE_FILES:
            target = folder / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(text.encode("utf-8"))

    with unit_session(acceptance_inputs, "rebuilt", str(tmp_path / "plain")) as u:
        since_one, answers_one = u.since, reads(u)
    with unit_session(acceptance_inputs, "rebuilt", str(tmp_path / "dressed")) as u:
        dress(Path(u.store_root).parent.parent)  # the label folder, outside the state directory
        dress(tmp_path / "dressed")
        since_two, answers_two = u.since, reads(u)

    assert same(answers_one, answers_two, since_one, since_two) == []


def test_prior_calls_on_other_projects_change_no_answer(acceptance_inputs, tmp_path):
    from tests.acceptance.differential import same, unit_session

    def reads(u, p: str) -> list:
        tools = project_reads(u.request("GET", "/tools").body)
        assert tools, "GET /tools lists no GET tool with '{project}' as its only placeholder"
        return [u.tool(name, project=p) for name in tools]

    def names_of(u) -> list[str]:
        names = project_names(u.tool("list_projects"))
        assert len(names) >= 2, f"list_projects lists fewer than two projects: {names!r}"
        return names

    with unit_session(acceptance_inputs, "rebuilt", str(tmp_path / "one")) as u:
        x = names_of(u)[0]
        since_one, x_one = u.since, reads(u, x)
    with unit_session(acceptance_inputs, "rebuilt", str(tmp_path / "two")) as u:
        names = names_of(u)
        assert names[0] == x, (names[0], x)
        for q in names[1:]:
            reads(u, q)
        since_two, x_two = u.since, reads(u, x)

    assert same(x_one, x_two, since_one, since_two) == []
