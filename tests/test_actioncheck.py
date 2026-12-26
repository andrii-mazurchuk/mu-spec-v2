"""The differential action check, actioncheck: its case tables, its empty-log judgement, its record
judgement and preparation, and the check itself over both real units against the Ship check's stand-in
(T-861, T-863, T-864, T-862).

The log test drives run over two fake units, each an install root holding a fake mu_spec package
whose start module sits at the runner's ENTRY_FILE, so the Ship check's launch starts it like a real
one and every request either fake sends to GitHub lands in the stand-in's log. The end-to-end test runs the running unit, the install at
MU_SPEC_REFERENCE_INSTALL, against the rebuilt unit, this repository. Modules under test are
imported inside the test, so a module not yet written fails only the tests that need it.
"""

import json
import os
import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
REFERENCE_VAR = "MU_SPEC_REFERENCE_INSTALL"
VERDICT_TERMS = ("status_match", "body_match", "record_match", "log_empty")
CASE_COUNTS = (4, 8, 3, 5, 9, 3, 7)  # per CASES key, in CASES order
PAIR_CASES = ("build_mismatch+dead_end", "build_mismatch+unit_cycle", "dead_end+unit_cycle")

# A fake unit's start module, run as __main__ by launch: it does nothing at import. It answers
# GET /health, the project read (GET /projects/<p>) and every action route from the store copy under
# its injected state directory; every project read, the one each action makes included, first sends
# GET /user to GitHub's fixed host. set_repo writes its repo into the project's manifest. When
# SEND_POST is set, set_repo with the 'ok' case's body also sends POST /repos/o/r/issues there: the
# one difference between the two fakes.
_FAKE_UNIT = """\
import json, os, re, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

GITHUB = 'https://' + {host!r}
SEND_POST = {send_post!r}
SET_REPO = re.compile({route!r})
OK_BODY = json.loads({ok_body!r})
REPO_SHAPE = re.compile(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+')
PROJECT_READ = re.compile(r'/projects/([^/]+)')
ACTION = re.compile(r'/projects/([^/]+)/.+')


def github(method, path, data=None):
    request = urllib.request.Request(GITHUB + path, data=data, method=method,
                                     headers={{'Content-Type': 'application/json'}})
    try:
        urllib.request.urlopen(request, timeout=10).read()
    except Exception:
        pass


def project_dir(project):
    return os.path.join(os.environ[{state_var!r}], {projects!r}, project)


def read_project(project):
    github('GET', '/user')
    folder = project_dir(project)
    if not os.path.isdir(folder):
        return None
    path = os.path.join(folder, {manifest!r})
    if not os.path.isfile(path):
        return {{}}
    with open(path, 'rb') as f:
        return json.loads(f.read())


class Handler(BaseHTTPRequestHandler):
    def _answer(self, status, doc):
        body = json.dumps(doc).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split('?')[0]
        if path == '/health':
            self._answer(200, {{'ok': True}})
            return
        read = PROJECT_READ.fullmatch(path)
        if read is None:
            self._answer(404, {{'error': 'not found'}})
            return
        manifest = read_project(read.group(1))
        if manifest is None:
            self._answer(404, {{'error': 'unknown project'}})
            return
        self._answer(200, {{'project': read.group(1), 'manifest': manifest}})

    def do_POST(self):
        path = self.path.split('?')[0]
        raw = self.rfile.read(int(self.headers.get('Content-Length') or 0))
        try:
            body = json.loads(raw)
        except ValueError:
            body = None
        action = ACTION.fullmatch(path)
        if action is None:
            self._answer(404, {{'error': 'not found'}})
            return
        project = action.group(1)
        if SET_REPO.fullmatch(path) is None:
            manifest = read_project(project)
            self._answer(404 if manifest is None else 200, {{'project': project, 'ok': manifest is not None}})
            return
        if SEND_POST and body == OK_BODY:
            github('POST', '/repos/o/r/issues', b'{{"title": "x"}}')
        if not isinstance(body, dict) or 'repo' not in body:
            self._answer(400, {{'error': 'repo is required'}})
            return
        repo = body['repo']
        if not isinstance(repo, str):
            self._answer(400, {{'error': 'repo must be a string'}})
            return
        manifest = read_project(project)
        if manifest is None:
            self._answer(404, {{'error': 'unknown project'}})
            return
        if not REPO_SHAPE.fullmatch(repo):
            self._answer(400, {{'error': 'not a repository'}})
            return
        manifest['repo'] = repo
        with open(os.path.join(project_dir(project), {manifest!r}), 'wb') as f:
            f.write(json.dumps(manifest, indent=2).encode())
        self._answer(200, {{'project': project, 'repo': repo}})

    def log_message(self, *args):
        pass


if __name__ == '__main__':
    port = int(os.environ[{port_var!r}])
    ThreadingHTTPServer(('127.0.0.1', port), Handler).serve_forever()
"""


