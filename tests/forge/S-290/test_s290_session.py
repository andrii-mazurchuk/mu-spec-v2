"""Tests for S-953: unitcheck.session, CheckSession, open_session and attempt_faults.

The pure items build Attempts by hand. The session items stub the preflight, which its own entry judges and
whose probes would start on the fixed healthy port, and start scratch units through the session's launchers
with the runner's start_on, each on a free port, never the fixed healthy port. Every module under test is
imported inside the test, so while one is absent only the tests that need it fail.
"""

import http.client
import os
import re
import socket
import sys
import time

import pytest

WAIT = 60.0
SI = ("127.0.0.1", 4443)
FIXED_PORT = 19406  # S-311's fixed healthy port: Attempt data only, never bound by any test here

# A unit that listens on the injected host and port and answers every connection with a fixed 200.
LISTEN_MAIN = r'''
import os, socket

HOST, PORT = %r, %r
OK = b"HTTP/1.0 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{}"

if __name__ == "__main__":
    listener = socket.socket()
    listener.bind((os.environ[HOST], int(os.environ[PORT])))
    listener.listen(8)
    while True:
        conn, _ = listener.accept()
        try:
            conn.recv(65536)
            conn.sendall(OK)
        except OSError:
            pass
        conn.close()
'''

# http.server's ThreadingHTTPServer on the injected host, answering /health and nothing else.
HTTP_MAIN = r'''
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HOST, PORT = %r, %r


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != "/health":
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"{}")

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    ThreadingHTTPServer((os.environ[HOST], int(os.environ[PORT])), Handler).serve_forever()
'''

# socketserver's TCPServer on the injected host, a fixed 200 for /health, 404 otherwise.
TCP_MAIN = r'''
import os, socketserver

HOST, PORT = %r, %r
OK = b"HTTP/1.0 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{}"
MISSING = b"HTTP/1.0 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        line = self.rfile.readline(65536).split(b" ")
        while self.rfile.readline(65536) not in (b"\r\n", b"\n", b""):
            pass
        self.wfile.write(OK if len(line) > 1 and line[1] == b"/health" else MISSING)


if __name__ == "__main__":
    socketserver.TCPServer((os.environ[HOST], int(os.environ[PORT])), Handler).serve_forever()
'''


def A(op, event, name=None, asked=None, dest=None, numeric=False, process=0, child=None):
    from unitcheck.launch import Attempt

    return Attempt(op=op, event=event, name=name, dest=dest, asked=asked, numeric=numeric, at=0.0,
                   process=process, child=child, call=0)


BIND = ("127.0.0.1", FIXED_PORT)


def bind(process=0, addr=BIND):
    return A("bind", "bind", asked=addr, dest=addr, numeric=True, process=process)


def reverse(name="127.0.0.1", event="gethostbyaddr", process=0):
    return A("lookup", event, name=name, numeric=False, process=process)


def one_fault(seq, fault=None):
    """attempt_faults(seq) is exactly one text, naming the fault's process, op, event and destination."""
    from unitcheck.session import attempt_faults

    fault = seq[-1] if fault is None else fault
    texts = attempt_faults(seq, SI)
    assert isinstance(texts, tuple), texts
    assert len(texts) == 1, (seq, texts)
    text = texts[0]
    assert isinstance(text, str), texts
    assert str(fault.process) in text, (fault, text)
    assert fault.op in text, (fault, text)
    assert fault.event in text, (fault, text)
    where = fault.name if fault.name is not None else (fault.asked or fault.dest or (None,))[0]
    if where is not None:
        assert where in text, (fault, text)
    return text


def scratch_install(base, name, main):
    """An install whose program is its start module mu_spec/main.py."""
    package = base / name / "mu_spec"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("")
    (package / "main.py").write_text(main)
    return package.parent


class Root:
    """A check root and its pristine copies, the store holding projects/."""

    def __init__(self, tmp_path):
        self.root = tmp_path / "check"
        self.root.mkdir()
        self.store = tmp_path / "pristine-store"
        (self.store / "projects").mkdir(parents=True)
        self.prompts = tmp_path / "pristine-prompts"
        self.prompts.mkdir()
        self.restore()

    def restore(self):
        from startcheck.runner import restore

        restore(str(self.root), str(self.store), str(self.prompts))


