"""S-939 (unit S-289): unitcheck.preflight, judged from its contract alone.

Every preflight here gets a real StandIn and Neighbour and a fresh scratch folder under tmp_path. Stubs are
put where the contract names the parts preflight uses: the names unitcheck.preflight imports (start, alive,
built_forward, calibrate, InterposedLauncher, ENTRY_FILE) and its own constants (PROBE_SOURCE). A "quick" probe
is a start module of the test's own that performs no step and exits 0: every launched probe then fails at
once, while numeric_answers, judged in the check's own process, is judged exactly as on a full run.
The modules under test are imported inside each test, so a missing module fails only the tests that need it.
"""

import dataclasses
import json
import os
import socket
import sys
from pathlib import Path

import pytest


QUICK_PROBE = 'if __name__ == "__main__":\n    pass\n'

LISTENING_PROBE = '''
if __name__ == "__main__":
    import http.server
    import socketserver

    class Health(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200 if self.path == "/health" else 404)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args):
            pass

    socketserver.TCPServer.allow_reuse_address = True
    socketserver.TCPServer((%(host)r, %(port)d), Health).serve_forever()
'''

# Only the launch that creates the marker sleeps; every later launch exits 0 at once.
HUNG_FIRST_PROBE = '''
if __name__ == "__main__":
    import os
    import time

    try:
        os.close(os.open(%(marker)r, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
        first = True
    except FileExistsError:
        first = False
    if first:
        time.sleep(%(seconds)r)
'''


def R(n):
    return b'{"kind":"probe","n":%d}\n' % n


class Parts:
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


def run(scratch):
    from unitcheck.preflight import preflight

    Path(scratch).mkdir(parents=True, exist_ok=True)
    parts = Parts()
    try:
        return preflight(str(scratch), dict(os.environ), parts.standin, parts.neighbour)
    finally:
        parts.close()


def outcome(scratch):
    """(results or None, PreflightError or None), with the error's shape checked against the contract."""
    from unitcheck.preflight import PROBES, PreflightError

    try:
        return run(scratch), None
    except PreflightError as e:
        failed = tuple(e.failed)
        assert failed, e
        assert all(f in PROBES for f in failed), failed
        assert list(failed) == sorted(failed, key=PROBES.index), failed
        assert len(set(failed)) == len(failed), failed
        assert len(tuple(e.details)) == len(failed), (failed, e.details)
        for line in e.details:
            assert isinstance(line, str) and "\n" not in line, e.details
        return None, e


def detail_of(error, behaviour):
    return tuple(error.details)[tuple(error.failed).index(behaviour)]


def launched_probes():
    from unitcheck.preflight import PROBES

    return tuple(p for p in PROBES if p != "numeric_answers")


def use_probe(monkeypatch, tmp_path, name, text):
    import unitcheck.preflight

    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    monkeypatch.setattr(unitcheck.preflight, "PROBE_SOURCE", str(path))
    return path


class Recorder:
    """start, as unitcheck.preflight imports it, passed through; keeps every Started and every RunnerError."""

    def __init__(self, monkeypatch, before=None, after=None):
        import unitcheck.preflight
        from startcheck.runner import RunnerError

        self.started, self.errors, self.calls = [], [], []
        real = unitcheck.preflight.start

        def start(*args, **kwargs):
            self.calls.append((args, kwargs))
            if before:
                before(len(self.calls), args, kwargs)
            try:
                s = real(*args, **kwargs)
            except RunnerError as e:
                self.errors.append(e)
                raise
            self.started.append(s)
            if after:
                after(len(self.calls), args, kwargs, s)
            return s

        monkeypatch.setattr(unitcheck.preflight, "start", start)

    def living(self):
        from startcheck.runner import alive

        return [s for s in self.started if alive(s)]

    def stop_all(self):
        from startcheck.runner import RunnerError, alive, stop

        for s in self.started:
            if alive(s):
                try:
                    stop(s)
                except RunnerError:
                    pass


def refused(host, port):
    try:
        socket.create_connection((host, port), timeout=5).close()
    except ConnectionRefusedError:
        return True
    except OSError:
        return False
    return False


