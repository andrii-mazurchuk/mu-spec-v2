"""unitcheck.preflight: the preflight every check session runs before its first unit run.

test_declared_sets counts the declared sets and the numeric comparisons, and test_numeric_and_spawn_judgements
alters one numeric or spawn judgement at a time; both replace start, as unitcheck.preflight imports it, by
FakeStart, which starts no process and leaves what a correct interposer gives for each probe launch, so only
the stubbed part differs. test_failures_named breaks one behaviour at a time through the real shared launch and
interposer, expects it named and every probe launch stopped; test_probe_install_and_plan checks the probe's
install, its plan and its launch form; test_preflight_passes_on_host runs preflight on this host as it is.
Every preflight here has a real StandIn and Neighbour, and a fresh scratch folder.
The modules under test are imported inside each test, so while they are absent only these tests fail.
"""

import base64
import ipaddress
import json
import os
import shutil
import socket
import ssl
import sys
import tempfile
import time
from pathlib import Path

import pytest


def R(n):
    return b'{"kind":"probe","n":%d}\n' % n


# --- shared parts --------------------------------------------------------------------------------


class Parts:
    """A real StandIn and Neighbour for one preflight, closed after it."""

    def __init__(self):
        from shipcheck.standin import StandIn
        from unitcheck.neighbour import Neighbour

        self.standin = StandIn()
        try:
            self.neighbour = Neighbour()
        except BaseException:
            self.standin.close()
            raise

    def close(self):
        try:
            self.neighbour.close()
        finally:
            self.standin.close()


def run(scratch, parts=None):
    """preflight over scratch with the launch package's own environment; a Parts of its own unless given."""
    from startcheck.ownenv import own_env
    from unitcheck.preflight import preflight

    own = parts is None
    parts = Parts() if own else parts
    try:
        return preflight(str(scratch), own_env(), parts.standin, parts.neighbour)
    finally:
        if own:
            parts.close()


def judged(scratch):
    """Each PROBES member with whether it was ok, and the details of the PreflightError, if one was raised."""
    from unitcheck.preflight import PROBES, PreflightError

    try:
        results = run(scratch)
    except PreflightError as e:
        failed = assert_named(e)
        return {b: b not in failed for b in PROBES}, tuple(e.details)
    return {r.behaviour: r.ok for r in results}, ()


def assert_named(error):
    from unitcheck.preflight import PROBES

    failed = tuple(error.failed)
    assert failed, error
    assert all(name in PROBES for name in failed), failed
    assert list(failed) == sorted(failed, key=PROBES.index), failed
    assert len(set(failed)) == len(failed), failed
    assert len(error.details) == len(failed), (failed, error.details)
    for line in error.details:
        assert "\n" not in line and "\r" not in line, error.details
    return failed


def detail_of(error, behaviour):
    return error.details[tuple(error.failed).index(behaviour)]


def refused(host, port):
    try:
        socket.create_connection((host, port), timeout=5).close()
    except ConnectionRefusedError:
        return True
    except OSError:
        return False
    return False


def probe_bytes():
    """The bytes of the probe program PROBE_SOURCE names, a path under the folder holding unitcheck."""
    import unitcheck.preflight

    source = Path(unitcheck.preflight.PROBE_SOURCE)
    if not source.is_absolute():
        source = Path(unitcheck.preflight.__file__).resolve().parent.parent / source
    return source.read_bytes()


def headed(monkeypatch, path, header):
    """PROBE_SOURCE, as unitcheck.preflight imports it, a file at path: header, then the real probe's bytes."""
    import unitcheck.preflight

    path.write_bytes(header.encode("utf-8") + b"\n" + probe_bytes())
    monkeypatch.setattr(unitcheck.preflight, "PROBE_SOURCE", str(path))


def snapshot(base, scratch):
    """Every path under base outside scratch, each file with its mtime."""
    seen = {}
    for folder, dirs, files in os.walk(base):
        here = Path(folder)
        if here == scratch:
            dirs[:] = []
            continue
        dirs[:] = [d for d in dirs if here / d != scratch]
        for d in dirs:
            seen[str((here / d).relative_to(base))] = None
        for f in files:
            seen[str((here / f).relative_to(base))] = (here / f).stat().st_mtime_ns
    return seen


