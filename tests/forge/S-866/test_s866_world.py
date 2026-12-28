"""S-866: tests.acceptance.inprocess.world, the in-process harness over a working copy of the store.

Modules under test are imported inside each test, so a module not yet written fails only the
tests that use it.
"""

import ast
import inspect
import os
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
WORLD_FILE = REPO_ROOT / "tests" / "acceptance" / "inprocess" / "world.py"
MANIFEST = "manifest.json"


def _tree_bytes(folder: Path) -> dict[str, bytes]:
    """Every file under folder, by its relative POSIX path, with its bytes."""
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in sorted(folder.rglob("*")) if p.is_file()}


def _staged_projects(inputs) -> Path:
    return Path(inputs.staged_store) / "projects"


# ---- S-866#1 -------------------------------------------------------------------------------------


def test_working_copy_is_a_copy_under_tmp_state(acceptance_inputs, tmp_path):
    """S-866#1: working_copy copies <staged_store>/projects to tmp_path/state/projects and returns it."""
    from tests.acceptance.inprocess import world

    staged = _staged_projects(acceptance_inputs)
    projects = world.working_copy(acceptance_inputs, tmp_path)
    assert Path(projects) == tmp_path / "state" / "projects"
    assert Path(projects) != staged
    assert _tree_bytes(Path(projects)) == _tree_bytes(staged)


def test_project_names_are_manifest_dirs_of_the_copy_in_code_point_order(acceptance_inputs, tmp_path, monkeypatch):
    """S-866#1: runtime_over's store lists the copy's manifest-holding directories, code point order."""
    from tests.acceptance.inprocess import world

    projects = Path(world.working_copy(acceptance_inputs, tmp_path))
    # a directory with no manifest is no project; only the copy gets it, never the staged store
    (projects / "zz-no-manifest").mkdir()
    (projects / "zz-no-manifest" / "intent.jsonl").write_bytes(b"")
    expected = sorted(d.name for d in projects.iterdir() if d.is_dir() and (d / MANIFEST).is_file())
    assert expected, "the acceptance store holds at least one project"

    runtime = world.runtime_over(projects, acceptance_inputs, monkeypatch)
    assert list(runtime.store.project_names()) == expected
    assert Path(runtime.config.root) == projects


def test_staged_store_unchanged_after_the_test_writes(acceptance_inputs, tmp_path, monkeypatch):
    """S-866#1: writes through the world land in the copy; the staged store stays byte-unchanged."""
    from tests.acceptance.inprocess import world

    staged = _staged_projects(acceptance_inputs)
    before = _tree_bytes(staged)
    pristine_before = _tree_bytes(Path(acceptance_inputs.pristine_projects))

    projects = Path(world.working_copy(acceptance_inputs, tmp_path))
    runtime = world.runtime_over(projects, acceptance_inputs, monkeypatch)
    world.tool(runtime, "create_project", project="s866-new", in_response_to="msg-0001")
    # the test's own write to the copy
    first = sorted(d for d in projects.iterdir() if (d / MANIFEST).is_file())[0]
    (first / "s866-extra.txt").write_bytes(b"written by the test")

    assert _tree_bytes(staged) == before
    assert _tree_bytes(Path(acceptance_inputs.pristine_projects)) == pristine_before
    assert (first / "s866-extra.txt").is_file()
    assert not (staged / first.name / "s866-extra.txt").exists()


def test_restart_is_a_second_runtime_over_the_same_folder(acceptance_inputs, tmp_path, monkeypatch):
    """S-866#1: each runtime_over call builds a fresh runtime over the same folder."""
    from tests.acceptance.inprocess import world

    projects = Path(world.working_copy(acceptance_inputs, tmp_path))
    first = world.runtime_over(projects, acceptance_inputs, monkeypatch)
    second = world.runtime_over(projects, acceptance_inputs, monkeypatch)
    assert first is not second
    assert first.store is not second.store
    assert list(second.store.project_names()) == list(first.store.project_names())


# ---- S-866#2 -------------------------------------------------------------------------------------


def test_environment_removed_first_then_set(acceptance_inputs, tmp_path, monkeypatch):
    """S-866#2: a token and another root in the test process never reach runtime_over's config."""
    from tests.acceptance.inprocess import world

    projects = Path(world.working_copy(acceptance_inputs, tmp_path))
    other = tmp_path / "other-root"
    other.mkdir()
    monkeypatch.setenv("MU_SPEC_GITHUB_TOKEN", "s866-secret-token")
    monkeypatch.setenv("MU_SPEC_ROOT", str(other))
    monkeypatch.setenv("MU_SPEC_HOST", "203.0.113.9")

    runtime = world.runtime_over(projects, acceptance_inputs, monkeypatch)
    config = runtime.config
    assert config.github_token is None
    assert Path(config.root) == projects
    assert Path(config.state_dir) == projects.parent
    assert Path(config.prompts_dir) == Path(acceptance_inputs.pristine_prompts)
    assert config.port == 0
    # MU_SPEC_HOST removed and never set again: the absent default, not the test process's value
    assert config.host == "127.0.0.1"
    assert runtime.problems == ()