def control_wrapped(monkeypatch, change):
    """InterposedLauncher, as unitcheck.preflight imports it, whose controls give change(real attempts)."""
    import unitcheck.preflight

    class Changed:
        def __init__(self, inner):
            self._inner = inner

        def attempts(self):
            return tuple(change(tuple(self._inner.attempts())))

        def __getattr__(self, name):
            return getattr(self._inner, name)

    real = unitcheck.preflight.InterposedLauncher

    class Launcher(real):
        def control(self, prepared):
            return Changed(super().control(prepared))

    monkeypatch.setattr(unitcheck.preflight, "InterposedLauncher", Launcher)


def strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for v in value:
            yield from strings(v)
    elif isinstance(value, dict):
        for k, v in value.items():
            yield k
            yield from strings(v)


def same_path(a, b):
    return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


def snapshot(base, scratch):
    seen = {}
    for folder, dirs, files in os.walk(base):
        here = Path(folder)
        dirs[:] = [d for d in dirs if here / d != scratch]
        for d in dirs:
            seen[str((here / d).relative_to(base))] = None
        for f in files:
            seen[str((here / f).relative_to(base))] = (here / f).stat().st_mtime_ns
    return seen


def mismatch_case(args, kwargs):
    """For a getaddrinfo sample (host, port, family, type): its NUMERIC_ERROR_CASES case when it is a family
    mismatch, else None."""
    host = args[0] if args else kwargs["host"]
    family = args[2] if len(args) > 2 else kwargs.get("family", 0)
    six = ":" in str(host)
    if family in (0, socket.AF_INET6 if six else socket.AF_INET):
        return None
    return "v6_as_v4" if six else "v4_as_v6"


# --- the declared sets ----------------------------------------------------------------------------


def test_probes_thirteen_distinct():
    """S-939#16: PROBES has 13 distinct members, in the declared order."""
    from unitcheck.preflight import PROBES

    assert PROBES == ("numeric_answers", "observe_lookup", "observe_connect_name", "observe_send",
                      "observe_bind_name", "log_routes", "disk_full_reaches_writer", "holding", "per_kind",
                      "held_open", "redirect", "process_routes", "spawn_cover")
    assert len(set(PROBES)) == 13


def test_route_cases_fourteen():
    """S-939#17: ROUTE_CASES has 14 distinct (route, buffering) pairs."""
    from unitcheck.preflight import ROUTE_CASES

    assert len(ROUTE_CASES) == 14 == len(set(ROUTE_CASES))
    routes = {r for r, _ in ROUTE_CASES}
    assert routes == {"builtin_open", "io_open", "path_open", "os_fdopen", "logging_handler", "os_write"}
    assert ("logging_handler", "stream") in ROUTE_CASES and ("os_write", "raw") in ROUTE_CASES


def test_samples_and_comparisons(tmp_path, monkeypatch):
    """S-939#18: 81 getaddrinfo samples, 27 of them family mismatches, 89 comparisons in all, counted both
    from the declared sets and from the calls one preflight makes to the built answers."""
    import unitcheck.preflight
    from unitcheck.preflight import NUMERIC_FAMILIES, NUMERIC_HOSTS, NUMERIC_PORTS, NUMERIC_REVERSE, NUMERIC_TYPES

    samples = [(h, p, f, t) for h in NUMERIC_HOSTS for p in NUMERIC_PORTS for f in NUMERIC_FAMILIES
               for t in NUMERIC_TYPES]
    assert len(samples) == 81 == len(set(samples))
    assert sum(1 for s in samples if mismatch_case(s, {})) == 27
    assert len(NUMERIC_REVERSE) == 2

    calls = {"getaddrinfo": [], "gethostbyname": 0, "gethostbyname_ex": 0, "reverse": 0}
    real_forward = unitcheck.preflight.built_forward
    real_reverse = unitcheck.preflight.built_reverse

    def built_forward(op, *args, **kwargs):
        if op == "getaddrinfo":
            calls[op].append((args, kwargs))
        else:
            calls[op] += 1
        return real_forward(op, *args, **kwargs)

    def built_reverse(*args, **kwargs):
        calls["reverse"] += 1
        return real_reverse(*args, **kwargs)

    monkeypatch.setattr(unitcheck.preflight, "built_forward", built_forward)
    monkeypatch.setattr(unitcheck.preflight, "built_reverse", built_reverse)
    use_probe(monkeypatch, tmp_path, "quick.py", QUICK_PROBE)
    outcome(tmp_path / "scratch")

    assert len(calls["getaddrinfo"]) == 81, len(calls["getaddrinfo"])
    assert sum(1 for a, k in calls["getaddrinfo"] if mismatch_case(a, k)) == 27
    assert calls["gethostbyname"] == 3 and calls["gethostbyname_ex"] == 3, calls
    assert calls["reverse"] == 2, calls
    assert len(calls["getaddrinfo"]) + calls["gethostbyname"] + calls["gethostbyname_ex"] + calls["reverse"] == 89


