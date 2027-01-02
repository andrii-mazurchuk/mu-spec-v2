"""S-1039 items 23 to 37: launch_args, numeric lookups answered by the interposer, calibrated errors,
reverse lookups and local_lookup. Items marked 'in process' run in the test's own process, the rest
over a fresh child interpreter under install."""

import copy
import os
import socket
import subprocess
import sys

import pytest

import s263_harness as h

LOOKUP_OPS = ("getaddrinfo", "gethostbyname", "gethostbyname_ex", "gethostbyaddr", "getnameinfo")
NUMERIC_FLAGS = socket.NI_NUMERICHOST | socket.NI_NUMERICSERV

RECORD_ALL_LOOKUPS = """
for _n in %r:
    setattr(socket, _n, recorder(_n, getattr(socket, _n)))
""" % (LOOKUP_OPS,)


def _complete_doc() -> dict:
    from unitcheck import interposer

    return {
        "control": ["127.0.0.1", 5],
        "standin": ["127.0.0.1", 6],
        "github_host": h.GITHUB_HOST,
        "neighbour_tcp": ["127.0.0.1", 7],
        "neighbour_udp": ["127.0.0.1", 8],
        "condition": "present",
        "log_path": os.path.normcase(os.path.realpath("lifecycle.jsonl")),
        "mode": "off",
        "k": None,
        "numeric_errors": [[c, "gaierror", 11001, "x"] for c in interposer.NUMERIC_ERROR_CASES],
    }


def _row(rows, case):
    return next(r for r in rows if r[0] == case)


def _cls(e: BaseException):
    for name, c in (("gaierror", socket.gaierror), ("herror", socket.herror), ("OSError", OSError)):
        if isinstance(e, c):
            return name
    return None


# ---- launch_args (in process) ---------------------------------------------------------------


def test_launch_args_tuples_and_process_default():
    """S-1039#23: in process, launch_args of a complete document with control ['127.0.0.1', 5] and no
    'process' gives control ('127.0.0.1', 5) and process 0."""
    from unitcheck import interposer

    args = interposer.launch_args(_complete_doc())
    assert args.control == ("127.0.0.1", 5) and isinstance(args.control, tuple)
    assert args.process == 0
    assert args.standin == ("127.0.0.1", 6) and isinstance(args.standin, tuple)


def test_launch_args_rejects_incomplete_documents():
    """S-1039#24: in process, launch_args raises ValueError for the document less 'condition', less
    'numeric_errors', with standin ['h'], with numeric_errors' rows reversed, and with three rows."""
    from unitcheck import interposer

    base = _complete_doc()
    interposer.launch_args(copy.deepcopy(base))  # the complete document itself is accepted

    bad = []
    d = copy.deepcopy(base); del d["condition"]; bad.append(("less condition", d))
    d = copy.deepcopy(base); del d["numeric_errors"]; bad.append(("less numeric_errors", d))
    d = copy.deepcopy(base); d["standin"] = ["h"]; bad.append(("standin ['h']", d))
    d = copy.deepcopy(base); d["numeric_errors"] = list(reversed(d["numeric_errors"])); bad.append(("reversed", d))
    d = copy.deepcopy(base); d["numeric_errors"] = d["numeric_errors"][:3]; bad.append(("three rows", d))
    for what, doc in bad:
        with pytest.raises(ValueError):
            interposer.launch_args(doc)
            pytest.fail(f"no ValueError for the document {what}")


# ---- numeric lookups under 'hung', every real lookup recorded (child) -------------------------


def _hung(ctrl, log, nb, body, rows=None):
    nb.set("hung")
    rows = rows if rows is not None else h.cal_rows()
    doc = h.document(ctrl.address, log_path=log, condition="hung", nb_tcp=nb.tcp, nb_udp=nb.udp, numeric_errors=rows)
    res = h.run_child(ctrl, doc, body, pre=RECORD_ALL_LOOKUPS)
    return res, rows


def _events(ctrl, event):
    return [a for a in ctrl.attempts() if a.get("event") == event]


