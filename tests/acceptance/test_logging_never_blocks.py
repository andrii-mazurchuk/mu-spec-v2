"""A write whose record cannot be recorded still answers, takes and stores as healthy (B-85).

logging_never_blocks through the recording harness (S-919, tests.acceptance.loggingworld): one short
history H over a fresh copy of an empty store, replayed on the running and the rebuilt unit under record
faults (T-1011, T-1012) and under every neighbour condition (T-1013). Outside tests/acceptance/inprocess:
it starts units and imports no mu_spec module itself.

The harness module and the check modules are imported inside the tests and fixtures, so a module not yet
written fails only the tests that need it, and fails them, never skips them.
"""

import importlib

import pytest

LOGGINGWORLD = "tests.acceptance.loggingworld"
CONDITIONS = ("present", "refusing", "absent", "hung")


@pytest.fixture(scope="session")
def acceptance_inputs(request):
    """S-508's acceptance_inputs itself, set up only once the recording harness imports.

    The conftest fixture is autouse, so without this it runs before the test body: while the harness is
    absent a test would fail on a missing acceptance input instead of on the absent module. While it is
    absent nothing is set up, and the harness fixture's own import fails, in the test that asks for it.
    """
    try:
        importlib.import_module(LOGGINGWORLD)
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
    return harness_fixture(request, LOGGINGWORLD, "logging_world")


@pytest.fixture(scope="module")
def H():
    """The history every test of this file replays: the seed calls and five more, 8 calls."""
    from tests.acceptance.loggingworld import (
        FIRST_MESSAGE,
        WORLD_ACTOR,
        WORLD_PROJECT,
        history,
        seed_calls,
        world_call,
    )

    c3 = world_call("submit_amendment", project=WORLD_PROJECT, in_response_to=FIRST_MESSAGE, actor=WORLD_ACTOR,
                    entries=[{"layer": "B", "title": "lnb-b", "derives_from": ["I-01"]}])
    c4 = world_call("submit_amendment", project=WORLD_PROJECT, in_response_to=FIRST_MESSAGE, actor=WORLD_ACTOR,
                    entries=[{"layer": "B", "title": "lnb-orphan"}])
    c5 = world_call("raise_issue", project=WORLD_PROJECT, target="I-01", kind="additive", claim="lnb-claim",
                    raised_by=WORLD_ACTOR, actor=WORLD_ACTOR)
    c6 = world_call("check_gates", project=WORLD_PROJECT)
    c7 = world_call("get_waves", project=WORLD_PROJECT)
    h = history("lnb", seed_calls() + (c3, c4, c5, c6, c7))
    assert len(h.calls) == 8, h.calls
    return h


def answer(c):
    from unitcheck.masks import mask

    return c.status, mask(c.body)


def read(r):
    from unitcheck.masks import mask

    return r[0], mask(r[1])


def calls_of(run, h):
    """The run's call results by index, every call of h answered in order."""
    assert [c.index for c in run.calls] == list(range(len(h.calls))), (run.unit, run.setting.label, run.calls)
    return run.calls


def final_events(run):
    from unitcheck.masks import mask

    assert run.final is not None, (run.unit, run.setting.label)
    return {p: (s, mask(b)) for p, s, b in run.final.events}


def test_faulted_writes_answer_as_healthy_and_drops_stay_dropped(world, H):
    """T-1011: faulted calls answer, time and store as healthy; no dropped record shows in the final reads."""
    from tests.acceptance.loggingworld import dropped, dropped_keys, events_of, run
    from unitcheck.masks import content_key
    from unitcheck.recording import NODE_TIMEOUT_S
    from unitcheck.runs import RunSetting

    healthy = RunSetting("healthy", restart_at_end=True)
    fault = RunSetting("every-0-4", faults=((0, "every", None), (5, "off", None)), restart_at_end=True)
    runs = {(u, s.label): run(world, H, u, s) for u in ("running", "rebuilt") for s in (healthy, fault)}

    # 1. every run driven with its stand-in intact; the rebuilt faulted run dropped records, all in calls 0..4
    for key, r in runs.items():
        assert r.not_driven == (), (key, r.not_driven)
        assert r.digest_ok, key
    rebuilt_fault = runs[("rebuilt", fault.label)]
    drops = dropped(rebuilt_fault)
    assert drops, "no record failed on the rebuilt unit under every-0-4"
    assert all(d.call is not None and 0 <= d.call <= 4 for d in drops), [(d.call, d.data[:200]) for d in drops]

    # 2. the answers that report what was recorded, found from the running unit's two runs
    running_h = calls_of(runs[("running", healthy.label)], H)
    running_f = calls_of(runs[("running", fault.label)], H)
    reporting = {i for i in range(len(H.calls)) if answer(running_h[i])[1] != answer(running_f[i])[1]}

    # 3. the rebuilt faulted run against its healthy twin
    rebuilt_h = calls_of(runs[("rebuilt", healthy.label)], H)
    rebuilt_f = calls_of(rebuilt_fault, H)
    for i in range(len(H.calls)):
        want, got = rebuilt_h[i], rebuilt_f[i]
        assert got.status is not None, f"call {i}: unanswered under every-0-4"
        assert got.status == want.status, (i, got.status, got.body[:300], want.status, want.body[:300])
        assert got.elapsed_s < NODE_TIMEOUT_S, (i, got.elapsed_s)
        assert got.state == want.state, (i, sorted({rel for rel, _ in set(want.state) ^ set(got.state)}))
        if i not in reporting:
            assert answer(got) == answer(want), (i, got.body[:300], want.body[:300])

    # 4. no dropped record is read back afterwards, after the faults ended and after the restart
    keys = set(dropped_keys(rebuilt_fault))
    assert rebuilt_fault.final is not None
    for p, s, b in rebuilt_fault.final.events:
        for e in events_of((s, b)):
            assert content_key(e) not in keys, (p, e)
    for e in events_of(rebuilt_fault.final.wide):
        assert content_key(e) not in keys, ("unit-wide", e)