# --- numeric_answers --------------------------------------------------------------------------------


def test_type_zero_fails_numeric(tmp_path, monkeypatch):
    """S-939#2: built_forward answering type 0 for every sample fails numeric_answers on a non-win32 host."""
    import unitcheck.preflight

    if sys.platform == "win32":
        pytest.skip("on win32 a type-0 answer is one entry with type and proto 0, as the system gives")
    real = unitcheck.preflight.built_forward

    def built_forward(op, *args, **kwargs):
        if op == "getaddrinfo":
            if len(args) >= 4:
                args = args[:3] + (0,) + args[4:]
            else:
                kwargs["type"] = 0
        return real(op, *args, **kwargs)

    monkeypatch.setattr(unitcheck.preflight, "built_forward", built_forward)
    use_probe(monkeypatch, tmp_path, "quick.py", QUICK_PROBE)
    _, error = outcome(tmp_path / "scratch")
    assert error is not None and "numeric_answers" in error.failed


def test_calibrate_none_named(tmp_path, monkeypatch):
    """S-939#3: calibrate recording ('v6_by_name', None, None, None) fails numeric_answers naming the case."""
    import unitcheck.preflight
    from unitcheck.interposer import calibrate

    changed = tuple(("v6_by_name", None, None, None) if row[0] == "v6_by_name" else tuple(row)
                    for row in calibrate())
    monkeypatch.setattr(unitcheck.preflight, "calibrate", lambda: changed)
    use_probe(monkeypatch, tmp_path, "quick.py", QUICK_PROBE)
    _, error = outcome(tmp_path / "scratch")
    assert error is not None and "numeric_answers" in error.failed
    assert "v6_by_name" in detail_of(error, "numeric_answers"), error.details


def test_numeric_without_stubs_passes(tmp_path, monkeypatch):
    """S-939#4 (control): with nothing stubbed but the probe, numeric_answers is not among the failures."""
    use_probe(monkeypatch, tmp_path, "quick.py", QUICK_PROBE)
    _, error = outcome(tmp_path / "scratch")
    assert error is not None  # the quick probe fails every launched probe
    assert "numeric_answers" not in error.failed, error.details
    assert set(error.failed) <= set(launched_probes())


def test_eai_family_fails_calibrated_passes(tmp_path, monkeypatch):
    """S-939#4: built_forward raising gaierror(EAI_FAMILY) for every family mismatch, where the system raises
    another errno, fails numeric_answers; raising the calibrated class, errno and text instead passes it."""
    import unitcheck.preflight
    from unitcheck.interposer import calibrate

    differs = False
    for host, family in (("127.0.0.1", socket.AF_INET6), ("10.0.0.1", socket.AF_INET6), ("::1", socket.AF_INET)):
        try:
            socket.getaddrinfo(host, 80, family, 0, 0, socket.AI_NUMERICHOST)
            differs = True
        except OSError as e:
            if type(e) is not socket.gaierror or e.errno != socket.EAI_FAMILY:
                differs = True
    if not differs:
        pytest.skip("this host's resolver itself raises gaierror(EAI_FAMILY) for every family mismatch")

    cal = {row[0]: row for row in calibrate()}
    classes = {"gaierror": socket.gaierror, "herror": socket.herror, "OSError": OSError}
    real = unitcheck.preflight.built_forward

    def eai_family(op, *args, **kwargs):
        if op == "getaddrinfo" and mismatch_case(args, kwargs):
            raise socket.gaierror(socket.EAI_FAMILY, "family")
        return real(op, *args, **kwargs)

    def calibrated(op, *args, **kwargs):
        case = mismatch_case(args, kwargs) if op == "getaddrinfo" else None
        if case:
            _, name, code, text = cal[case]
            raise classes[name](code, text)
        return real(op, *args, **kwargs)

    use_probe(monkeypatch, tmp_path, "quick.py", QUICK_PROBE)
    monkeypatch.setattr(unitcheck.preflight, "built_forward", eai_family)
    _, error = outcome(tmp_path / "first")
    assert error is not None and "numeric_answers" in error.failed

    monkeypatch.setattr(unitcheck.preflight, "built_forward", calibrated)
    _, error = outcome(tmp_path / "second")
    assert error is not None
    assert "numeric_answers" not in error.failed, error.details