def test_numeric_forward_lookups_built(ctrl, log, nb):
    """S-1039#25: under 'hung', all five LOOKUP_OPS recorded: getaddrinfo('10.0.0.1', 80) and
    gethostbyname('::1') are each reported once, op 'lookup', numeric true; the second raises
    CAL['v6_by_name']; no recorder is called."""
    body = """
try:
    RESULT["gai"] = [[x[0], x[1], x[2], x[3], list(x[4])] for x in socket.getaddrinfo("10.0.0.1", 80)]
except Exception as e:
    RESULT["gai"] = err(e)
try:
    socket.gethostbyname("::1")
    RESULT["ghn"] = "ok"
except Exception as e:
    RESULT["ghn"] = err(e)
"""
    res, rows = _hung(ctrl, log, nb, body)
    assert isinstance(res["gai"], list) and res["gai"], res
    assert all(e[4] == ["10.0.0.1", 80] for e in res["gai"])
    att = ctrl.attempts()
    assert len(att) == 2, att
    for event in ("getaddrinfo", "gethostbyname"):
        (a,) = _events(ctrl, event)
        assert a["op"] == "lookup" and a["numeric"] is True
    assert res["ghn"] != "ok"
    h.assert_raised(res["ghn"], _row(rows, "v6_by_name"))
    assert res["calls"] == []


def test_wrong_family_raises_calibrated(ctrl, log, nb):
    """S-1039#26: getaddrinfo('10.0.0.1', 80, AF_INET6) raises CAL['v4_as_v6'], getaddrinfo('::1', 80,
    AF_INET) CAL['v6_as_v4'], under 'hung' with no real lookup called."""
    body = """
for key, host, fam in (("a", "10.0.0.1", socket.AF_INET6), ("b", "::1", socket.AF_INET)):
    try:
        socket.getaddrinfo(host, 80, fam)
        RESULT[key] = "ok"
    except Exception as e:
        RESULT[key] = err(e)
"""
    res, rows = _hung(ctrl, log, nb, body)
    assert res["a"] != "ok" and res["b"] != "ok", res
    h.assert_raised(res["a"], _row(rows, "v4_as_v6"))
    h.assert_raised(res["b"], _row(rows, "v6_as_v4"))
    assert res["calls"] == []


def test_numeric_getnameinfo_built(ctrl, log, nb):
    """S-1039#27: getnameinfo(('10.0.0.1', 80), NI_NUMERICHOST | NI_NUMERICSERV) is reported numeric true,
    under 'hung' with no real lookup called."""
    body = """
RESULT["r"] = list(socket.getnameinfo(("10.0.0.1", 80), socket.NI_NUMERICHOST | socket.NI_NUMERICSERV))
"""
    res, _ = _hung(ctrl, log, nb, body)
    assert res["r"] == ["10.0.0.1", "80"]
    att = ctrl.attempts()
    assert len(att) == 1, att
    assert att[0]["op"] == "lookup" and att[0]["numeric"] is True
    assert res["calls"] == []


def test_gethostbyaddr_numeric_address_answered(ctrl, log, nb):
    """S-1039#28: under 'hung', gethostbyaddr('10.0.0.1') answers ('10.0.0.1', [], ['10.0.0.1']) within 1 s,
    reported once, event 'gethostbyaddr', name '10.0.0.1', asked null, numeric false; no real lookup."""
    body = """
t0 = time.monotonic()
r = socket.gethostbyaddr("10.0.0.1")
RESULT["dt"] = time.monotonic() - t0
RESULT["r"] = [r[0], list(r[1]), list(r[2])]
"""
    res, _ = _hung(ctrl, log, nb, body)
    assert res["r"] == ["10.0.0.1", [], ["10.0.0.1"]]
    assert res["dt"] < 1.0
    att = ctrl.attempts()
    assert len(att) == 1, att
    a = att[0]
    assert (a["op"], a["event"], a["name"], a["asked"], a["numeric"]) == ("lookup", "gethostbyaddr", "10.0.0.1", None, False)
    assert res["calls"] == []


