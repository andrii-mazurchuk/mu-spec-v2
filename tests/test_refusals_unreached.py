"""The two UNREACHED_KEYS refusals a handler raises, held in process (T-790, T-802).

No call sequence reaches ISSUE_TARGET_NOT_ID or AUDIT_NOT_RECORDED on either unit (S-723), so each
is held by a plain unit test of the rebuilt package: no acceptance input, no unit launched, no
running-unit bytes. ISSUE_TARGET_NOT_ID's fixture is one more state line for a filed issue,
appended to the store-root issue log through append_issues with a target that is no identifier;
AUDIT_NOT_RECORDED's failure is the store's append_log raising. Every arranging call is asserted
2xx, not one status: post_request, create_project and raise_issue admit with 201. Modules under
test are imported inside each test, so a module not yet written fails only the tests that need it.
"""

import collections.abc
import re

SHIP = object()  # the sentinel Ship part: neither test reaches it


class RecordingGitHub:
    """A GitHub client stand-in: every method call on it is recorded as a request, none is sent."""

    def __init__(self) -> None:
        self.requests = []

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)

        def request(*args, **kwargs):
            self.requests.append((name, args, kwargs))

        return request


def plain(x):
    """x with every Mapping turned into a dict and every tuple into a list, recursively."""
    if isinstance(x, collections.abc.Mapping):
        return {k: plain(v) for k, v in x.items()}
    if isinstance(x, (tuple, list)):
        return [plain(v) for v in x]
    return x


def strings(doc):
    if isinstance(doc, str):
        yield doc
    elif isinstance(doc, dict):
        for v in doc.values():
            yield from strings(v)
    elif isinstance(doc, list):
        for v in doc:
            yield from strings(v)


def one_match(body, pattern: str) -> str:
    found = sorted({s for s in strings(plain(body)) if re.fullmatch(pattern, s)})
    assert len(found) == 1, (pattern, body)
    return found[0]


