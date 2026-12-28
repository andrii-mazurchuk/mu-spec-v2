"""The six writer person-only actions' handlers in mu_spec.writes.actions (T-859, T-870, T-871).

Their checks before the project lookup are held apart as PRE_ORDERS; cut units calls only take_cut,
re-raising its refusals unchanged and returning its Built unchanged as a lines turn, judging neither
soundness nor modules itself; the manifest actions change only their keys over literal manifests in
today's layout, save the whole manifest as manifest_form (mu_spec.manifest's canonical_manifest itself)
gives it, and carry no rewrites. Through a
real writer a taken cut appends one cut-log line, leaves the manifest bytes as they were and records
its one change line last, after the action's event, and a failed append raises out of submit with
nothing appended or recorded. Ratify and reject are judged through one fake SlicingFacts: their
checks, the slices saved under sorted canonical ids, the held behaviour filed sorted per receiving
slice and the proposal state replaced, as record rewrites in commit order. Modules
under test are imported inside the test, so a module not yet written fails only the tests that need it.
"""

import ast
import copy
import datetime
import json
import pathlib

import pytest

from mu_spec.outside import FixedClock

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
ACTIONS_SOURCE = REPO_ROOT / "mu_spec" / "writes" / "actions.py"
ACTIONS_PACKAGE = "mu_spec.writes"
AT = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)
IMPORT_MODULES = ("mu_spec.writer", "mu_spec.refusals", "mu_spec.codec", "mu_spec.manifest", "mu_spec.rules")
# what the module may import beyond IMPORT_MODULES
IMPORT_ALLOWED = ("__future__", "typing", "dataclasses", "datetime", "copy")

D_MOD = {"project": "p", "slices": {}, "allocation": {"S": 2}, "modules": {"a.py": ["S-1"]},
         "repo": None, "labels": [], "pickup": []}
D_EMPTY = dict(D_MOD, modules={})
D_ABSENT = {key: value for key, value in D_MOD.items() if key != "modules"}
D_LAB = dict(D_MOD, labels=["old"], pickup=["claimed"])

SOUND = {"sound": True, "complete": True, "clean": True, "findings": [], "cosmetic": [], "slice_findings": []}
UNSOUND = dict(SOUND, sound=False, findings=[{"kind": "orphan", "id": "B-9"}])
UNSOUND_TEXT = "graph is unsound -- it contains orphaned entries"


class FakeFacts:
    """A ShipFacts whose take_cut records each call with its positional arguments.

    take_cut raises cut when it is an exception, answers cut(*args) when it is callable and cut
    otherwise. Every other member raises AssertionError when called: the cut handler uses facts only
    through take_cut.
    """

    def __init__(self, cut=None):
        self.cut = cut
        self.cuts = []

    def take_cut(self, *args):
        self.cuts.append(args)
        if isinstance(self.cut, BaseException):
            raise self.cut
        if callable(self.cut):
            return self.cut(*args)
        return self.cut

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)

        def member(*args, **kwargs):
            raise AssertionError(f"the cut handler called facts.{name}; it may call only take_cut")

        return member


class SoundFacts(FakeFacts):
    """A FakeFacts whose gate_report answers SOUND."""

    def gate_report(self, state):
        return copy.deepcopy(SOUND)


class FakeIds:
    """An IdAllocator over doc recording every allocation without touching doc."""

    def __init__(self, doc):
        self._doc = doc
        self.allocated = []

    @property
    def doc(self):
        return self._doc

    def next(self, prefix):
        self.allocated.append(prefix)
        return f"{prefix}-{len(self.allocated)}"


def cut_line(at, note):
    """The cut-log line the fake take_cut forms for (at, note)."""
    return {"seq": 1, "at": at.timestamp(), "note": note, "members": [], "units": {}, "edges": {},
            "unimplemented": [], "stale_modules": [], "untested": [], "unimplemented_tests": [],
            "unfollowed_tests": [], "dangling": []}


def raised_by(fn, *args):
    """The Refused fn(*args) raises; fails when it raises none."""
    from mu_spec.refusals import Refused

    with pytest.raises(Refused) as caught:
        fn(*args)
    return caught.value


