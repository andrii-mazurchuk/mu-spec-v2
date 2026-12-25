"""Re-appending each cut log's last line by append_lines restores the running unit's bytes (T-838).

An in-process check over a staged acceptance copy (S-655's second kind): it runs only the rebuilt
package, in the test process, which the subtree's rebuilt_package fixture checks is imported from the
rebuilt install. It launches no unit. Each cut log the running unit wrote has its last line taken off;
Store.append_lines then appends that line's document again, and the file must come back to the
running unit's bytes in one in-place append, every other file under the copy byte- and
time-unchanged, the observer told of each install and commit. Imports mu_spec.store, mu_spec.outside,
mu_spec.codec and mu_spec.order only. Modules under test are imported inside the test, so a module
not yet written fails only the tests that need it.
"""

import os
import shutil

T0 = 10**18


class Recorder:
    """The InstallObserver's reports, in call order."""

    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def installed(self, project, data, *, notify):
        self.calls.append(("installed", project, data, notify))

    def committed(self, project):
        self.calls.append(("committed", project))


def files_under(root) -> list[str]:
    out = []
    for here, _dirs, names in os.walk(root):
        for name in names:
            out.append(os.path.relpath(os.path.join(here, name), root).replace(os.sep, "/"))
    return sorted(out)


def snapshot(root) -> dict[str, tuple[bytes, int]]:
    snap = {}
    for rel in files_under(root):
        path = os.path.join(root, rel)
        with open(path, "rb") as f:
            data = f.read()
        snap[rel] = (data, os.stat(path).st_mtime_ns)
    return snap


def same_path(a, b) -> bool:
    return os.path.normcase(os.path.abspath(os.fspath(a))) == os.path.normcase(os.path.abspath(os.fspath(b)))


def test_cut_line_append_matches_running_unit_bytes(acceptance_inputs, tmp_path, monkeypatch):
    from mu_spec.codec import CUT_LOG_NAME, decode_project_log, record_path
    from mu_spec.order import names_sorted
    from mu_spec.outside import load_config
    from mu_spec.store import Store

    # Arrange: the working copy and its config
    W = tmp_path / "work"
    shutil.copytree(acceptance_inputs.staged_store, W)
    R = W / "projects"
    c = load_config({"MU_SPEC_ROOT": str(R), "HOLONIC_STATE_DIR": str(tmp_path / "state"),
                     "MU_SPEC_PORT": "9100"}, tmp_path)[0]
    assert c.root == R, f"config root {c.root!r} is not the copy's projects folder {R!r}"

    # Q: the projects whose cut log ends in a whole, decoded last line; O_p, d_p, B_p for each
    full: dict[str, bytes] = {}
    last_doc: dict[str, object] = {}
    head: dict[str, bytes] = {}
    for name in names_sorted(d.name for d in R.iterdir() if d.is_dir()):
        d = R / name
        log = d / CUT_LOG_NAME
        if not record_path(R, name).is_file() or not log.is_file():
            continue
        O_p = log.read_bytes()
        if not O_p.endswith(b"\n"):
            continue
        lines = decode_project_log("x", O_p).lines
        if not lines:
            continue
        lp = lines[-1]
        if lp.doc is None or not O_p.endswith(lp.raw + b"\n"):
            continue
        full[name] = O_p
        last_doc[name] = lp.doc
        head[name] = O_p[: len(O_p) - len(lp.raw) - 1]
    Q = list(full)
    assert Q, f"no project under {R} has a cut log ending in a whole decoded line"
    assert any(head[p] != b"" for p in Q), f"every cut log of {Q!r} holds one line: a truncating write is not caught"
    for p in Q:
        (R / p / CUT_LOG_NAME).write_bytes(head[p])

    obs = Recorder()
    s = Store(c, observer=obs)
    for rel in files_under(W):
        os.utime(W / rel, ns=(T0, T0))
    snap0 = snapshot(W)
    obs.calls.clear()
    for p in Q:
        assert s.read(p).logs[CUT_LOG_NAME].data == head[p], p

    # Act: no cut log may be reached by a replace or a rename
    cut_logs = [R / p / CUT_LOG_NAME for p in Q]
    real_replace, real_rename = os.replace, os.rename

    def guarded(real):
        def call(src, dst, *args, **kwargs):
            if any(same_path(dst, log) for log in cut_logs):
                raise AssertionError(f"{real.__name__} onto the cut log {os.fspath(dst)!r}: not an in-place append")
            return real(src, dst, *args, **kwargs)
        return call

    monkeypatch.setattr(os, "replace", guarded(real_replace))
    monkeypatch.setattr(os, "rename", guarded(real_rename))
    for p in Q:
        s.append_lines(p, CUT_LOG_NAME, [last_doc[p]])
    monkeypatch.setattr(os, "replace", real_replace)
    monkeypatch.setattr(os, "rename", real_rename)

    # 1. each cut log is the running unit's bytes again, on disk and in the held copy
    for p in Q:
        on_disk = (R / p / CUT_LOG_NAME).read_bytes()
        assert on_disk == full[p], f"{p}'s cut log after the append is not the running unit's bytes"
        assert s.read(p).logs[CUT_LOG_NAME].data == full[p], f"{p}'s held cut log is not the appended bytes"

    # 2. every other file keeps its bytes and its st_mtime_ns; no file appeared
    cut_rels = {f"projects/{p}/{CUT_LOG_NAME}" for p in Q}
    after = snapshot(W)
    assert sorted(after) == sorted(snap0), f"files appeared or vanished: {sorted(set(after) ^ set(snap0))!r}"
    changed = [rel for rel in snap0 if rel not in cut_rels and after[rel] != snap0[rel]]
    assert changed == [], f"files other than the cut logs changed: {changed!r}"

    # 3. one install of the manifest's bytes, notified, then its commit, per project in Q order
    expected = []
    for p in Q:
        expected.append(("installed", p, record_path(R, p).read_bytes(), True))
        expected.append(("committed", p))
    shape = [call[:2] + call[3:] if call[0] == "installed" else call for call in obs.calls]
    assert shape == [call[:2] + call[3:] if call[0] == "installed" else call for call in expected], shape
    for got, want in zip(obs.calls, expected, strict=True):
        if got[0] == "installed" and got[2] != want[2]:
            at = next((i for i, (a, b) in enumerate(zip(got[2], want[2])) if a != b), min(len(got[2]), len(want[2])))
            raise AssertionError(f"{got[1]}: installed {len(got[2])} bytes, the manifest holds {len(want[2])};"
                                 f" first difference at {at}: {got[2][max(at - 20, 0):at + 20]!r} != {want[2][max(at - 20, 0):at + 20]!r}")
    assert obs.calls == expected

    # 4. a fresh store reads the same cut log as the held one
    fresh = Store(c)
    for p in Q:
        assert fresh.read(p).logs[CUT_LOG_NAME] == s.read(p).logs[CUT_LOG_NAME], p
