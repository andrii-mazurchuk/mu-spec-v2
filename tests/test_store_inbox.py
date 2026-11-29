"""The inbox: inbox.jsonl directly under the store root, grown only by append_inbox (T-516, T-529).

A plain unit test: no acceptance input, no unit started, no running-unit bytes. The message states are
literal and encoded by the rebuilt codec. Modules under test are imported inside the test, so a
module not yet written fails only the tests that need it.

The write interception is the helper of tests/test_store_log.py (`test_appends_serialised`).
"""

import builtins
import io
import json
import os
import threading

import pytest

M1 = {"id": "msg-0001", "type": "initiate", "title": "café"}
M2 = {"id": "msg-0001", "status": "accepted"}


class Recorder:
    """An InstallObserver recording its installs and commits; inside committed it reads the inbox."""

    def __init__(self):
        self.events = []
        self.store = None
        self.seen_in_commit = []

    def installed(self, project, data, *, notify):
        self.events.append(("installed", project, data, notify))

    def committed(self, project):
        self.events.append(("committed", project))
        if self.store is not None:
            self.seen_in_commit.append(self.store.read_inbox())

    def appended(self, record):
        pass


def _names(arg, paths):
    if isinstance(arg, (str, bytes, os.PathLike)):
        key = os.path.normcase(os.path.abspath(os.fsdecode(os.fspath(arg))))
        return any(key == os.path.normcase(os.path.abspath(str(p))) for p in paths)
    return False


def _under(arg, root):
    if isinstance(arg, (str, bytes, os.PathLike)):
        key = os.path.normcase(os.path.abspath(os.fsdecode(os.fspath(arg))))
        top = os.path.normcase(os.path.abspath(str(root)))
        return key == top or key.startswith(top + os.sep)
    return False