def runtime(monkeypatch, tmp_path):
    from mu_spec.registry import build_runtime

    monkeypatch.setenv("HOLONIC_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("MU_SPEC_PORT", "9100")
    monkeypatch.delenv("MU_SPEC_ROOT", raising=False)
    monkeypatch.delenv("MU_SPEC_GITHUB_TOKEN", raising=False)
    github = RecordingGitHub()
    return build_runtime(ship_builder=lambda client: SHIP, github=github), github


def project_with_entry(rt, actor: str) -> str:
    """Project 'p' created and holding one intent entry, all through dispatch; that entry's id."""
    from mu_spec.tools.catalogue import dispatch

    out = dispatch(rt, "post_request", {"type": "initiate", "title": actor, "project": "p", "actor": actor})
    assert 200 <= out.status < 300, out
    mid = one_match(out.body, r"msg-\d+")
    out = dispatch(rt, "create_project", {"project": "p", "in_response_to": mid, "actor": actor})
    assert 200 <= out.status < 300, out
    out = dispatch(rt, "submit_amendment", {"project": "p", "in_response_to": mid, "actor": actor,
                                            "entries": [{"layer": "I", "title": "one"}]})
    assert 200 <= out.status < 300, out
    created = plain(out.body)["created"]
    assert len(created) == 1, out
    return created[0]


def log_doc(record) -> dict:
    """A lifecycle log record as a plain dict, whether read back as a mapping or as a LogRecord."""
    return plain(record if isinstance(record, collections.abc.Mapping) else record.doc)


def test_issue_target_not_id(monkeypatch, tmp_path):
    from mu_spec.codec import (
        ISSUE_ID_KEY,
        MUTATION_KIND,
        issues_path,
        record_path,
        thaw_value,
    )
    from mu_spec.refusals import CATALOGUE
    from mu_spec.tools.catalogue import dispatch

    rt, github = runtime(monkeypatch, tmp_path)
    i1 = project_with_entry(rt, "itni")
    out = dispatch(rt, "raise_issue", {"project": "p", "target": i1, "kind": "additive", "claim": "itni",
                                       "actor": "itni"})
    assert 200 <= out.status < 300, out
    iid = one_match(out.body, r"iss-\d+")

    # one more state line for the issue: its current state (its last line) with a target that is no identifier
    issues = rt.store.read_issues()
    lines = issues.lines if issues is not None else ()
    states = [line.doc for line in lines
              if isinstance(line.doc, collections.abc.Mapping) and line.doc.get(ISSUE_ID_KEY) == iid]
    assert states, iid
    assert states[-1]["target"] == i1, states[-1]
    rt.store.append_issues([dict(thaw_value(states[-1]), target="zz")])
    path = record_path(rt.config.root, "p")
    before = path.read_bytes()
    issue_log = issues_path(rt.config.root)
    before_issues = issue_log.read_bytes()
    logged = len(rt.store.read_log(project="p"))

    expected = iid + " targets 'zz', which is not an identifier, so there is no layer to originate at"
    assert CATALOGUE["ISSUE_TARGET_NOT_ID"].template.format(iid=iid, target="zz") == expected
    assert CATALOGUE["ISSUE_TARGET_NOT_ID"].status == 400

    # 1. the citation's rule answers, with the target as its repr
    call = {"project": "p", "in_response_to": iid, "actor": "itni", "entries": [{"layer": "I", "title": "two"}]}
    out1 = dispatch(rt, "submit_amendment", call)
    assert out1.status == 400, out1
    assert plain(out1.body) == {"error": expected}

    # 2. before ENTRIES_REQUIRED in the check order
    out2 = dispatch(rt, "submit_amendment", {**call, "entries": []})
    assert out2.status == 400, out2
    assert plain(out2.body) == {"error": expected}

    # 3. no state written, one change-log line per refused call, nothing sent
    assert path.read_bytes() == before
    assert issue_log.read_bytes() == before_issues
    since = [log_doc(r) for r in rt.store.read_log(project="p")[logged:]]
    assert len(since) == 2, since
    for record in since:
        assert record["kind"] == MUTATION_KIND, record
        assert record["facts"]["status"] == 400, record
    assert github.requests == []


def test_audit_not_recorded(monkeypatch, tmp_path):
    from mu_spec.codec import MUTATION_KIND
    from mu_spec.refusals import CATALOGUE
    from mu_spec.store import Store
    from mu_spec.tools.catalogue import dispatch

    rt, github = runtime(monkeypatch, tmp_path)
    i1 = project_with_entry(rt, "anr")

    def audit(run_id: str) -> dict:
        return {"project": "p", "scope": [i1], "layer": "I", "outcome": "pass", "questions": ["recorded?"],
                "auditor": "anr", "run_id": run_id, "actor": "anr"}

    assert CATALOGUE["AUDIT_NOT_RECORDED"].status == 400
    assert CATALOGUE["AUDIT_NOT_RECORDED"].template == "the audit could not be recorded"

    # 1. the audit record's append fails: the catalogue's refusal, nothing raised, nothing logged
    k0 = len(rt.store.read_log())

    def log_down(self, record, *args, **kwargs):
        raise OSError("log down")

    with monkeypatch.context() as patched:
        patched.setattr(Store, "append_log", log_down)
        out1 = dispatch(rt, "record_audit", audit("anr-1"))
    assert out1.status == 400, out1
    assert plain(out1.body) == {"error": "the audit could not be recorded"}
    assert len(rt.store.read_log()) == k0

    # 2. the same call with a working log is admitted and adds its audit record
    out2 = dispatch(rt, "record_audit", audit("anr-2"))
    assert 200 <= out2.status < 300, out2
    log = rt.store.read_log()
    assert len(log) > k0
    kinds = [log_doc(r).get("kind") for r in log[k0:]]
    assert [k for k in kinds if k != MUTATION_KIND], kinds

    # 3. nothing sent
    assert github.requests == []