def serving_port():
    """A port the OS gives on the loopback host just now; never the fixed healthy port."""
    from startcheck.runner import free_port

    port = free_port()
    while port == FIXED_PORT:
        port = free_port()
    return port


def start_free(launcher, cmd, root):
    """One unit started by the runner through launcher, in START_VARIANT, served on a free port."""
    from startcheck.runner import start_on, stop
    from unitcheck.launch import START_VARIANT

    root.restore()
    port = serving_port()
    assert port != FIXED_PORT
    it = start_on(cmd, START_VARIANT, str(root.root), dict(os.environ), port, launcher)
    if it.outcome != "listening":
        stop(it)
        raise AssertionError((it.outcome, it.stdout[-2000:], it.stderr[-2000:]))
    assert it.port == port, (it.port, port)
    return it


def get(port, path, timeout=WAIT):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.request("GET", path)
        response = conn.getresponse()
        response.read()
        return response.status
    finally:
        conn.close()


def refused(port):
    try:
        socket.create_connection(("127.0.0.1", port), timeout=10).close()
    except ConnectionRefusedError:
        return True
    except OSError:
        return False
    return False


@pytest.fixture
def stubbed(monkeypatch):
    """open_session with the preflight stubbed to pass; yields the session and closes it."""
    import unitcheck.session
    from unitcheck.session import open_session

    monkeypatch.setattr(unitcheck.session, "preflight", lambda *args, **kwargs: ())
    s = open_session(dict(os.environ))
    try:
        yield s
    finally:
        s.neighbour.set("present")
        s.close()


# ---------------------------------------------------------------- open_session


def test_failing_preflight_raises_and_leaves_no_standin(monkeypatch):
    """S-953#1: open_session with a preflight stubbed to fail raises PreflightError, no stand-in listening."""
    import unitcheck.session
    from shipcheck.standin import StandIn
    from unitcheck.neighbour import Neighbour
    from unitcheck.preflight import PreflightError
    from unitcheck.session import open_session

    seen = []
    error = PreflightError(("holding",), ("expected held, saw not held",))

    def failing(*args, **kwargs):
        names = ("scratch", "own_env", "standin", "neighbour")
        given = dict(zip(names, args), **kwargs)
        seen.append(given)
        raise error

    monkeypatch.setattr(unitcheck.session, "preflight", failing)
    with pytest.raises(PreflightError) as caught:
        open_session(dict(os.environ))
    assert caught.value is error
    assert len(seen) == 1, seen
    standin = seen[0]["standin"]
    assert isinstance(standin, StandIn), seen
    assert isinstance(seen[0]["neighbour"], Neighbour), seen
    assert refused(standin.port), standin.port


def test_passing_preflight_gives_session_with_its_results(monkeypatch):
    """S-953#1: the preflight runs once, in a fresh scratch folder, before open_session returns; its results are kept."""
    import unitcheck.session
    from unitcheck.preflight import ProbeResult
    from unitcheck.session import open_session

    seen = []
    results = (ProbeResult("numeric_answers", True, "ok"),)

    def passing(*args, **kwargs):
        names = ("scratch", "own_env", "standin", "neighbour")
        given = dict(zip(names, args), **kwargs)
        assert os.path.isdir(given["scratch"]), given
        seen.append(given)
        return results

    monkeypatch.setattr(unitcheck.session, "preflight", passing)
    s = open_session(dict(os.environ))
    try:
        assert len(seen) == 1, seen
        assert seen[0]["standin"] is s.standin
        assert seen[0]["neighbour"] is s.neighbour
        assert tuple(s.preflight) == results
        assert s.neighbour.condition == "present"
        assert not refused(s.standin.port)
    finally:
        s.close()
    assert refused(s.standin.port)


# ---------------------------------------------------------------- launcher and controls


