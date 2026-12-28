"""The dashboard's Ship press and the run it names, judged through dashboard_reads (T-1002; B-112).

ship_press_names_run on the rebuilt unit: the person-only Ship (emit_tickets) is sent by its declared
request, exactly as the page sends it, against a GitHub stand-in that holds the run's request open.
While it is held, every view's head and whole screen answers name the run by the one run id the Ship
screen first named, and a progress ask for that id answers that the run is in progress; released, the
progress asks for it answer in progress until the first that says it has ended. Outside
tests/acceptance/inprocess: nothing here imports mu_spec.

The harness module and the constants are imported inside the test and its fixture, so while one is not
yet written the test fails, never skips.
"""

import importlib
import threading
import time

import pytest

READWORLD = "tests.acceptance.readworld"
IN_PROGRESS = ("running", "finishing")


@pytest.fixture
def world(request):
    """S-897's session fixture read_world, by name, from its own module registered as a plugin."""
    plugin = importlib.import_module(READWORLD)
    manager = request.config.pluginmanager
    if not manager.is_registered(plugin):
        manager.register(plugin, READWORLD)
    return request.getfixturevalue("read_world")


def run_of(answer) -> str | None:
    """The run id a screen answer's run part names, None when it names none."""
    doc = answer.doc
    run = doc.get("run") if isinstance(doc, dict) else None
    return run.get("id") if isinstance(run, dict) and isinstance(run.get("id"), str) else None


def state_of(answer) -> object:
    return answer.doc.get("state") if isinstance(answer.doc, dict) else None


def ok(answer) -> bool:
    return 200 <= answer.status < 300


def test_run_named_alike_in_screens_and_progress(world):
    from dashcheck.cost import (
        END_ALLOWANCE_S,
        RUN_HOLD_INDEX,
        SHIP_PROGRESS_INTERVAL_S,
        START_WINDOW_S,
    )
    from shipcheck.standin import Script
    from tests.acceptance.readworld import VIEWS, action, progress, ranked, screen, unit

    script = Script(issues=(), links=(), next_number=1, next_id=1, user={"login": "acc"}, push=True,
                    refuse={}, unanswered=frozenset(), hold=RUN_HOLD_INDEX)
    S = R = None
    pressed: dict[str, object] = {}
    presser: threading.Thread | None = None
    seen: list[tuple[str, str, object]] = []   # (view, part, answer) while the stand-in holds the run
    named: list[object] = []                   # progress(u, S, R) while held
    polls: list[object] = []                   # progress(u, S, R) after release, to 'ended'

    with unit(world, "rebuilt", script=script) as u:
        time.sleep(max(0.0, u.started_at + START_WINDOW_S - time.monotonic()))
        try:
            # The first project whose Ship press is admitted; the press waits on the held request.
            for p in ranked(u):
                world.standin.reset(script)
                box: dict[str, object] = {}

                def press(p=p, box=box) -> None:
                    box["a"] = action(u, "emit_tickets", p, {})

                thread = threading.Thread(target=press, daemon=True)
                thread.start()
                deadline = time.monotonic() + END_ALLOWANCE_S
                while time.monotonic() < deadline:
                    if "a" in box and not ok(box["a"]):
                        break
                    tick = time.monotonic()
                    # 1. The run is found by a whole read of the Ship screen.
                    s = screen(u, p, "ship", "whole")
                    if run_of(s) is not None:
                        R = run_of(s)
                        break
                    if "a" in box:
                        break
                    time.sleep(max(0.0, tick + SHIP_PROGRESS_INTERVAL_S - time.monotonic()))
                if R is not None or ("a" in box and ok(box["a"])):
                    S, pressed, presser = p, box, thread
                    break
                thread.join(END_ALLOWANCE_S)

            assert S is not None, "no project of the acceptance copy admitted a Ship press"
            assert R is not None, f"no whole read of {S}'s Ship screen named the run"

            # 2. While the stand-in holds the run's request: every view's head and whole, and its progress.
            deadline = time.monotonic() + END_ALLOWANCE_S
            while not world.standin.held() and time.monotonic() < deadline:
                time.sleep(0.05)
            assert world.standin.held(), "the stand-in never received the run's held request"
            for v in VIEWS:
                seen.append((v, "head", screen(u, S, v, "head")))
                seen.append((v, "whole", screen(u, S, v, "whole")))
                named.append(progress(u, S, R))

            # 3. Released: the run's progress polled to 'ended', every answer kept.
            world.standin.release()
            deadline = time.monotonic() + END_ALLOWANCE_S
            while time.monotonic() < deadline:
                tick = time.monotonic()
                a = progress(u, S, R)
                polls.append(a)
                if state_of(a) == "ended":
                    break
                time.sleep(max(0.0, tick + SHIP_PROGRESS_INTERVAL_S - time.monotonic()))
        finally:
            if world.standin.held():
                world.standin.release()
            if presser is not None:
                presser.join(END_ALLOWANCE_S)

    # 1. A project that can ship was admitted, and the press's own answer is 2xx.
    assert "a" in pressed and ok(pressed["a"]), (S, pressed)
    # 2. Every view's head and whole answer names the run the Ship screen named.
    wrong = [(v, part, a.status, a.doc.get("run") if isinstance(a.doc, dict) else a.body[:200])
             for v, part, a in seen if a.status != 200 or run_of(a) != R]
    assert seen and wrong == [], (R, wrong)
    # 3. The progress ask for that run, while it is held, answers that it is in progress.
    wrong = [(a.status, a.body[:200]) for a in named if a.status != 200 or state_of(a) not in IN_PROGRESS]
    assert named and wrong == [], (R, wrong)
    # 4. Released, its progress answers in progress until the first, and last, that says 'ended'.
    states = [state_of(a) for a in polls]
    assert states and states[-1] == "ended", \
        f"run {R} on {S} never answered 'ended' within {END_ALLOWANCE_S} s: {states[-5:]}"
    assert all(state in IN_PROGRESS for state in states[:-1]), states