def reference_install() -> str:
    root = os.environ.get(REFERENCE_VAR)
    if not root:
        pytest.fail(f"{REFERENCE_VAR} is not set: it must name the running unit's install root")
    return root


def scratch(tmp_path):
    """A check root and pristine store and prompts copies, as the Ship check's own tests lay them out."""
    store = tmp_path / "pristine_store"
    (store / "projects").mkdir(parents=True)
    prompts = tmp_path / "pristine_prompts"
    prompts.mkdir()
    (prompts / "default.md").write_bytes(b"d")
    root = tmp_path / "check"
    root.mkdir()
    return str(root), str(store), str(prompts)


def fake_install(where: Path, send_post: bool, route: str, ok_body: str) -> str:
    """An install root launch accepts: an empty mu_spec/__init__.py and the fake start module at the
    runner's ENTRY_FILE, with no mu_spec/__main__.py."""
    from shipcheck.standin import GITHUB_HOST
    from startcheck.runner import ENTRY_FILE

    from mu_spec.codec import MANIFEST_NAME
    from mu_spec.config import PROJECTS_SUBDIR, VALUE_NAMES

    state_var, _, port_var = VALUE_NAMES[:3]
    package = where / "mu_spec"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    source = _FAKE_UNIT.format(host=GITHUB_HOST, send_post=send_post, route=route, ok_body=ok_body,
                               state_var=state_var, port_var=port_var, projects=PROJECTS_SUBDIR,
                               manifest=MANIFEST_NAME)
    where.joinpath(*ENTRY_FILE).write_text(source, encoding="utf-8")
    return str(where)


def false_terms(v) -> list[str]:
    return [term for term in VERDICT_TERMS if getattr(v, term) is not True]


def test_case_tables():
    from actioncheck import (
        CASES,
        EMPTY_LOG_ACTIONS,
        PRE_RUN_PAIRS,
        SHIP_CHECK_CASES,
        ActionCase,
        cases,
    )
    from shipcheck.judge import SCENARIOS

    from mu_spec.declarations import ACTIONS

    names = {spec.name for spec in ACTIONS}
    assert len(names) == 8
    assert set(CASES) | set(SHIP_CHECK_CASES) == names
    assert set(CASES) & set(SHIP_CHECK_CASES) == {"emit_tickets"}
    assert "rollback_tickets" not in CASES

    for action, scenarios in SHIP_CHECK_CASES.items():
        for name in scenarios:
            assert name in SCENARIOS, (action, name)

    cs = cases()
    # a cases() also expanding SHIP_CHECK_CASES gives 50, rollback_tickets ones among them
    assert len(cs) == 39
    assert [len(CASES[a]) for a in CASES] == list(CASE_COUNTS)
    # a cases() iterating CASES keys sorted puts emit_tickets second, not ratify
    assert [(c.action, c.case) for c in cs] == [(a, k) for a in CASES for k in CASES[a]]
    assert not [c for c in cs if c.action == "rollback_tickets"]

    for key in CASES:
        assert len(CASES[key]) >= 3, key

    joined = {"+".join(pair) for pair in PRE_RUN_PAIRS}
    for name in PAIR_CASES:
        assert name in CASES["emit_tickets"], name
        assert name in joined, name

    assert set(EMPTY_LOG_ACTIONS) == set(CASES) - {"emit_tickets"}

    for c in cs:
        assert isinstance(c, ActionCase)
        assert isinstance(c.store_prep, str) and c.store_prep, (c.action, c.case)


