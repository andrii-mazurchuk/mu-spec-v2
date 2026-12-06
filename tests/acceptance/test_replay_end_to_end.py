"""End to end: the replay check over the acceptance copy, its start store and its histories (T-670).

The replay check runs over the staged acceptance store with the running and the rebuilt install, the reads at
every read point left to project_reads; it must pass, classify as classify does over every cut admitted line's
completion, replay or end every project a whole admitted create line names under body 'project', give every
left-out line a reason that matches it, and hand off a start store that is the copy less exactly the replayed
projects and histories every one of which confirms. Every other project is reported as history incomplete. The
basename is unique under tests/ (tests/unitcheck/test_replay_check.py is the replay
module's unit test). The modules under test are imported inside the test, so while they are absent only this
test fails.
"""

import json
from pathlib import Path


def files(root):
    """Every file under root by its relative path, with its bytes."""
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def test_replay_end_to_end(acceptance_inputs, tmp_path):
    from mu_spec.codec import inbox_path, issues_path, log_path, record_path
    from startcheck.ownenv import own_env as launch_env
    from unitcheck.invariants import stored_projects
    from unitcheck.replay import (
        CREATE_TOOL,
        INCOMPLETE,
        LEFT_OUT,
        LEFT_OUT_REASONS,
        NO_PROJECT,
        classify,
        completion,
        read_lines,
        run,
    )
    from unitcheck.runs import confirm

    from mu_spec.outside import PROJECTS_SUBDIR
    from startcheck.runner import UnitCommand

    inputs = acceptance_inputs
    before = files(Path(inputs.pristine_projects))
    running = UnitCommand("running", inputs.running_install)
    rebuilt = UnitCommand("rebuilt", inputs.rebuilt_install)
    pristine_store = inputs.staged_store
    check_root = tmp_path / "check"
    check_root.mkdir()
    work = tmp_path / "work"
    work.mkdir()
    own_env = launch_env()

    report, out = run(running, rebuilt, str(check_root), pristine_store, inputs.pristine_prompts, own_env,
                      work=str(work))

    assert report.passed, report
    assert tuple(report.failures) == (), report.failures
    assert tuple(report.outbound) == (), report.outbound
    assert out is not None

    # Expected, from the same module over the same copy.
    lines = read_lines(pristine_store)
    completions = {line.position: completion(pristine_store, lines, i)
                   for i, line in enumerate(lines) if line.admitted and line.cut}
    c = classify(lines, completions, stored_projects(pristine_store))

    assert set(report.replayed) == set(c.replayed) | {NO_PROJECT}, (sorted(report.replayed), c.replayed)
    assert set(report.stored_state) == set(c.stored_state), (sorted(report.stored_state), c.stored_state)
    for p, n in report.stored_state.items():
        print(f"{p}: {INCOMPLETE} ({n} lines not sent)")
    assert dict(report.ending) == dict(c.ending), (report.ending, c.ending)
    assert report.no_project_ending == c.no_project_ending, (report.no_project_ending, c.no_project_ending)

    # Every project a whole admitted create line names is replayed, or ended by a cut line it cannot complete.
    # The literal 'project' is the running unit's create_project input, written here and not read from the
    # module, so a replay module reading the wrong input cannot agree with itself.
    created = set()
    for line in lines:
        if line.admitted and not line.cut and line.call.kind == "tool" and line.call.name == CREATE_TOOL:
            try:
                doc = json.loads(line.call.body)
            except ValueError:
                continue
            if isinstance(doc, dict) and isinstance(doc.get("project"), str):
                created.add(doc["project"])
    for p in sorted(created):
        assert p in report.replayed or p in report.ending, (p, sorted(report.replayed), report.ending)
    print(f"created in the log: {len(created)}, replayed: {sum(p in report.replayed for p in created)}")

    by_position = {line.position: line for line in lines}
    for p, tally in report.replayed.items():
        for position, reason in tally.left_out:
            line = by_position[position]
            assert reason in LEFT_OUT_REASONS, (p, position, reason)
            assert (reason == "ship") == ((line.call.kind, line.call.name) in LEFT_OUT), (p, position, reason)
            assert (reason == "cut_refused") == (line.cut and not line.admitted), (p, position, reason)
            no_state = completions[position].no_state if position in completions else None
            if reason in ("cut_dry_run", "cut_keyed_repeat") or no_state is not None:
                assert reason == no_state, (p, position, reason, no_state)

    assert [h.name for h in out.histories] == list(c.replayed) + [NO_PROJECT], [h.name for h in out.histories]
    for h in out.histories:
        assert confirm(h) == (), (h.name, confirm(h))

    # The start store: the copy less exactly the replayed projects; the rest byte for byte.
    start = Path(out.start_store) / PROJECTS_SUBDIR
    staged = Path(pristine_store) / PROJECTS_SUBDIR
    for p in c.replayed:
        assert not record_path(start, p).parent.exists(), p
    for p in c.stored_state:
        folder = record_path(staged, p).parent
        if folder.exists():
            assert files(record_path(start, p).parent) == files(folder), p
    for kept in (inbox_path, issues_path, log_path):
        if kept(staged).exists():
            assert kept(start).read_bytes() == kept(staged).read_bytes(), kept.__name__
        else:
            assert not kept(start).exists(), kept.__name__

    # The pristine copy the staged store was taken from is unchanged.
    assert files(Path(inputs.pristine_projects)) == before

    print(f"ending: {dict(report.ending)}")
    print(f"no-project lines not sent: {report.no_project_not_sent}")
    print(f"completed lines: {sum(tally.completed for tally in report.replayed.values())}")
    print(f"uncovered: {report.uncovered}")
