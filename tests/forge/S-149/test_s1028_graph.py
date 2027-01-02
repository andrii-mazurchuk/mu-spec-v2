"""S-1028 items 10-13: in the import graph of dashboard/src, only the action tracker reads the routes
and classifies an answer, nothing re-exports either, and actions.ts imports nothing."""

from s149_page import ACTIONS, DASHBOARD, OUTCOME, TRACKER, import_graph, importers, resolve, clause_names


def test_graph_reader_sanity():
    """S-1028#10 (reader check): the resolver and clause reader take the forms the graph needs."""
    assert resolve("src/views.ts", "./actions") == ACTIONS
    assert resolve("src/views.ts", "./actions.js") == ACTIONS
    assert resolve("src/sub/x.ts", "../outcome.ts") == OUTCOME
    assert clause_names("{ ACTION_ROUTES as R, type ActionName }") == ["ACTION_ROUTES", "ActionName"]
    assert clause_names("* as A") == ["*"]


def test_tracker_alone_imports_routes():
    """S-1028#10: src/tracker.ts exists and is the only importer of ACTION_ROUTES from src/actions.ts."""
    assert (DASHBOARD / TRACKER).is_file()
    found = importers(import_graph(), ACTIONS, "ACTION_ROUTES")
    assert TRACKER in found  # an empty sweep fails
    assert found == {TRACKER}


def test_tracker_alone_imports_classify():
    """S-1028#11: src/tracker.ts imports classifyAction from src/outcome.ts and no other file does."""
    found = importers(import_graph(), OUTCOME, "classifyAction")
    assert TRACKER in found
    assert found == {TRACKER}


def test_no_reexport():
    """S-1028#12: no file re-exports ACTION_ROUTES or classifyAction, by name or by export * from actions/outcome."""
    named = sorted(
        e["from"] for e in import_graph() if e["reexport"] and (
            "ACTION_ROUTES" in e["names"] or "classifyAction" in e["names"]
            or ("*" in e["names"] and e["target"] in (ACTIONS, OUTCOME))
        )
    )
    assert named == []


def test_actions_imports_nothing():
    """S-1028#13: src/actions.ts has no import or export-from declaration."""
    assert (DASHBOARD / ACTIONS).is_file()
    assert [e for e in import_graph() if e["from"] == ACTIONS] == []
