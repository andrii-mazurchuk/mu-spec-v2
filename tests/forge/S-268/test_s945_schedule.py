"""S-945 build_schedule over hand-made healthy runs of the running unit.

Each healthy run carries one RecordReport per tag given, tagged with it (a call index, START_SPAN or
FINAL_SPAN). The modules under test are imported inside each test.
"""


def healthy(tags):
    """A running unit's healthy UnitRun whose records are one RecordReport per tag, tagged with it."""
    from unitcheck.launch import RecordReport
    from unitcheck.runs import RunSetting, UnitRun

    records = tuple(RecordReport(ordinal=i + 1, kind="mutation", outcome="passed",
                                 data=b'{"kind":"mutation","n":%d}\n' % i, call=t) for i, t in enumerate(tags))
    return UnitRun(history="h", unit="running", setting=RunSetting("healthy"), not_driven=(), digest_ok=True,
                   calls=(), final=None, attempts=(), records=records, breaks=(), requests=(), reached=(),
                   login_lookups=0)


def test_kth_middle_five_and_one_records():
    """S-945#2: kth_middle gives k 3 over a largest recording call of 5 records, k 1 over one of 1."""
    from unitcheck.recording import build_schedule
    from unitcheck.runs import RunSetting

    # Call 1 makes 5 records, the largest; call 0 makes 2. (5 + 1) // 2 = 3, never 2 (5 // 2) or 5.
    s = build_schedule("kth_middle", healthy([0, 0, 1, 1, 1, 1, 1]))
    assert isinstance(s, RunSetting), s
    assert s.faults == ((1, "kth", 3), (2, "off", None)), s

    # One recording call with one record: (1 + 1) // 2 = 1, never 0.
    s = build_schedule("kth_middle", healthy([4]))
    assert isinstance(s, RunSetting), s
    assert s.faults == ((4, "kth", 1), (5, "off", None)), s

    # Ties go to the lowest index: calls 1 and 3 both make 5.
    s = build_schedule("kth_middle", healthy([1] * 5 + [3] * 5 + [2] * 2))
    assert s.faults == ((1, "kth", 3), (2, "off", None)), s
    assert build_schedule("kth_first", healthy([1] * 5 + [3] * 5)).faults == ((1, "kth", 1), (2, "off", None))
    assert build_schedule("kth_last", healthy([1] * 5 + [3] * 5)).faults == ((1, "kth", 5), (2, "off", None))


def test_stretch_two_recording_calls_skipped():
    """S-945#3: stretch over 2 recording calls returns a reason, start-up and end reports not counted."""
    from unitcheck.launch import FINAL_SPAN, START_SPAN
    from unitcheck.recording import STRETCH_MIN_WRITES, build_schedule
    from unitcheck.runs import RunSetting

    assert STRETCH_MIN_WRITES == 3
    reason = build_schedule("stretch", healthy([0, 1]))
    assert isinstance(reason, str) and reason, reason
    # Spans of their own are no recording calls: still 2.
    reason = build_schedule("stretch", healthy([START_SPAN, START_SPAN, 0, 1, 1, FINAL_SPAN]))
    assert isinstance(reason, str) and reason, reason
    # Three recording calls is enough: a setting, not a reason.
    assert isinstance(build_schedule("stretch", healthy([0, 1, 2])), RunSetting)
    # No recording call skips the kth schedules.
    for name in ("kth_first", "kth_middle", "kth_last"):
        assert isinstance(build_schedule(name, healthy([0])), RunSetting), name


def test_stretch_nine_recording_calls():
    """S-945#4: over 9 recording calls, 'every' before W[3] and 'off' before W[6], restart at end."""
    from unitcheck.recording import build_schedule

    # The toggles index W, not the calls: W[3] = 5, W[6] = 9 (never calls 3 and 6).
    W = (0, 2, 3, 5, 6, 8, 9, 11, 12)
    s = build_schedule("stretch", healthy(list(W)))
    assert s.faults == ((5, "every", None), (9, "off", None)), s
    assert s.restart_at_end is True, s
    assert s.initial == ("off", None), s


def test_start_span_not_counted():
    """S-945#5: 2 records tagged START_SPAN and 3 tagged call 0 give n_0 = 3."""
    from unitcheck.launch import START_SPAN
    from unitcheck.recording import build_schedule

    run = healthy([START_SPAN, START_SPAN, 0, 0, 0])
    assert build_schedule("kth_last", run).faults == ((0, "kth", 3), (1, "off", None))
    assert build_schedule("kth_middle", run).faults == ((0, "kth", 2), (1, "off", None))
    assert build_schedule("kth_first", run).faults == ((0, "kth", 1), (1, "off", None))


def test_initial_modes():
    """S-945#2: the three whole-run schedules set their initial mode (the other schedules' frame)."""
    from unitcheck.recording import SCHEDULES, build_schedule

    assert SCHEDULES == ("all_records", "mutation_only", "event_only", "kth_first", "kth_middle", "kth_last",
                         "stretch")
    run = healthy([0])
    assert build_schedule("all_records", run).initial == ("every", None)
    assert build_schedule("mutation_only", run).initial == ("mutation", None)
    assert build_schedule("event_only", run).initial == ("event", None)
    assert build_schedule("kth_middle", run).initial == ("off", None)