@pytest.mark.parametrize("seed", [None, 7])
def test_launcher_prepare_is_seeded_launch_form(stubbed, tmp_path, seed):
    """S-953#2: launcher() is an S-692 Launcher; argv is sys.executable, ('-s',) up to '-c'; extra_env SSL_CERT_FILE only."""
    from shipcheck.standin import CERT_FIXTURE
    from startcheck.runner import Prepared, UnitCommand, interpreter_flags
    from unitcheck.launch import InterposedLauncher

    root = Root(tmp_path)
    launcher = stubbed.launcher()
    assert isinstance(launcher, InterposedLauncher), launcher
    cmd = UnitCommand("running", str(root.root), hash_seed=seed)
    p = launcher.prepare(cmd, str(root.root))
    try:
        assert isinstance(p, Prepared), p
        argv = tuple(p.argv)
        assert argv[0] == sys.executable, argv
        assert "-c" in argv, argv
        assert argv[1:argv.index("-c")] == interpreter_flags(cmd) == ("-s",), argv
        assert dict(p.extra_env) == {"SSL_CERT_FILE": CERT_FIXTURE}, p.extra_env
        assert not [n for n in p.extra_env if n.upper().startswith("PYTHON")], p.extra_env
    finally:
        p.done()


def test_two_prepares_give_two_controls_in_order(stubbed, tmp_path):
    """S-953#3: controls() holds the Control of every start a session launcher prepared, in prepare order."""
    from startcheck.runner import UnitCommand

    root = Root(tmp_path)
    assert stubbed.controls() == ()
    first, second = stubbed.launcher(), stubbed.launcher()
    p1 = first.prepare(UnitCommand("running", str(root.root)), str(root.root))
    p2 = second.prepare(UnitCommand("rebuilt", str(root.root)), str(root.root))
    try:
        controls = stubbed.controls()
        assert len(controls) == 2, controls
        assert controls[0] is first.control(p1)
        assert controls[1] is second.control(p2)
        assert controls[0] is not controls[1]
    finally:
        p1.done()
        p2.done()


def test_two_starts_give_two_controls_in_order(stubbed, tmp_path):
    """S-953#3, S-953#17: two starts through session.launcher(), each on a free injected port, give two controls in order."""
    from mu_spec.outside import ENV_NAMES
    from startcheck.runner import UnitCommand, stop

    root = Root(tmp_path)
    quiet = UnitCommand("running", str(scratch_install(tmp_path, "quiet",
                                                       LISTEN_MAIN % (ENV_NAMES["host"], ENV_NAMES["port"]))))
    stubbed.neighbour.set("present")
    launchers, started = [], []
    try:
        for _ in range(2):
            launchers.append(stubbed.launcher())
            it = start_free(launchers[-1], quiet, root)
            started.append(it)
            assert it.port != FIXED_PORT
            stop(it)
    finally:
        for it in started:
            stop(it)
    controls = stubbed.controls()
    assert len(controls) == 2, controls
    assert controls[0] is launchers[0].control(started[0].prepared)
    assert controls[1] is launchers[1].control(started[1].prepared)
    assert controls[0] is not controls[1]


# ---------------------------------------------------------------- attempt_faults


def test_github_numeric_standin_and_covered_spawn_pass():
    """S-953#4: a lookup of GITHUB_HOST, a numeric lookup, a connect asked at the stand-in and a spawn with child 1."""
    from shipcheck.standin import GITHUB_HOST
    from unitcheck.session import attempt_faults

    seq = [A("lookup", "getaddrinfo", name=GITHUB_HOST),
           A("lookup", "getaddrinfo", name="10.0.0.1", numeric=True),
           A("connect", "connect", asked=SI, dest=SI),
           A("spawn", "get_command_line", child=1)]
    assert attempt_faults(seq, SI) == ()
    # 'asked', else 'dest': a connect with no asked whose dest is the stand-in passes too.
    assert attempt_faults([A("connect", "connect", dest=SI)], SI) == ()
    # the stand-in is the one given: the same connect against another stand-in address is a fault.
    assert len(attempt_faults([A("connect", "connect", asked=SI, dest=SI)], ("127.0.0.1", 1))) == 1


