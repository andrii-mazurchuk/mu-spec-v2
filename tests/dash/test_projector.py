"""mu_spec.dash.projector: build, one snapshot to one project's Projection (S-612).

T-677 pins that a build answers each bundle read once and joins heads in HEAD order, that a
repeat build is byte-equal, that each view's token moves with the marker, the cached identity's
type, the inbox and given exactly where coverage says, and that the run part is copied from a
real run registry's progress view alone, never from the emission view. The fixture store is
written by the test as the running unit's (5556b7f) files, each file's bytes a literal copied from
what that unit writes for the state described; no unit is launched and no write tool, person-only
action or write handler is called. Modules under test are imported inside the test, so a module
not yet written fails only the tests that need it.
"""

import ast
import collections
import dataclasses
import datetime
import json
import os
import pathlib

from mu_spec.outside import FixedClock

T = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)
MARKER = ("n", 1, "bot")
ORDER_SAME_UNDER_GIVEN = ("order", "read", "waves", "modules", "ship")
INBOX_VIEWS = ("spine", "queues")
ENTRY_IDS = ("I-01", "B-01", "A-01", "S-01", "T-01")
# what the progress view carries and the ship head's emission read never does
RUN_ONLY_KEYS = ("admitted", "stage", "stage_done", "stage_total", "percent")
# the modules no import of this file may name: the unit's entry point, its write handlers and its
# action handlers, all downstream of S-612's
FORBIDDEN_IMPORTS = ("mu_spec.main", "mu_spec.writes", "mu_spec.actions", "mu_spec.dash.actionroute")

# -- the fixture store: the running unit's files for project p, byte for byte --------------------
#
# p holds I-01 <- B-01 <- A-01 <- S-01 <- T-01 (each deriving from the one before); the ratified
# slicing {"s1": ["B-01"]} made s1, and A-01 and S-01 were then written into it; T-01 names no
# slice. src/core.py implements S-01 and tests/test_core.py T-01, and one cut was taken.

# post_request's one initiate request for p (inbox.Inbox._append: json.dumps of Message.to_json)
INBOX = (
    b'{"id": "msg-0001", "type": "initiate", "title": "projector project", '
    b'"body": "a project for the projector", "project": "p", "targets": [], "origin": "unknown", '
    b'"status": "pending", "at": 1767225600.0, "resolution": null}\n'
)
# another inbox in the same layout: the same request, then a second request for p
INBOX_TWO = INBOX + (
    b'{"id": "msg-0002", "type": "feature", "title": "another request", "body": "", '
    b'"project": "p", "targets": [], "origin": "unknown", "status": "pending", "at": 1767225660.0, '
    b'"resolution": null}\n'
)

# storage.Manifest.to_json: indent 2, no trailing newline
MANIFEST = b"""{
  "project": "p",
  "slices": {
    "s1": {
      "members": [
        "A-01",
        "B-01",
        "S-01"
      ],
      "type": "slice"
    }
  },
  "allocation": {
    "I": 1,
    "B": 1,
    "A": 1,
    "S": 1,
    "T": 1
  },
  "modules": {
    "src/core.py": [
      "S-01"
    ],
    "tests/test_core.py": [
      "T-01"
    ]
  },
  "repo": null,
  "labels": [],
  "pickup": [],
  "delegation": null
}"""

# service.ratify's _write_proposal: the ratified slicing, status back to none
PROPOSAL = b"""{
  "status": "none",
  "ratified": {
    "s1": [
      "B-01"
    ]
  }
}"""

# units.append_cut's one line for this graph: S-01's test unit, then S-01's own
CUT_LOG = (
    b'{"seq": 1, "at": 1767225600.0, "note": "", "members": ["S-01-T", "S-01"], '
    b'"units": {"S-01-T": {"anchor": "S-01", "entries": ["T-01"], "modules": ["tests/test_core.py"], '
    b'"slices": ["s1"], "body_bytes": 16}, "S-01": {"anchor": "S-01", "entries": ["S-01"], '
    b'"modules": ["src/core.py"], "slices": ["s1"], "body_bytes": 16}}, '
    b'"edges": {"S-01": ["S-01-T"], "S-01-T": []}, "unimplemented": [], "stale_modules": [], '
    b'"untested": [], "unimplemented_tests": [], "unfollowed_tests": [], "dangling": [], '
    b'"marks": {"I": 1, "B": 1, "A": 1, "S": 1, "T": 1}}\n'
)

# p's files by path under its directory (storage.render_entries for the entry files; the holding
# file is left empty once ratify has filed B-01 into its slice)
PROJECT_FILES = {
    "manifest.json": MANIFEST,
    "proposal.json": PROPOSAL,
    "units.jsonl": CUT_LOG,
    "intent.jsonl": b'{"id": "I-01", "title": "p I", "body": "the I entry of p"}\n',
    "behaviour/_unassigned.jsonl": b"",
    "behaviour/s1.jsonl": b'{"id": "B-01", "derives_from": ["I-01"], "title": "p B", "body": "the B entry of p"}\n',
    "architecture/s1.jsonl": b'{"id": "A-01", "derives_from": ["B-01"], "title": "p A", "body": "the A entry of p"}\n',
    "spec/s1.jsonl": b'{"id": "S-01", "derives_from": ["A-01"], "title": "p S", "body": "the S entry of p"}\n',
    "tests.jsonl": b'{"id": "T-01", "derives_from": ["S-01"], "title": "p T", "body": "the T entry of p"}\n',
}
INBOX_FILE = "inbox.jsonl"


