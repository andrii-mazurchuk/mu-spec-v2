"""Each view and each project is chosen by pressing the name today's page shows for it (B-113).

choose_by_name through the dashboard_browser harness (tests.acceptance.browserworld, S-889): today's
dashboard and the rebuilt one, each on the acceptance copy, have every view's and three projects'
shown names pressed in turn, and what each page shows as selected afterwards is compared (T-1003).
Outside tests/acceptance/inprocess: it starts units and imports no mu_spec module itself.

The harness modules and the constants are imported inside the tests and fixtures, so a module not yet
written fails only the tests that need it, and fails them, never skips them.
"""

import importlib
import time

import pytest

READWORLD = "tests.acceptance.readworld"
BROWSERWORLD = "tests.acceptance.browserworld"


@pytest.fixture(scope="session")
def acceptance_inputs(request):
    """S-508's acceptance_inputs itself, set up only once the reads harness imports.

    The conftest fixture is autouse, so without this it runs before the test body: while the harness is
    absent a test would fail on a missing acceptance input instead of on the absent module.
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


@pytest.fixture
def chromium(request):
    return harness_fixture(request, BROWSERWORLD, "browser")


def press(pv, label: str, name: str) -> None:
    """Presses the displayed name; a name the page does not show fails the test (assert 1)."""
    try:
        pv.click_text(name)
    except Exception as exc:  # noqa: BLE001 -- whatever click_text raises, the name was not pressed
        pytest.fail(f"{label}: no displayed element reads {name!r}: {exc!r}")


def test_choose_views_and_projects_by_name(world, chromium):
    from dashcheck.browser import SETTLE_S, VIEW_TITLES
    from dashcheck.cost import START_WINDOW_S
    from tests.acceptance.browserworld import open_page
    from tests.acceptance.readworld import VIEWS, ranked, unit

    with unit(world, "running") as r0:
        names = ranked(r0)
    assert names, "the acceptance copy lists no project"
    chosen = list(dict.fromkeys((names[0], names[len(names) // 2], names[-1])))

    s: dict[str, dict[tuple[str, str], object]] = {"running": {}, "rebuilt": {}}
    for label in ("running", "rebuilt"):
        with unit(world, label) as u:
            time.sleep(max(0.0, u.started_at + START_WINDOW_S - time.monotonic()))
            with open_page(chromium, u, remembered=names[-1]) as pv:
                for v in VIEWS:
                    press(pv, label, VIEW_TITLES[v])
                    time.sleep(SETTLE_S)
                    s[label]["view", v] = dict(pv.selected())
                for p in chosen:
                    press(pv, label, p)
                    time.sleep(SETTLE_S)
                    s[label]["project", p] = dict(pv.selected())

    # 2. Each view's press leaves that view shown as selected on the rebuilt page.
    for v in VIEWS:
        assert s["rebuilt"]["view", v]["view"] == v, (v, s["rebuilt"]["view", v])

    # 3. Each project's press leaves that project shown as selected on the rebuilt page.
    for p in chosen:
        assert s["rebuilt"]["project", p]["project"] == p, (p, s["rebuilt"]["project", p])

    # 4. Both pages show the same choice after every press.
    assert s["rebuilt"].keys() == s["running"].keys(), (s["rebuilt"].keys(), s["running"].keys())
    for k in s["running"]:
        assert s["rebuilt"][k] == s["running"][k], (k, s["running"][k], s["rebuilt"][k])