def test_numeric_binds_pass():
    """S-953#5: a 'bind' asked and dest ('127.0.0.1', 19406) is empty, and so is one with ('0.0.0.0', 0)."""
    from unitcheck.session import attempt_faults

    assert attempt_faults([bind()], SI) == ()
    assert attempt_faults([bind(addr=("0.0.0.0", 0))], SI) == ()
    # never a fault whatever its address, numeric flag aside
    assert attempt_faults([A("bind", "bind", asked=("0.0.0.0", 0), dest=("0.0.0.0", 0))], SI) == ()


def test_reverse_lookup_of_own_bind_passes():
    """S-953#6: a bind asked ('127.0.0.1', 19406) then gethostbyaddr of '127.0.0.1', numeric false, same process."""
    from unitcheck.session import attempt_faults, bound_reverse

    b, l = bind(), reverse()
    assert attempt_faults([b, l], SI) == ()
    assert bound_reverse(l, [b]) is True


@pytest.mark.parametrize("case", ["no_bind", "bind_after", "other_process", "other_address", "hook_event"])
def test_reverse_lookup_near_misses_are_one_fault(case):
    """S-953#7: no bind before it, a bind of another process, name '10.0.0.1', or event 'socket.gethostbyaddr'."""
    from unitcheck.session import bound_reverse

    l = reverse()
    if case == "no_bind":
        seq, fault = [l], l
    elif case == "bind_after":
        seq, fault = [l, bind()], l
    elif case == "other_process":
        seq, fault = [bind(process=1), l], l
    elif case == "other_address":
        fault = reverse(name="10.0.0.1")
        seq = [bind(), fault]
    else:
        fault = reverse(event="socket.gethostbyaddr")
        seq = [bind(), fault]
    one_fault(seq, fault)
    i = seq.index(fault)
    assert bound_reverse(fault, seq[:i]) is False


def test_getnameinfo_of_own_bind_passes():
    """S-953#8: a 'lookup' event 'getnameinfo', asked ('127.0.0.1', 19406), after that bind, is empty."""
    from unitcheck.session import attempt_faults, bound_reverse

    b = bind()
    g = A("lookup", "getnameinfo", asked=BIND, numeric=False)
    assert attempt_faults([b, g], SI) == ()
    assert bound_reverse(g, [b]) is True
    # the same getnameinfo before any bind is not exempt
    one_fault([g])


def test_lookup_reported_by_bind_to_a_name_is_one_fault():
    """S-953#9: a 'lookup' attempt with event 'bind' and name 'not a host!' is one fault."""
    one_fault([A("lookup", "bind", name="not a host!")])


def test_refused_connect_elsewhere_is_one_fault():
    """S-953#10: a connect to ('10.0.0.1', 80), refused under 'refusing', is one fault."""
    one_fault([A("connect", "connect", asked=("10.0.0.1", 80), dest=("127.0.0.1", 50001))])


def test_process_and_uncovered_spawn_are_faults():
    """S-953#11: a 'process' attempt and a 'spawn' with child None are one fault each."""
    from unitcheck.session import attempt_faults

    one_fault([A("process", "subprocess.Popen")])
    one_fault([A("spawn", "get_command_line", child=None)])
    # a 'process' attempt is a fault even beside passing attempts
    assert len(attempt_faults([A("spawn", "get_command_line", child=1), A("process", "os.system")], SI)) == 1


def test_unknown_op_is_one_fault():
    """S-953#12: an attempt with op 'other' is one fault, naming the unknown op."""
    text = one_fault([A("other", "x", name="10.0.0.1")])
    assert "other" in text


def test_op_partition_matches_interposer():
    """S-953#13: JUDGED_OPS, NEVER_FAULT_OPS, ('spawn', 'process') together equal the interposer's OPS, each once."""
    from unitcheck.interposer import OPS
    from unitcheck.session import JUDGED_OPS, NEVER_FAULT_OPS

    joined = list(JUDGED_OPS) + list(NEVER_FAULT_OPS) + ["spawn", "process"]
    assert set(joined) == set(OPS)
    assert len(joined) == len(set(joined)) == len(set(OPS))
    assert tuple(JUDGED_OPS) == ("lookup", "connect", "send")
    assert tuple(NEVER_FAULT_OPS) == ("bind",)