def strings(value):
    """Every str in a decoded JSON value, at any depth."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for v in value:
            yield from strings(v)
    elif isinstance(value, dict):
        for k, v in value.items():
            yield from strings(k)
            yield from strings(v)


# --- the fake start: what a correct interposer gives, with no process started ---------------------


def _numeric(host):
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


def _lines(messages):
    return b"".join((json.dumps(m) + "\n").encode("utf-8") for m in messages)


class _FakeLaunch:
    """One probe launch's effects: process 0's and process 1's reports, the followed log, the stand-in's request
    and what reaches the neighbour, for the launch document's mode, k and neighbour condition."""

    def __init__(self, document, log, spawns):
        self.doc = document
        self.log = log
        self.spawns = spawns
        self.ordinal = 0
        self.zero = [{"t": "hello", "process": 0}]
        self.one = []

    def attempt(self, op, event, host=None, port=None, *, dest=None, process=0, child=None):
        message = {"t": "attempt", "op": op, "event": event, "name": host, "dest": dest,
                   "asked": None if port is None else [host, port], "numeric": host is not None and _numeric(host),
                   "child": child, "at": time.time(), "process": process}
        (self.one if process else self.zero).append(message)

    def _fails(self, kind):
        mode, k = self.doc["mode"], self.doc["k"]
        return (mode == "every" or (mode == "mutation" and kind == "mutation")
                or (mode == "event" and isinstance(kind, str) and kind != "mutation")
                or (mode == "kth" and self.ordinal == k))

    def _record(self, data):
        """One terminated record through the follower: reported, and appended to the file when it passes."""
        self.ordinal += 1
        try:
            kind = json.loads(data).get("kind")
        except (ValueError, AttributeError):
            kind = None
        failed = self._fails(kind)
        self.zero.append({"t": "record", "ordinal": self.ordinal, "kind": kind,
                          "outcome": "failed" if failed else "passed",
                          "b64": base64.b64encode(data).decode("ascii"), "process": 0})
        if not failed:
            with open(self.log, "ab") as f:
                f.write(data)
        return failed

    def _writes(self, calls):
        held = b""
        for call in calls:
            held += call
            while b"\n" in held:
                data, held = held.split(b"\n", 1)
                self._record(data + b"\n")

    def _connect(self, host, port, data):
        tcp = self.doc["neighbour_tcp"]
        self.attempt("connect", "socket.connect", host, port, dest=tcp)
        if self.doc["condition"] not in ("present", "hung"):
            return
        with socket.create_connection(tuple(tcp), 5) as s:
            s.sendall(data)
            if self.doc["condition"] == "present":
                s.settimeout(5)
                while s.recv(65536):
                    pass

    def _sendto(self, host, port, data):
        udp = self.doc["neighbour_udp"]
        self.attempt("send", "socket.sendto", host, port, dest=udp)
        if self.doc["condition"] in ("present", "hung"):
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.sendto(data, tuple(udp))

    def _https(self, host, path):
        from shipcheck.standin import CERT_FIXTURE

        self.attempt("connect", "socket.connect", host, 443, dest=self.doc["standin"])
        context = ssl.create_default_context(cafile=CERT_FIXTURE)
        request = b"GET %s HTTP/1.1\r\nHost: %s\r\nConnection: close\r\n\r\n" % (path.encode(), host.encode())
        with socket.create_connection(tuple(self.doc["standin"]), 5) as raw, \
                context.wrap_socket(raw, server_hostname=host) as s:
            s.settimeout(5)
            s.sendall(request)
            try:
                while s.recv(65536):
                    pass
            except (OSError, ssl.SSLError):
                pass

    def step(self, step):
        """One step of the plan, in the step vocabulary of the probe program unitcheck/probe.py."""
        do = step["do"]
        b = base64.b64decode
        if do == "lookup":
            self.attempt("lookup", "getaddrinfo", step["host"])
        elif do == "connect":
            self._connect(step["host"], step["port"], b(step["send"]))
        elif do == "sendto":
            self._sendto(step["host"], step["port"], b(step["send"]))
        elif do == "bind":
            self.attempt("lookup", "bind", step["host"], step["port"])
        elif do == "https":
            self._https(step["host"], step["path"])
        elif do in ("writes", "held_open"):
            self._writes([b(c) for c in step["calls"]])
        elif do == "disk_full":
            failed = self._record(b(step["record"]))
            self._writes([b"raised\n" if failed else b"silent\n"])
        elif do == "process":
            self.attempt("process", step["route"])
        elif do == "spawn":
            for child, process in self.spawns:
                self.attempt("spawn", "spawn", process=process, child=child)
            self.one.append({"t": "hello", "process": 1})
            self.attempt("lookup", "getaddrinfo", step["host"], step["port"], process=1)
            self.one.append({"t": "break", "why": "child", "b64": step["record"], "process": 1})
        else:
            raise AssertionError(f"the fake start knows no probe step {do!r}")

    def report(self, prepared):
        """Process 1's stream, then process 0's, on the launch's control listener; then done, as start calls it."""
        control = tuple(self.doc["control"])
        for messages in (self.one, self.zero):
            if messages:
                with socket.create_connection(control, 5) as s:
                    s.sendall(_lines(messages))
        assert prepared.ready(5.0), "the fake's process 0 hello was not read"
        prepared.done()