# --- the probe install ------------------------------------------------------------------------------


def test_install_at_first_launch(tmp_path, monkeypatch):
    """S-939#9: at preflight's first launch os.path.join(<scratch>/install, *ENTRY_FILE) is a regular file
    holding PROBE_SOURCE's bytes, beside an empty package __init__, and the package holds no __main__ module."""
    from startcheck.runner import ENTRY_FILE

    source = use_probe(monkeypatch, tmp_path, "quick.py", "# probe of the test's own\n" + QUICK_PROBE)
    scratch = tmp_path / "scratch"
    install = scratch / "install"
    entry = os.path.join(str(install), *ENTRY_FILE)
    seen = []

    def before(n, args, kwargs):
        if n == 1:
            seen.append((os.path.isfile(entry) and not os.path.islink(entry),
                         Path(entry).read_bytes() if os.path.isfile(entry) else None,
                         os.path.lexists(install / "mu_spec" / "__main__.py"),
                         (install / "mu_spec" / "__init__.py").read_bytes()
                         if (install / "mu_spec" / "__init__.py").is_file() else None))

    recorder = Recorder(monkeypatch, before=before)
    try:
        outcome(scratch)
    finally:
        recorder.stop_all()
    assert seen, "preflight launched no probe"
    regular, data, main_module, init = seen[0]
    assert regular, entry
    assert data == source.read_bytes()
    assert not main_module
    assert init == b""
    assert not os.path.lexists(install / "mu_spec" / "__main__.py")


def test_main_module_alone_fails_launched(tmp_path, monkeypatch):
    """S-939#10: the probe copied as the package's __main__ module alone fails every probe that launches it,
    and only those (numeric_answers runs in the check's own process)."""
    import unitcheck.preflight

    monkeypatch.setattr(unitcheck.preflight, "ENTRY_FILE", ("mu_spec", "__main__.py"))
    recorder = Recorder(monkeypatch)
    try:
        _, error = outcome(tmp_path / "scratch")
    finally:
        recorder.stop_all()
    assert error is not None
    assert tuple(error.failed) == launched_probes(), error.failed


# --- launches through the real shared launch -------------------------------------------------------


def test_correct_interposer_all_ok(tmp_path, monkeypatch):
    """S-939#13: on a correct interposer every PROBES member is ok, once each, in PROBES order.
    S-939#11: the plan of every launch holds followed_log(<scratch>/root).
    S-939#12: every launch's Prepared argv is sys.executable, then ('-s',), then '-c'; start raises no
    RunnerError. S-939#15: nothing outside scratch is written."""
    import unitcheck.launch
    from startcheck.runner import REACH_HOST, interpreter_flags, reach_port
    from unitcheck.launch import START_VARIANT, followed_log
    from unitcheck.preflight import INTERPRETERS, PLAN_NAME, PROBES, ProbeResult

    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (tmp_path / "beside.txt").write_text("untouched\n")
    (tmp_path / "folder").mkdir()
    (tmp_path / "folder" / "inside.txt").write_text("untouched\n")
    before_snap = snapshot(tmp_path, scratch)
    followed = str(followed_log(str(scratch / "root")))
    plans_without = []

    def before(n, args, kwargs):
        with open(scratch / "install" / PLAN_NAME, encoding="utf-8") as f:
            plan = json.load(f)
        if not any(same_path(s, followed) for s in strings(plan) if s):
            plans_without.append(n)

    prepared = []
    real_prepare = unitcheck.launch.InterposedLauncher.prepare

    def prepare(self, cmd, check_root):
        p = real_prepare(self, cmd, check_root)
        prepared.append((cmd, p))
        return p

    monkeypatch.setattr(unitcheck.launch.InterposedLauncher, "prepare", prepare)
    recorder = Recorder(monkeypatch, before=before)
    try:
        results, error = outcome(scratch)
        assert error is None, (error.failed, error.details)
        assert not recorder.living()
    finally:
        recorder.stop_all()

    assert [r.behaviour for r in results] == list(PROBES) * len(INTERPRETERS)
    assert all(isinstance(r, ProbeResult) and r.ok for r in results), [r for r in results if not r.ok]
    assert all(isinstance(r.detail, str) and "\n" not in r.detail for r in results)
    assert not recorder.errors, recorder.errors
    assert recorder.calls and not plans_without, plans_without
    assert len(prepared) == len(recorder.calls)
    for cmd, p in prepared:
        argv = tuple(p.argv)
        assert argv[0] == sys.executable, argv
        assert argv[1:argv.index("-c")] == ("-s",) == interpreter_flags(cmd), argv
    assert snapshot(tmp_path, scratch) == before_snap
    assert refused(REACH_HOST, reach_port(START_VARIANT))


