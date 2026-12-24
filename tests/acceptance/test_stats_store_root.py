"""/stats agrees byte for byte with the running unit once computed_at is set equal (T-832).

A differential test: neither unit is imported by this process. The inputs come from S-519's
acceptance_inputs fixture; each unit is started alone by the start check's runner through the shared
launch, on its own copy restored from the staged store, and stopped on every path. Ports are judged
free as the unit's own server binds them (port_is_free of test_two_breaches_and_unknown_tool), before
each start and after each stop. Two variants: the healthy one, and the healthy one with MU_SPEC_ROOT
given as an absolute text holding '..', which the unit's store_root must collapse as realpath does.
Modules under test are imported inside the test, so a module not yet written fails only the tests
that need it.
"""

import collections
import json
import os
import pathlib
import sys
import time

START_VARIANT = "hhhhhh"  # every value healthy, reached on HEALTHY_PORT
ROOT_VAR = "MU_SPEC_ROOT"
FREE_WINDOW_S = 15.0  # after a stop, the wait for the port to be free


def root_text(check_root: str) -> str:
    """Q: the projects folder inside the store, named through store/x/.. and left uncollapsed."""
    return str(pathlib.Path(check_root) / "store") + os.sep + "x" + os.sep + ".." + os.sep + "projects"


def decoded(raw: bytes) -> collections.OrderedDict:
    """The answer with key order kept, computed_at set to 0 where it is a number."""
    d = json.loads(raw, object_pairs_hook=collections.OrderedDict)
    at = d.get("computed_at") if isinstance(d, dict) else None
    if isinstance(at, (int, float)) and not isinstance(at, bool):
        d["computed_at"] = 0
    return d


def store_roots(d: object) -> list[object]:
    """Every value held under the key 'store_root', at any depth."""
    found = []
    if isinstance(d, dict):
        for k, v in d.items():
            if k == "store_root":
                found.append(v)
            found.extend(store_roots(v))
    elif isinstance(d, list):
        for v in d:
            found.extend(store_roots(v))
    return found


def test_stats_store_root_matches_running_unit(request, tmp_path, monkeypatch):
    # S-519's session fixture, looked up in the test; its helpers are taken from the conftest module
    # that defined it, whatever name pytest imported that module under
    inputs = request.getfixturevalue("acceptance_inputs")
    conftest = sys.modules[type(inputs).__module__]
    call = conftest.call

    from startcheck import runner
    from startcheck.ownenv import own_env
    from startcheck.runner import UnitCommand, restore, start, stop
    from startcheck.variants import HEALTHY_PORT
    from tests.acceptance.test_dispatch_order import port_is_free
    from unitcheck.session import open_session

    check_root = str(tmp_path / "check")
    os.mkdir(check_root)
    q = root_text(check_root)
    variants = {"V1": {}, "V2": {ROOT_VAR: q}}

    # the injected variables of one start: the variant's, plus the ones the current case adds
    added: dict[str, str] = {}
    healthy_env = runner.start_env
    monkeypatch.setattr(runner, "start_env", lambda *a, **kw: healthy_env(*a, **kw) | added)

    env = own_env()
    session = open_session(env)
    units = (UnitCommand("running", inputs.running_install), UnitCommand("rebuilt", inputs.rebuilt_install))

    seen: dict[tuple[str, str], tuple[int, bytes]] = {}
    try:
        for name, extra in variants.items():
            for cmd in units:
                restore(check_root, inputs.staged_store, inputs.pristine_prompts)
                if extra:
                    os.mkdir(os.path.join(check_root, "store", "x"))
                added.clear()
                added.update(extra)
                assert port_is_free(HEALTHY_PORT), f"port {HEALTHY_PORT} is taken before starting {cmd.label}"
                unit = start(cmd, START_VARIANT, check_root, env, session.launcher())
                try:
                    if unit.outcome != "listening" or unit.port is None:
                        raise AssertionError((name, cmd.label, unit.outcome, unit.stderr))
                    seen[(name, cmd.label)] = call(unit.port, "GET", "/stats", None)
                finally:
                    stop(unit)
                deadline = time.monotonic() + FREE_WINDOW_S
                while not port_is_free(HEALTHY_PORT):
                    assert time.monotonic() < deadline, f"port {HEALTHY_PORT} is still taken after stopping {cmd.label}"
                    time.sleep(0.1)
    finally:
        session.close()

    for name in variants:
        run_status, run_raw = seen[(name, "running")]
        reb_status, reb_raw = seen[(name, "rebuilt")]

        # 2. preconditions on the running unit
        assert run_status == 200, f"{name}: the running unit answered {run_status}: {run_raw!r}"
        run_d = decoded(run_raw)
        at = json.loads(run_raw).get("computed_at")
        assert isinstance(at, (int, float)) and not isinstance(at, bool), f"{name}: computed_at is {at!r}"
        roots = store_roots(run_d)
        assert len(roots) == 1 and isinstance(roots[0], str), f"{name}: store_root is {roots!r}"
        if name == "V2":
            store_root = roots[0]
            assert os.path.isabs(store_root), store_root
            assert ".." not in pathlib.PurePath(store_root).parts, store_root
            assert store_root == os.path.realpath(q), (store_root, os.path.realpath(q))

        # 1. the rebuilt unit answers the same status and the same document, key order included
        assert reb_status == run_status, f"{name}: status {reb_status} (rebuilt) vs {run_status} (running)"
        reb_d = decoded(reb_raw) if reb_status == 200 else reb_raw
        assert reb_d == run_d, f"{name}:\nrunning={json.dumps(run_d)}\nrebuilt={json.dumps(reb_d)}"
