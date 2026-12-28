"""Switching project, view or filter: one first request, at most one fill-in, timed against today (B-90).

Promise dashboard_view_switch. Two tests drive the page's own scheduler and apply rules through the
scheduler_sim harness (tests.acceptance.schedworld, S-887) over scripted traces: what a switch sends,
that it leaves the background rhythm where it was, that overlapping switches show only the latest
choice in every arrival order, and that a failed first request shows failed. The third drives both
dashboards in headless Chromium through the dashboard_browser harness (tests.acceptance.browserworld,
S-889) on the acceptance copy and compares the median switch times, with project_switch_margin on the
project with the most entries. Harness modules are imported inside each test, so a world not yet
written fails only the tests that use it.
"""

import statistics
import time

# ---------- scheduler_sim ----------


def test_switch_requests_and_rhythm():
    from tests.acceptance.schedworld import (
        Event,
        Trace,
        bun_ready,
        count_in,
        run_trace,
        times,
        without,
    )

    bun_ready()
    t = Trace(interval=10000, open_visible=True, length_ms=35000, events=(Event("switch", 12000, project="q"),))

    r = run_trace(t)
    r0 = run_trace(without(t, 0))
    heads = [s for s in r.sends if s.kind == "head"]
    assert len(heads) == 1, r.sends
    h = heads[0]

    # 1. The head at the switch; in the span up to the next ask, the head and at most one rest only.
    assert h.at == 12000, h
    span = [s for s in r.sends if 12000 <= s.at < 20000]
    assert count_in(r, 12000, 20000) <= 2, span
    assert count_in(r, 12000, 20000, ["head"]) == 1, span
    assert all(s.kind in ("head", "rest") for s in span), span
    assert sum(1 for s in span if s.kind == "rest") <= 1, span

    # 2. The rhythm is the one with no switch.
    assert times(r, "ask") == times(r0, "ask") == [0, 10000, 20000, 30000], (r.sends, r0.sends)

    # 3. The next ask asks about the screen now shown.
    ask = next(s for s in r.sends if s.kind == "ask" and s.at == 20000)
    assert ask.epoch == h.epoch, (ask, h)


def test_overlapping_switches_and_failed_head():
    from tests.acceptance.schedworld import Answer, Event, Trace, bun_ready, run_trace

    bun_ready()
    t1 = Trace(
        interval=10000,
        open_visible=True,
        length_ms=25000,
        events=(
            Event("switch", 12000, project="q", view="spine"),
            Event("switch", 12100, project="r", view="order"),
            Event("switch", 12200, project="q", view="waves"),
        ),
        # Arriving at 12900, 12600 and 12300: the latest first, the abandoned ones after it.
        answers={("head", 1): Answer(900, "parts"), ("head", 2): Answer(500, "parts"), ("head", 3): Answer(100, "parts")},
    )
    t2 = Trace(
        interval=10000,
        open_visible=True,
        length_ms=15000,
        events=(Event("switch", 12000, project="q"),),
        answers={("head", 1): Answer(50, "failure")},
    )

    r1 = run_trace(t1)
    r2 = run_trace(t2)
    heads = [s for s in r1.sends if s.kind == "head"]
    assert len(heads) == 3, r1.sends
    h1, h2, h3 = heads
    by_seq = {s.seq: s for s in r1.sends}

    # 1. While the latest head is outstanding, the screen shows loading.
    for at, page in r1.pages:
        if 12000 <= at < 12300:
            assert page["screen"]["status"] == "loading", (at, page)

    # 2. From the latest head's answer on, only the latest choice is shown, whatever arrives after it.
    later = [(at, page) for at, page in r1.pages if at >= 12300]
    assert later, r1.pages
    for at, page in later:
        shown = page["shownSeq"]
        assert shown not in (h1.seq, h2.seq), (at, page, h1, h2)
        assert shown in by_seq and by_seq[shown].epoch == h3.epoch, (at, page, h3)

    # 3. Any fill-in is for the latest choice.
    for s in r1.sends:
        if s.kind == "rest":
            assert s.epoch == h3.epoch, (s, h3)

    # 4. A failed head shows failed, never the previous screen as current.
    at_failure = [page for at, page in r2.pages if at == 12050]
    assert at_failure, r2.pages
    assert all(page["screen"]["status"] == "failed" for page in at_failure), at_failure


# ---------- dashboard_browser ----------

SWITCH_WAIT_S = 30.0   # the longest wait for a switch's marker, and for the page to settle


def _register_worlds(request, *modules) -> None:
    """The harness modules' fixtures (read_world, browser and what they need) made visible to this test."""
    manager = request.config.pluginmanager
    for module in modules:
        if not manager.is_registered(module):
            manager.register(module)


def _settle(pv, quiet_s: float) -> None:
    """Waits until every recorded request has answered and none has arrived for quiet_s."""
    deadline = time.monotonic() + SWITCH_WAIT_S
    while time.monotonic() < deadline:
        recorded = pv.requests()
        last = max((r.at for r in recorded), default=0.0)
        if all(r.status is not None for r in recorded) and time.monotonic() - last >= quiet_s:
            return
        time.sleep(0.05)