def test_log_empty_judging(tmp_path, monkeypatch):
    import actioncheck
    from shipcheck import judge
    from startcheck.runner import ENTRY_FILE, UnitCommand

    from mu_spec.declarations import ACTIONS

    # the bodies are masked by the Ship check's own mask, not a copy of it
    assert actioncheck.mask is judge.mask

    set_repo = tuple(c for c in actioncheck.cases() if c.action == "set_repo")
    assert [c.case for c in set_repo] == list(actioncheck.CASES["set_repo"])
    (ok,) = [c for c in set_repo if c.case == "ok"]
    (spec,) = [s for s in ACTIONS if s.name == "set_repo"]
    route = "/" + re.escape(spec.path.lstrip("/")).replace(re.escape("{project}"), "[^/]+")
    ok_body = json.dumps(dict(ok.body))

    installs = (fake_install(tmp_path / "running_install", False, route, ok_body),
                fake_install(tmp_path / "rebuilt_install", True, route, ok_body))
    # laid out as launch starts a unit: a package __main__ alone would never reach /health
    for install in installs:
        assert os.path.isfile(os.path.join(install, *ENTRY_FILE)) is True, install
        assert os.path.exists(os.path.join(install, "mu_spec", "__main__.py")) is False, install
    running_fake = UnitCommand("running", installs[0])
    rebuilt_fake = UnitCommand("rebuilt", installs[1])
    root, store, prompts = scratch(tmp_path)

    # restricted to the set_repo cases, whichever of the two tables run reads them from
    monkeypatch.setattr(actioncheck, "CASES", {"set_repo": actioncheck.CASES["set_repo"]})
    monkeypatch.setattr(actioncheck, "cases", lambda: set_repo)

    verdicts = actioncheck.run(running_fake, rebuilt_fake, root, store, prompts, dict(os.environ))

    judged = [v for v in verdicts if v.action == "set_repo"]
    assert len(judged) == 5
    assert [v.case for v in judged] == list(actioncheck.CASES["set_repo"])
    by_case = {v.case: v for v in judged}

    # only the rebuilt fake sends the POST: a check reading the running unit's log alone passes it
    v = by_case["ok"]
    assert v.log_empty is False, v
    assert v.passed is False, v
    assert v.status_match is True, v
    assert v.body_match is True, v
    assert v.record_match is True, v

    # both fakes send GET /user on every read: a check keeping IDENTITY_REQUEST fails all of these
    for name, v in by_case.items():
        if name == "ok":
            continue
        assert v.log_empty is True, v
        assert v.passed is True, v


def L(at, t="a") -> bytes:
    """One cut-log-like line. ensure_ascii=False keeps a U+2028 in t as the raw character (for an ASCII t
    the bytes are json.dumps' defaults exactly), so step 4's line holds a break splitlines would split on."""
    return json.dumps({"seq": 1, "at": at, "t": t}, ensure_ascii=False).encode()


def files_under(root: str) -> dict[str, bytes]:
    """Every regular file under root by its '/'-separated relative path, with its bytes."""
    top = Path(root)
    return {p.relative_to(top).as_posix(): p.read_bytes() for p in top.rglob("*") if p.is_file()}