def imported_modules(tree: ast.AST, package: str) -> list[tuple[str, ...]]:
    """For every name an Import or ImportFrom in tree brings in, the modules it may come from.

    `import X` gives (X,); `from X import name` gives (X, X.name), since name may be a submodule;
    relative ones are resolved against package.
    """
    names = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.extend((alias.name,) for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                parts = package.split(".")
                base = parts[: len(parts) - node.level + 1]
                module = ".".join(base + ([node.module] if node.module else []))
            else:
                module = node.module or ""
            names.extend((module, f"{module}.{alias.name}") for alias in node.names)
    return names


def import_permitted(candidates: tuple[str, ...]) -> bool:
    """Whether any module an imported name may come from is IMPORT_MODULES' or IMPORT_ALLOWED's."""
    return any(module in IMPORT_MODULES or module.startswith("mu_spec.rules.")
               or module.split(".")[0] in IMPORT_ALLOWED
               for module in candidates)


def test_writer_action_handlers():
    from mu_spec.codec import CUT_LOG_NAME, MUTATION_KIND, ProjectRecord
    from mu_spec.declarations import ACTIONS
    from mu_spec.refusals import CheckContext, Refused, refuse, run_checks
    from mu_spec.writer import Built, WriteCall
    from mu_spec.writes.actions import (
        LABEL_MAX,
        LINES_ACTIONS,
        MANIFEST_KEYS,
        MANIFEST_ORDER,
        PRE_ORDERS,
        PROPOSAL_REWRITE,
        REWRITE_ACTIONS,
        WRITE_HANDLERS,
        WRITER_ACTIONS,
        CutUnitsHandler,
        SetDelegationHandler,
        SetLabelsHandler,
        SetRepoHandler,
        canonical_id,
        manifest_form,
    )
    from mu_spec.writes.reasonform import answer_body

    def state_of(d):
        return ProjectRecord.from_doc("p", copy.deepcopy(d))

    assert AT.timestamp() == 1767225600.0

    # 1. the declarations
    assert WRITER_ACTIONS == ("cut_units", "ratify", "reject", "set_repo", "set_labels", "set_delegation")
    assert set(WRITE_HANDLERS) == set(PRE_ORDERS) == set(MANIFEST_KEYS) == set(WRITER_ACTIONS)
    assert set(WRITER_ACTIONS) <= {spec.name for spec in ACTIONS}
    assert LINES_ACTIONS == ("cut_units",)
    assert set(LINES_ACTIONS) <= set(WRITER_ACTIONS)
    assert not set(LINES_ACTIONS) & set(REWRITE_ACTIONS)
    assert set(REWRITE_ACTIONS) == {"ratify", "reject"}
    assert REWRITE_ACTIONS["reject"] == (PROPOSAL_REWRITE,)
    assert MANIFEST_KEYS["cut_units"] == ()
    assert MANIFEST_KEYS["set_labels"] == ("labels", "pickup")
    assert LABEL_MAX == 50
    import mu_spec.manifest

    assert manifest_form is mu_spec.manifest.canonical_manifest

    # 2. the checks before the project lookup, run with no state
    def pre(action, body):
        run_checks(PRE_ORDERS[action], CheckContext("nope", None, body))

    assert raised_by(pre, "set_repo", {}).refusal.name == "REPO_REQUIRED"
    e = raised_by(pre, "set_repo", {"repo": 5})
    assert e.refusal.name == "REPO_NOT_STRING"
    assert e.status == 400
    assert e.message == "'repo' must be a string, or null to clear it"
    pre("set_repo", {"repo": "not a repo"})
    assert raised_by(pre, "set_labels", {}).refusal.name == "LABELS_REQUIRED"
    pre("set_labels", {"labels": [""]})
    e = raised_by(pre, "set_delegation", {"enabled": "yes"})
    assert e.refusal.name == "DELEGATION_NOT_BOOL"
    assert e.message == "'enabled' must be true or false"
    pre("set_delegation", {"enabled": True})
    for action in ("cut_units", "ratify", "reject"):
        assert tuple(PRE_ORDERS[action]) == (), action

    # 3. cut units: take_cut alone judges the cut; every other facts member raises AssertionError
    cut_call = WriteCall("cut_units", {"note": "n"}, "a", None, False)
    assert tuple(CutUnitsHandler.check_order) == ()

    def cut(d, facts):
        state = state_of(d)
        doc = copy.deepcopy(d)
        before = copy.deepcopy(doc)
        ids = FakeIds(doc)
        h = CutUnitsHandler(facts)
        return h, state, doc, before, ids

    def refused(name, extra):
        with pytest.raises(Refused) as caught:
            refuse(name, extra=extra)
        return caught.value

    # 3a. take_cut's CUT_UNSOUND is kept and re-raised unchanged
    cu = refused("CUT_UNSOUND", {"project": "p", "cut": False, "reason": None, "gates": UNSOUND})
    facts = FakeFacts(cu)
    h, state, doc, before, ids = cut(D_MOD, facts)
    assert raised_by(h.build, state, cut_call, doc, ids, AT) is cu
    assert h.refused is cu
    assert cu.status == 409
    b = answer_body(cu)
    assert list(b) == ["project", "cut", "reason", "gates"]
    assert b["project"] == "p"
    assert b["cut"] is False
    assert b["reason"] == UNSOUND_TEXT
    assert b["gates"] == UNSOUND
    assert "error" not in b
    assert doc == before
    assert ids.allocated == []
    assert facts.cuts == [(state, AT, "n")]

    # 3b. take_cut's CUT_NO_MODULES is kept and re-raised unchanged
    cn = refused("CUT_NO_MODULES", {"project": "p", "cut": False, "reason": None, "unimplemented": ["S-1", "S-2"]})
    facts = FakeFacts(cn)
    h, state, doc, before, ids = cut(D_EMPTY, facts)
    assert raised_by(h.build, state, cut_call, doc, ids, AT) is cn
    assert h.refused is cn
    assert cn.status == 409
    b = answer_body(cn)
    assert b["reason"] == cn.message
    assert b["unimplemented"] == ["S-1", "S-2"]
    assert "gates" not in b
    assert "error" not in b
    assert facts.cuts == [(state, AT, "n")]

    # 3c. a manifest declaring no modules is not refused by the handler: take_cut's Built is returned
    bt = Built({"project": "p", "cut": True, "seq": 1}, 200, appends={CUT_LOG_NAME: (cut_line(AT, "n"),)})
    for d in (D_EMPTY, D_ABSENT):
        facts = FakeFacts(bt)
        h, state, doc, before, ids = cut(d, facts)
        assert h.build(state, cut_call, doc, ids, AT) is bt, d
        assert h.refused is None

    # 3d. a taken cut's Built is returned unchanged, doc and ids untouched
    facts = FakeFacts(bt)
    h, state, doc, before, ids = cut(D_MOD, facts)
    assert h.build(state, cut_call, doc, ids, AT) is bt
    assert h.refused is None
    assert doc == before
    assert ids.allocated == []
    assert facts.cuts == [(state, AT, "n")]

    # 4. set labels: labels checked before pickup, stored trimmed with first occurrences kept
    def labels(body):
        state = state_of(D_LAB)
        h = SetLabelsHandler()
        run_checks(h.check_order, CheckContext("p", state, body))
        return h, state

    body = {"labels": [" a ", "a", "b"]}
    h, state = labels(body)
    doc = copy.deepcopy(D_LAB)
    before = copy.deepcopy(doc)
    built = h.build(state, WriteCall("set_labels", body, "a", None, False), doc, FakeIds(doc), AT)
    assert built.status == 200
    assert dict(built.body) == {"project": "p", "labels": ["a", "b"], "pickup": ["claimed"]}
    assert doc["labels"] == ["a", "b"]
    assert doc["pickup"] == ["claimed"]
    assert doc == manifest_form({**before, "labels": ["a", "b"]})
    assert list(doc) == list(MANIFEST_ORDER)
    assert doc["delegation"] is None

    e = raised_by(labels, {"labels": ["x" * 51]})
    assert e.refusal.name == "LABEL_TOO_LONG"
    assert e.message == "'" + "x" * 51 + "' is longer than 50 characters"
    labels({"labels": ["x" * 50]})
    assert raised_by(labels, {"labels": ["a"], "pickup": [""]}).refusal.name == "LABEL_EMPTY"
    assert raised_by(labels, {"labels": ["a"], "pickup": "c"}).refusal.name == "LABELS_NOT_LIST"
    assert raised_by(labels, {"labels": [""], "pickup": "c"}).refusal.name == "LABEL_EMPTY"

    # 5. set repo changes only repo, saves the manifest by manifest_form, and its records start with the change line
    repo_call = WriteCall("set_repo", {"repo": "o/r"}, "a", None, False)
    h = SetRepoHandler()
    doc = copy.deepcopy(D_MOD)
    before = copy.deepcopy(doc)
    built = h.build(state_of(D_MOD), repo_call, doc, FakeIds(doc), AT)
    assert built.status == 200
    assert dict(built.body) == {"project": "p", "repo": "o/r"}
    assert doc == manifest_form({**before, "repo": "o/r"})
    assert list(doc) == list(MANIFEST_ORDER)
    assert doc["delegation"] is None
    assert not built.appends
    assert not getattr(built, "rewrites", ())
    records = h.log_records(repo_call, built, AT)
    assert records and records[0].kind == MUTATION_KIND
    assert all(record.seq is None for record in records)

    # 6. set delegation stores its object with at a number, the manifest in MANIFEST_ORDER
    h = SetDelegationHandler()
    doc = copy.deepcopy(D_MOD)
    h.build(state_of(D_MOD), WriteCall("set_delegation", {"enabled": True, "note": "go"}, "a", None, False),
            doc, FakeIds(doc), AT)
    assert list(doc["delegation"]) == ["enabled", "note", "actor", "at"]
    assert doc["delegation"]["enabled"] is True
    assert doc["delegation"]["note"] == "go"
    assert doc["delegation"]["at"] == 1767225600.0
    assert isinstance(doc["delegation"]["at"], (int, float))
    assert not isinstance(doc["delegation"]["at"], (bool, str))
    assert list(doc) == list(MANIFEST_ORDER)

    # 6b. manifest_form: MANIFEST_ORDER keys only, '' and non-object delegation as None, slice members and
    # module ids as sorted canonical ids without repeats, paths and slices in str order
    def b(n):
        return canonical_id("B-" + str(n))

    f = manifest_form({"extra": 1, **D_MOD, "repo": "", "delegation": "yes",
                       "slices": {"z": {"members": [dot(7), b(100), b(11), b(7)], "type": "t"}},
                       "modules": {"b.py": [b(2), b(1)], "a.py": []}})
    assert list(f) == list(MANIFEST_ORDER)
    assert f["repo"] is None
    assert f["delegation"] is None
    want = sorted({b(7), b(100), b(11)})
    assert want != [b(7), b(11), b(100)]  # so str order and identifier-number order differ
    assert f["slices"]["z"] == {"members": want, "type": "t"}
    assert list(f["modules"]) == ["a.py", "b.py"]
    assert sorted([b(1), b(2)]) != [b(2), b(1)]
    assert f["modules"]["b.py"] == sorted([b(1), b(2)])

    # 7. the module's imports are only those listed, and it reads no ship or github attribute
    tree = ast.parse(ACTIONS_SOURCE.read_text(encoding="utf-8"), filename=str(ACTIONS_SOURCE))
    for candidates in imported_modules(tree, ACTIONS_PACKAGE):
        assert import_permitted(candidates), (
            f"mu_spec/writes/actions.py imports {candidates[-1]!r}: it may import only {IMPORT_MODULES}"
        )
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            assert node.attr not in ("ship", "github"), (
                f"mu_spec/writes/actions.py reads an attribute named {node.attr!r} at line {node.lineno}"
            )


def set_environment(monkeypatch, **texts: str) -> None:
    """Every configuration variable absent but those given, by field name."""
    from mu_spec.outside import ENV_NAMES

    for name in ENV_NAMES.values():
        monkeypatch.delenv(name, raising=False)
    for field, text in texts.items():
        monkeypatch.setenv(ENV_NAMES[field], text)


class FakeGitHub:
    """A GitHubClient stand-in: every method call on it is recorded as a request, none is sent."""

    def __init__(self) -> None:
        self.requests = []

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)

        def request(*args, **kwargs):
            self.requests.append((name, args, kwargs))

        return request