def test_environment_variables_as_set(acceptance_inputs, tmp_path, monkeypatch):
    """S-866#2: after runtime_over the ENV_NAMES variables are exactly the four it sets."""
    from mu_spec.outside import ENV_NAMES

    from tests.acceptance.inprocess import world

    projects = Path(world.working_copy(acceptance_inputs, tmp_path))
    for name in ENV_NAMES.values():
        monkeypatch.setenv(name, "s866-leftover")
    world.runtime_over(projects, acceptance_inputs, monkeypatch)

    present = {name: os.environ[name] for name in ENV_NAMES.values() if name in os.environ}
    assert set(present) == {"HOLONIC_STATE_DIR", "MU_SPEC_ROOT", "MU_SPEC_PROMPTS_DIR", "MU_SPEC_PORT"}
    assert Path(present["HOLONIC_STATE_DIR"]) == projects.parent
    assert Path(present["MU_SPEC_ROOT"]) == projects
    assert Path(present["MU_SPEC_PROMPTS_DIR"]) == Path(acceptance_inputs.pristine_prompts)
    assert present["MU_SPEC_PORT"] == "0"


def test_environment_set_through_monkeypatch_only(acceptance_inputs, tmp_path):
    """S-866#2: undoing the monkeypatch restores the test process's environment as it was."""
    from tests.acceptance.inprocess import world

    projects = Path(world.working_copy(acceptance_inputs, tmp_path))
    mp = pytest.MonkeyPatch()
    mp.setenv("MU_SPEC_GITHUB_TOKEN", "s866-before")
    before = dict(os.environ)
    inner = pytest.MonkeyPatch()
    try:
        world.runtime_over(projects, acceptance_inputs, inner)
        assert "MU_SPEC_GITHUB_TOKEN" not in os.environ
    finally:
        inner.undo()
    try:
        assert dict(os.environ) == before
    finally:
        mp.undo()


# ---- S-866#3 -------------------------------------------------------------------------------------


def test_ship_holds_the_fake_passed_and_list_projects_makes_no_call(acceptance_inputs, tmp_path, monkeypatch):
    """S-866#3: runtime.ship.client is the FakeGitHub passed; list_projects leaves its calls empty."""
    from tests.acceptance.inprocess import world

    projects = Path(world.working_copy(acceptance_inputs, tmp_path))
    fake = world.FakeGitHub()
    runtime = world.runtime_over(projects, acceptance_inputs, monkeypatch, github=fake)
    assert isinstance(runtime.ship, world.StubShip)
    assert runtime.ship.client is fake
    outcome = world.tool(runtime, "list_projects")
    assert outcome.status == 200
    assert fake.calls == []


def test_default_github_is_a_fresh_fake(acceptance_inputs, tmp_path, monkeypatch):
    """S-866#3: with no github passed, the Ship part holds a FakeGitHub, a new one per runtime."""
    from tests.acceptance.inprocess import world

    projects = Path(world.working_copy(acceptance_inputs, tmp_path))
    first = world.runtime_over(projects, acceptance_inputs, monkeypatch)
    second = world.runtime_over(projects, acceptance_inputs, monkeypatch)
    assert isinstance(first.ship.client, world.FakeGitHub)
    assert isinstance(second.ship.client, world.FakeGitHub)
    assert first.ship.client is not second.ship.client


def test_fake_github_records_then_raises_unreachable():
    """S-866#3: FakeGitHub is a GitHubClient that records each request and raises GitHubUnreachable('fake', False)."""
    from mu_spec.github import GitHubClient, GitHubUnreachable

    from tests.acceptance.inprocess import world

    fake = world.FakeGitHub()
    assert isinstance(fake, GitHubClient)
    assert fake.calls == []
    with pytest.raises(GitHubUnreachable) as first:
        fake.request("GET", "/repos/o/r")
    assert first.value.reason == "fake"
    assert first.value.timed_out is False
    body = {"title": "t"}
    with pytest.raises(GitHubUnreachable):
        fake.request("POST", "/repos/o/r/issues", body)
    assert fake.calls == [("GET", "/repos/o/r", None), ("POST", "/repos/o/r/issues", body)]
    assert all(isinstance(c, tuple) for c in fake.calls)


def test_stub_ship_builder_keeps_the_client_only():
    """S-866#3: stub_ship_builder answers a StubShip keeping exactly the client it was given."""
    from tests.acceptance.inprocess import world

    fake = world.FakeGitHub()
    ship = world.stub_ship_builder(fake)
    assert isinstance(ship, world.StubShip)
    assert ship.client is fake
    members = {n for n in vars(ship)} if hasattr(ship, "__dict__") else {"client"}
    assert members == {"client"}
    for name in ("run_view", "marked_view", "identity", "press_ship", "auto_ship", "check_access"):
        assert not hasattr(ship, name)


# ---- S-866#4 -------------------------------------------------------------------------------------


