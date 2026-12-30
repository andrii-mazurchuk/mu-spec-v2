"""S-354 (S-944): unitcheck.invariants.run over faked unit runs: the facts and details runs, the judged history and
each attempt's verdict. open_session, unit_run and outbound_faults are replaced as the module calls them
(s354_support.faked); the unit's modules are imported inside each test.
"""

from pathlib import Path

from s354_support import (
    MUTATION_LINE,
    commands,
    faked,
    files,
    full_facts,
    judged_case,
    only_fault,
    spine_only,
    store,
    verdict,
)


def test_facts_and_details_runs(tmp_path, monkeypatch):
    """S-944#1: the facts run sends exactly project_reads(p) per stored project then store_call(); the details run
    only detail_call(p, x), identifier order."""
    from unitcheck.invariants import JUDGED_LABEL, detail_call, run, store_call, stored_projects
    from unitcheck.replay import project_reads

    P = store(tmp_path / "P", ("b", "a"))
    prompts = tmp_path / "prompts"
    prompts.mkdir()
    running, rebuilt = commands(tmp_path)
    facts = full_facts(("a", "b"))

    def answer(unit, label, calls, i):
        got = facts(calls[i]) if label != JUDGED_LABEL else None
        return {} if got is None else {"status": got[0], "body": got[1]}

    runs, _ = faked(monkeypatch, answer)
    root = tmp_path / "root"
    root.mkdir()
    run(running, rebuilt, str(root), P, str(prompts), {}, read_calls=spine_only)

    facts_run, details_run = runs[0], runs[1]
    assert facts_run["cmd"] == running and details_run["cmd"] == running, (facts_run["cmd"], details_run["cmd"])
    order = stored_projects(P)
    assert set(order) == {"a", "b"}, order
    want = sum((project_reads(p) for p in order), ()) + (store_call(),)
    assert facts_run["history"].calls == want, facts_run["history"].calls
    # The spine holds S-0, S-2, S-5 for each project; detail reads in identifier order, project by project.
    want_details = tuple(detail_call(p, x) for p in order for x in ("S-0", "S-2", "S-5"))
    assert details_run["history"].calls == want_details, details_run["history"].calls
    # Only the two judged runs follow, neither a facts nor a details run.
    assert len(runs) == 4, [(r["cmd"].label, r["setting"].label) for r in runs]
    assert all(r["setting"].label == JUDGED_LABEL for r in runs[2:]), [r["setting"] for r in runs]


def test_spine_404_forms_nothing(tmp_path, monkeypatch):
    """S-944#2: a running spine read answered 404 leaves that project with no attempt formed."""
    from unitcheck.invariants import ATTEMPTS

    report, runs, _, _ = judged_case(monkeypatch, tmp_path, projects=("a", "b"), spine_status={"b": 404})
    of = {(x.project, x.attempt): x for x in report.attempts}
    assert len(report.attempts) == 14 and len(of) == 14, report.attempts
    for _, name, _, _, _ in ATTEMPTS:
        assert of[("b", name)].call is None, of[("b", name)]
        assert of[("a", name)].call is not None, of[("a", name)]
    assert all(v.project == "a" for v in report.verdicts), report.verdicts
    judged = runs[2]["history"].calls
    assert judged and all(c.project != "b" for c in judged), judged


def test_admitted_attempt_is_wrong_attempt(tmp_path, monkeypatch):
    """S-944#3: a running unit admitting split_into_existing gives 'wrong attempt', never counted for its rule."""
    from unitcheck.invariants import NO_ATTEMPT_RULES

    admitted = {"status": 200, "body": b'{"ok": true}'}
    report, _, _, _ = judged_case(monkeypatch, tmp_path,
                                  attempts=lambda u, p, n: admitted if n == "split_into_existing" else {})
    v = verdict(report, "split_into_existing")
    assert any("wrong attempt" in f for f in v.faults), v
    assert v.own_rule is False, v
    assert report.unreached == ("split_into_existing",), report.unreached
    assert report.other_rule == (), report.other_rule
    assert all(not w.faults for w in report.verdicts if w.attempt != "split_into_existing"), report.verdicts
    assert report.passed is False, report
    assert report.no_attempt == NO_ATTEMPT_RULES, report.no_attempt