def test_cut_through_writer(tmp_path, monkeypatch):
    from mu_spec.codec import (
        CUT_LOG_NAME,
        MUTATION_KIND,
        ProjectRecord,
        encode_record,
        record_path,
    )
    from mu_spec.outside import PROJECTS_SUBDIR
    from mu_spec.registry import build_runtime
    from mu_spec.writer import Built, WriteCall
    from mu_spec.writes.actions import CutUnitsHandler

    D = tmp_path / "state"
    manifest = record_path(D / PROJECTS_SUBDIR, "p")
    manifest.parent.mkdir(parents=True)
    manifest.write_bytes(encode_record(ProjectRecord.from_doc("p", copy.deepcopy(D_MOD))))
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    set_environment(monkeypatch, port="9100", state_dir=str(D))
    rt = build_runtime(ship_builder=lambda client: object(), clock=FixedClock(AT), github=FakeGitHub())
    manifest = record_path(rt.config.root, "p")
    cut_log = manifest.parent / CUT_LOG_NAME
    w = rt.registry.writer("p")

    def taken(state, at, note):
        return Built({"project": "p", "cut": True, "seq": 1}, 200, appends={CUT_LOG_NAME: (cut_line(at, note),)})

    facts = SoundFacts(taken)
    m0 = manifest.read_bytes()
    c0 = cut_log.read_bytes() if cut_log.exists() else b""
    log0 = rt.store.read_log(project="p")
    n0 = len(log0)

    # 1. a taken cut appends one cut-log line, leaves the manifest bytes, and records its change line last
    out = w.submit(WriteCall("cut_units", {"note": "n"}, "a", None, False), CutUnitsHandler(facts))
    assert out.status == 200, out
    assert manifest.read_bytes() == m0
    c1 = cut_log.read_bytes()
    assert c1.startswith(c0)
    added = c1[len(c0):].splitlines()
    assert len(added) == 1, added
    assert json.loads(added[0]) == cut_line(AT, "n")
    log1 = rt.store.read_log(project="p")
    new = log1[n0:]
    assert new, "a taken cut recorded nothing"
    # the writer records the action's event before the change line, and the change line only once
    kinds = [record.kind for record in new]
    assert kinds.count(MUTATION_KIND) == 1, kinds
    assert new[-1].kind == MUTATION_KIND, kinds
    old_seqs = [record.seq for record in log0]
    new_seqs = [record.seq for record in new]
    assert all(isinstance(seq, int) for seq in new_seqs), new_seqs
    assert new_seqs == sorted(set(new_seqs)), new_seqs
    assert not old_seqs or min(new_seqs) > max(old_seqs), (old_seqs, new_seqs)

    # 2. a failed append raises out of submit with nothing appended or recorded
    n1 = len(log1)
    err = OSError("disk full")

    def failing(*args, **kwargs):
        raise err

    monkeypatch.setattr(rt.store, "append_lines", failing)
    h = CutUnitsHandler(facts)
    with pytest.raises(OSError) as raised:
        w.submit(WriteCall("cut_units", {"note": "n2"}, "a", None, False), h)
    assert raised.value is err
    assert h.refused is None
    assert cut_log.read_bytes() == c1
    assert manifest.read_bytes() == m0
    assert len(rt.store.read_log(project="p")) == n1