def test_tool_reaches_dispatch_with_the_inputs(acceptance_inputs, tmp_path, monkeypatch):
    """S-866#4: tool(runtime, 'create_project', project='p', ...) reaches dispatch with that name and inputs."""
    import mu_spec.tools.catalogue as catalogue
    from mu_spec.writer import Outcome

    from tests.acceptance.inprocess import world

    projects = Path(world.working_copy(acceptance_inputs, tmp_path))
    runtime = world.runtime_over(projects, acceptance_inputs, monkeypatch)
    seen = []
    answer = Outcome(299, {"s866": True})

    def recording(rt, name, args):
        seen.append((rt, name, dict(args)))
        return answer

    monkeypatch.setattr(catalogue, "dispatch", recording)
    if hasattr(world, "dispatch"):
        monkeypatch.setattr(world, "dispatch", recording)

    got = world.tool(runtime, "create_project", project="p", in_response_to="msg-0001")
    assert got is answer
    assert seen == [(runtime, "create_project", {"project": "p", "in_response_to": "msg-0001"})]
    assert seen[0][0] is runtime


def test_tool_passes_an_input_named_name(acceptance_inputs, tmp_path, monkeypatch):
    """S-866#4: the tool name is positional-only, so an input called name reaches dispatch."""
    import mu_spec.tools.catalogue as catalogue
    from mu_spec.writer import Outcome

    from tests.acceptance.inprocess import world

    params = list(inspect.signature(world.tool).parameters.values())
    assert params[1].name == "name"
    assert params[1].kind is inspect.Parameter.POSITIONAL_ONLY
    assert params[0].kind is inspect.Parameter.POSITIONAL_ONLY

    projects = Path(world.working_copy(acceptance_inputs, tmp_path))
    runtime = world.runtime_over(projects, acceptance_inputs, monkeypatch)
    seen = []

    def recording(rt, name, args):
        seen.append((name, dict(args)))
        return Outcome(200, {})

    monkeypatch.setattr(catalogue, "dispatch", recording)
    if hasattr(world, "dispatch"):
        monkeypatch.setattr(world, "dispatch", recording)

    world.tool(runtime, "create_project", project="p", name="n", in_response_to="msg-0001")
    assert seen == [("create_project", {"project": "p", "name": "n", "in_response_to": "msg-0001"})]


def test_tool_answers_as_dispatch(acceptance_inputs, tmp_path, monkeypatch):
    """S-866#4: tool answers the Outcome the catalogue's dispatch gives for the same call."""
    from mu_spec.tools.catalogue import dispatch
    from mu_spec.writer import Outcome

    from tests.acceptance.inprocess import world

    projects = Path(world.working_copy(acceptance_inputs, tmp_path))
    runtime = world.runtime_over(projects, acceptance_inputs, monkeypatch)
    got = world.tool(runtime, "list_projects")
    assert isinstance(got, Outcome)
    assert got == dispatch(runtime, "list_projects", {})
    unknown = world.tool(runtime, "s866-no-such-tool")
    assert unknown == dispatch(runtime, "s866-no-such-tool", {})
    assert unknown.status != 200


# ---- S-866#5 -------------------------------------------------------------------------------------


def _world_tree() -> ast.Module:
    assert WORLD_FILE.is_file(), f"{WORLD_FILE} is not written"
    return ast.parse(WORLD_FILE.read_text(encoding="utf-8"), filename=str(WORLD_FILE))


def test_world_reads_no_environ_sys_path_or_running_install():
    """S-866#5: by AST, world.py names no os.environ, sys.path or running_install."""
    tree = _world_tree()
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            if node.attr in ("environ", "environb", "running_install"):
                found.append(f"attribute {node.attr} at line {node.lineno}")
            if node.attr == "path" and isinstance(node.value, ast.Name) and node.value.id == "sys":
                found.append(f"sys.path at line {node.lineno}")
        elif isinstance(node, ast.Name) and node.id in ("environ", "running_install"):
            found.append(f"name {node.id} at line {node.lineno}")
        elif isinstance(node, ast.ImportFrom) and node.module in ("os", "sys"):
            for alias in node.names:
                if alias.name in ("environ", "environb", "path", "getenv", "putenv", "unsetenv"):
                    found.append(f"from {node.module} import {alias.name} at line {node.lineno}")
        elif isinstance(node, ast.Constant) and node.value in ("environ", "running_install"):
            found.append(f"text {node.value!r} at line {node.lineno}")
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr in ("getenv", "putenv", "unsetenv"):
                found.append(f"os.{node.func.attr} at line {node.lineno}")
    assert found == []


def test_world_imports_nothing_under_startcheck():
    """S-866#5: by AST, world.py imports no startcheck module."""
    tree = _world_tree()
    imported = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.append(node.module or "")
    assert imported, "world.py imports the parts it is built from"
    assert [m for m in imported if m == "startcheck" or m.startswith("startcheck.")] == []


def test_world_passes_the_acceptance_sweep():
    """S-866#5: sweep_acceptance over the repository finds no breach in tests.acceptance.inprocess.world."""
    from sweeps.acceptance import sweep_acceptance

    _world_tree()
    failures = sweep_acceptance(REPO_ROOT)
    assert [f for f in failures if f.subject == "tests.acceptance.inprocess.world"] == []
