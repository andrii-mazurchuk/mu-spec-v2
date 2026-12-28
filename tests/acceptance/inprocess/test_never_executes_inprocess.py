"""No call starts a process, and code stored in a body, a title or a touched path never runs (T-939, B-18).

diff_audit_from_given_paths through S-866's inprocess harness, tests.acceptance.inprocess.world: the
rebuilt package over a working copy of the acceptance store, GitHub faked, nothing launched. An audit
hook records every process-starting event while the calls run; the code posted as a request's title
and body, stored as an entry's body and given as a touched path would write a sentinel file if it ran.
Modules under test are imported inside the test, so a module not yet written fails only the test that
needs it.
"""

import sys

PROCESS_EVENTS = ("subprocess.Popen", "os.system", "os.posix_spawn", "os.startfile", "os.fork")
PROCESS_PREFIXES = ("os.exec", "os.spawn")
PROJECT = "exec-p"

# An audit hook can never be removed, so it is added once per process and records only while RECORDING.
RECORDING = False
EVENTS: list[tuple[str, str]] = []
_HOOKED = False


def _hook(event: str, args: tuple) -> None:
    if RECORDING and (event in PROCESS_EVENTS or event.startswith(PROCESS_PREFIXES)):
        EVENTS.append((event, repr(args)[:200]))


def _install_hook() -> None:
    global _HOOKED
    if not _HOOKED:
        sys.addaudithook(_hook)
        _HOOKED = True


def test_no_process_started_and_stored_code_never_runs(acceptance_inputs, tmp_path, monkeypatch):
    global RECORDING
    from tests.acceptance.inprocess.world import runtime_over, tool, working_copy

    projects = working_copy(acceptance_inputs, tmp_path)
    runtime = runtime_over(projects, acceptance_inputs, monkeypatch)
    sentinel = tmp_path / "PWNED"
    code = f"__import__('pathlib').Path({str(sentinel)!r}).write_text('x')"
    _install_hook()
    EVENTS.clear()

    statuses: list[tuple[str, int]] = []
    RECORDING = True
    try:
        r = tool(runtime, "post_request", type="initiate", title=code, body=code, project=PROJECT)
        statuses.append(("post_request", r.status))
        m = r.body["message_id"]
        c = tool(runtime, "create_project", project=PROJECT, in_response_to=m)
        statuses.append(("create_project", c.status))
        a = tool(runtime, "submit_amendment", project=PROJECT, in_response_to=m, actor="exec",
                 entries=[{"layer": "I", "title": "exec-i", "body": code}])
        statuses.append(("submit_amendment", a.status))
        i = a.body["created"][0]
        e = tool(runtime, "get_entry", project=PROJECT, id=i)
        statuses.append(("get_entry", e.status))
        d = tool(runtime, "audit_diff", project=PROJECT, touched=[code, "mu_spec/x.py"])
        statuses.append(("audit_diff", d.status))
    finally:
        RECORDING = False

    # No process started: a diff audit that asks git for the changes records subprocess.Popen.
    assert EVENTS == [], EVENTS
    # No stored or given text ran: a store evaluating a title, a body or a path writes the sentinel.
    assert not sentinel.exists(), f"{sentinel} was written: stored or given code ran"
    assert all(200 <= s < 300 for _, s in statuses), statuses
    # The stored body is only stored and returned, byte for byte.
    assert e.body["body"] == code, e.body