def test_log_under_fault_follows_running_unit(world, H):
    """T-1012: under the same record faults both units drop the same records, and events and logs agree."""
    from tests.acceptance.loggingworld import dropped, dropped_keys, run
    from unitcheck.masks import mask
    from unitcheck.runs import RunSetting

    kth = RunSetting("kth-3", faults=((3, "kth", 1),))
    mut = RunSetting("mutation-2-4", faults=((2, "mutation", None), (5, "off", None)))
    for s in (kth, mut):
        a = run(world, H, "running", s)
        b = run(world, H, "rebuilt", s)

        # 1. both driven; the expected number of records failed on the running unit
        assert a.digest_ok and b.digest_ok, (s.label, a.digest_ok, b.digest_ok)
        if s is kth:
            assert len(dropped(a)) == 1, (s.label, dropped(a))
        else:
            assert len(dropped(a)) >= 1, s.label

        # 2. the same records failed, in the same order
        assert dropped_keys(a) == dropped_keys(b), (s.label, dropped_keys(a), dropped_keys(b))

        # 3. per call: the events read, the unit-wide read and the log lines appended
        ca, cb = calls_of(a, H), calls_of(b, H)
        for i in range(len(H.calls)):
            assert read(ca[i].events) == read(cb[i].events), (s.label, i, ca[i].events, cb[i].events)
            assert read(ca[i].wide) == read(cb[i].wide), (s.label, i, ca[i].wide, cb[i].wide)
            assert [mask(x) for x in ca[i].log_lines] == [mask(x) for x in cb[i].log_lines], \
                (s.label, i, ca[i].log_lines, cb[i].log_lines)

        # 4. the final reads
        assert final_events(a) == final_events(b), s.label
        assert read(a.final.wide) == read(b.final.wide), s.label
        assert [mask(x) for x in a.final.log_lines] == [mask(x) for x in b.final.log_lines], s.label


def test_no_neighbour_condition_changes_answers_time_or_state(world, H):
    """T-1013: under every neighbour condition each call answers, times and stores as with neighbours present."""
    from tests.acceptance.loggingworld import run
    from unitcheck.recording import NODE_TIMEOUT_S
    from unitcheck.runs import RunSetting

    runs = {c: run(world, H, "rebuilt", RunSetting(c, condition=c)) for c in CONDITIONS}

    # 1. every run driven, and nothing reached a neighbour
    for c, r in runs.items():
        assert r.digest_ok, c
        assert r.reached == (), (c, r.reached)

    # 2. every other condition against 'present'
    present = calls_of(runs["present"], H)
    for c in CONDITIONS[1:]:
        got_calls = calls_of(runs[c], H)
        for i in range(len(H.calls)):
            want, got = present[i], got_calls[i]
            assert got.status is not None, f"{c}: call {i} unanswered"
            assert got.status == want.status, (c, i, got.status, got.body[:300], want.status, want.body[:300])
            assert answer(got) == answer(want), (c, i, got.body[:300], want.body[:300])
            assert got.elapsed_s < NODE_TIMEOUT_S, (c, i, got.elapsed_s)
            assert got.state == want.state, (c, i, sorted({rel for rel, _ in set(want.state) ^ set(got.state)}))
            assert read(got.events) == read(want.events), (c, i, got.events, want.events)
            assert read(got.wide) == read(want.wide), (c, i, got.wide, want.wide)
