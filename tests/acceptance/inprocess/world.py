"""Harness inprocess: the rebuilt package built over a working copy of the acceptance store (S-866).

The rebuilt mu_spec is imported from the repository root (rebuilt_package has checked where it came
from) and its parts are built by build_runtime; no unit process is started, no port is opened and
nothing of the running install is read. GitHub is faked: the Ship part only keeps the client, and the
tools it serves are not called in this world. The environment is set only through monkeypatch.
"""

import pathlib
import shutil

from mu_spec.github import GitHubClient, GitHubUnreachable
from mu_spec.outside import ENV_NAMES
from mu_spec.registry import Runtime, build_runtime
from mu_spec.tools.catalogue import dispatch
from mu_spec.writer import Outcome
from tests.acceptance.conftest import STAGED_PROJECTS, AcceptanceInputs

STATE_SUBDIR = "state"  # the working copy's state folder under the test's tmp_path


class FakeGitHub(GitHubClient):
    """A recording client that never reaches the network."""

    def __init__(self) -> None:
        super().__init__(None)
        self.calls: list[tuple[str, str, object]] = []

    def request(self, method: str, path: str, body=None):
        self.calls.append((method, path, body))
        raise GitHubUnreachable("fake", False)


class StubShip:
    """A Ship part that only keeps the client build_runtime handed it."""

    def __init__(self, client: GitHubClient) -> None:
        self.client = client


def stub_ship_builder(client: GitHubClient) -> StubShip:
    return StubShip(client)


def working_copy(inputs: AcceptanceInputs, tmp_path: pathlib.Path) -> pathlib.Path:
    """A copy of the staged projects folder at tmp_path/state/projects; the staged store is never written."""
    projects = tmp_path / STATE_SUBDIR / STAGED_PROJECTS
    shutil.copytree(pathlib.Path(inputs.staged_store) / STAGED_PROJECTS, projects)
    return projects


def runtime_over(projects: pathlib.Path, inputs: AcceptanceInputs, monkeypatch,
                 github: FakeGitHub | None = None) -> Runtime:
    """A fresh runtime over projects: every ENV_NAMES variable removed, then the four the world sets."""
    projects = pathlib.Path(projects)
    for name in ENV_NAMES.values():
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(ENV_NAMES["state_dir"], str(projects.parent))
    monkeypatch.setenv(ENV_NAMES["mu_spec_root"], str(projects))
    monkeypatch.setenv(ENV_NAMES["prompts_dir"], str(inputs.pristine_prompts))
    monkeypatch.setenv(ENV_NAMES["port"], "0")
    return build_runtime(ship_builder=stub_ship_builder, github=github if github is not None else FakeGitHub())


def tool(runtime: Runtime, name: str, /, **inputs: object) -> Outcome:
    """One tool call through the catalogue's dispatch."""
    return dispatch(runtime, name, inputs)