def test_other_rule_reported_and_unreached(tmp_path, monkeypatch):
    """S-944#4: one refusing entry_id with 'invalid JSON' lists it in other_rule; with no project reaching that
    rule it is in unreached and the report fails."""
    other = {"status": 400, "body": b'{"error": "invalid JSON"}'}

    report, _, _, _ = judged_case(monkeypatch, tmp_path, attempts=lambda u, p, n: other if n == "entry_id" else {})
    assert report.other_rule == ("a/entry_id",), report.other_rule
    v = verdict(report, "entry_id")
    assert v.faults == () and v.own_rule is False, v
    assert report.unreached == ("entry_id",), report.unreached
    assert report.passed is False, report


def test_other_rule_reached_elsewhere(tmp_path, monkeypatch):
    """S-944#4: the same refusal on one project while another reaches entry_id's own rule: other_rule lists it,
    yet the rule is reached, so nothing is unreached and the report passes."""
    other = {"status": 400, "body": b'{"error": "invalid JSON"}'}

    report, _, _, _ = judged_case(monkeypatch, tmp_path, projects=("a", "b"),
                                  attempts=lambda u, p, n: other if (p, n) == ("b", "entry_id") else {})
    assert report.other_rule == ("b/entry_id",), report.other_rule
    assert verdict(report, "entry_id", "a").own_rule is True, report.verdicts
    assert report.unreached == (), report.unreached
    assert report.passed is True, report


def test_rebuilt_refusal_one_byte_apart(tmp_path, monkeypatch):
    """S-944#5: a rebuilt refusal one byte apart fails, a byte of a masked time field included (no mask)."""
    from s354_support import refusal

    def apart(u, p, n):
        if (u, n) == ("rebuilt", "entry_slice_key"):
            got = refusal(n)
            return {"body": got["body"] + b" "}
        return {}

    report, _, _, _ = judged_case(monkeypatch, tmp_path, attempts=apart)
    only_fault(report, "entry_slice_key")
    assert verdict(report, "entry_slice_key").rebuilt[1] != verdict(report, "entry_slice_key").running[1]

    def timed(u, p, n):
        if n == "second_successor":
            return refusal(n, at="2026-12-30T10:00:0" + ("1Z" if u == "running" else "2Z"))
        return {}

    report, _, _, _ = judged_case(monkeypatch, tmp_path / "t", attempts=timed)
    only_fault(report, "second_successor")


def test_rebuilt_admits_repeated_member(tmp_path, monkeypatch):
    """S-944#6: a rebuilt unit admitting the repeated member while the running unit refuses fails."""
    admitted = {"status": 200, "body": b'{"ok": true}'}
    report, _, _, _ = judged_case(monkeypatch, tmp_path,
                                  attempts=lambda u, p, n: admitted
                                  if (u, n) == ("rebuilt", "repeated_member_proposal") else {})
    only_fault(report, "repeated_member_proposal")
    v = verdict(report, "repeated_member_proposal")
    assert v.own_rule is True and v.rebuilt[0] == 200, v
    assert report.unreached == (), report.unreached


def test_rewriting_attempt_fails_and_marks_later(tmp_path, monkeypatch):
    """S-944#7: an attempt rewriting a record fails through changed and marks later verdicts after_landed."""
    from mu_spec.codec import record_path
    from unitcheck.invariants import ATTEMPTS

    rec = record_path(Path("projects"), "a").as_posix()
    report, _, _, _ = judged_case(monkeypatch, tmp_path,
                                  attempts=lambda u, p, n: {"changed": ((rec, b'{"x":1}'),)}
                                  if (u, n) == ("rebuilt", "split_foreign_member") else {})
    only_fault(report, "split_foreign_member")
    names = [a[1] for a in ATTEMPTS]
    at = names.index("split_foreign_member")
    assert len(report.verdicts) == 7, report.verdicts
    for v in report.verdicts:
        assert v.after_landed is (names.index(v.attempt) > at), v