def refuse_opens(monkeypatch, matches, make_error):
    """builtins.open, io.open and os.open raise make_error() for a path matches accepts."""
    real_open, real_os_open = io.open, os.open

    def w_open(file, *args, **kwargs):
        if matches(file):
            raise make_error()
        return real_open(file, *args, **kwargs)

    def w_os_open(path, *args, **kwargs):
        if matches(path):
            raise make_error()
        return real_os_open(path, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", w_open)
    monkeypatch.setattr(io, "open", w_open)
    monkeypatch.setattr(os, "open", w_os_open)


def test_append_inbox(tmp_path, monkeypatch):
    from mu_spec.codec import decode_inbox, encode_inbox_line, inbox_path, thaw_value
    from mu_spec.store import Store

    from mu_spec.outside import load_config
    from test_store_log import check_coverage, interception

    def config(state):
        return load_config({"HOLONIC_STATE_DIR": str(state), "MU_SPEC_PORT": "9100"}, tmp_path)[0]

    c = config(tmp_path / "state")
    R = c.root
    R.mkdir(parents=True)
    IP = inbox_path(R)
    B = encode_inbox_line({"id": "msg-0001", "type": "initiate", "body": "b"}) + encode_inbox_line(
        {"id": "msg-0001", "status": "accepted"})
    IP.write_bytes(B)
    m1 = {"id": "msg-0002", "type": "initiate", "title": "x"}
    m2 = {"id": "msg-0002", "status": "accepted"}

    # start-up holds the inbox and reports it with notify False
    obs = Recorder()
    s = Store(c, observer=obs)
    obs.store = s
    assert s.read_inbox().data == B
    assert obs.events == [("installed", None, B, False)]

    # an append: never a replace, one write call, the whole file reported, then committed
    obs.events.clear()
    with monkeypatch.context() as m:
        def no_replace(*args, **kwargs):
            raise OSError("replace refused by the test")

        m.setattr(os, "replace", no_replace)
        C = tmp_path / "coverage.scratch"
        ic = interception(m, IP, C)
        check_coverage(ic, C)
        s.append_inbox([m1, m2])
        on_inbox = ic.on(IP)
    data = IP.read_bytes()
    assert data == B + encode_inbox_line(m1) + encode_inbox_line(m2)
    assert len(on_inbox) == 1, f"{len(on_inbox)} opens of the inbox for one append"
    assert on_inbox[0].writes == 1
    assert s.read_inbox() == decode_inbox(data)
    assert s.read_inbox() == Store(c).read_inbox()
    assert obs.events == [("installed", None, data, True), ("committed", None)]
    assert len(obs.seen_in_commit) == 1 and obs.seen_in_commit[0] == decode_inbox(data)

    # the first append on a root with no inbox creates it holding that line only
    c2 = config(tmp_path / "state2")
    s2 = Store(c2)
    s2.append_inbox([m1])
    assert inbox_path(c2.root).read_bytes() == encode_inbox_line(m1)

    # empty docs: refused before any file is opened, nothing reported
    obs.events.clear()
    held = s.read_inbox()
    with monkeypatch.context() as m:
        refuse_opens(m, lambda p: _under(p, R), lambda: AssertionError("a file was opened"))
        with pytest.raises(ValueError):
            s.append_inbox([])
    assert IP.read_bytes() == data
    assert s.read_inbox() is held
    assert obs.events == []

    # a failed write, and separately a failed fsync: raised, nothing installed or reported
    e_write = OSError("write")

    def failing_write(append):
        raise e_write

    with monkeypatch.context() as m:
        interception(m, IP, hook=failing_write)
        with pytest.raises(OSError) as caught:
            s.append_inbox([m1])
    assert caught.value is e_write
    assert IP.read_bytes() == data
    assert s.read_inbox() is held
    assert obs.events == []

    e_fsync = OSError("fsync")

    def failing_fsync(fd):
        raise e_fsync

    with monkeypatch.context() as m:
        m.setattr(os, "fsync", failing_fsync)
        with pytest.raises(OSError) as caught:
            s.append_inbox([m1])
    assert caught.value is e_fsync
    assert s.read_inbox() is held
    assert obs.events == []

    # concurrent appends never interleave
    c3 = config(tmp_path / "state3")
    s3 = Store(c3)
    given = [{"t": i, "k": j} for i in range(10) for j in range(100)]

    def many(i):
        for j in range(100):
            s3.append_inbox([{"t": i, "k": j}])

    threads = [threading.Thread(target=many, args=(i,), daemon=True) for i in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    pieces = inbox_path(c3.root).read_bytes().split(b"\n")
    assert pieces[-1] == b""
    lines = pieces[:-1]
    assert len(lines) == 1000
    file_docs = [json.loads(line) for line in lines]
    assert all(d in given for d in file_docs)
    assert sorted(map(repr, file_docs)) == sorted(map(repr, given))
    assert [thaw_value(line.doc) for line in s3.read_inbox().lines] == file_docs

    assert not hasattr(Store, "write_inbox")


def test_inbox_place_and_first_append(tmp_path, monkeypatch):
    from mu_spec.codec import encode_inbox_line, inbox_path, temp_path, thaw_value
    from mu_spec.store import Store

    from mu_spec.outside import load_config

    state = tmp_path / "state"
    c = load_config({"HOLONIC_STATE_DIR": str(state), "MU_SPEC_PORT": "9100"}, tmp_path)[0]
    R = c.root
    IP = inbox_path(R)
    obs = Recorder()
    s = Store(c, observer=obs)
    I1 = encode_inbox_line(M1)
    I2 = encode_inbox_line(M2)

    # 1. no inbox yet; the root made at start-up, no inbox file
    assert s.read_inbox() is None
    assert obs.events == []
    assert R.is_dir()
    assert not IP.exists()

    # 2. the open fails: nothing created, installed or reported
    with monkeypatch.context() as m:
        refuse_opens(m, lambda p: _names(p, [IP]), lambda: OSError("no inbox"))
        with pytest.raises(OSError):
            s.append_inbox([M1])
    assert not IP.exists()
    assert s.read_inbox() is None
    assert obs.events == []

    # 3. the first append creates the inbox, ASCII-escaped, and reports the whole file
    s.append_inbox([M1])
    assert IP.parent == R and IP.name == "inbox.jsonl"
    assert IP.read_bytes() == I1
    assert all(b <= 0x7F for b in I1)
    assert s.read_inbox().data == I1
    assert [thaw_value(line.doc) for line in s.read_inbox().lines] == [M1]
    assert obs.events == [("installed", None, I1, True), ("committed", None)]
    assert not temp_path(IP).exists()
    assert s.project_names() == []
    assert all(p == R or R in p.parents for p in state.rglob("*"))

    # 4. a second append, seen by a fresh Store; the inbox is not a project
    s.append_inbox([M2])
    assert IP.read_bytes() == I1 + I2
    f = Store(c)
    assert f.read_inbox().data == I1 + I2
    assert [thaw_value(line.doc) for line in f.read_inbox().lines] == [M1, M2]
    assert f.project_names() == []

    # 5. MU_SPEC_ROOT given: the inbox lies under it, never under the state directory
    O = tmp_path / "override"
    S2 = tmp_path / "s2"
    c2 = load_config({"HOLONIC_STATE_DIR": str(S2), "MU_SPEC_ROOT": str(O), "MU_SPEC_PORT": "9100"}, tmp_path)[0]
    s2 = Store(c2)
    s2.append_inbox([M1])
    assert inbox_path(O).read_bytes() == I1
    assert [p for p in S2.rglob("inbox.jsonl")] == []