def test_log_elsewhere_fails_log_routes(tmp_path, monkeypatch):
    """S-939#11: with every plan naming log_path(<scratch>/root/store) where it named the followed log, the
    probe writes elsewhere and log_routes fails."""
    from mu_spec.codec import log_path
    from unitcheck.launch import followed_log
    from unitcheck.preflight import PLAN_NAME

    scratch = tmp_path / "scratch"
    followed = str(followed_log(str(scratch / "root")))
    other = str(log_path(scratch / "root" / "store"))
    assert not same_path(followed, other)
    replaced = []

    def swap(value):
        if isinstance(value, str):
            if value and same_path(value, followed):
                replaced.append(value)
                return other
            return value
        if isinstance(value, list):
            return [swap(v) for v in value]
        if isinstance(value, dict):
            return {k: swap(v) for k, v in value.items()}
        return value

    def before(n, args, kwargs):
        plan = scratch / "install" / PLAN_NAME
        held = json.loads(plan.read_text(encoding="utf-8"))
        plan.write_text(json.dumps(swap(held)), encoding="utf-8")

    recorder = Recorder(monkeypatch, before=before)
    try:
        _, error = outcome(scratch)
    finally:
        recorder.stop_all()
    assert replaced, "no plan named the followed log"
    assert error is not None and "log_routes" in error.failed


def test_unreported_connects_fail(tmp_path, monkeypatch):
    """S-939#1: a stub interposer reporting nothing for connects (no 'connect' attempt and no attempt naming
    'probe.invalid') fails observe_connect_name, and preflight raises PreflightError naming it."""
    control_wrapped(monkeypatch, lambda attempts: [a for a in attempts
                                                   if a.op != "connect" and a.name != "probe.invalid"])
    recorder = Recorder(monkeypatch)
    try:
        _, error = outcome(tmp_path / "scratch")
    finally:
        recorder.stop_all()
    assert error is not None and "observe_connect_name" in error.failed


def test_holding_leak_fails(tmp_path, monkeypatch):
    """S-939#5: a follower that lets the first call of record 2 through, under ('kth', 2), fails holding."""
    import unitcheck.preflight
    from unitcheck.launch import followed_log

    scratch = tmp_path / "scratch"
    log = Path(followed_log(str(scratch / "root")))
    real = unitcheck.preflight.InterposedLauncher
    modes = []

    class Launcher(real):
        def __init__(self, standin, neighbour, mode="off", k=None):
            super().__init__(standin, neighbour, mode, k)
            self.stub_mode = (mode, k)

    def launcher_of(args, kwargs):
        return kwargs["launcher"] if "launcher" in kwargs else args[4]

    def after(n, args, kwargs, started):
        mode = getattr(launcher_of(args, kwargs), "stub_mode", None)
        modes.append(mode)
        if mode == ("kth", 2) and log.exists():
            data = log.read_bytes()
            cut = data.index(b"\n") + 1 if b"\n" in data else len(data)
            log.write_bytes(data[:cut] + R(2)[:-2] + data[cut:])

    monkeypatch.setattr(unitcheck.preflight, "InterposedLauncher", Launcher)
    recorder = Recorder(monkeypatch, after=after)
    try:
        _, error = outcome(scratch)
    finally:
        recorder.stop_all()
    assert ("kth", 2) in modes, modes
    assert error is not None and "holding" in error.failed, None if error is None else error.details