def test_missing_rebuilt_log_line(tmp_path, monkeypatch):
    """S-944#8: a missing rebuilt log line fails; a log line differing only in a masked time field does not."""
    report, _, _, _ = judged_case(monkeypatch, tmp_path,
                                  attempts=lambda u, p, n: {"log_lines": ()}
                                  if (u, n) == ("rebuilt", "repeated_member_score") else {})
    only_fault(report, "repeated_member_score")

    moved = MUTATION_LINE.replace(b"10:00:00", b"11:11:11")
    assert moved != MUTATION_LINE
    report, _, _, _ = judged_case(monkeypatch, tmp_path / "m",
                                  attempts=lambda u, p, n: {"log_lines": (moved,)} if u == "rebuilt" else {})
    assert all(v.faults == () for v in report.verdicts), report.verdicts
    assert report.passed is True, report


def test_no_attempt_always(tmp_path, monkeypatch):
    """S-944#9: every report has no_attempt == NO_ATTEMPT_RULES, passing, failing, or with nothing formed."""
    from unitcheck.invariants import NO_ATTEMPT_RULES

    report, _, _, _ = judged_case(monkeypatch, tmp_path / "pass")
    assert report.passed is True and report.no_attempt == NO_ATTEMPT_RULES, report
    report, _, _, _ = judged_case(monkeypatch, tmp_path / "fail",
                                  outbound=lambda r: ("x",) if r.unit == "rebuilt" else ())
    assert report.passed is False and report.no_attempt == NO_ATTEMPT_RULES, report
    report, _, _, _ = judged_case(monkeypatch, tmp_path / "none", spine_status={"a": 404})
    assert all(a.call is None for a in report.attempts), report.attempts
    assert report.no_attempt == NO_ATTEMPT_RULES, report.no_attempt


def test_every_rule_reached_passes(tmp_path, monkeypatch):
    """S-944#10: a report reaching every rule without fault passes; a bracket moving only under mask is no
    fault."""
    from unitcheck.invariants import ATTEMPTS

    report, _, sessions, _ = judged_case(
        monkeypatch, tmp_path,
        reads=lambda u, p, after, n: {"body": b'{"computed_at": 2.0}' if after else b'{"computed_at": 1.0}'})
    assert len(report.verdicts) == 7, report.verdicts
    assert [v.attempt for v in report.verdicts] == [a[1] for a in ATTEMPTS], report.verdicts
    assert all(v.own_rule is True and v.faults == () and v.after_landed is False for v in report.verdicts)
    assert (report.other_rule, report.unreached, report.outbound) == ((), (), ()), report
    assert report.passed is True, report
    assert len(sessions) == 1 and sessions[0].closed == 1, sessions

    # The same run with the running unit's bracket after one attempt changed is no pass.
    report, _, _, _ = judged_case(monkeypatch, tmp_path / "r",
                                  reads=lambda u, p, after, n: {"body": b'{"r":2}'}
                                  if (u, after, n) == ("running", True, "entry_id") else {})
    only_fault(report, "entry_id")


def test_judged_runs_copy_pristine_store(tmp_path, monkeypatch):
    """S-944#11: judged runs copy pristine_store, never a start store; the pristine copy is left as it was."""
    from unitcheck.invariants import INVARIANTS_SCRIPT, JUDGED_LABEL

    _, runs, _, P = judged_case(monkeypatch, tmp_path)
    judged = [r for r in runs if r["setting"].label == JUDGED_LABEL]
    assert [r["cmd"].label for r in judged] == ["running", "rebuilt"], judged
    for r in runs:
        assert r["start_store"] == P, r["start_store"]
    for r in judged:
        assert r["setting"].keep_files is True, r["setting"]
        assert r["history"].script == INVARIANTS_SCRIPT, r["history"].script
        assert r["pristine_prompts"] == str(tmp_path / "prompts"), r["pristine_prompts"]
    assert judged[0]["history"] == judged[1]["history"]
    assert set(files(P)) and all(v == b"{}" for v in files(P).values()), files(P)