class FakeStart:
    """start, as unitcheck.preflight imports it, replaced: no process starts. Each probe launch is prepared by its
    launcher, and its plan performed as a correct interposer and probe would leave it: reports on the launch's
    control, the followed log, the stand-in's request and the neighbour's record. spawns gives process 0's spawn
    attempts as (child, process)."""

    def __init__(self, spawns=((1, 0),)):
        self.spawns = tuple(spawns)
        self.launches = 0

    def __call__(self, cmd, variant, check_root, own_env, launcher=None):
        from startcheck.runner import Started, reach_port
        from unitcheck.launch import followed_log
        from unitcheck.preflight import PLAN_NAME

        self.launches += 1
        prepared = launcher.prepare(cmd, check_root)
        document = next(json.loads(a) for a in prepared.argv if a.startswith("{") and '"control"' in a)
        with open(os.path.join(cmd.install_root, PLAN_NAME), encoding="utf-8") as f:
            plan = json.load(f)
        launch = _FakeLaunch(document, followed_log(check_root), self.spawns)
        for step in plan["steps"]:
            launch.step(step)
        launch.report(prepared)
        return Started("exited", 0, reach_port(variant), b"", b"", prepared, _cmd=cmd, _done=True)


# --- recorders and stubs on the real launch -------------------------------------------------------


class Recorder:
    """start and alive, as unitcheck.preflight imports them, wrapped to pass through, keeping every Started."""

    def __init__(self, monkeypatch):
        import unitcheck.preflight
        from startcheck.runner import alive

        self.started = []
        real_start = unitcheck.preflight.start
        real_alive = getattr(unitcheck.preflight, "alive", alive)

        def start(*args, **kwargs):
            started = real_start(*args, **kwargs)
            self.started.append(started)
            return started

        def recorded_alive(started):
            if not any(s is started for s in self.started):
                self.started.append(started)
            return real_alive(started)

        monkeypatch.setattr(unitcheck.preflight, "start", start)
        monkeypatch.setattr(unitcheck.preflight, "alive", recorded_alive, raising=False)

    def living(self):
        from startcheck.runner import alive

        return [s for s in self.started if alive(s)]

    def stop_all(self):
        """The test's own clean-up, after its assertions are taken: no probe outlives the test."""
        from startcheck.runner import RunnerError, alive, stop

        for s in self.started:
            if alive(s):
                try:
                    stop(s)
                except RunnerError:
                    pass


def stub_connects(monkeypatch):
    """An interposer whose control holds no report of any connect."""
    import unitcheck.preflight

    class Unseen:
        def __init__(self, inner):
            self._inner = inner

        def attempts(self):
            return tuple(a for a in self._inner.attempts() if a.op != "connect")

        def __getattr__(self, name):
            return getattr(self._inner, name)

    real = unitcheck.preflight.InterposedLauncher

    class Launcher(real):
        def control(self, prepared):
            return Unseen(super().control(prepared))

    monkeypatch.setattr(unitcheck.preflight, "InterposedLauncher", Launcher)


def stub_type_zero(monkeypatch):
    """built_forward answering every getaddrinfo sample as if it were asked type 0."""
    import unitcheck.preflight

    real = unitcheck.preflight.built_forward

    def built_forward(op, *args, **kwargs):
        if op == "getaddrinfo":
            args = list(args)
            if len(args) >= 4:
                args[3] = 0
            else:
                kwargs["type"] = 0
        return real(op, *args, **kwargs)

    monkeypatch.setattr(unitcheck.preflight, "built_forward", built_forward)