def test_getnameinfo_without_flags_answered(ctrl, log, nb):
    """S-1039#29: under 'hung', getnameinfo(('10.0.0.1', 80), 0) answers ('10.0.0.1', '80'), reported once,
    event 'getnameinfo', name null, asked ('10.0.0.1', 80), numeric false; no real lookup."""
    body = """
RESULT["r"] = list(socket.getnameinfo(("10.0.0.1", 80), 0))
"""
    res, _ = _hung(ctrl, log, nb, body)
    assert res["r"] == ["10.0.0.1", "80"]
    att = ctrl.attempts()
    assert len(att) == 1, att
    a = att[0]
    assert (a["op"], a["event"], a["name"], a["asked"], a["numeric"]) == ("lookup", "getnameinfo", None, ["10.0.0.1", 80], False)
    assert res["calls"] == []


def test_name_lookups_answer_at_once_under_hung(ctrl, log, nb):
    """S-1039#30: under 'hung', gethostbyname_ex, gethostbyaddr and getnameinfo (port 80) of 'x.invalid'
    each answer within 1 s, each reported once; no real lookup is called."""
    body = """
OUT = {}
for op, call in (("gethostbyname_ex", lambda: socket.gethostbyname_ex("x.invalid")),
                 ("gethostbyaddr", lambda: socket.gethostbyaddr("x.invalid")),
                 ("getnameinfo", lambda: socket.getnameinfo(("x.invalid", 80), 0))):
    t0 = time.monotonic()
    try:
        call()
        OUT[op] = ["ok", time.monotonic() - t0]
    except Exception as e:
        OUT[op] = ["err", err(e)]
RESULT["out"] = OUT
"""
    res, _ = _hung(ctrl, log, nb, body)
    for op in ("gethostbyname_ex", "gethostbyaddr", "getnameinfo"):
        status, dt = res["out"][op]
        assert status == "ok", (op, res["out"][op])
        assert dt < 1.0, (op, dt)
        assert len(_events(ctrl, op)) == 1, (op, ctrl.attempts())
    assert res["calls"] == []


def test_injected_error_comes_from_launch_document(ctrl, log, nb):
    """S-1039#31: with numeric_errors' 'v4_as_v6' row ['v4_as_v6', 'gaierror', INJECTED_ERRNO, 'x'], the
    rest CAL's: getaddrinfo('10.0.0.1', 80, AF_INET6) raises socket.gaierror, errno 424242, text 'x'."""
    from unitcheck import interposer

    rows = [r if r[0] != "v4_as_v6" else ["v4_as_v6", "gaierror", interposer.INJECTED_ERRNO, "x"] for r in h.cal_rows()]
    body = """
try:
    socket.getaddrinfo("10.0.0.1", 80, socket.AF_INET6)
    RESULT["r"] = "ok"
except Exception as e:
    RESULT["r"] = err(e)
"""
    doc = h.document(ctrl.address, log_path=log, nb_tcp=nb.tcp, nb_udp=nb.udp, numeric_errors=rows)
    res = h.run_child(ctrl, doc, body)
    assert res["r"] != "ok"
    assert res["r"]["type"] == "gaierror"
    assert res["r"]["errno"] == 424242
    assert res["r"]["strerror"] == "x"


# ---- built answers and calibration (in process unless stated) -------------------------------


def test_built_forward_raises_as_real_call():
    """S-1039#32: in process, per NUMERIC_ERROR_CASES member, built_forward of its CALIBRATION call raises
    the class and errno of the real call made the same way."""
    from unitcheck import interposer

    for case in interposer.NUMERIC_ERROR_CASES:
        op, literal, family = interposer.CALIBRATION[case]
        args = (literal, None, family, 0, 0, socket.AI_NUMERICHOST) if op == "getaddrinfo" else (literal,)
        try:
            getattr(socket, op)(*args)
        except Exception as e:
            real = e
        else:
            pytest.skip(f"this host's {op}{args!r} answers; the preflight halts on such a host")
        with pytest.raises(Exception) as built:
            interposer.built_forward(op, *args)
        assert _cls(built.value) == _cls(real), (case, built.value, real)
        assert type(built.value) is {"gaierror": socket.gaierror, "herror": socket.herror}.get(_cls(real), type(built.value))
        assert built.value.errno == real.errno, (case, built.value, real)