# Fixture ids are literal strings of this test's own fake slicing, never references to entries of a
# specification: raw(n) is the unpadded spelling, dot(n) the same with U+00B7 for the hyphen, and
# the canonical spelling b(n) is taken from canonical_id inside the test, never written by hand.
def raw(n):
    return "B-" + str(n)


def dot(n):
    return "B·" + str(n)


PROPOSAL_NONE_STATE = {"status": "none", "proposal": {}, "note": "", "last_rejection": None}


def E(i):
    """A behaviour entry as held_behaviour answers it: id first, no 'layer'."""
    return {"id": i, "derives_from": ["A-1"], "title": i}


def SE(i):
    """A behaviour entry as slice_behaviour answers it, its keys in another order."""
    return {"title": i, "id": i, "derives_from": ["A-1"]}


def PENDING(prop, note="n"):
    """A proposal state with prop waiting for ratification."""
    return {"status": "pending", "proposal": prop, "note": note, "last_rejection": None}


class FakeSlicing:
    """A SlicingFacts recording every call by name with its arguments.

    proposal_state answers ps; entry_ids answers entries; slice_findings answers findings;
    held_behaviour answers held; slice_behaviour(state, name) answers stored.get(name, ()).
    """

    def __init__(self, ps, entries, findings=(), held=(), stored=None):
        self.ps = ps
        self.entries = frozenset(entries)
        self.findings = findings
        self.held = held
        self.stored = stored or {}
        self.calls = []

    def proposal_state(self, state):
        self.calls.append(("proposal_state", (state,)))
        return copy.deepcopy(self.ps)

    def entry_ids(self, state):
        self.calls.append(("entry_ids", (state,)))
        return self.entries

    def slice_findings(self, state, slices):
        self.calls.append(("slice_findings", (state, slices)))
        return self.findings

    def held_behaviour(self, state):
        self.calls.append(("held_behaviour", (state,)))
        return tuple(copy.deepcopy(entry) for entry in self.held)

    def slice_behaviour(self, state, name):
        self.calls.append(("slice_behaviour", (state, name)))
        return tuple(copy.deepcopy(entry) for entry in self.stored.get(name, ()))

    def called(self, name):
        return [args for called, args in self.calls if called == name]