def test_probe_exit_one_fails_its_probe(tmp_path, monkeypatch):
    """S-939#6: one launch (the first) whose probe exits 1 (outcome 'exited', exit code 1), its reports
    otherwise those of a correct run, fails the probe it serves: exactly one launched probe fails."""

    def after(n, args, kwargs, started):
        if n == 1:
            started.outcome = "exited"
            started.exit_code = 1

    recorder = Recorder(monkeypatch, after=after)
    try:
        _, error = outcome(tmp_path / "scratch")
    finally:
        recorder.stop_all()
    assert error is not None
    assert len(error.failed) == 1 and error.failed[0] in launched_probes(), error.failed


def test_listening_named_stopped_restartable(tmp_path, monkeypatch):
    """S-939#7: a stub probe listening on reach_port(START_VARIANT) and never exiting fails each probe it serves
    as 'listening', is not alive once preflight raises, and a second preflight then starts without
    RunnerError."""
    from startcheck.runner import REACH_HOST, reach_port
    from unitcheck.launch import START_VARIANT
    from unitcheck.preflight import PreflightError

    port = reach_port(START_VARIANT)
    use_probe(monkeypatch, tmp_path, "listening.py", LISTENING_PROBE % {"host": REACH_HOST, "port": port})
    recorder = Recorder(monkeypatch)
    try:
        _, error = outcome(tmp_path / "scratch")
        assert error is not None
        assert recorder.started
        assert all(s.outcome == "listening" for s in recorder.started), [s.outcome for s in recorder.started]
        assert not recorder.living(), [s.outcome for s in recorder.living()]
        assert refused(REACH_HOST, port)
        assert tuple(error.failed) == launched_probes(), error.failed
        for name in error.failed:
            assert "listening" in detail_of(error, name), error.details

        use_probe(monkeypatch, tmp_path, "quick.py", QUICK_PROBE)
        count = len(recorder.started)
        try:
            run(tmp_path / "again")
        except PreflightError:
            pass
        assert not recorder.errors, recorder.errors
        assert len(recorder.started) > count
    finally:
        recorder.stop_all()


def test_hung_named_not_alive(tmp_path, monkeypatch):
    """S-939#8: a stub sleeping past START_ALLOWANCE_S fails the probe it serves as 'hung' and is not alive."""
    from startcheck.runner import START_ALLOWANCE_S

    use_probe(monkeypatch, tmp_path, "hung.py",
              HUNG_FIRST_PROBE % {"marker": str(tmp_path / "first"), "seconds": 2 * START_ALLOWANCE_S + 5})
    recorder = Recorder(monkeypatch)
    try:
        _, error = outcome(tmp_path / "scratch")
        assert error is not None
        assert recorder.started
        # the sleeping launch was ended at the allowance, not by itself
        assert recorder.started[0].outcome == "hung" and recorder.started[0].exit_code is None
        assert not recorder.living(), [s.outcome for s in recorder.living()]
    finally:
        recorder.stop_all()
    hung = [n for n in error.failed if "hung" in detail_of(error, n)]
    assert hung and set(hung) <= set(launched_probes()), error.details


SPAWN_CASES = {
    "tracker_then_child": ((2147483647, 0), (1, 0)),
    "two_child_one": ((1, 0), (1, 0)),
}


@pytest.mark.parametrize("case", sorted(SPAWN_CASES))
def test_spawn_cover_attempts(tmp_path, monkeypatch, case):
    """S-939#14: process 0's spawn attempts (child, process) [(2147483647, 0), (1, 0)] pass spawn_cover on POSIX
    and fail it on win32; [(1, 0), (1, 0)] fails it. The real spawn attempts are replaced by these."""
    wanted = SPAWN_CASES[case]
    replaced = []

    def change(attempts):
        spawns = [a for a in attempts if a.op == "spawn" and a.process == 0]
        if not spawns:
            return attempts
        replaced.append(len(spawns))
        template = spawns[0]
        rest = [a for a in attempts if not (a.op == "spawn" and a.process == 0)]
        return [dataclasses.replace(template, child=c, process=p) for c, p in wanted] + rest

    control_wrapped(monkeypatch, change)
    recorder = Recorder(monkeypatch)
    try:
        _, error = outcome(tmp_path / "scratch")
    finally:
        recorder.stop_all()
    assert replaced, "no launch reported a spawn attempt to replace"
    failed = () if error is None else tuple(error.failed)
    if case == "tracker_then_child" and sys.platform != "win32":
        assert "spawn_cover" not in failed, error.details
        assert not failed, error.details
    else:
        assert "spawn_cover" in failed, failed
        assert failed == ("spawn_cover",), error.details