def written_store(tmp_path):
    """The fixture store written under tmp_path / "state" (no issue log), and the Config S-339's loader
    gives for it: the state directory variable set to that directory, the rest as this process has them."""
    from mu_spec.config import PROJECTS_SUBDIR, VALUE_FIELDS, VALUE_NAMES
    from mu_spec.outside import load_config

    state = tmp_path / "state"
    root = state / PROJECTS_SUBDIR
    for relpath, data in PROJECT_FILES.items():
        path = root.joinpath("p", *relpath.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    (root / INBOX_FILE).write_bytes(INBOX)

    environ = dict(os.environ)
    environ[VALUE_NAMES[VALUE_FIELDS.index("state_dir")]] = str(state)
    config, _ = load_config(environ, tmp_path)
    assert pathlib.Path(config.root) == root, f"the store root is {config.root}, not the fixture's {root}"
    return config


def opened_store(config):
    """S-601's Store over the fixture with a Stamps observer attached to its read; fails naming the
    manifest when p is absent or undecodable."""
    from mu_spec.codec import RecordUnreadable
    from mu_spec.dash.stamps import Stamps
    from mu_spec.store import Store

    stamps = Stamps()
    store = Store(config, observer=stamps)
    stamps.attach(store.read)
    manifest = pathlib.Path(config.root) / "p" / "manifest.json"
    try:
        record = store.read("p")
    except (RecordUnreadable, ValueError) as exc:
        raise AssertionError(f"{manifest}: the store reports p undecodable: {exc!r}") from exc
    assert record is not None, f"{manifest}: the store holds no project p"
    return store, stamps


def read_answer(run_read, rt, tool: str, args: dict) -> dict:
    """One read through run_read, decoded; it must answer 2xx, else the fixture stops naming it."""
    answer = json.loads(run_read(rt, tool, args))
    assert 200 <= answer["status"] < 300, f"{tool} {args!r} answered {answer!r}"
    return answer


def parts(projection) -> dict:
    """Each view's head, rest and selections."""
    return {view: (vp.head, vp.rest, dict(vp.selections)) for view, vp in projection.views.items()}


def tokens(projection) -> dict:
    return {view: vp.token for view, vp in projection.views.items()}


def keys_anywhere(value) -> set:
    """Every key of every object anywhere inside a decoded JSON value."""
    found = set()
    if isinstance(value, dict):
        for k, v in value.items():
            found.add(k)
            found |= keys_anywhere(v)
    elif isinstance(value, list):
        for v in value:
            found |= keys_anywhere(v)
    return found


def imported_modules(source: str) -> set:
    """Every module an import statement anywhere in source names."""
    names = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            names.add(node.module)
    return names


def test_build_parts_and_tokens(tmp_path, monkeypatch):
    from mu_spec.dash.readsource import Given, ReadRuntime, run_read
    from mu_spec.dash.runpart import run_part
    from mu_spec.dash.snapshot import Identity, strip_progress, take_snapshot
    from mu_spec.dash.stamps import Stamp, record_digest
    from mu_spec.dash.views import BUNDLE, ENTRY_TOOL, HEAD, LAYER_TOOL, LAYERS
    from mu_spec.ship.runs import PROGRESS_FIELDS, RunRegistry

    # Arrange: the stored records, the store over them, and the snapshot (steps 1-6)
    config = written_store(tmp_path)
    clock = FixedClock(T)
    store, stamps = opened_store(config)
    snap = dataclasses.replace(take_snapshot("p", stamps, lambda name: (MARKER, None), ()),
                               identity=Identity("bot", "Bot"), marker=MARKER, progress=None)

    alone = ReadRuntime(snap, config, clock)
    J = read_answer(run_read, alone, "get_spine", {})
    spine_ids = [row["id"] for row in J["body"]["spine"]]
    cuts = read_answer(run_read, alone, "list_cuts", {})["body"]["cuts"]
    assert len(cuts) == 1, f"list_cuts answered {cuts!r}, not the fixture's one cut"
    read_answer(run_read, alone, "get_proposal", {})

    from mu_spec.dash import projector

    build = projector.build
    real_run_read = projector.run_read
    calls = []

    def counting(read_rt, tool, inputs):
        calls.append((tool, json.dumps(inputs, sort_keys=True)))
        return real_run_read(read_rt, tool, inputs)

    def pair(tool, inputs):
        return tool, json.dumps(inputs, sort_keys=True)

    # Act
    with monkeypatch.context() as patched:
        patched.setattr(projector, "run_read", counting)
        P = build(snap, config, clock)

    # 1. every bundle read answered exactly once; every other read an entry or a layer page
    assert len(BUNDLE) == 16
    counted = collections.Counter(calls)
    bundle_pairs = {pair(*BUNDLE[name]) for name in BUNDLE}
    assert len(bundle_pairs) == 16
    for name in BUNDLE:
        assert counted[pair(*BUNDLE[name])] == 1, (name, counted[pair(*BUNDLE[name])])
    others = [call for call in calls if call not in bundle_pairs]
    assert others, "no entry or layer read was made"
    assert {tool for tool, _ in others} <= {ENTRY_TOOL, LAYER_TOOL}, others

    # 2. the spine head joins its HEAD reads in order, each run_read's own bytes; spine has no rest, ship has
    head = json.loads(P.views["spine"].head.fields)
    assert list(head) == list(HEAD["spine"])
    for name in HEAD["spine"]:
        assert set(head[name]) == {"status", "body"}, (name, head[name])
        assert head[name] == json.loads(run_read(ReadRuntime(snap, config, clock), *BUNDLE[name])), name
    assert P.views["spine"].rest is None
    assert P.views["ship"].rest is not None

    # 3. a second build of the snapshot is byte-equal in every part, token and run part
    P2 = build(snap, config, clock)
    assert set(P2.views) == set(P.views)
    assert parts(P2) == parts(P)
    assert tokens(P2) == tokens(P)
    assert P2.run == P.run

    # 4. read's selections hold every layer, its head B's part; spine's one key per listed entry id
    read = P.views["read"]
    assert set(read.selections) == set(LAYERS)
    assert read.head == read.selections["B"][0]
    assert set(P.views["spine"].selections) == set(spine_ids)
    assert set(spine_ids) == set(ENTRY_IDS), spine_ids

    # 5. only the marker's counter changes: ship's token moves, spine's does not
    Q = build(dataclasses.replace(snap, marker=("n", 2, "bot")), config, clock)
    assert Q.views["ship"].token != P.views["ship"].token
    assert Q.views["spine"].token == P.views["spine"].token

    # 6. only the identity's type changes, the login still the marker's: ship's token moves
    R = build(dataclasses.replace(snap, identity=Identity("bot", "User")), config, clock)
    assert R.views["ship"].token != P.views["ship"].token

    # 7. only the inbox digest changes: queues' and spine's tokens move, order's does not
    b2 = INBOX_TWO
    assert b2 != snap.inbox.data
    U = build(dataclasses.replace(snap, inbox=Stamp(b2, record_digest(b2), 1)), config, clock)
    for view in INBOX_VIEWS:
        assert U.views[view].token != P.views[view].token, view
    assert U.views["order"].token == P.views["order"].token

    # 8. with given, the records the store holds: every part byte-equal; tokens equal off the inbox and
    # issue log, different on them
    given = Given(store.read("p"), store.read_inbox(), store.read_issues())
    G = build(snap, config, clock, given=given)
    assert parts(G) == parts(P)
    assert G.run == P.run
    for view in ORDER_SAME_UNDER_GIVEN:
        assert G.views[view].token == P.views[view].token, view
    for view in INBOX_VIEWS:
        assert G.views[view].token != P.views[view].token, view

    # 9. the run part: null without progress; copied from a real registry's progress view, never from run
    assert P.run == b"null"
    runs = RunRegistry(FixedClock(T))
    run = runs.admit("p", "person_ship", None, runs.generation("p"))
    runs.report(run, step="creating", total=5, processed=2)
    pv = runs.progress_view("p")[0]
    assert (pv["stage"], pv["stage_done"], pv["stage_total"], pv["percent"]) == ("issues", 2, 5, 40)
    assert "time_left" not in pv
    ev = strip_progress(pv)
    assert not any(name in ev for name in PROGRESS_FIELDS)
    V = build(dataclasses.replace(snap, run=ev, progress=pv), config, clock)
    v_run = json.loads(V.run)
    assert v_run == json.loads(run_part(pv, "n"))
    assert v_run["id"] == "n:" + str(pv["admitted"])
    assert (v_run["stage"], v_run["stage_done"], v_run["stage_total"], v_run["percent"]) == ("issues", 2, 5, 40)
    assert "time_left" not in v_run
    emission = [name for name in HEAD["ship"] if BUNDLE[name][0] == "get_emission"]
    assert len(emission) == 1, HEAD["ship"]
    held = keys_anywhere(json.loads(V.views["ship"].head.fields)[emission[0]])
    assert not held & set(RUN_ONLY_KEYS), held & set(RUN_ONLY_KEYS)
    W = build(dataclasses.replace(snap, run=ev, progress=None), config, clock)
    assert W.run == b"null"

    # 10. this module imports nothing under the entry point, the write handlers or the action handlers
    names = imported_modules(pathlib.Path(__file__).read_text(encoding="utf-8"))
    bad = sorted(n for n in names if any(n == f or n.startswith(f + ".") for f in FORBIDDEN_IMPORTS))
    assert not bad, bad
