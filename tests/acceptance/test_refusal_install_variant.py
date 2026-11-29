"""NO_DASHBOARD by the install variant: an install without its page answers as the running unit's (T-500).

A differential test: neither unit is imported by this process. The inputs come from S-519's
acceptance_inputs fixture; each unit is started alone by S-491's start through the shared launch, the
same healthy variant for both, on its own copy restored from the staged store. Each unit answers the
dashboard request on its own install; the one file of a copy of that install whose bytes equal the
answer is removed, so no file name is assumed, and the unit started from the copy answers again.
INSTALL_TABLE['NO_DASHBOARD'] is read by path from tests/acceptance/refusal_table.py. Modules under
test are imported inside the test, so a module not yet written fails only the tests that need it.
"""

import http.client
import importlib.util
import json
import shutil
from pathlib import Path

HERE = Path(__file__).resolve().parent
START_VARIANT = "hhhhhh"  # every value healthy, reached on HEALTHY_PORT
PAGE_CANDIDATES = ("/", "/dashboard")  # the dashboard request is the first the running unit answers with its page


def install_table() -> dict:
    spec = importlib.util.spec_from_file_location("_refusal_data_refusal_table", HERE / "refusal_table.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.INSTALL_TABLE


def get(port: int, path: str) -> tuple[int, str, bytes]:
    from startcheck.runner import REACH_HOST

    conn = http.client.HTTPConnection(REACH_HOST, port, timeout=60)
    try:
        conn.request("GET", path)
        response = conn.getresponse()
        return response.status, response.getheader("Content-Type") or "", response.read()
    finally:
        conn.close()


def test_no_dashboard_install_variant(request, tmp_path):
    inputs = request.getfixturevalue("acceptance_inputs")

    from startcheck.ownenv import own_env
    from unitcheck.session import open_session

    from startcheck.runner import UnitCommand, restore, start, stop

    status_expected, template = install_table()["NO_DASHBOARD"]
    root = tmp_path / "check"
    root.mkdir()
    env = own_env()

    def answer(label: str, install: str, path: str | None) -> tuple:
        restore(str(root), inputs.staged_store, inputs.pristine_prompts)
        session = open_session(env)
        try:
            unit = start(UnitCommand(label, install), START_VARIANT, str(root), env, session.launcher())
            try:
                assert unit.outcome == "listening" and unit.port is not None, (label, install, unit.outcome,
                                                                               unit.stderr)
                if path is None:
                    for candidate in PAGE_CANDIDATES:
                        status, kind, body = get(unit.port, candidate)
                        if status == 200 and body and kind.startswith("text/html"):
                            return candidate, status, body
                    raise AssertionError(f"{label}: none of {PAGE_CANDIDATES} answers the dashboard page")
                status, _, body = get(unit.port, path)
                return path, status, body
            finally:
                stop(unit)
        finally:
            session.close()

    page = None
    removed = {}
    for label, install in (("running", inputs.running_install), ("rebuilt", inputs.rebuilt_install)):
        # 1. the page on the unchanged install
        page, status, body = answer(label, install, page)
        assert status == 200 and body, f"{label}: the dashboard request {page} answered {status}, {len(body)} bytes"
        # 2. a copy of the install without the one file whose bytes equal the answer
        copy = tmp_path / label
        shutil.copytree(install, copy)
        matches = [p for p in sorted(copy.rglob("*")) if p.is_file() and p.read_bytes() == body]
        assert len(matches) == 1, f"{install}: {len(matches)} files equal its dashboard answer"
        matches[0].unlink()
        # 3. the same request on the copy
        _, status, body = answer(label, str(copy), page)
        removed[label] = (status, body)

    running, rebuilt = removed["running"], removed["rebuilt"]
    assert rebuilt == running, f"running {running!r} vs rebuilt {rebuilt!r}"
    assert running[0] == rebuilt[0] == status_expected == 404, (running[0], rebuilt[0])
    doc = json.loads(running[1])
    assert doc.get("error") == template, doc
