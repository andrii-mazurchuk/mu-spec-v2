"""NO_DASHBOARD by the install variant: an install without its page answers as the running unit's (T-500).

A differential test: neither unit is imported by this process. The inputs come from S-655's
acceptance_inputs fixture; each unit is started alone by S-692's start through the shared launch, the
same healthy variant and own_env() for both, on its own copy restored from the staged store. Each unit
answers the dashboard request (the unit contract's GET /dashboard, the same on both) on its own
install; the one file of a copy of that install whose bytes equal the answer is removed, so no file
name is assumed, and the unit started from the copy answers again. INSTALL_TABLE['NO_DASHBOARD'] is
read by path from tests/acceptance/refusal_table.py. Modules under test are imported inside the test,
so a module not yet written fails only the tests that need it.
"""

import http.client
import importlib.util
import json
import shutil
from pathlib import Path

HERE = Path(__file__).resolve().parent
START_VARIANT = "hhhhhh"  # every value healthy, reached on HEALTHY_PORT
DASHBOARD = ("GET", "/dashboard")  # the unit-contract request that serves the dashboard page (UNIT_CONTRACT.md)


def install_table() -> dict:
    spec = importlib.util.spec_from_file_location("_refusal_data_refusal_table", HERE / "refusal_table.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.INSTALL_TABLE


def send(port: int) -> tuple[int, bytes]:
    from startcheck.runner import REACH_HOST

    conn = http.client.HTTPConnection(REACH_HOST, port, timeout=60)
    try:
        conn.request(*DASHBOARD)
        response = conn.getresponse()
        return response.status, response.read()
    finally:
        conn.close()


def test_no_dashboard_install_variant(request, tmp_path):
    inputs = request.getfixturevalue("acceptance_inputs")

    from startcheck.ownenv import own_env
    from startcheck.runner import UnitCommand, restore, start, stop
    from unitcheck.session import open_session

    status_expected, template = install_table()["NO_DASHBOARD"]
    root = tmp_path / "check"
    root.mkdir()
    env = own_env()

    def answer(label: str, install: str) -> tuple[int, bytes]:
        restore(str(root), inputs.staged_store, inputs.pristine_prompts)
        session = open_session(env)
        try:
            unit = start(UnitCommand(label, install), START_VARIANT, str(root), env, session.launcher())
            try:
                assert unit.outcome == "listening" and unit.port is not None, (label, install, unit.outcome,
                                                                               unit.stderr)
                return send(unit.port)
            finally:
                stop(unit)
        finally:
            session.close()

    removed = {}
    for label, install in (("running", inputs.running_install), ("rebuilt", inputs.rebuilt_install)):
        # 1. the page on the unchanged install
        status, page = answer(label, install)
        assert status == 200 and page, f"{label}: {DASHBOARD} on {install} answered {status}, {len(page)} bytes"
        # 2. a copy of the install without the one file whose bytes equal the answer
        copy = tmp_path / label
        shutil.copytree(install, copy)
        matches = [p for p in sorted(copy.rglob("*")) if p.is_file() and p.read_bytes() == page]
        assert len(matches) == 1, f"{install}: {len(matches)} files equal its dashboard answer"
        matches[0].unlink()
        # 3. the same request on the copy
        removed[label] = answer(label, str(copy))

    running, rebuilt = removed["running"], removed["rebuilt"]
    # 1. the same status and bytes on both units
    assert rebuilt == running, f"running {running!r} vs rebuilt {rebuilt!r}"
    # 2. NO_DASHBOARD's status, and the running unit's message its template (it has no fields)
    assert running[0] == rebuilt[0] == status_expected == 404, (running[0], rebuilt[0])
    doc = json.loads(running[1])
    assert doc.get("error") == template, doc