def test_calibrate_cached_once_per_process():
    """S-1039#33: in a fresh process with the system's three FORWARD_LOOKUPS counted, calibrate() twice
    makes 4 system calls in all."""
    program = f"""
import sys, socket
sys.path.insert(0, {h.REPO!r})
N = [0]
def counted(real):
    def f(*a, **kw):
        N[0] += 1
        return real(*a, **kw)
    return f
for n in ("getaddrinfo", "gethostbyname", "gethostbyname_ex"):
    setattr(socket, n, counted(getattr(socket, n)))
import unitcheck.interposer as I
first = I.calibrate()
second = I.calibrate()
assert first == second
print("COUNT", N[0])
"""
    out = subprocess.run([sys.executable, "-c", program], capture_output=True, text=True, cwd=h.REPO, timeout=60)
    assert out.returncode == 0, out.stderr
    counts = [line for line in out.stdout.splitlines() if line.startswith("COUNT ")]
    assert counts == ["COUNT 4"], out.stdout


def test_built_forward_ipv4_stream():
    """S-1039#34: in process, built_forward('getaddrinfo', '10.0.0.1', 80, 0, SOCK_STREAM) is
    [(AF_INET, SOCK_STREAM, p, '', ('10.0.0.1', 80))], p 0 on win32 else IPPROTO_TCP, and equals the real
    getaddrinfo('10.0.0.1', 80, 0, SOCK_STREAM, 0, AI_NUMERICHOST)."""
    from unitcheck import interposer

    p = 0 if sys.platform == "win32" else socket.IPPROTO_TCP
    built = interposer.built_forward("getaddrinfo", "10.0.0.1", 80, 0, socket.SOCK_STREAM)
    assert list(built) == [(socket.AF_INET, socket.SOCK_STREAM, p, "", ("10.0.0.1", 80))]
    real = socket.getaddrinfo("10.0.0.1", 80, 0, socket.SOCK_STREAM, 0, socket.AI_NUMERICHOST)
    assert list(built) == list(real)


def test_built_forward_ipv6_scope():
    """S-1039#35: built_forward('getaddrinfo', 'fe80::1%3', None, AF_INET6, SOCK_DGRAM)[0][4] ==
    ('fe80::1', 0, 0, 3)."""
    from unitcheck import interposer

    built = interposer.built_forward("getaddrinfo", "fe80::1%3", None, socket.AF_INET6, socket.SOCK_DGRAM)
    assert tuple(built[0][4]) == ("fe80::1", 0, 0, 3)
    assert built[0][0] == socket.AF_INET6 and built[0][1] == socket.SOCK_DGRAM


def test_built_reverse_numeric():
    """S-1039#36: built_reverse(('::1', 80, 0, 0), NI_NUMERICHOST | NI_NUMERICSERV) == ('::1', '80'), equal to
    the real getnameinfo's."""
    from unitcheck import interposer

    built = interposer.built_reverse(("::1", 80, 0, 0), NUMERIC_FLAGS)
    assert tuple(built) == ("::1", "80")
    assert tuple(built) == tuple(socket.getnameinfo(("::1", 80, 0, 0), NUMERIC_FLAGS))


def test_local_lookup_reverse_never_numeric():
    """S-1039#37: local_lookup of '127.0.0.1' is False for 'gethostbyaddr', True for 'getaddrinfo'."""
    from unitcheck import interposer

    assert interposer.local_lookup("gethostbyaddr", "127.0.0.1") is False
    assert interposer.local_lookup("getaddrinfo", "127.0.0.1") is True