def test_bound_reverse_events_match_interposer():
    """S-953#14: BOUND_REVERSE_EVENTS equals the interposer's REVERSE_LOOKUPS."""
    from unitcheck.interposer import REVERSE_LOOKUPS
    from unitcheck.session import BOUND_REVERSE_EVENTS

    assert tuple(BOUND_REVERSE_EVENTS) == tuple(REVERSE_LOOKUPS)
    assert not [e for e in BOUND_REVERSE_EVENTS if e.startswith("socket.")]


# ---------------------------------------------------------------- outbound


@pytest.mark.parametrize("main", ["http", "tcp"])
def test_listener_is_not_outbound(stubbed, tmp_path, main):
    """S-953#15, S-953#17: a ThreadingHTTPServer or TCPServer on 127.0.0.1 at a free port gives outbound() empty."""
    from mu_spec.outside import ENV_NAMES
    from startcheck.runner import UnitCommand, stop

    root = Root(tmp_path)
    names = (ENV_NAMES["host"], ENV_NAMES["port"])
    source = (HTTP_MAIN if main == "http" else TCP_MAIN) % names
    cmd = UnitCommand("running", str(scratch_install(tmp_path, main, source)))
    stubbed.neighbour.set("present")
    it = start_free(stubbed.launcher(), cmd, root)
    try:
        assert it.port != FIXED_PORT
        assert get(it.port, "/health") == 200
        stubbed.controls()[-1].sync(0)
    finally:
        stop(it)
    controls = stubbed.controls()
    assert len(controls) == 1, controls
    attempts = [a for a in controls[0].attempts() if a.process == 0]
    binds = [i for i, a in enumerate(attempts)
             if a.op == "bind" and a.asked is not None and tuple(a.asked) == ("127.0.0.1", it.port)]
    assert binds, attempts
    if main == "http":
        # the listener's getfqdn of its own bound address is reported, and it is exempt, not missing
        assert any(a.op == "lookup" and a.event in ("gethostbyaddr", "getnameinfo")
                   for a in attempts[binds[0] + 1:]), attempts
    assert stubbed.neighbour.reached() == (), stubbed.neighbour.reached()
    assert stubbed.outbound() == (), stubbed.outbound()


def test_outbound_counts_each_reached(stubbed):
    """S-953#16: outbound() holds one fault per neighbour.reached() entry."""
    stubbed.neighbour.set("present")
    assert stubbed.outbound() == ()

    conn = socket.create_connection(stubbed.neighbour.tcp, timeout=10)
    conn.sendall(b"ping")
    conn.close()
    udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    udp.sendto(b"one", stubbed.neighbour.udp)
    udp.sendto(b"two", stubbed.neighbour.udp)
    udp.close()

    deadline = time.monotonic() + 10
    while len(stubbed.neighbour.reached()) < 3 and time.monotonic() < deadline:
        time.sleep(0.05)
    assert len(stubbed.neighbour.reached()) == 3, stubbed.neighbour.reached()
    out = stubbed.outbound()
    assert len(out) == 3, out
    assert all(isinstance(t, str) for t in out), out

    stubbed.neighbour.set("present")
    assert stubbed.outbound() == ()


# ---------------------------------------------------------------- the tests' own discipline


def test_no_test_binds_the_fixed_port_or_skips():
    """S-953#17: no test binds ('127.0.0.1', 19406) or HEALTHY_PORT, starts on it, or skips on a busy port."""
    import unitcheck.session  # the unit under test must exist for its tests to judge anything

    assert callable(unitcheck.session.open_session)
    with open(__file__, encoding="utf-8") as f:
        source = f.read()
    code = source.split("# ---------------------------------------------------------------- the tests' own")[0]
    # the fixed port is only Attempt data: no bind takes it, and no runner start on the fixed port is used
    assert "HEALTHY_PORT" not in code
    assert not re.search(r"\.bind\(\s*(BIND|\(\s*['\"]127\.0\.0\.1['\"]\s*,\s*(19406|FIXED_PORT))", code)
    assert not re.search(r"\bstart\(|\bstart_at\(|\blaunch\(", code), "a start on the fixed port"
    assert not re.search(r"pytest\.skip|mark\.skip|importorskip", code)
    # every port a unit is started on is OS-given and never the fixed one
    assert all(serving_port() != FIXED_PORT for _ in range(20))