def _masked(texts, freshness) -> list[str]:
    return [t for t in texts if not freshness.match(t)]


def _first_entry_id(doc) -> str:
    """The first entry id of a get_spine answer: the listing itself, or the one list a document holds."""
    listing = doc if isinstance(doc, list) else next(v for v in doc.values() if isinstance(v, list))
    return next(e["id"] for e in listing if isinstance(e, dict) and "id" in e)


def test_switch_medians_against_today(request):
    from dashcheck.browser import (
        FRESHNESS_TEXT,
        PROJECT_SWITCH_MARGIN,
        SETTLE_S,
        SWITCH_REPEATS,
        VIEW_TITLES,
        VIEWS,
        marker,
    )
    from dashcheck.cost import START_WINDOW_S
    from tests.acceptance import browserworld, readworld
    from tests.acceptance.browserworld import open_page
    from tests.acceptance.readworld import ranked, tool, unit

    _register_worlds(request, readworld, browserworld)
    world = request.getfixturevalue("read_world")
    browser = request.getfixturevalue("browser")

    def act(pv, kind: str, arg: str) -> float:
        if kind == "filter":
            return pv.type_search(arg)
        if kind == "screen":
            return pv.click_text(VIEW_TITLES[arg])
        return pv.click_text(arg)

    switches: list[tuple[str, str, str]] = []   # (kind, project the switch is counted on, its argument)
    markers: list[str | None] = []              # one per switch, fixed on the rebuilt dashboard
    durations: dict[str, dict[tuple[str, str], list[float]]] = {"rebuilt": {}, "running": {}}
    missed: list[str] = []                      # timed switches whose marker never showed

    for label in ("rebuilt", "running"):
        with unit(world, label) as u:
            if label == "rebuilt":
                order = ranked(u)
                assert len(order) >= 2, order
                largest, other = order[0], order[1]
                first_id = _first_entry_id(tool(u, "get_spine", project=largest).doc)
                switches = [("project", largest, largest)]
                switches += [("screen", largest, v) for v in (*VIEWS[1:], VIEWS[0])]
                switches += [("filter", largest, first_id), ("project", other, other)]
            time.sleep(max(0.0, u.started_at + START_WINDOW_S - time.monotonic()))
            with open_page(browser, u, remembered=other) as pv:
                _settle(pv, SETTLE_S)

                # One untimed round first: both dashboards warmed alike, the rebuilt one fixing the markers.
                for timed in (False, *([True] * SWITCH_REPEATS)):
                    for i, (kind, project, arg) in enumerate(switches):
                        before = _masked(pv.texts(), FRESHNESS_TEXT)
                        t0 = act(pv, kind, arg)
                        if timed and markers[i] is not None:
                            t1 = pv.wait_text(markers[i], SWITCH_WAIT_S)
                            if t1 is None:
                                missed.append(f"{label}: {kind} switch to {arg!r} on {project}, marker {markers[i]!r}")
                            else:
                                durations[label].setdefault((project, kind), []).append(t1 - t0)
                        _settle(pv, SETTLE_S)
                        if label == "rebuilt" and not timed:
                            after = _masked(pv.texts(), FRESHNESS_TEXT)
                            markers.append(marker(after, set(before)))
                        if kind == "filter":
                            # The filter cleared again, untimed, so the next round starts from the same screen.
                            pv.type_search("")
                            _settle(pv, SETTLE_S)

    untimed = [f"{kind} switch to {arg!r} on {project}"
               for (kind, project, arg), m in zip(switches, markers, strict=True) if m is None]
    medians = {label: {key: statistics.median(ds) for key, ds in by_key.items()}
               for label, by_key in durations.items()}
    for key in sorted(set(medians["rebuilt"]) | set(medians["running"])):
        today, rebuilt = medians["running"].get(key), medians["rebuilt"].get(key)
        ratio = today / rebuilt if today is not None and rebuilt else None
        print(f"{key[0]}\t{key[1]}\ttoday {today}\trebuilt {rebuilt}\tratio {ratio}")
    for line in untimed:
        print(f"untimed: {line}")

    # 3. Every timed switch showed its marker on both dashboards.
    assert missed == [], missed

    # 1. project_switch_margin: a project switch to the largest project takes at most half of today's.
    head = (largest, "project")
    assert head in medians["rebuilt"] and head in medians["running"], (head, medians)
    assert medians["rebuilt"][head] <= PROJECT_SWITCH_MARGIN * medians["running"][head], (head, medians)

    # 2. Every other timed switch is quicker than today's.
    for key, rebuilt in medians["rebuilt"].items():
        if key == head:
            continue
        assert key in medians["running"], (key, medians)
        assert rebuilt < medians["running"][key], (key, rebuilt, medians["running"][key])
