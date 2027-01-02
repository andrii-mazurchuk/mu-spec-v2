"""S-1127's NO_ANSWER sites differentially: each closes the connection with no HTTP answer on both units.

Neither unit is imported by this process. Each unit is started alone through the merged harness of
tests/acceptance/test_refusal_catalogue (the healthy variant, the build G, a fresh GitHub stand-in, its own
copy restored from the staged store). A fork of the first acceptance project in sorted order is made on each
unit, then each site is sent as raw bytes over its own connection, and the outcome read: 'closed' when the
connection ends with no byte received, 'hung' when nothing arrives within the bound, else the bytes. The
site that needs an unreadable projects location is sent last, after the projects folder of the unit's
store copy is replaced by a file.
"""

import json
import os
import re
import socket
import time

BOUND_S = 60.0
FORK = "s26-na"
BAD_UTF8 = b"\xff\xfe\xfa not UTF-8 \xc3\x28\n"


def _cat():
    import tests.acceptance.test_refusal_catalogue as cat

    return cat


def raw_outcome(port: int, data: bytes) -> object:
    from startcheck.runner import REACH_HOST

    with socket.create_connection((REACH_HOST, port), timeout=BOUND_S) as s:
        s.sendall(data)
        got = b""
        deadline = time.monotonic() + BOUND_S
        try:
            while time.monotonic() < deadline:
                piece = s.recv(65536)
                if not piece:
                    return "closed" if not got else got
                got += piece
        except (ConnectionResetError, ConnectionAbortedError):
            return "closed" if not got else got
        except TimeoutError:
            return "hung" if not got else got
    return "hung" if not got else got


def request_bytes(method: str, path: str, body: bytes | None, length: str | None = None) -> bytes:
    head = f"{method} {path} HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n"
    if body is not None or length is not None:
        head += "Content-Type: application/json\r\n"
        head += f"Content-Length: {length if length is not None else len(body)}\r\n"
    return head.encode("ascii") + b"\r\n" + (body or b"")


def tool_request(unit, name: str, args: dict) -> bytes:
    spec = unit.tools[name]
    args = dict(args)
    if "actor" in spec.get("input_schema", {}).get("properties", {}):
        args.setdefault("actor", "s26")
    path = spec["path"]
    for p in re.findall(r"\{(\w+)\}", path):
        path = unit.fill(path, {p: str(args.pop(p))})
    return request_bytes(spec["method"].upper(), path, json.dumps(args).encode("utf-8"))


def sites(unit, fork_env: dict) -> list[tuple[str, bytes]]:
    """(site name, request bytes) for every site but /stats, in NO_ANSWER's order."""
    out = []
    post_path = unit.tools["post_request"]["path"]
    out.append(("a body length header that is not an integer",
                request_bytes(unit.tools["post_request"]["method"].upper(), post_path,
                              b'{"type": "initiate", "title": "s26"}', length="abc")))
    i0, req = fork_env.get("I0"), fork_env.get("REQ")
    assert i0 and req, f"the fork {FORK} lists no intent entry or no request: {fork_env!r}"
    for edge in ("derives_from", "depends_on", "supersedes"):
        for value in (1, True):
            entry = {"layer": "B", "title": "s26", edge: value}
            if edge != "derives_from":
                entry["derives_from"] = [i0]
            out.append((f"submit_amendment: {edge} given as {value!r}",
                        tool_request(unit, "submit_amendment",
                                     {"project": FORK, "in_response_to": req, "entries": [entry]})))
    for value in ([], {}):
        out.append((f"raise_issue: round given as {value!r}",
                    tool_request(unit, "raise_issue", {"project": FORK, "target": i0, "kind": "additive",
                                                       "claim": "s26", "round": value})))
    for value in (["x"], {}):
        out.append((f"post_request: type given as {value!r}",
                    tool_request(unit, "post_request", {"type": value, "title": "s26"})))
    return out


def run_unit(harness, label: str, source: str | None) -> tuple[str, dict]:
    from startcheck.runner import PROMPTS, STORE

    cat = _cat()
    unit = cat.new_unit(harness, label, {})
    try:
        if source is None:
            source = unit.projects()[0]
        unit.fork(source, FORK, "no answer check")
        env = cat.fork_fixtures(unit, FORK)
        outcomes = {}
        for site, data in sites(unit, env):
            outcomes[site] = raw_outcome(unit.port, data)
        # a prompt file that is not UTF-8: the healthy prompts folder's default tier, its bytes replaced
        prompt = os.path.join(str(harness.root), PROMPTS, "default.md")
        assert os.path.isfile(prompt), prompt
        with open(prompt, "wb") as f:
            f.write(BAD_UTF8)
        outcomes["/prompts/{tier}: a prompt file that is not UTF-8"] = raw_outcome(
            unit.port, request_bytes("GET", "/prompts/default", None))
        # an unreadable projects location: the projects folder replaced by a file, last
        projects = os.path.join(str(harness.root), STORE, "projects")
        moved = projects + ".away"
        try:
            os.rename(projects, moved)
        except OSError as e:
            raise AssertionError(f"{label}: the projects folder could not be moved aside while the unit runs: {e}")
        with open(projects, "wb") as f:
            f.write(b"not a directory\n")
        outcomes["/stats: an unreadable projects location"] = raw_outcome(unit.port, request_bytes("GET", "/stats", None))
        return source, outcomes
    finally:
        harness.stop()


def test_no_answer_sites_close_on_both_units(acceptance_inputs, tmp_path):
    """S-1127#11: each NO_ANSWER site, and post_request with 'type' ['x'] or {}, closes the connection with no
    answer on both units."""
    cat = _cat()
    root = tmp_path / "check"
    root.mkdir()
    harness = cat.Harness(acceptance_inputs, root)
    try:
        source, running = run_unit(harness, "running", None)
        _, rebuilt = run_unit(harness, "rebuilt", source)
    finally:
        harness.stop()
    assert list(running) == list(rebuilt)
    assert len(running) == 1 + 6 + 2 + 2 + 2
    bad = {site: (running[site], rebuilt[site]) for site in running
           if running[site] != "closed" or rebuilt[site] != "closed"}
    assert not bad, f"sites answered (running, rebuilt): {bad!r}"
