"""S-1028 items 1-9: the page's action names and relative routes, read by running bun from the page
source root, against the unit's declared ACTIONS (S-989) and WAITING_ACTIONS (S-1004)."""

import re

from s149_page import SRC, strip_comments

EXPECTED = {"ratify", "reject", "cut_units", "set_repo", "set_labels", "emit_tickets", "set_delegation"}
SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")


def test_names(printed):
    """S-1028#1: seven distinct names, the expected set, no rollback_tickets."""
    names = printed["names"]
    assert len(names) == 7
    assert len(set(names)) == 7
    assert set(names) == EXPECTED
    assert "rollback_tickets" not in names


def test_route_keys(printed):
    """S-1028#2: Object.keys(ACTION_ROUTES) equals ACTION_NAMES as a set."""
    assert set(printed["route_keys"]) == set(printed["names"])
    assert len(printed["route_keys"]) == 7


def test_routes_post_and_relative(printed):
    """S-1028#3: every route is POST, its path neither absolute ('/...') nor scheme-led."""
    for a in printed["names"]:
        route = printed["routes"][a]
        assert route["method"] == "POST", a
        assert isinstance(route["path"], str), a
        assert not route["path"].startswith("/"), (a, route["path"])
        assert not SCHEME.match(route["path"]), (a, route["path"])


def test_routes_carry_project(printed):
    """S-1028#4: every path for 'zz9' contains 'zz9'."""
    for a in printed["names"]:
        assert "zz9" in printed["routes"][a]["path"], a


def test_paths_distinct(printed):
    """S-1028#5: the seven paths for 'zz9' are distinct."""
    paths = [printed["routes"][a]["path"] for a in printed["names"]]
    assert len(paths) == 7
    assert len(set(paths)) == 7


def exported_types(text: str) -> set[str]:
    text = strip_comments(text)
    types = set(re.findall(r"\bexport\s+(?:declare\s+)?(?:type|interface|enum|const\s+enum)\s+([A-Za-z_$][\w$]*)", text))
    for clause in re.findall(r"\bexport\s+type\s*\{([^}]*)\}", text):
        types |= {re.split(r"\s+as\s+", p.strip())[-1].strip() for p in clause.split(",") if p.strip()}
    for clause in re.findall(r"\bexport\s*\{([^}]*)\}", text):
        for p in clause.split(","):
            p = p.strip()
            if p.startswith("type "):
                types.add(re.split(r"\s+as\s+", p[5:].strip())[-1].strip())
    return types


def test_module_exports(printed):
    """S-1028#6: the module's runtime keys are exactly ACTION_NAMES and ACTION_ROUTES; ActionName is its only type."""
    assert set(printed["module_keys"]) == {"ACTION_NAMES", "ACTION_ROUTES"}
    assert len(printed["module_keys"]) == 2
    text = (SRC / "actions.ts").read_text(encoding="utf-8")
    assert exported_types(text) == {"ActionName"}


def test_names_equal_waiting_actions(printed):
    """S-1028#7: set(PRINTED.names) == set(WAITING_ACTIONS) (S-1004)."""
    from mu_spec.dash.settle import WAITING_ACTIONS

    assert set(printed["names"]) == set(WAITING_ACTIONS)


def test_routes_equal_declared_actions(printed):
    """S-1028#8: each route's method and path are the declared ACTIONS member's (S-989), project 'zz9', no leading '/'."""
    from mu_spec.declarations import ACTIONS

    declared = {spec.name: spec for spec in ACTIONS}
    for a in printed["names"]:
        assert a in declared, a
        spec = declared[a]
        assert printed["routes"][a]["method"] == spec.method, a
        assert printed["routes"][a]["path"] == spec.path.replace("{project}", "zz9").removeprefix("/"), a


def test_only_rollback_left_out(printed):
    """S-1028#9: ACTIONS (S-989) has exactly one member not in PRINTED.names, rollback_tickets."""
    from mu_spec.declarations import ACTIONS

    assert [spec.name for spec in ACTIONS if spec.name not in printed["names"]] == ["rollback_tickets"]