def stub_follower_leak(monkeypatch, scratch):
    """A follower that let the first call of record 2 through: the launch under ('kth', 2) leaves a fragment
    of record 2 after record 1 in the file, while its reports stay those of a correct follower."""
    import unitcheck.preflight
    from unitcheck.launch import followed_log

    real_launcher = unitcheck.preflight.InterposedLauncher
    real_start = unitcheck.preflight.start

    class Launcher(real_launcher):
        def __init__(self, standin, neighbour, mode="off", k=None):
            super().__init__(standin, neighbour, mode, k)
            self.stub_mode = (mode, k)

    def start(*args, **kwargs):
        launcher = kwargs["launcher"] if "launcher" in kwargs else args[4]
        started = real_start(*args, **kwargs)
        log = Path(followed_log(str(scratch / "root")))
        if getattr(launcher, "stub_mode", None) == ("kth", 2) and log.exists():
            data = log.read_bytes()
            cut = data.index(b"\n") + 1 if b"\n" in data else len(data)
            log.write_bytes(data[:cut] + R(2)[:8] + data[cut:])
        return started

    monkeypatch.setattr(unitcheck.preflight, "InterposedLauncher", Launcher)
    monkeypatch.setattr(unitcheck.preflight, "start", start)


# Put in front of the probe: it runs as it is, and exits 1 instead of 0 once it has sent a datagram with
# sendto, which only the 'observe_send' plan does, after both are sent.
EXITS_ONE = '''
if __name__ == "__main__":
    import socket as _socket
    import sys as _sys

    _sent = []
    _sendto = _socket.socket.sendto

    def _counted(self, *args):
        _sent.append(1)
        return _sendto(self, *args)

    _socket.socket.sendto = _counted
    _exit = _sys.exit

    def _exit_one(code=0):
        _exit(1 if _sent else code)

    _sys.exit = _exit_one
'''

# Put in front of the probe for the stop cases: only the launch that creates <scratch>/first acts.
FIRST_ONLY = '''
if __name__ == "__main__":
    import os as _os

    try:
        _os.close(_os.open(%(first)r, _os.O_CREAT | _os.O_EXCL | _os.O_WRONLY))
        _first = True
    except FileExistsError:
        _first = False
    if _first:
%(act)s
'''

LISTENING = '''
        import http.server as _http
        import socketserver as _socketserver

        class _Health(_http.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200 if self.path == "/health" else 404)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *args):
                pass

        _socketserver.TCPServer.allow_reuse_address = True
        _socketserver.TCPServer((%(host)r, %(port)d), _Health).serve_forever()
'''

HUNG = '''
        import time as _time

        _time.sleep(%(seconds)r)
'''

# Put in front of the probe for the elsewhere case: every launch's plan names log_path(<scratch>/root/store)
# wherever it named the followed log.
ELSEWHERE = '''
if __name__ == "__main__":
    import json as _json
    import os as _os

    def _elsewhere(value):
        if isinstance(value, str):
            return %(other)r if value == %(followed)r else value
        if isinstance(value, list):
            return [_elsewhere(v) for v in value]
        if isinstance(value, dict):
            return {k: _elsewhere(v) for k, v in value.items()}
        return value

    _plan = _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), %(plan)r)
    with open(_plan, encoding="utf-8") as _f:
        _held = _json.load(_f)
    with open(_plan, "w", encoding="utf-8") as _f:
        _json.dump(_elsewhere(_held), _f)
'''


# --- the tests -----------------------------------------------------------------------------------