def test_record_judging_and_prepare(tmp_path):
    from actioncheck import (
        CASE_PROJECT,
        case_project,
        cases,
        mask,
        masked_file,
        prepare,
        project_dir,
        record_equal,
        stored_files,
    )
    from shipcheck import judge
    from shipcheck.judge import SCENARIO_PROJECT
    from startcheck.runner import restore
    from startcheck.variants import STORE

    from mu_spec.codec import PROPOSAL_NAME
    from mu_spec.outside import PROJECTS_SUBDIR

    base = {
        "m.json": b'{"project": "x", "delegation": {"enabled": true, "at": 1.5}}',
        "c.jsonl": L(2.0) + b"\n" + L(3.0) + b"\n",
        PROPOSAL_NAME: b'{"status": "none"}',
        "b/h.jsonl": b'{"id": "B-01"}\n',
    }

    # 1. absent projects, and a record against its own copy
    assert record_equal(None, None) is True
    assert record_equal(None, {}) is False
    assert record_equal({}, None) is False
    assert record_equal(base, dict(base)) is True

    # 2. only time values differ: a raw-byte comparison says False
    timed = {**base, "m.json": b'{"project": "x", "delegation": {"enabled": true, "at": 9.5}}',
             "c.jsonl": L(8.0) + b"\n" + L(8.0) + b"\n"}
    assert record_equal(base, timed) is True

    # 3. every other stored byte stays compared, over every file of the project
    assert record_equal(base, {**base, PROPOSAL_NAME: b'{"status": "pending"}'}) is False
    assert record_equal(base, {**base, "b/h.jsonl": b'{"id": "B-02"}\n'}) is False
    assert record_equal(base, {**base, "z": b"{}"}) is False
    assert record_equal({**base, "z": b"{}"}, base) is False
    reordered = json.dumps({"at": 2.0, "seq": 1, "t": "a"}).encode()
    assert json.loads(reordered) == json.loads(L(2.0))
    assert record_equal(base, {**base, "c.jsonl": reordered + b"\n" + L(3.0) + b"\n"}) is False

    # 4. only b'\n' splits a line: a U+2028 inside a string is not a break
    t = "a" + chr(0x2028) + "b"
    U, U2 = L(2.0, t), L(7.0, t)
    assert json.loads(U)["t"] == t
    assert len(U.decode().splitlines()) == 2
    assert record_equal({"c.jsonl": U + b"\n"}, {"c.jsonl": U2 + b"\n"}) is True

    # 5. a piece that is not JSON is kept as it is; one JSON value goes through the Ship check's mask
    assert masked_file(b"torn{\n") == b"torn{\n"
    assert record_equal({"c": b"torn{"}, {"c": b"torn}"}) is False
    assert mask is judge.mask
    assert masked_file(b'{"at": 1}') == mask(b'{"at": 1}')

    # 6. the project's directory in the store copy, read whole
    root = str(tmp_path / "files")
    assert project_dir(root, "p") == os.path.join(root, STORE, PROJECTS_SUBDIR, "p")
    folder = Path(project_dir(root, "p"))
    (folder / "d").mkdir(parents=True)
    (folder / "a").write_bytes(b"first\n")
    (folder / "d" / "e").write_bytes(b'{"at": 1}')
    assert stored_files(root, "p") == {"a": b"first\n", "d/e": b'{"at": 1}'}
    assert stored_files(root, "q") is None

    # 7. the one case project, and a name no prepared copy holds for unknown_project
    assert CASE_PROJECT is SCENARIO_PROJECT
    store, prompts = tmp_path / "pristine_store", tmp_path / "pristine_prompts"
    (store / PROJECTS_SUBDIR).mkdir(parents=True)
    prompts.mkdir()
    (prompts / "default.md").write_bytes(b"d")
    check = str(tmp_path / "check")
    for c in cases():
        if c.case != "unknown_project":
            assert case_project(c) == CASE_PROJECT, (c.action, c.case)
            continue
        restore(check, str(store), str(prompts))
        prepare(c.store_prep, check)
        name = case_project(c)
        assert name != CASE_PROJECT, (c.action, c.case)
        assert not os.path.exists(project_dir(check, name)), (c.action, c.case, name)

    # 8. prepare's domain, and no project overwritten; each refusal leaves the files as they were
    restore(check, str(store), str(prompts))
    before = files_under(check)
    with pytest.raises(KeyError):
        prepare("nope", check)
    assert files_under(check) == before
    first = cases()[0].store_prep
    prepare(first, check)
    before = files_under(check)
    assert os.path.isdir(project_dir(check, CASE_PROJECT))
    with pytest.raises(ValueError):
        prepare(first, check)
    assert files_under(check) == before


@pytest.mark.acceptance
def test_actions_match_running_unit(tmp_path):
    from actioncheck import cases, run
    from startcheck.runner import UnitCommand

    running = UnitCommand("running", reference_install())
    rebuilt = UnitCommand("rebuilt", str(REPO_ROOT))
    root, store, prompts = scratch(tmp_path)
    own_env = dict(os.environ)

    verdicts = run(running, rebuilt, root, store, prompts, own_env)

    assert len(verdicts) == 39
    assert [(v.action, v.case) for v in verdicts] == [(c.action, c.case) for c in cases()]

    failing = []
    for v in verdicts:
        if v.passed is not True or false_terms(v):
            failing.append(f"{v.action} / {v.case}: false {false_terms(v)}, passed {v.passed}, "
                           f"running {v.running_answer!r}, rebuilt {v.rebuilt_answer!r}")
    assert not failing, "\n".join(failing)
