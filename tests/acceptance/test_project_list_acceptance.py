"""Every stored project is listed from the dashboard's first answer, whether or not its screens are ready (B-82).

project_list_complete through dashboard_reads (S-897): the first screen read after the start names exactly
the projects the running unit lists, and so does every read through the start window, and an empty store
answers an empty list (T-981); a project created empty answers its screen at once, and a fork is listed at
once and answers its screen from 20 seconds after the fork (T-982). Outside tests/acceptance/inprocess: it
starts units and imports no mu_spec module itself.

The harness module and the constants are imported inside the tests and fixtures, so a module not yet
written fails only the tests that need it, and fails them, never skips them.
"""

import importlib
import time

import pytest

READWORLD = "tests.acceptance.readworld"
EMPTY_PROJECT = "b82-empty"
FORK_PROJECT = "b82-fork"


@pytest.fixture(scope="session")
def acceptance_inputs(request):
    """S-508's acceptance_inputs itself, set up only once the reads harness imports.

    The conftest fixture is autouse, so without this it runs before the test body: while the harness is
    absent a test would fail on a missing acceptance input instead of on the absent module. While it is
    absent nothing is set up, and the harness fixture's own import fails, in the test that asks for it.
    """
    try:
        importlib.import_module(READWORLD)
    except ImportError:
        return None
    return request.getfixturevalue("acceptance_inputs")


def harness_fixture(request, module: str, name: str):
    """A harness module's pytest fixture by name, the module imported and registered here."""
    plugin = importlib.import_module(module)
    manager = request.config.pluginmanager
    if not manager.is_registered(plugin):
        manager.register(plugin, module)
    return request.getfixturevalue(name)


@pytest.fixture
def world(request):
    return harness_fixture(request, READWORLD, "read_world")


def project_names(answer) -> list[str]:
    """The project names of a list_projects answer, in its own order."""
    assert answer.status == 200, f"list_projects answered {answer.status}: {answer.body[:300]!r}"
    doc = answer.doc
    lists = [v for v in doc.values() if isinstance(v, list)] if isinstance(doc, dict) else [doc]
    assert len(lists) == 1 and isinstance(lists[0], list), f"list_projects holds no single listing: {answer.body[:300]!r}"
    return [p if isinstance(p, str) else p["name"] for p in lists[0]]


def names_of(a) -> list[str] | None:
    """The names a screen answer carries, None when it carries no list."""
    names = a.doc.get("names") if isinstance(a.doc, dict) else None
    return names if isinstance(names, list) else None


def test_first_answer_lists_every_project(world):
    from dashcheck.cost import START_WINDOW_S
    from tests.acceptance.readworld import screen, tool, unit

    with unit(world, "running") as r0:
        expected = project_names(tool(r0, "list_projects"))
    assert expected, "the running unit lists no project on the acceptance copy"

    A = []
    with unit(world, "rebuilt") as u:
        a0 = screen(u, None, "spine", "head", fallback=True)
        while time.monotonic() < u.started_at + START_WINDOW_S:
            for p in expected:
                A.append((p, screen(u, p, "spine", "head")))
    with unit(world, "rebuilt", store="empty") as e:
        z = screen(e, None, "spine", "head", fallback=True)

    # 1. The very first answer names every stored project, once each.
    assert a0.status == 200 and isinstance(a0.doc, dict), (a0.status, a0.body[:300])
    first = names_of(a0)
    assert first is not None, a0.doc
    assert sorted(first) == sorted(expected), {"missing": sorted(set(expected) - set(first)),
                                               "extra": sorted(set(first) - set(expected))}
    assert len(first) == len(set(first)), sorted(first)
    # 2. Every later answer through the start window names the same list, at the same list token.
    assert A, "no screen read was sent during the start window"
    moved = [(p, a.status, a.body[:200]) for p, a in A
             if not (isinstance(a.doc, dict) and names_of(a) is not None
                     and sorted(names_of(a)) == sorted(expected)
                     and a.doc.get("list_token") == a0.doc["list_token"])]
    assert moved == [], moved[:20]
    # 3. The empty store: no_project with an empty list, never a refusal.
    assert z.status == 200, (z.status, z.body[:300])
    assert isinstance(z.doc, dict), z.body[:300]
    assert z.doc.get("status") == "no_project", z.doc
    assert z.doc.get("names") == [], z.doc


def test_created_and_forked_projects(world):
    from dashcheck.cost import START_WINDOW_S
    from tests.acceptance.readworld import (
        VIEWS,
        create_empty,
        fork,
        ranked,
        screen,
        unit,
    )

    kept = []
    with unit(world, "rebuilt") as u:
        time.sleep(max(0.0, u.started_at + START_WINDOW_S - time.monotonic()))
        L = screen(u, None, "spine", "head", fallback=True).doc["list_token"]
        F = ranked(u)[0]

        create_empty(u, EMPTY_PROJECT)
        c = [(v, screen(u, EMPTY_PROJECT, v, "head", list_token=L)) for v in VIEWS]

        tf = fork(u, F, FORK_PROJECT)
        while True:
            began = time.monotonic()
            for v in VIEWS:
                s = time.monotonic()
                kept.append((s - tf, v, screen(u, FORK_PROJECT, v, "head", list_token=L)))
            if began - tf >= START_WINDOW_S:
                break

    # 1. The project created empty answers its screen from the first request, and is listed.
    for v, a in c:
        assert a.status == 200, (v, a.status, a.body[:300])
        assert isinstance(a.doc, dict), (v, a.body[:300])
        assert a.doc.get("status") == "parts", (v, a.doc)
        assert EMPTY_PROJECT in (names_of(a) or []), (v, a.doc)
    # 2. The fork: listed at once, loading or its own screen, never a refusal or a substituted project.
    bad = [(round(d, 2), v, a.status, a.body[:200]) for d, v, a in kept
           if not (a.status == 200 and isinstance(a.doc, dict)
                   and a.doc.get("status") in ("parts", "preparing")
                   and "project" not in a.doc
                   and FORK_PROJECT in (names_of(a) or []))]
    assert bad == [], bad[:20]
    # 3. From START_WINDOW_S after the fork, every request answers the screen.
    late = [(round(d, 2), v, a.doc.get("status") if isinstance(a.doc, dict) else None)
            for d, v, a in kept if d >= START_WINDOW_S
            and not (isinstance(a.doc, dict) and a.doc.get("status") == "parts")]
    assert any(d >= START_WINDOW_S for d, _, _ in kept), "no request for the fork was sent after its window"
    assert late == [], late[:20]