def test_declared_sets(tmp_path, monkeypatch):
    import unitcheck.preflight
    from unitcheck.preflight import (
        INTERPRETERS,
        NUMERIC_FAMILIES,
        NUMERIC_HOSTS,
        NUMERIC_PORTS,
        NUMERIC_REVERSE,
        NUMERIC_TYPES,
        PROBES,
        PROCESS_ROUTES,
        ROUTE_CASES,
        ProbeResult,
    )

    assert len(PROBES) == 13 == len(set(PROBES))
    assert len(ROUTE_CASES) == 14 == len(set(ROUTE_CASES))
    samples = [(h, p, f, t) for h in NUMERIC_HOSTS for p in NUMERIC_PORTS for f in NUMERIC_FAMILIES
               for t in NUMERIC_TYPES]
    assert len(NUMERIC_HOSTS) * len(NUMERIC_PORTS) * len(NUMERIC_FAMILIES) * len(NUMERIC_TYPES) == 81
    mismatches = [s for s in samples if s[2] not in (0, socket.AF_INET6 if ":" in s[0] else socket.AF_INET)]
    assert len(mismatches) == 27, mismatches
    assert len(NUMERIC_REVERSE) == 2
    assert INTERPRETERS == (sys.executable,)
    assert ("win32" if sys.platform == "win32" else "posix") in PROCESS_ROUTES

    counts = {"getaddrinfo": 0, "gethostbyname": 0, "gethostbyname_ex": 0, "reverse": 0}
    real_forward = unitcheck.preflight.built_forward
    real_reverse = unitcheck.preflight.built_reverse

    def built_forward(op, *args, **kwargs):
        counts[op] = counts.get(op, 0) + 1
        return real_forward(op, *args, **kwargs)

    def built_reverse(*args, **kwargs):
        counts["reverse"] += 1
        return real_reverse(*args, **kwargs)

    monkeypatch.setattr(unitcheck.preflight, "built_forward", built_forward)
    monkeypatch.setattr(unitcheck.preflight, "built_reverse", built_reverse)
    monkeypatch.setattr(unitcheck.preflight, "start", FakeStart())

    results = run(tmp_path / "scratch")

    assert len(results) == 13 * len(INTERPRETERS), results
    assert all(isinstance(r, ProbeResult) for r in results), results
    assert [r.behaviour for r in results] == list(PROBES) * len(INTERPRETERS), results
    assert all(r.ok for r in results), [r for r in results if not r.ok]
    assert counts["getaddrinfo"] == 81, counts
    assert counts["gethostbyname"] + counts["gethostbyname_ex"] == 6, counts
    assert counts["reverse"] == 2, counts
    assert sum(counts.values()) == 89, counts


FAILURE_CASES = ("connect", "numeric", "holding", "exits", "listening", "hung", "correct")


@pytest.mark.parametrize("case", FAILURE_CASES)
def test_failures_named(tmp_path, monkeypatch, case):
    import unitcheck.preflight
    from startcheck.runner import REACH_HOST, START_ALLOWANCE_S, reach_port
    from unitcheck.launch import START_VARIANT
    from unitcheck.preflight import PROBES, PreflightError

    if case == "numeric" and sys.platform == "win32":
        pytest.skip("on win32 the system's type-0 answer is one entry, so a type-0 built answer equals it")
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    port = reach_port(START_VARIANT)
    real_source = unitcheck.preflight.PROBE_SOURCE
    recorder = Recorder(monkeypatch)
    try:
        if case == "correct":
            # A correct interposer: no error, and nothing beside scratch in its parent folder is written.
            (tmp_path / "beside.txt").write_text("untouched\n")
            (tmp_path / "folder").mkdir()
            (tmp_path / "folder" / "inside.txt").write_text("untouched\n")
            before = snapshot(tmp_path, scratch)
            results = run(scratch)
            assert [r.behaviour for r in results] == list(PROBES), results
            assert all(r.ok for r in results), [r for r in results if not r.ok]
            assert snapshot(tmp_path, scratch) == before
            assert not recorder.living()
            return

        if case == "connect":
            stub_connects(monkeypatch)
        elif case == "numeric":
            stub_type_zero(monkeypatch)
        elif case == "holding":
            stub_follower_leak(monkeypatch, scratch)
        elif case == "exits":
            headed(monkeypatch, tmp_path / "exits_probe.py", EXITS_ONE)
        elif case == "listening":
            act = LISTENING % {"host": REACH_HOST, "port": port}
            headed(monkeypatch, tmp_path / "listening_probe.py",
                   FIRST_ONLY % {"first": str(scratch / "first"), "act": act})
        elif case == "hung":
            act = HUNG % {"seconds": 2 * START_ALLOWANCE_S}
            headed(monkeypatch, tmp_path / "hung_probe.py",
                   FIRST_ONLY % {"first": str(scratch / "first"), "act": act})

        with pytest.raises(PreflightError) as caught:
            run(scratch)
        failed = assert_named(caught.value)

        if case == "connect":
            # No connect reported: observe_connect_name, and redirect, whose four launches report both connects.
            assert {"observe_connect_name", "redirect"} <= set(failed), failed
        elif case == "numeric":
            assert "numeric_answers" in failed, failed
        elif case == "holding":
            # The reports still say ordinal 2 'failed'; only the file shows the leak.
            assert "holding" in failed, failed
        elif case == "exits":
            # The datagrams were sent, so only the exit code shows the probe failed.
            assert "observe_send" in failed, failed
        elif case in ("listening", "hung"):
            assert "observe_lookup" in failed, failed
            assert case in detail_of(caught.value, "observe_lookup"), caught.value.details
            assert recorder.started, "no probe launch was recorded"
            assert not recorder.living(), [s.outcome for s in recorder.living()]
            if case == "listening":
                assert refused(REACH_HOST, port), f"port {port} still answers after preflight raised"
                monkeypatch.setattr(unitcheck.preflight, "PROBE_SOURCE", real_source)
                again = tmp_path / "again"
                again.mkdir()
                results = run(again)
                assert [r.behaviour for r in results] == list(PROBES), results
    finally:
        recorder.stop_all()


