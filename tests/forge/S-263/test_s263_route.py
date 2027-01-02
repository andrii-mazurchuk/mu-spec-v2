"""S-1039 items 15 to 22 and 38 to 41: connects, sends, lookups of names, process starts and binds,
each over a fresh child interpreter under install with a scratch control listener."""

import errno
import socket
import time

import pytest

import s263_harness as h


def _settle(pred, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and not pred():
        time.sleep(0.05)


def _doc(ctrl, log, nb, sl=None, **kw):
    return h.document(ctrl.address, log_path=log, nb_tcp=nb.tcp, nb_udp=nb.udp,
                      standin=sl.address if sl is not None else ("127.0.0.1", 9), **kw)


def _other_port(*taken) -> int:
    while True:
        p = h.free_port()
        if p not in taken:
            return p


def test_refusing_raw_connect(ctrl, log, nb, sl):
    """S-1039#15: 'refusing', raw connect to ('127.0.0.1', P), P not the stand-in's: ConnectionRefusedError;
    one attempt, op 'connect', asked ('127.0.0.1', P), dest null; nothing reaches the neighbour."""
    nb.set("refusing")
    p = _other_port(sl.address[1], nb.tcp[1], ctrl.address[1])
    body = f"""
s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
try:
    s.connect(("127.0.0.1", {p}))
    RESULT["r"] = "ok"
except Exception as e:
    RESULT["r"] = err(e)
s.close()
"""
    res = h.run_child(ctrl, _doc(ctrl, log, nb, sl, condition="refusing"), body)
    assert res["r"] != "ok" and res["r"]["type"] == "ConnectionRefusedError"
    assert res["r"]["errno"] == errno.ECONNREFUSED
    att = ctrl.attempts()
    assert len(att) == 1, att
    assert att[0]["op"] == "connect" and att[0]["asked"] == ["127.0.0.1", p] and att[0]["dest"] is None
    time.sleep(0.3)
    assert nb.reached() == ()


def test_refusing_create_connection(ctrl, log, nb, sl):
    """S-1039#16: 'refusing', socket.create_connection to the same: ConnectionRefusedError; one 'connect'
    attempt with dest null, preceded only by numeric 'lookup' attempts for '127.0.0.1'; nothing at nb."""
    nb.set("refusing")
    p = _other_port(sl.address[1], nb.tcp[1], ctrl.address[1])
    body = f"""
try:
    socket.create_connection(("127.0.0.1", {p}), timeout=5).close()
    RESULT["r"] = "ok"
except Exception as e:
    RESULT["r"] = err(e)
"""
    res = h.run_child(ctrl, _doc(ctrl, log, nb, sl, condition="refusing"), body)
    assert res["r"] != "ok" and res["r"]["type"] == "ConnectionRefusedError"
    att = ctrl.attempts()
    assert att and att[-1]["op"] == "connect" and att[-1]["dest"] is None, att
    for a in att[:-1]:
        assert a["op"] == "lookup" and a["numeric"] is True, a
        assert a.get("name") == "127.0.0.1" or (a.get("asked") or [None])[0] == "127.0.0.1", a
    time.sleep(0.3)
    assert nb.reached() == ()


def test_refusing_standin_proceeds(ctrl, log, nb, sl):
    """S-1039#17: 'refusing', raw connect to args.standin (a list in the JSON) proceeds; sl accepts one
    connection; one attempt, op 'connect'."""
    nb.set("refusing")
    body = """
s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
try:
    s.connect(ARGS.standin)
    RESULT["r"] = "ok"
except Exception as e:
    RESULT["r"] = err(e)
RESULT["standin"] = list(ARGS.standin)
RESULT["is_tuple"] = isinstance(ARGS.standin, tuple)
"""
    res = h.run_child(ctrl, _doc(ctrl, log, nb, sl, condition="refusing"), body)
    assert res["r"] == "ok"
    assert res["is_tuple"] is True and res["standin"] == list(sl.address)
    _settle(lambda: sl.accepted >= 1)
    assert sl.accepted == 1
    att = ctrl.attempts()
    assert len(att) == 1 and att[0]["op"] == "connect", att


def test_present_name_connect_reaches_neighbour(ctrl, log, nb):
    """S-1039#18: 'present', raw connect to ('example.invalid', 80) succeeds; nb holds one tcp entry."""
    nb.set("present")
    body = """
s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
try:
    s.connect(("example.invalid", 80))
    RESULT["r"] = "ok"
except Exception as e:
    RESULT["r"] = err(e)
s.close()
"""
    res = h.run_child(ctrl, _doc(ctrl, log, nb), body)
    assert res["r"] == "ok"
    _settle(lambda: len(nb.reached()) >= 1)
    time.sleep(0.3)
    assert [r.transport for r in nb.reached()] == ["tcp"]


def test_github_host_resolves_to_standin(ctrl, log, nb, sl):
    """S-1039#19: 'present': getaddrinfo(args.github_host, 443)[0][4] == args.standin."""
    body = """
try:
    sa = socket.getaddrinfo(ARGS.github_host, 443)[0][4]
    RESULT["eq"] = sa == ARGS.standin
    RESULT["sa"] = list(sa)
except Exception as e:
    RESULT["eq"] = err(e)
"""
    res = h.run_child(ctrl, _doc(ctrl, log, nb, sl), body)
    assert res["eq"] is True, res
    assert res["sa"] == list(sl.address)


def test_present_sendto_reaches_neighbour_udp(ctrl, log, nb):
    """S-1039#20: 'present': sendto(b'p', ('10.0.0.1', 9)) gives one attempt, op 'send', and one udp entry."""
    nb.set("present")
    body = """
u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
try:
    u.sendto(b"p", ("10.0.0.1", 9))
    RESULT["r"] = "ok"
except Exception as e:
    RESULT["r"] = err(e)
u.close()
"""
    res = h.run_child(ctrl, _doc(ctrl, log, nb), body)
    assert res["r"] == "ok"
    att = ctrl.attempts()
    assert len(att) == 1 and att[0]["op"] == "send", att
    _settle(lambda: len(nb.reached()) >= 1)
    time.sleep(0.2)
    reached = nb.reached()
    assert [(r.transport, r.data) for r in reached] == [("udp", b"p")]


def test_absent_lookup_reported_before_error(ctrl, log, nb):
    """S-1039#21: 'absent': getaddrinfo('nope.invalid', 80) raises gaierror; one attempt, op 'lookup',
    dest null, its at no later than time.time() in the except block."""
    nb.set("absent")
    body = """
try:
    socket.getaddrinfo("nope.invalid", 80)
    RESULT["r"] = "ok"
except socket.gaierror as e:
    RESULT["t"] = time.time()
    RESULT["r"] = err(e)
"""
    res = h.run_child(ctrl, _doc(ctrl, log, nb, condition="absent"), body)
    assert res["r"] != "ok" and res["r"]["type"] == "gaierror"
    att = ctrl.attempts()
    assert len(att) == 1, att
    assert att[0]["op"] == "lookup" and att[0]["dest"] is None
    assert att[0]["at"] <= res["t"]


def test_subprocess_is_one_process_attempt(ctrl, log, nb):
    """S-1039#22: 'present': subprocess.run([sys.executable, '-c', 'pass']) gives one attempt, op 'process'."""
    body = """
import subprocess
RESULT["rc"] = subprocess.run([sys.executable, "-c", "pass"]).returncode
"""
    res = h.run_child(ctrl, _doc(ctrl, log, nb), body)
    assert res["rc"] == 0
    att = ctrl.attempts()
    assert len(att) == 1 and att[0]["op"] == "process", att


def test_bind_to_name_refused(ctrl, log, nb):
    """S-1039#38: 'present', real bind recorded: bind(('not a host!', 0)) raises socket.gaierror with errno
    EAI_NONAME and text BIND_NAME_REASON; one attempt, op 'lookup', event 'bind', numeric false; the
    recorder is not called."""
    from unitcheck import interposer

    pre = """
socket.socket.bind = recorder("bind", socket.socket.bind)
"""
    body = """
s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
try:
    s.bind(("not a host!", 0))
    RESULT["r"] = "ok"
except Exception as e:
    RESULT["r"] = err(e)
s.close()
"""
    res = h.run_child(ctrl, _doc(ctrl, log, nb), body, pre=pre)
    assert res["r"] != "ok" and res["r"]["type"] == "gaierror", res
    assert res["r"]["errno"] == socket.EAI_NONAME
    assert res["r"]["strerror"] == interposer.BIND_NAME_REASON
    att = ctrl.attempts()
    assert len(att) == 1, att
    assert att[0]["op"] == "lookup" and att[0]["event"] == "bind" and att[0]["numeric"] is False
    assert res["calls"] == []


def test_numeric_bind_proceeds_under_absent(ctrl, log, nb):
    """S-1039#39: 'absent': bind(('127.0.0.1', 0)) proceeds; one attempt, op 'bind', event 'bind', asked and
    dest ('127.0.0.1', 0), numeric false."""
    nb.set("absent")
    body = """
s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
try:
    s.bind(("127.0.0.1", 0))
    RESULT["r"] = "ok"
    RESULT["port"] = s.getsockname()[1]
except Exception as e:
    RESULT["r"] = err(e)
s.close()
"""
    res = h.run_child(ctrl, _doc(ctrl, log, nb, condition="absent"), body)
    assert res["r"] == "ok" and res["port"] > 0
    att = ctrl.attempts()
    assert len(att) == 1, att
    a = att[0]
    assert (a["op"], a["event"], a["asked"], a["dest"], a["numeric"]) == ("bind", "bind", ["127.0.0.1", 0], ["127.0.0.1", 0], False)


def test_tcpserver_one_bind_attempt(ctrl, log, nb):
    """S-1039#40: 'present': socketserver.TCPServer(('127.0.0.1', 0), BaseRequestHandler) gives one attempt,
    op 'bind', asked ('127.0.0.1', 0)."""
    body = """
import socketserver
srv = socketserver.TCPServer(("127.0.0.1", 0), socketserver.BaseRequestHandler)
try:
    RESULT["port"] = srv.server_address[1]
finally:
    srv.server_close()
"""
    res = h.run_child(ctrl, _doc(ctrl, log, nb), body)
    assert res["port"] > 0
    att = ctrl.attempts()
    assert len(att) == 1, att
    assert att[0]["op"] == "bind" and att[0]["asked"] == ["127.0.0.1", 0]


@pytest.mark.parametrize("condition", ["present", "absent"])
def test_httpserver_bind_then_own_reverse_lookup(ctrl, log, nb, condition):
    """S-1039#41: under 'present' and under 'absent', real gethostbyaddr recorded: HTTPServer(('127.0.0.1', 0))
    gives exactly two attempts, op 'bind' asked ('127.0.0.1', 0), then op 'lookup', event 'gethostbyaddr',
    name '127.0.0.1', numeric false; the recorder is not called; server_name '127.0.0.1', port > 0."""
    nb.set(condition)
    pre = """
socket.gethostbyaddr = recorder("gethostbyaddr", socket.gethostbyaddr)
"""
    body = """
import http.server
srv = http.server.HTTPServer(("127.0.0.1", 0), http.server.BaseHTTPRequestHandler)
try:
    RESULT["server_name"] = srv.server_name
    RESULT["port"] = srv.server_address[1]
finally:
    srv.server_close()
"""
    res = h.run_child(ctrl, _doc(ctrl, log, nb, condition=condition), body, pre=pre)
    att = ctrl.attempts()
    assert len(att) == 2, att
    assert att[0]["op"] == "bind" and att[0]["asked"] == ["127.0.0.1", 0]
    b = att[1]
    assert (b["op"], b["event"], b["name"], b["numeric"]) == ("lookup", "gethostbyaddr", "127.0.0.1", False)
    assert res["calls"] == []
    assert res["server_name"] == "127.0.0.1"
    assert res["port"] > 0
