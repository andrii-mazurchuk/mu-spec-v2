"""The inbox: inbox.jsonl directly under the store root, grown only by append_inbox (T-529, T-710).

A plain unit test: no acceptance input, no unit started, no running-unit bytes. The message states are
literal and encoded by the rebuilt codec. Modules under test are imported inside the test, so a
module not yet written fails only the tests that need it.

The write counter is defined here; this module imports no other test module.
"""

import builtins
import io
import json
import os
import threading

import pytest

M1 = {"id": "msg-0001", "type": "initiate", "title": "café"}
M2 = {"id": "msg-0001", "status": "accepted"}


class Opened:
    """One open of the watched path and the write calls made through it."""

    def __init__(self, route):
        self.route = route  # 'open' or 'os.open'
        self.writes = 0
        self.data: list = []  # what each counted write call was given, in call order


class _Counted:
    """A file opened on the watched path; each write call is counted, after the hook."""

    def __init__(self, f, counter, opened):
        self._f, self._counter, self._opened = f, counter, opened

    def write(self, data):
        self._counter.count(self._opened, data)
        return self._f.write(data)

    def writelines(self, lines):
        lines = list(lines)
        self._counter.count(self._opened, b"".join(bytes(x) for x in lines))
        return self._f.writelines(lines)

    def __enter__(self):
        self._f.__enter__()
        return self

    def __exit__(self, *exc):
        return self._f.__exit__(*exc)

    def __iter__(self):
        return iter(self._f)

    def __getattr__(self, name):
        return getattr(self._f, name)


class Counter:
    """Every open of one path and every write call on it, by builtins.open, io.open or os.open."""

    def __init__(self, path, hook):
        self.key = _key(path)
        self.hook = hook  # called before each counted write; may raise
        self.opens: list[Opened] = []
        self.fds: dict[int, Opened] = {}
        self._lock = threading.Lock()

    def start(self, route):
        with self._lock:
            self.opens.append(Opened(route))
            return self.opens[-1]

    def count(self, opened, data):
        if self.hook is not None:
            self.hook()
        with self._lock:
            opened.writes += 1
            opened.data.append(data if isinstance(data, str) else bytes(data))


def _key(arg):
    if isinstance(arg, (str, bytes, os.PathLike)):
        return os.path.normcase(os.path.abspath(os.fsdecode(os.fspath(arg))))
    return None


def count_writes(monkeypatch, path, hook=None):
    """Install a Counter of path on builtins.open, io.open, os.open and os.write."""
    counter = Counter(path, hook)
    real_open, real_os_open, real_write, real_close = io.open, os.open, os.write, os.close

    def w_open(file, *args, **kwargs):
        if isinstance(file, int) and file in counter.fds:
            return _Counted(real_open(file, *args, **kwargs), counter, counter.fds[file])
        if _key(file) == counter.key:
            opened = counter.start("open")
            return _Counted(real_open(file, *args, **kwargs), counter, opened)
        return real_open(file, *args, **kwargs)

    def w_os_open(path, *args, **kwargs):
        fd = real_os_open(path, *args, **kwargs)
        if _key(path) == counter.key:
            counter.fds[fd] = counter.start("os.open")
        return fd

    def w_write(fd, data):
        if fd in counter.fds:
            counter.count(counter.fds[fd], data)
        return real_write(fd, data)

    def w_close(fd):
        counter.fds.pop(fd, None)
        return real_close(fd)

    monkeypatch.setattr(builtins, "open", w_open)
    monkeypatch.setattr(io, "open", w_open)
    monkeypatch.setattr(os, "open", w_os_open)
    monkeypatch.setattr(os, "write", w_write)
    monkeypatch.setattr(os, "close", w_close)
    return counter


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
    key = _key(arg)
    return key is not None and any(key == _key(p) for p in paths)


def _under(arg, root):
    key, top = _key(arg), _key(root)
    return key is not None and (key == top or key.startswith(top + os.sep))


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
    from mu_spec.outside import load_config
    from mu_spec.store import Store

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
        counter = count_writes(m, IP)
        s.append_inbox([m1, m2])
    data = IP.read_bytes()
    assert data == B + encode_inbox_line(m1) + encode_inbox_line(m2)
    assert sum(o.writes for o in counter.opens) == 1, "the append is not one write call"
    written = [d for o in counter.opens for d in o.data]
    assert written == [encode_inbox_line(m1) + encode_inbox_line(m2)], "the one write is not the appended lines alone"
    assert s.read_inbox() == decode_inbox(data)
    assert s.read_inbox() == Store(c).read_inbox()
    assert obs.events == [("installed", None, data, True), ("committed", None)]
    assert len(obs.seen_in_commit) == 1 and obs.seen_in_commit[0] is s.read_inbox()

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
    with monkeypatch.context() as m:
        counter = count_writes(m, IP)
        with pytest.raises(ValueError):
            s.append_inbox([])
    assert counter.opens == []
    assert IP.read_bytes() == data
    assert s.read_inbox() is held
    assert obs.events == []

    # a failed write, and separately a failed fsync: raised, nothing installed or reported
    e_write = OSError("write")

    def failing_write():
        raise e_write

    with monkeypatch.context() as m:
        count_writes(m, IP, hook=failing_write)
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
    from mu_spec.outside import load_config
    from mu_spec.store import Store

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