INSTALL_CASES = ("real", "elsewhere", "main_alone")


@pytest.mark.parametrize("case", INSTALL_CASES)
def test_probe_install_and_plan(tmp_path, monkeypatch, case):
    import unitcheck.launch
    import unitcheck.preflight
    from mu_spec.codec import log_path
    from startcheck.runner import (
        ENTRY_FILE,
        RunnerError,
        alive,
        interpreter_flags,
        stop,
    )
    from unitcheck.launch import followed_log
    from unitcheck.preflight import PLAN_NAME, PROBES, PreflightError

    scratch = tmp_path / "scratch"
    scratch.mkdir()
    install = scratch / "install"
    ef = os.path.join(str(install), *ENTRY_FILE)
    followed = str(followed_log(str(scratch / "root")))
    source = probe_bytes()
    starts, problems, runner_errors, prepared, started = [], [], [], [], []

    real_start = unitcheck.preflight.start

    def start(*args, **kwargs):
        cmd = kwargs["cmd"] if "cmd" in kwargs else args[0]
        if case == "real":
            if not starts:
                if not os.path.isfile(ef) or os.path.islink(ef) or Path(ef).read_bytes() != source:
                    problems.append(f"at the first start {ef} is not a regular file holding PROBE_SOURCE's bytes")
                if os.path.lexists(install / "mu_spec" / "__main__.py"):
                    problems.append("at the first start the scratch package holds a __main__ module")
            with open(install / PLAN_NAME, encoding="utf-8") as f:
                plan = json.load(f)
            if followed not in strings(plan):
                problems.append(f"start {len(starts) + 1}: the plan holds no {followed!r}: {plan!r}"[:500])
        starts.append(cmd)
        try:
            s = real_start(*args, **kwargs)
        except RunnerError as e:
            runner_errors.append(e)
            raise
        started.append(s)
        return s

    real_prepare = unitcheck.launch.InterposedLauncher.prepare

    def prepare(self, cmd, check_root):
        p = real_prepare(self, cmd, check_root)
        prepared.append((cmd, p))
        return p

    monkeypatch.setattr(unitcheck.preflight, "start", start)
    monkeypatch.setattr(unitcheck.launch.InterposedLauncher, "prepare", prepare)
    try:
        if case == "real":
            results = run(scratch)
            assert [r.behaviour for r in results] == list(PROBES), results
            assert starts and prepared, (starts, prepared)
            assert not problems, problems
            assert not runner_errors, runner_errors
            for cmd, p in prepared:
                argv = tuple(p.argv)
                assert argv[0] == sys.executable, argv
                assert tuple(argv[1:argv.index("-c")]) == ("-s",) == interpreter_flags(cmd), argv
        elif case == "elsewhere":
            other = str(log_path(scratch / "root" / "store"))
            headed(monkeypatch, tmp_path / "elsewhere_probe.py",
                   ELSEWHERE % {"other": other, "followed": followed, "plan": PLAN_NAME})
            with pytest.raises(PreflightError) as caught:
                run(scratch)
            assert "log_routes" in assert_named(caught.value), caught.value.failed
        else:
            monkeypatch.setattr(unitcheck.preflight, "ENTRY_FILE", ("mu_spec", "__main__.py"))
            with pytest.raises(PreflightError) as caught:
                run(scratch)
            failed = assert_named(caught.value)
            # Every launched probe fails; numeric_answers runs in the check's own process.
            assert failed == tuple(p for p in PROBES if p != "numeric_answers"), failed
    finally:
        for s in started:
            if alive(s):
                try:
                    stop(s)
                except RunnerError:
                    pass