def members_of(value):
    """The member ids of one slice as slice_findings was given it: a stored slice object or its members."""
    from collections.abc import Mapping

    return list(value["members"]) if isinstance(value, Mapping) else list(value)


def test_ratify_and_reject_handlers():
    from mu_spec.codec import MUTATION_KIND, ProjectRecord
    from mu_spec.refusals import CheckContext, Refused, run_checks
    from mu_spec.writer import WriteCall
    from mu_spec.writes.actions import (
        MANIFEST_ORDER,
        PROPOSED_TYPE,
        RATIFIED_FIELD,
        RatifyHandler,
        RejectHandler,
        canonical_id,
    )

    def b(n):
        return canonical_id("B-" + str(n))

    # preconditions: the spellings the steps below tell apart
    assert canonical_id(raw(1)) == canonical_id(dot(1)) == b(1)
    for n in (1, 2, 3, 4, 5, 7, 9, 20, 99, 100):
        assert isinstance(b(n), str), n
    assert b(1) != raw(1)
    assert b(3) != raw(3)
    assert b(4) != raw(4)
    assert canonical_id(5) is None
    assert canonical_id("") is None
    assert canonical_id("nonsense") is None

    D = {"project": "p", "slices": {"old": {"members": [b(5)], "type": "feature"}}, "allocation": {"B": 200},
         "modules": {}, "repo": None, "labels": [], "pickup": []}
    # b(4) is superseded but stored
    entry_ids = frozenset({b(1), b(2), b(3), b(4), b(5), b(7), b(9), b(20), b(100)})

    def S(members):
        return {"members": members, "type": "feature"}

    class Press:
        """One fresh handler over a fresh doc of D, its checks run and then its build."""

        def __init__(self, handler_class, action, sl, body):
            self.state = ProjectRecord.from_doc("p", copy.deepcopy(D))
            self.doc = copy.deepcopy(D)
            self.before = copy.deepcopy(self.doc)
            self.ids = FakeIds(self.doc)
            self.sl = sl
            self.h = handler_class(sl)
            self.call = WriteCall(action, body, "a", None, False)

        def __call__(self):
            run_checks(self.h.check_order, CheckContext("p", self.state, self.call.args))
            return self.h.build(self.state, self.call, self.doc, self.ids, AT)

    def ratify(ps, entries=entry_ids, **slicing):
        return Press(RatifyHandler, "ratify", FakeSlicing(ps, entries, **slicing), {})

    def refused(press):
        e = raised_by(press)
        assert press.doc == press.before
        assert press.h.refused is e
        return e

    def content_of(built, kind, name):
        found = [content for k, s, content in built.rewrites if (k, s) == (kind, name)]
        assert len(found) == 1, ([(k, s) for k, s, _ in built.rewrites], kind, name)
        return found[0]

    def ids_in(content):
        return [entry["id"] for entry in content]

    # 1a. no proposal waiting
    e = refused(ratify(PROPOSAL_NONE_STATE))
    assert e.refusal.name == "NO_PROPOSAL_WAITING"
    assert e.status == 400
    assert e.message == "no proposal is waiting for ratification"

    # 1b. members not a list
    e = refused(ratify(PENDING({"a": S(raw(1))})))
    assert e.refusal.name == "MEMBERS_NOT_LIST"
    assert e.message == "members of 'a' must be a list"

    # 1c. a member not an entry, named in the canonical spelling; a superseded one stored is an entry
    e = refused(ratify(PENDING({"a": S([raw(99)])})))
    assert e.refusal.name == "NOT_AN_ENTRY"
    assert e.message == canonical_id(raw(99)) + " is not an entry in 'p'"
    e = refused(ratify(PENDING({"a": S([raw(4)])}), entries=entry_ids - {b(4)}))
    assert e.refusal.name == "NOT_AN_ENTRY"
    assert e.message.startswith(b(4)), e.message
    assert raw(4) + " " not in e.message, e.message
    press = ratify(PENDING({"a": S([raw(4)])}))
    try:
        press()
    except Refused as exc:
        assert exc.refusal.name != "NOT_AN_ENTRY", exc.message

    # 1d. a member that does not parse
    e = refused(ratify(PENDING({"a": S(["nonsense"])})))
    assert e.refusal.name == "UNREADABLE_ID"
    assert e.status == 400

    # 1e. one id under two proposed slices, in one spelling or two
    e = refused(ratify(PENDING({"a": S([raw(1)]), "b": S([raw(1)])})))
    assert e.refusal.name == "TWO_OWNERS"
    assert e.message.startswith(b(1) + " is proposed for both 'a' and 'b'."), e.message
    e = refused(ratify(PENDING({"a": S([raw(2)]), "b": S([dot(2)])})))
    assert e.refusal.name == "TWO_OWNERS"
    assert e.message.startswith(b(2) + " is proposed for both 'a' and 'b'."), e.message

    # 1f. the structure is judged on the current slices with the proposed ones added, in canonical spelling
    press = ratify(PENDING({"a": S([raw(1)])}),
                   findings=(("cycle", "a", "x"), ("edge", "b", "y")))
    e = refused(press)
    assert e.refusal.name == "BREAKS_STRUCTURE"
    assert e.message == "ratifying would break the slice structure: cycle in a: x; edge in b: y"
    calls = press.sl.called("slice_findings")
    assert calls, "slice_findings was never asked"
    state, slices = calls[0]
    assert state is press.state
    assert set(slices) == {"old", "a"}
    old = slices["old"]
    assert old == D["slices"]["old"] or members_of(old) == [b(5)], old
    assert members_of(slices["a"]) == [b(1)]

    # 2. a passing ratify saves the proposed slices under sorted canonical ids by manifest_form, keeps an
    # existing slice it does not name, files the held behaviour per receiving slice, then the rest, then
    # replaces the proposal state
    ps = PENDING({"zeta": S([raw(3), raw(1)]), "mid": S([raw(9)])})
    assert sorted(["zeta", "mid"]) == ["mid", "zeta"]  # so name order would put 'mid' first
    assert sorted([b(3), b(1)]) != [b(3), b(1)]  # so proposal order and str order differ
    press = ratify(ps, held=(E(b(3)), E(b(1)), E(b(7)), E(b(9))), stored={"zeta": (SE(b(2)),)})
    built = press()
    doc, before = press.doc, press.before
    # a new slice takes PROPOSED_TYPE, never the proposal's 'feature'
    assert doc["slices"] == {"mid": {"members": [b(9)], "type": PROPOSED_TYPE},
                             "old": D["slices"]["old"],
                             "zeta": {"members": sorted([b(3), b(1)]), "type": PROPOSED_TYPE}}
    assert list(doc["slices"]) == ["mid", "old", "zeta"]
    assert list(doc) == list(MANIFEST_ORDER)
    assert doc["delegation"] is None
    for key, value in before.items():
        if key != "slices":
            assert doc[key] == value, key
    assert not built.appends
    assert [(k, s) for k, s, _ in built.rewrites] == [
        ("behaviour", "zeta"), ("behaviour", "mid"), ("behaviour", None), ("proposal", None)]
    assert sorted([b(2), b(3), b(1)]) != [b(2), b(3), b(1)]  # so stored-then-held order differs
    assert ids_in(content_of(built, "behaviour", "zeta")) == sorted([b(2), b(3), b(1)])
    assert ids_in(content_of(built, "behaviour", "mid")) == [b(9)]
    assert ids_in(content_of(built, "behaviour", None)) == [b(7)]
    # each filed entry is written as slicing answered it: same keys, key order and values, no 'layer'
    zeta = {entry["id"]: entry for entry in content_of(built, "behaviour", "zeta")}
    for n in (3, 1):
        assert zeta[b(n)] == E(b(n))
        assert list(zeta[b(n)]) == ["id", "derives_from", "title"]
    assert zeta[b(2)] == SE(b(2))
    assert list(zeta[b(2)]) == ["title", "id", "derives_from"]
    for name, n in (("mid", 9), (None, 7)):
        item, = content_of(built, "behaviour", name)
        assert item == E(b(n))
        assert list(item) == ["id", "derives_from", "title"]
    proposal =content_of(built, "proposal", None)
    assert proposal["status"] == "none"
    # the proposal is kept as stored, its raw spellings not rewritten
    assert proposal[RATIFIED_FIELD] == ps["proposal"]
    assert "note" not in proposal
    assert "last_rejection" not in proposal
    assert built.status == 200
    assert built.body["project"] == "p"
    assert built.body["ratified"] is True
    assert built.body["filed"] == sorted([b(3), b(1), b(9)])
    assert built.body["slices"] == {"zeta": sorted([b(3), b(1)]), "mid": [b(9)]}
    assert list(built.body["slices"]) == ["zeta", "mid"]
    assert "old" not in built.body["slices"]
    assert press.ids.allocated == []
    assert press.h.refused is None

    # 5. ratify's records: the change line first, its 'was' the slices and proposal state before
    records = press.h.log_records(press.call, built, AT)
    assert records and records[0].kind == MUTATION_KIND
    was = records[0].doc["facts"]["was"]
    assert was["slices"] == {"old": [b(5)]}
    assert was["proposal"] == ps
    assert all(record.seq is None for record in records)

    # 3. filed is in str order, not identifier-number order
    ps3 = PENDING({"a": S([raw(100), raw(20), raw(3)])})
    want = sorted([b(100), b(20), b(3)])
    assert want != [b(3), b(20), b(100)]
    built = ratify(ps3, held=(E(b(100)), E(b(20)), E(b(3))))()
    assert built.body["filed"] == want

    # 4. nothing held names no behaviour rewrite; an entry already in its slice is not added twice;
    # two spellings of one id in one slice are one member
    built = ratify(ps3)()
    assert [(k, s) for k, s, _ in built.rewrites] == [("proposal", None)]
    assert built.body["filed"] == []
    built = ratify(PENDING({"a": S([raw(1)])}), held=(E(b(1)),), stored={"a": (E(b(1)),)})()
    assert ids_in(content_of(built, "behaviour", "a")) == [b(1)]
    assert ids_in(content_of(built, "behaviour", None)) == []
    press = ratify(PENDING({"a": S([raw(1), dot(1)])}))
    built = press()
    assert press.doc["slices"]["a"]["members"] == [b(1)]
    assert built.body["slices"] == {"a": [b(1)]}

    # 6. reject: a pending proposal kept under last_rejection with the call's note, nothing else rewritten
    def reject(ps, body):
        return Press(RejectHandler, "reject", FakeSlicing(ps, entry_ids), body)

    e = refused(reject(PROPOSAL_NONE_STATE, {}))
    assert e.refusal.name == "NO_PROPOSAL_WAITING"
    ps6 = PENDING({"a": S([raw(1)])}, note="mine")
    press = reject(ps6, {})
    built = press()
    assert press.doc == press.before
    assert len(built.rewrites) == 1
    kind, name, content = built.rewrites[0]
    assert (kind, name) == ("proposal", None)
    assert content == {"status": "none", "last_rejection": {"note": "", "proposal": ps6["proposal"]}}
    assert RATIFIED_FIELD not in content
    assert built.status == 200
    assert dict(built.body) == {"project": "p", "rejected": True, "next": "slicing runs again"}
    records = press.h.log_records(press.call, built, AT)
    assert records and records[0].kind == MUTATION_KIND
    assert records[0].doc["facts"]["was"] == {"proposal": ps6}
    press = reject(ps6, {"note": "why"})
    (_, _, content), = press().rewrites
    assert content["last_rejection"]["note"] == "why"
