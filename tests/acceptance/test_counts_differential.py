"""/stats and /stats/structure answer the running unit's metrics, store_root and git_sha excepted (T-683).

A differential test: neither unit is imported by this process. The inputs come from S-519's
acceptance_inputs fixture; each unit is started alone by the start check's runner through the shared
launch, on its own copy restored from the staged store, and reached only through S-519's call. The key
the counts answer places its metrics under is read from mu_spec.contract's answer, never written here.
Modules under test are imported inside the test, so a module not yet written fails only the tests
that need it.
"""

import hashlib
import json
import os
import sys
from pathlib import Path

START_VARIANT = "hhhhhh"  # every value healthy, reached on HEALTHY_PORT
PATHS = ("/stats", "/stats/structure")
UNCOMPARED = ("store_root", "git_sha")


def snapshot(root: str) -> dict[str, str]:
    """Every file under root, by relative path, to the digest of its bytes."""
    out = {}
    for dirpath, _, files in os.walk(root):
        for name in files:
            path = os.path.join(dirpath, name)
            out[os.path.relpath(path, root)] = hashlib.sha256(Path(path).read_bytes()).hexdigest()
    return out


def metrics_key() -> str:
    """The key the contract's counts answer places the metrics object under."""
    from mu_spec.contract import answer

    marker = {"marker": "counts"}
    found = answer(None, lambda: marker, "GET", "/stats", 0.0)
    doc = json.loads(found.body)
    keys = [k for k, v in doc.items() if v == marker]
    assert len(keys) == 1, f"the counts answer holds the metrics under no single key: {doc!r}"
    return keys[0]


def same_place(a: str, b: str) -> bool:
    return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


def test_counts_equal_running_unit(request, tmp_path):
    # S-519's session fixture, looked up in the test; its helpers are taken from the conftest module
    # that defined it, whatever name pytest imported that module under
    inputs = request.getfixturevalue("acceptance_inputs")
    conftest = sys.modules[type(inputs).__module__]
    call = conftest.call

    from mu_spec.counts import STATS_KEYS, STRUCTURE_KEYS

    from startcheck.ownenv import own_env
    from startcheck.runner import UnitCommand, restore, start, stop
    from startcheck.variants import STORE
    from unitcheck.session import open_session

    M = metrics_key()
    check_root = str(tmp_path)
    staged_before = snapshot(inputs.staged_store)
    env = own_env()
    session = open_session(env)
    units = (UnitCommand("running", inputs.running_install), UnitCommand("rebuilt", inputs.rebuilt_install))

    seen: dict[str, dict[str, tuple[int, object]]] = {}
    try:
        for cmd in units:
            restore(check_root, inputs.staged_store, inputs.pristine_prompts)
            unit = start(cmd, START_VARIANT, check_root, env, session.launcher())
            try:
                if unit.outcome != "listening" or unit.port is None:
                    raise AssertionError((cmd.label, unit.outcome, unit.stderr))
                answers = {}
                for path in PATHS:
                    status, raw = call(unit.port, "GET", path, None)
                    answers[path] = (status, json.loads(raw) if status == 200 else raw)
                seen[cmd.label] = answers
            finally:
                stop(unit)
    finally:
        session.close()

    # 1. both units answer 200 to both requests
    for label, answers in seen.items():
        for path, (status, body) in answers.items():
            assert status == 200, f"{label} GET {path} answered {status}: {body!r}"

    run_stats = seen["running"]["/stats"][1][M]
    reb_stats = seen["rebuilt"]["/stats"][1][M]

    # 2. /stats: the same keys in STATS_KEYS order, every value but store_root and git_sha equal as JSON text
    assert list(run_stats) == list(STATS_KEYS), list(run_stats)
    assert list(reb_stats) == list(STATS_KEYS), list(reb_stats)
    differ = [f"{k}: running={json.dumps(run_stats[k])} rebuilt={json.dumps(reb_stats[k])}"
              for k in STATS_KEYS
              if k not in UNCOMPARED and json.dumps(run_stats[k]) != json.dumps(reb_stats[k])]
    assert not differ, "\n".join(differ)
    projects_location = os.path.join(check_root, STORE, "projects")
    for label, stats in (("running", run_stats), ("rebuilt", reb_stats)):
        root = stats["store_root"]
        assert isinstance(root, str), f"{label} store_root is {root!r}"
        assert same_place(root, projects_location), f"{label} store_root {root!r} is not {projects_location!r}"

    # 3. /stats/structure: equal as JSON text, keys in STRUCTURE_KEYS order
    run_structure = seen["running"]["/stats/structure"][1][M]
    reb_structure = seen["rebuilt"]["/stats/structure"][1][M]
    assert list(run_structure) == list(STRUCTURE_KEYS), list(run_structure)
    assert json.dumps(reb_structure) == json.dumps(run_structure)

    # 4. coverage: the running unit's answer holds the state the comparison needs
    assert run_stats["entries"] > 0, "entries is 0 on the running unit"
    assert run_stats["slices"] > 0, "slices is 0 on the running unit"
    assert run_stats["open_issues"] > 0, "open_issues is 0 on the running unit"
    assert run_stats["change_locality_mean"] is not None, "change_locality_mean is null on the running unit"
    assert run_stats["corrections_by_layer"], "corrections_by_layer is empty on the running unit"

    # 5. the staged copy is byte-unchanged
    assert snapshot(inputs.staged_store) == staged_before