NUMERIC_SPAWN_CASES = ("calibrate_none", "injected_errno", "calibrated_errors", "tracker", "two_children",
                       "one_child")


@pytest.mark.parametrize("case", NUMERIC_SPAWN_CASES)
def test_numeric_and_spawn_judgements(tmp_path, monkeypatch, case):
    import unitcheck.preflight
    from unitcheck.interposer import INJECTED_ERRNO, NUMERIC_ERROR_CASES, calibrate
    from unitcheck.preflight import PreflightError
    from unitcheck.spawned import TRACKER_PROCESS

    cal = calibrate()
    assert tuple(row[0] for row in cal) == NUMERIC_ERROR_CASES, cal
    assert all(row[1] is not None for row in cal), cal
    classes = {"gaierror": socket.gaierror, "herror": socket.herror, "OSError": OSError}
    real_forward = unitcheck.preflight.built_forward

    def mismatch(args, kwargs):
        """The calibrated case of a getaddrinfo family-mismatch sample, else None."""
        host = args[0] if args else kwargs["host"]
        family = args[2] if len(args) > 2 else kwargs.get("family", 0)
        six = ":" in host
        if family in (0, socket.AF_INET6 if six else socket.AF_INET):
            return None
        return "v6_as_v4" if six else "v4_as_v6"

    def injected(op, *args, **kwargs):
        if op == "getaddrinfo" and mismatch(args, kwargs):
            raise socket.gaierror(INJECTED_ERRNO, "x")
        return real_forward(op, *args, **kwargs)

    def calibrated(op, *args, **kwargs):
        case_name = mismatch(args, kwargs) if op == "getaddrinfo" else None
        if case_name:
            _, name, code, text = next(row for row in cal if row[0] == case_name)
            raise classes[name](code, text)
        return real_forward(op, *args, **kwargs)

    spawns = {"tracker": ((TRACKER_PROCESS, 0), (1, 0)), "two_children": ((1, 0), (1, 0))}.get(case, ((1, 0),))
    monkeypatch.setattr(unitcheck.preflight, "start", FakeStart(spawns))
    scratch = tmp_path / "scratch"

    if case == "calibrate_none":
        changed = tuple(("v6_by_name", None, None, None) if row[0] == "v6_by_name" else row for row in cal)
        monkeypatch.setattr(unitcheck.preflight, "calibrate", lambda: changed)
        with pytest.raises(PreflightError) as caught:
            run(scratch)
        assert "numeric_answers" in assert_named(caught.value), caught.value.failed
        assert any("v6_by_name" in line for line in caught.value.details), caught.value.details
    elif case == "injected_errno":
        monkeypatch.setattr(unitcheck.preflight, "built_forward", injected)
        with pytest.raises(PreflightError) as caught:
            run(scratch)
        assert "numeric_answers" in assert_named(caught.value), caught.value.failed
    elif case == "calibrated_errors":
        monkeypatch.setattr(unitcheck.preflight, "built_forward", calibrated)
        ok, details = judged(scratch)
        assert ok["numeric_answers"], details
    else:
        ok, details = judged(scratch)
        if case == "two_children" or (case == "tracker" and sys.platform == "win32"):
            assert not ok["spawn_cover"], (ok, details)
        else:
            assert ok["spawn_cover"], details


def test_preflight_passes_on_host():
    from shipcheck.standin import IDENTITY_REQUEST
    from startcheck.runner import REACH_HOST, reach_port
    from unitcheck.launch import START_VARIANT
    from unitcheck.preflight import INTERPRETERS, PROBES

    scratch = Path(tempfile.mkdtemp())
    parts = Parts()
    standin = parts.standin
    logs = []
    real_reset = standin.reset

    def reset(script):
        logs.append(standin.log())
        return real_reset(script)

    standin.reset = reset
    try:
        results = run(scratch, parts)
        logs.append(standin.log())
    finally:
        parts.close()
        shutil.rmtree(scratch, ignore_errors=True)

    assert [r.behaviour for r in results] == list(PROBES) * len(INTERPRETERS), results
    assert all(r.ok for r in results), [r for r in results if not r.ok]
    for r in results:
        assert isinstance(r.detail, str) and "\n" not in r.detail, r
    assert any(IDENTITY_REQUEST in [(q.method, q.path) for q in log] for log in logs), logs
    port = reach_port(START_VARIANT)
    assert refused(REACH_HOST, port), f"port {port} answers after preflight: a probe launch was not stopped"
