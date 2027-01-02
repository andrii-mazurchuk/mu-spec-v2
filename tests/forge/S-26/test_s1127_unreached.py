"""S-1127's two UNREACHED_KEYS refusals a handler raises, held in process.

No unit is launched: the rebuilt runtime is built by build_runtime with a recording GitHub client (every
method call on it is a request, none is sent), and every call goes through dispatch. The arranging helpers
(runtime, project_with_entry, one_match, plain, log_doc) are the merged in-process suite's, in
tests/test_refusals_unreached.py. Modules under test are imported inside each test.
"""

import collections.abc


def _helpers():
    import tests.test_refusals_unreached as h

    return h


def _doc(record) -> dict:
    h = _helpers()
    if isinstance(record, collections.abc.Mapping):
        return h.plain(record)
    doc = getattr(record, "doc", None)
    return h.plain(doc) if doc is not None else {}


def test_issue_target_not_id_in_process(monkeypatch, tmp_path):
    """S-1127#7: an amendment citing a live issue whose current state targets 'zz' gets ISSUE_TARGET_NOT_ID,
    also with entries [] (before ENTRIES_REQUIRED); record and issue log unchanged, one mutation record with
    status 400 per call, no GitHub request."""
    from mu_spec.codec import ISSUE_ID_KEY, MUTATION_KIND, issues_path, record_path, thaw_value
    from mu_spec.refusals import CATALOGUE
    from mu_spec.tools.catalogue import dispatch

    h = _helpers()
    rt, github = h.runtime(monkeypatch, tmp_path)
    i1 = h.project_with_entry(rt, "s26-itni")
    out = dispatch(rt, "raise_issue", {"project": "p", "target": i1, "kind": "additive", "claim": "s26",
                                       "actor": "s26-itni"})
    assert 200 <= out.status < 300, out
    iid = h.one_match(out.body, r"iss-\d+")

    issues = rt.store.read_issues()
    states = [line.doc for line in (issues.lines if issues is not None else ())
              if isinstance(line.doc, collections.abc.Mapping) and line.doc.get(ISSUE_ID_KEY) == iid]
    assert states, iid
    rt.store.append_issues([dict(thaw_value(states[-1]), target="zz")])

    record = record_path(rt.config.root, "p")
    issue_log = issues_path(rt.config.root)
    before, before_issues = record.read_bytes(), issue_log.read_bytes()
    logged = len(rt.store.read_log(project="p"))
    expected = {"error": CATALOGUE["ISSUE_TARGET_NOT_ID"].template.format(iid=iid, target="zz")}
    assert expected["error"] == f"{iid} targets 'zz', which is not an identifier, so there is no layer to originate at"

    call = {"project": "p", "in_response_to": iid, "actor": "s26-itni", "entries": [{"layer": "I", "title": "two"}]}
    for n, args in enumerate((call, {**call, "entries": []}), start=1):
        answer = dispatch(rt, "submit_amendment", args)
        assert answer.status == 400, (n, answer)
        assert h.plain(answer.body) == expected, (n, answer)
        assert record.read_bytes() == before, n
        assert issue_log.read_bytes() == before_issues, n
        since = [_doc(r) for r in rt.store.read_log(project="p")[logged:]]
        assert len(since) == n, since
        assert since[-1].get("kind") == MUTATION_KIND, since[-1]
        assert since[-1]["facts"]["status"] == 400, since[-1]
    assert github.requests == []


def test_audit_not_recorded_in_process(monkeypatch, tmp_path):
    """S-1127#8: record_audit over a store whose append_log raises OSError for the audit record alone answers
    400 {'error': 'the audit could not be recorded'}, no audit record and one mutation record with status 400;
    with a working log the same call is 2xx and adds its audit record; no GitHub request."""
    from mu_spec.codec import MUTATION_KIND
    from mu_spec.store import Store
    from mu_spec.tools.catalogue import dispatch

    h = _helpers()
    rt, github = h.runtime(monkeypatch, tmp_path)
    i1 = h.project_with_entry(rt, "s26-anr")

    def audit(run_id: str) -> dict:
        return {"project": "p", "scope": [i1], "layer": "I", "outcome": "pass", "questions": ["recorded?"],
                "auditor": "s26-anr", "run_id": run_id, "actor": "s26-anr"}

    original = Store.append_log
    refused = []

    def audit_down(self, record, *args, **kwargs):
        if _doc(record).get("kind") != MUTATION_KIND:
            refused.append(_doc(record))
            raise OSError("audit log down")
        return original(self, record, *args, **kwargs)

    k0 = len(rt.store.read_log())
    with monkeypatch.context() as patched:
        patched.setattr(Store, "append_log", audit_down)
        out1 = dispatch(rt, "record_audit", audit("s26-1"))
    assert out1.status == 400, out1
    assert h.plain(out1.body) == {"error": "the audit could not be recorded"}
    assert refused, "the audit record never reached append_log"
    since = [_doc(r) for r in rt.store.read_log()[k0:]]
    assert len(since) == 1, (since, [r.get("kind") for r in refused])
    assert since[0].get("kind") == MUTATION_KIND, since
    assert since[0]["facts"]["status"] == 400, since

    k1 = len(rt.store.read_log())
    out2 = dispatch(rt, "record_audit", audit("s26-2"))
    assert 200 <= out2.status < 300, out2
    added = [_doc(r) for r in rt.store.read_log()[k1:]]
    audits = [d for d in added if d.get("kind") != MUTATION_KIND]
    assert audits, added
    assert github.requests == []
