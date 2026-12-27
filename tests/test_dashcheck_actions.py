"""The action page check: dashcheck.actions (S-857).

T-921 runs the check end to end, the shipped page against the rebuilt unit on the acceptance copy;
T-922 builds six page variants, each one change to the page source, and requires each to fail by the
mode its walk names; T-925 pins scenarios() to the declared lists and prepared_project to the one
project a preparation raised; T-924 applies every preparation scenarios() uses to a restored acceptance
copy and requires it to raise exactly one project the rebuilt unit lists; T-923 pins ranked_projects
against a fake unit answering recorded list_projects and get_spine answers; T-919 ranks the acceptance
copy and compares with the reference unit's own reads; T-920 records the order of restore, preparation,
pressed project, launch and ranking inside run, the project each scenario's actions name, and the
'no answers' floor of an empty verdict list. Every unit started here is stopped, and every fake closed,
on every path.

The acceptance inputs are those of the acceptance inputs fixture (S-782): the reference install named by
MU_SPEC_REFERENCE_INSTALL, its prompts folder, and a staged store holding projects/ copied once from
MU_SPEC_ACCEPTANCE_STORE; this module lies outside tests/acceptance, so it stages them the same way
itself. Units are started through the shared launch (S-544) against a GitHub stand-in reset with the
empty-repository script. Modules under test are imported inside the test, so a module not yet written
fails only the tests that need it.
"""

import collections
import contextlib
import json
import os
import shutil
import subprocess
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parents[1]
DASHBOARD = REPO / "dashboard"
REFERENCE_INSTALL_VAR = "MU_SPEC_REFERENCE_INSTALL"
ACCEPTANCE_STORE_VAR = "MU_SPEC_ACCEPTANCE_STORE"
EMPTY_REPO = "empty_repo"   # the Ship check scenario whose script every launch here answers with
# S-219 ACTION_NAMES, the seven actions every table is keyed by
ACTION_NAMES = ("ratify", "reject", "cut_units", "set_repo", "set_labels", "emit_tickets", "set_delegation")
CONDITIONS = ("quiet", "loaded")
CALL_TIMEOUT_S = 30.0
BUILD_TIMEOUT_S = 120.0


# --- the acceptance inputs ---------------------------------------------------------------------------

class Acceptance:
    """The acceptance inputs and the action check's (S-805) verdicts, each made once per session on first use. Nothing is
    read in fixture setup: a test reaches them only after importing the modules it judges, so an unset
    variable never hides the absent implementation behind a setup error."""

    def __init__(self, tmp_path_factory):
        self.factory = tmp_path_factory
        self._inputs = None
        self._verdicts = None

    def inputs(self):
        """running_install, staged_store and pristine_prompts, as S-782's acceptance_inputs gives them."""
        if self._inputs is None:
            running_install = os.environ.get(REFERENCE_INSTALL_VAR)
            if not running_install:
                pytest.fail(f"{REFERENCE_INSTALL_VAR} is not set: the acceptance checks need it", pytrace=False)
            if not os.path.isdir(running_install):
                pytest.fail(f"{REFERENCE_INSTALL_VAR}={running_install!r} does not name a directory",
                            pytrace=False)
            pristine_projects = os.environ.get(ACCEPTANCE_STORE_VAR)
            if not pristine_projects:
                pytest.fail(f"{ACCEPTANCE_STORE_VAR} is not set: the acceptance checks need it", pytrace=False)
            if not os.path.isdir(pristine_projects):
                pytest.fail(f"{ACCEPTANCE_STORE_VAR}={pristine_projects!r} does not name a directory",
                            pytrace=False)
            staged = self.factory.mktemp("staged_store")
            shutil.copytree(pristine_projects, staged / "projects")
            self._inputs = SimpleNamespace(
                running_install=os.path.abspath(running_install), staged_store=str(staged),
                pristine_prompts=os.path.join(os.path.abspath(running_install), "prompts"))
        return self._inputs

    def action_verdicts(self):
        """S-805 run's verdicts over the running and the rebuilt unit, run once before the page check."""
        if self._verdicts is None:
            from actioncheck import run
            from startcheck.ownenv import own_env
            from startcheck.runner import UnitCommand

            inputs = self.inputs()
            running = UnitCommand("running", inputs.running_install)
            rebuilt = UnitCommand("rebuilt", str(REPO))
            root = self.factory.mktemp("action_check")
            self._verdicts = run(running, rebuilt, str(root), inputs.staged_store, inputs.pristine_prompts,
                                 own_env())
        return self._verdicts


@pytest.fixture(scope="session")
def acceptance(tmp_path_factory):
    return Acceptance(tmp_path_factory)


def check_root(tmp_path, name="check"):
    root = tmp_path / name
    root.mkdir()
    return str(root)


# --- HTTP over the declared tools ----------------------------------------------------------------------

def tool(name):
    from mu_spec.declarations import TOOLS

    (spec,) = [t for t in TOOLS if t.name == name]
    return spec.method, "/" + spec.path.lstrip("/")


def tool_path(name, project=None):
    method, path = tool(name)
    if project is not None:
        path = path.replace("{project}", urllib.parse.quote(project, safe=""))
    return method, path


def action_path(action, project):
    """The S-396 ACTIONS path of action with project filled in, no leading '/'."""
    from mu_spec.declarations import ACTIONS

    (spec,) = [a for a in ACTIONS if a.name == action]
    return spec.path.lstrip("/").replace("{project}", project)


def http_call(port, method, path, body=None):
    """One request with a JSON body ({} when none is given); (status, body bytes)."""
    import http.client

    from startcheck.runner import REACH_HOST

    data = json.dumps({} if body is None else body).encode("utf-8")
    conn = http.client.HTTPConnection(REACH_HOST, port, timeout=CALL_TIMEOUT_S)
    try:
        conn.request(method, path, body=data, headers={"Content-Type": "application/json"})
        answer = conn.getresponse()
        return answer.status, answer.read()
    finally:
        conn.close()


def listing_field(doc):
    """The one list-valued top-level field of an answer: the project listing, or the entry listing."""
    fields = [k for k, v in doc.items() if isinstance(v, list)]
    assert len(fields) == 1, ("the answer holds no single listing", doc)
    return fields[0]


def read_json(port, name, project=None):
    status, body = http_call(port, *tool_path(name, project))
    assert status == 200, (name, project, status, body)
    doc = json.loads(body)
    assert isinstance(doc, dict), (name, project, doc)
    return doc


def listed_projects(port):
    doc = read_json(port, "list_projects")
    return list(doc[listing_field(doc)])


def entry_count(port, project):
    doc = read_json(port, "get_spine", project)
    return len(doc[listing_field(doc)])


def restored(tmp_path, name, inputs, store_prep=None):
    """A check root under tmp_path restored from the staged store by S-692's restore, then, when
    store_prep is given, raised by S-805's prepare."""
    from startcheck.runner import restore

    root = check_root(tmp_path, name)
    restore(root, inputs.staged_store, inputs.pristine_prompts)
    if store_prep is not None:
        from actioncheck import prepare

        prepare(store_prep, root)
    return root


@contextlib.contextmanager
def unit_on(cmd, root):
    """cmd started through the shared launch on root as it lies, against a GitHub stand-in reset with the
    empty-repository script; stopped, and the stand-in closed, on leaving."""
    from shipcheck.judge import scenario
    from shipcheck.launch import launch
    from shipcheck.standin import StandIn
    from startcheck.ownenv import own_env
    from startcheck.runner import stop

    standin = StandIn()
    try:
        standin.reset(scenario(EMPTY_REPO).script)
        started = launch(cmd, root, own_env(), standin)
        try:
            yield started
        finally:
            stop(started)
    finally:
        standin.close()


def stored_tree(root):
    """Relative path -> bytes of every file under root."""
    out = {}
    for dirpath, _, files in os.walk(root):
        for f in files:
            full = os.path.join(dirpath, f)
            out[os.path.relpath(full, root)] = Path(full).read_bytes()
    return out


def rebuilt_unit():
    from startcheck.runner import UnitCommand

    return UnitCommand("rebuilt", str(REPO))


def reference_unit(inputs):
    from startcheck.runner import UnitCommand

    return UnitCommand("running", inputs.running_install)


# --- page variants --------------------------------------------------------------------------------------

def shipped_function(source, name, wrapper):
    """source with its exported function name renamed <name>__shipped and wrapper, a new export, appended."""
    head = f"export function {name}("
    assert source.count(head) == 1, f"the page source does not declare {head!r} once"
    return source.replace(head, f"function {name}__shipped(") + "\n" + wrapper + "\n"


def give_up_classify(status, outcome):
    return f"""export function classifyAction(action: any, result: any): any {{
  if (result.kind === "answer" && result.status === {status}) {{
    return {outcome};
  }}
  return classifyAction__shipped(action, result);
}}"""


V3_CLASSIFY = """export function classifyAction(action: any, result: any): any {
  if (result.kind === "no_answer" && result.reason === "network") {
    return { kind: "refused", status: 0, message: "Nothing was written." };
  }
  return classifyAction__shipped(action, result);
}"""

# an unknown outcome leaves the live record nc_available where the shipped tracker makes it nc_unavailable
V4_TRACK = """export function track(s: any, e: any): any {
  const t = track__shipped(s, e);
  if (e.type !== "outcome") return t;
  const keys = new Map(t.state.keys);
  let changed = false;
  for (const [k, K] of t.state.keys as Map<string, any>) {
    const before: any = s.keys.get(k);
    if (K.live && K.live.id === e.id && K.live.status === "nc_unavailable"
        && before && before.live && before.live.id === e.id && before.live.status === "waiting") {
      keys.set(k, { ...K, live: { ...K.live, status: "nc_available" } });
      changed = true;
    }
  }
  return changed ? { ...t, state: { ...t.state, keys } } : t;
}"""

# a press from another screen than the held record's meets no live record, as if keyed by screen too
V5_TRACK = """export function track(s: any, e: any): any {
  if (e.type === "press") {
    const k = JSON.stringify([e.project, e.action]);
    const K: any = s.keys.get(k);
    if (K && K.live && K.live.screen !== e.screen
        && (K.live.status === "waiting" || K.live.status === "nc_unavailable")) {
      const keys = new Map(s.keys);
      keys.set(k, { ...K, live: null, earlier: [...K.earlier, K.live] });
      return track__shipped({ ...s, keys }, e);
    }
  }
  return track__shipped(s, e);
}"""

V6_FORMS = """export const REFUSAL_FORMS: any = {
  ...REFUSAL_FORMS__shipped,
  set_repo: [
    { ...REFUSAL_FORMS__shipped.set_repo[0], pattern: "^z" + REFUSAL_FORMS__shipped.set_repo[0].pattern.slice(1) },
    ...REFUSAL_FORMS__shipped.set_repo.slice(1),
  ],
};"""


def drift_forms(source):
    head = "export const REFUSAL_FORMS"
    assert source.count(head) == 1, f"the page source does not declare {head!r} once"
    return source.replace(head, "const REFUSAL_FORMS__shipped") + "\n" + V6_FORMS + "\n"


def variant_edits(give_up_status):
    """name -> (page source file, its edit)."""
    confirmed = '{ kind: "confirmed", body: result.body }'
    refused = ('{ kind: "refused", status: result.status, '
               'message: String(result.body && (result.body as any).error) }')
    return {
        "V1": ("src/outcome.ts",
               lambda s: shipped_function(s, "classifyAction", give_up_classify(give_up_status, confirmed))),
        "V2": ("src/outcome.ts",
               lambda s: shipped_function(s, "classifyAction", give_up_classify(give_up_status, refused))),
        "V3": ("src/outcome.ts", lambda s: shipped_function(s, "classifyAction", V3_CLASSIFY)),
        "V4": ("src/tracker.ts", lambda s: shipped_function(s, "track", V4_TRACK)),
        "V5": ("src/tracker.ts", lambda s: shipped_function(s, "track", V5_TRACK)),
        "V6": ("src/outcome.ts", drift_forms),
    }


def build_variant(where, rel, edit):
    """(page source root, install root) of one variant: the page source copied with one edit, built by
    the page build (S-13) into its own page, and a copy of the rebuilt package serving that page."""
    from pagebuild.check import BUILD_COMMAND, OUT_PAGE, PAGE_PATH

    page_root = where / "page"
    shutil.copytree(DASHBOARD, page_root, ignore=shutil.ignore_patterns("node_modules", "out"))
    target = page_root / rel
    source = target.read_text(encoding="utf-8")
    changed = edit(source)
    assert changed != source, rel
    target.write_text(changed, encoding="utf-8")
    done = subprocess.run(list(BUILD_COMMAND), cwd=page_root, capture_output=True, text=True,
                          encoding="utf-8", timeout=BUILD_TIMEOUT_S, check=False)
    assert done.returncode == 0, (where.name, done.stdout, done.stderr)
    page = page_root / OUT_PAGE
    assert page.is_file(), (where.name, OUT_PAGE)

    install = where / "install"
    shutil.copytree(REPO / "mu_spec", install / "mu_spec", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copyfile(page, install / PAGE_PATH)
    return str(page_root), str(install)


# --- T-921 ------------------------------------------------------------------------------------------------

@pytest.mark.acceptance
def test_action_page_check_end_to_end(tmp_path, acceptance):
    from actioncheck import prepare
    from dashcheck.actions import prepared_project, run, scenarios
    from startcheck.ownenv import own_env

    inputs, action_verdicts = acceptance.inputs(), acceptance.action_verdicts()
    rebuilt = rebuilt_unit()

    # the copy's projects, listed on an unprepared restored copy
    with unit_on(rebuilt, restored(tmp_path, "listing", inputs)) as started:
        projects = listed_projects(started.port)
    # the scenarios' prepared projects, each from its preparation on a restored copy
    prepared = set()
    for i, store_prep in enumerate(dict.fromkeys(s.store_prep for s in scenarios())):
        root = restored(tmp_path, f"prep{i}", inputs, store_prep)
        prepared.add(prepared_project(root, inputs.staged_store))

    report = run(rebuilt, str(DASHBOARD), check_root(tmp_path), inputs.staged_store, inputs.pristine_prompts,
                 own_env(), action_verdicts, prepare)

    assert report.scenario_faults == (), "\n".join(report.scenario_faults)
    assert report.count_faults == (), "\n".join(report.count_faults)
    assert report.forms_faults == (), "\n".join(report.forms_faults)
    assert report.passed is True

    # a report timing only the pressed projects misses the copy's other projects
    expected = {(p, a, c) for p in projects for a in ACTION_NAMES for c in CONDITIONS}
    timed = [(p, a, c) for p, a, c, _ in report.answer_times]
    assert len(timed) == len(set(timed)), sorted(k for k, n in collections.Counter(timed).items() if n > 1)
    assert set(timed) == expected, sorted(set(timed) ^ expected)
    for p, a, c, t in report.answer_times:
        assert isinstance(t, float) and t >= 0.0, (p, a, c, t)

    for p, a, n in report.unknown_by_wait:
        assert isinstance(n, int) and not isinstance(n, bool) and n >= 0, (p, a, n)
        assert p in set(projects) | prepared and a in ACTION_NAMES, (p, a, n)


# --- T-922 ------------------------------------------------------------------------------------------------

@pytest.mark.acceptance
def test_page_variants_fail(tmp_path, acceptance):
    from actioncheck import prepare
    from dashcheck.actions import run
    from dashcheck.forms import read_tables
    from dashcheck.forward import NODE_GIVE_UP
    from startcheck.ownenv import own_env
    from startcheck.runner import UnitCommand

    inputs, action_verdicts = acceptance.inputs(), acceptance.action_verdicts()

    give_up_status, _ = NODE_GIVE_UP
    shipped = read_tables(str(DASHBOARD))["refusal_forms"]["set_repo"][0]
    assert shipped["pattern"].startswith("^"), shipped

    reports = {}
    for name, (rel, edit) in variant_edits(give_up_status).items():
        where = tmp_path / name
        where.mkdir()
        page_root, install = build_variant(where, rel, edit)
        if name == "V6":
            drifted = read_tables(page_root)["refusal_forms"]["set_repo"][0]
            assert drifted["name"] == shipped["name"], (drifted, shipped)
            assert drifted["pattern"] == "^z" + shipped["pattern"][1:] != shipped["pattern"], (drifted, shipped)
        reports[name] = run(UnitCommand("rebuilt", install), page_root, check_root(where),
                            inputs.staged_store, inputs.pristine_prompts, own_env(), action_verdicts, prepare)

    def names(faults, *words):
        return any(all(w in f for w in words) for f in faults)

    missed = []
    for name, report in reports.items():
        if report.passed is not False:
            missed.append(f"{name}: passed {report.passed!r}")
    # V1: done at once on the node's give-up, before any judged screen answer
    r = reports["V1"]
    if not (names(r.scenario_faults, "commit_give_up") and names(r.scenario_faults, "give_up_commit_late")):
        missed.append(f"V1: no commit_give_up and give_up_commit_late faults: {r.scenario_faults!r}")
    # V2: the node's error text drawn as a failure
    r = reports["V2"]
    if not names(r.scenario_faults, "commit_give_up"):
        missed.append(f"V2: no commit_give_up fault: {r.scenario_faults!r}")
    # V3: a dropped connection drawn as a failure
    r = reports["V3"]
    if not names(r.scenario_faults, "drop"):
        missed.append(f"V3: no drop fault: {r.scenario_faults!r}")
    # V4: the control available right after the give-up, before the relayed answer
    r = reports["V4"]
    if not names(r.scenario_faults, "give_up_commit_late"):
        missed.append(f"V4: no give_up_commit_late fault: {r.scenario_faults!r}")
    # V5: presses from order and ship while held raise received('cut_units') by 2
    r = reports["V5"]
    if not names(r.count_faults, "cut_units"):
        missed.append(f"V5: no cut_units count fault: {r.count_faults!r}")
    # V6: the drifted pattern differs from pattern_of of the template; no scenario reaches it
    r = reports["V6"]
    if not names(r.forms_faults, "set_repo", shipped["name"]):
        missed.append(f"V6: no forms fault naming set_repo and {shipped['name']}: {r.forms_faults!r}")
    if r.scenario_faults != () or r.count_faults != ():
        missed.append(f"V6: scenario or count faults: {r.scenario_faults!r} {r.count_faults!r}")
    assert not missed, "\n".join(missed)


# --- T-925 ------------------------------------------------------------------------------------------------

def test_scenarios_and_prepared_project(tmp_path):
    from actioncheck import cases
    from dashcheck.actions import prepared_project, scenarios
    from dashcheck.forward import MODES
    from mu_spec.declarations import ACTIONS
    from mu_spec.outside import PROJECTS_SUBDIR
    from shipcheck.judge import scenario
    from startcheck.variants import STORE

    acts = [spec.name for spec in ACTIONS if spec.name != "rollback_tickets"]
    ok = {c.action: c for c in cases() if c.case == "ok"}
    empty = scenario(EMPTY_REPO)
    assert len(acts) == 7 and len(MODES) == 4, (acts, MODES)
    # an action other than Ship whose 'ok' body is non-empty: a scenarios with empty values differs there
    assert any(dict(ok[a].body) for a in acts if a != "emit_tickets"), {a: ok[a].body for a in acts}

    # Part 1: action first, then mode, each in its declared order; 7 x 4 = 28 and no rollback_tickets
    sc = scenarios()
    assert [(s.action, s.mode) for s in sc] == [(a, m) for a in acts for m in MODES], \
        [(s.action, s.mode) for s in sc]
    assert not [s for s in sc if s.action == "rollback_tickets"]
    for s in sc:
        if s.action == "emit_tickets":
            # Ship takes the empty-repository preparation, never its 'ok' case's
            assert s.store_prep == empty.store_prep and dict(s.values) == {}, s
        else:
            assert s.store_prep == ok[s.action].store_prep, (s, ok[s.action])
            assert dict(s.values) == dict(ok[s.action].body), (s, ok[s.action])
    assert scenarios() == sc

    # Part 2: the one project added or changed, by bytes
    pristine = tmp_path / "pristine"
    originals = {
        Path(PROJECTS_SUBDIR, "alpha", "manifest.json"): b'{"n":1}',
        Path(PROJECTS_SUBDIR, "alpha", "cuts.jsonl"): b"x\n",
        Path(PROJECTS_SUBDIR, "beta", "manifest.json"): b'{"n":2}',
    }
    for rel, data in originals.items():
        (pristine / rel).parent.mkdir(parents=True, exist_ok=True)
        (pristine / rel).write_bytes(data)

    def case(name, *edits):
        root = tmp_path / name
        projects = root / STORE / PROJECTS_SUBDIR
        shutil.copytree(pristine / PROJECTS_SUBDIR, projects)
        for rel, data in edits:
            (projects / rel).parent.mkdir(parents=True, exist_ok=True)
            (projects / rel).write_bytes(data)
        return str(root)

    add_gamma = ("gamma/manifest.json", b"{}")
    rewrite_beta = ("beta/manifest.json", b'{"n":3}')   # the same 7 bytes long: a size check misses it
    add_alpha = ("alpha/extra.jsonl", b"y\n")
    assert len(rewrite_beta[1]) == len(originals[Path(PROJECTS_SUBDIR, "beta", "manifest.json")])

    outcomes = {}
    for name, edits, expected in (("C1", (add_gamma,), "gamma"), ("C2", (rewrite_beta,), "beta"),
                                  ("C3", (add_alpha,), "alpha"), ("C4", (), ValueError),
                                  ("C5", (rewrite_beta, add_alpha), ValueError)):
        root = case(name, *edits)
        if expected is ValueError:
            with pytest.raises(ValueError):
                prepared_project(root, str(pristine))
        else:
            outcomes[name] = prepared_project(root, str(pristine))
            assert outcomes[name] == expected, (name, outcomes[name], expected)
        for rel, data in originals.items():
            assert (pristine / rel).read_bytes() == data, (name, rel)
        assert {Path(p) for p in stored_tree(pristine)} == set(originals), name


# --- T-924 ------------------------------------------------------------------------------------------------

@pytest.mark.acceptance
def test_every_preparation_raises_one_project(tmp_path, acceptance):
    from dashcheck.actions import prepared_project, scenarios
    from mu_spec.outside import PROJECTS_SUBDIR
    from shipcheck.judge import scenario
    from startcheck.variants import STORE

    preps = list(dict.fromkeys(s.store_prep for s in scenarios()))
    assert preps and scenario(EMPTY_REPO).store_prep in preps, preps

    inputs = acceptance.inputs()
    pristine = stored_tree(inputs.staged_store)
    rebuilt = rebuilt_unit()
    for i, store_prep in enumerate(preps):
        root = restored(tmp_path, f"prep{i}", inputs, store_prep)
        try:
            project = prepared_project(root, inputs.staged_store)
        except ValueError as e:
            pytest.fail(f"{store_prep!r} raises no single project: {e}")
        assert os.path.isdir(os.path.join(root, STORE, PROJECTS_SUBDIR, project)), (store_prep, project)
        with unit_on(rebuilt, root) as started:
            listed = listed_projects(started.port)
        assert project in listed, (store_prep, project, listed)
        # a prepare writing into the pristine store changes its bytes
        assert stored_tree(inputs.staged_store) == pristine, store_prep


# --- T-923 ------------------------------------------------------------------------------------------------

class FakeUnit:
    """Answers list_projects and get_spine for the projects in spines at their declared method and path,
    404 to anything else; records every request as (method, path)."""

    def __init__(self, host, projects_doc, spines):
        self.lock = threading.Lock()
        self.requests = []
        routes = {tool_path("list_projects"): projects_doc}
        for project, doc in spines.items():
            routes[tool_path("get_spine", project)] = doc
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def handle_any(self):
                path = self.path.split("?", 1)[0]
                with fake.lock:
                    fake.requests.append((self.command, path))
                length = int(self.headers.get("Content-Length") or 0)
                if length:
                    self.rfile.read(length)
                doc = routes.get((self.command, path))
                status, body = (200, json.dumps(doc).encode("utf-8")) if doc is not None else (404, b"{}")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                self.handle_any()

            def do_POST(self):
                self.handle_any()

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer((host, 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.port = self.server.server_address[1]

    def seen(self):
        with self.lock:
            return list(self.requests)

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.mark.acceptance
def test_ranked_projects_order(tmp_path, acceptance):
    from dashcheck.actions import ranked_projects
    from startcheck.runner import REACH_HOST

    inputs = acceptance.inputs()

    # LP and SP recorded from the reference install on a restored acceptance copy
    with unit_on(reference_unit(inputs), restored(tmp_path, "running", inputs)) as started:
        lp = read_json(started.port, "list_projects")
        sp = None
        for project in lp[listing_field(lp)]:
            doc = read_json(started.port, "get_spine", project)
            if len(doc[listing_field(doc)]) >= 9:
                sp = doc
                break
    assert sp is not None, "no project of the acceptance copy lists at least 9 entries"
    lp_field, sp_field = listing_field(lp), listing_field(sp)

    def spine(n):
        return {**sp, sp_field: sp[sp_field][:n]}

    fake = FakeUnit(REACH_HOST, {**lp, lp_field: ["c", "b", "a"]}, {"c": spine(9), "b": spine(5), "a": spine(9)})
    try:
        empty = FakeUnit(REACH_HOST, {**lp, lp_field: []}, {})
        try:
            # (-count, name): a, c, b; name order alone gives a, b, c; the listing's order on ties c, a, b;
            # ascending count b, a, c
            assert ranked_projects(fake.port) == ("a", "c", "b")
            # one list_projects and one get_spine per listed project, each at its declared method and path
            seen = fake.seen()
            assert len(seen) == 4 and sorted(seen) == sorted(
                [tool_path("list_projects")] + [tool_path("get_spine", p) for p in "cba"]), seen

            with pytest.raises(ValueError):
                ranked_projects(empty.port)
        finally:
            empty.close()
    finally:
        fake.close()


# --- T-919 ------------------------------------------------------------------------------------------------

@pytest.mark.acceptance
def test_ranked_projects_on_the_copy(tmp_path, acceptance):
    from dashcheck.actions import ranked_projects
    from startcheck.variants import STORE

    inputs = acceptance.inputs()

    # EXPECT from the reference unit alone, on its own copy
    with unit_on(reference_unit(inputs), restored(tmp_path, "running", inputs)) as started:
        names = listed_projects(started.port)
        counts = {p: entry_count(started.port, p) for p in names}
    expect = tuple(sorted(names, key=lambda p: (-counts[p], p)))
    assert expect, "the acceptance copy lists no project"

    rebuilt_root = restored(tmp_path, "rebuilt", inputs)
    with unit_on(rebuilt_unit(), rebuilt_root) as started:
        ranked = ranked_projects(started.port)
    # a ranking by stored size or manifest order, or one keeping only the first few, differs from EXPECT
    assert isinstance(ranked, tuple), ranked
    assert ranked == expect, (ranked, expect, counts)

    # the ranking writes nothing
    staged = stored_tree(inputs.staged_store)
    copy = stored_tree(os.path.join(rebuilt_root, STORE))
    changed = sorted(rel for rel in set(staged) | set(copy) if staged.get(rel) != copy.get(rel))
    assert not changed, changed


# --- T-920 ------------------------------------------------------------------------------------------------

@pytest.mark.acceptance
def test_run_prepares_and_presses_the_prepared_project(tmp_path, acceptance, monkeypatch):
    import actioncheck
    from dashcheck import actions
    from startcheck.ownenv import own_env

    inputs = acceptance.inputs()

    events = []
    real_restore, real_launch = actions.restore, actions.launch
    real_prepared, real_ranked = actions.prepared_project, actions.ranked_projects
    real_forwarding = actions.ForwardingStandIn

    def restore(*args, **kwargs):
        events.append(("restore",))
        return real_restore(*args, **kwargs)

    def launch(*args, **kwargs):
        events.append(("launch",))
        return real_launch(*args, **kwargs)

    def prepared_project(*args, **kwargs):
        project = real_prepared(*args, **kwargs)
        events.append(("pressed_on", project))
        return project

    def ranked_projects(*args, **kwargs):
        ranked = real_ranked(*args, **kwargs)
        events.append(("ranked", ranked))
        return ranked

    class ForwardingStandIn(real_forwarding):
        def reset(self):
            events.append(("log", self.log()))
            return super().reset()

        def close(self):
            events.append(("log", self.log()))
            return super().close()

    def prepare(store_prep, root):
        events.append(("prepare", store_prep))
        actioncheck.prepare(store_prep, root)

    monkeypatch.setattr(actions, "restore", restore)
    monkeypatch.setattr(actions, "launch", launch)
    monkeypatch.setattr(actions, "prepared_project", prepared_project)
    monkeypatch.setattr(actions, "ranked_projects", ranked_projects)
    monkeypatch.setattr(actions, "ForwardingStandIn", ForwardingStandIn)

    report = actions.run(rebuilt_unit(), str(DASHBOARD), check_root(tmp_path), inputs.staged_store,
                         inputs.pristine_prompts, own_env(), action_verdicts=[], prepare=prepare)

    kinds = [e[0] for e in events]
    sc = actions.scenarios()
    preps = [i for i, k in enumerate(kinds) if k == "prepare"]
    # once per scenario, with that scenario's preparation; never once for all, never in the timing passes
    assert len(preps) == len(sc) == 28, (len(preps), len(sc))
    assert collections.Counter(events[i][1] for i in preps) == collections.Counter(s.store_prep for s in sc)

    for i in preps:
        before = [j for j in range(i) if kinds[j] == "restore"]
        assert before, ("no restore before prepare", i)
        assert "launch" not in kinds[before[-1] + 1:i], ("launched between restore and prepare", i)
        after = kinds[i + 1:]
        window = after[:after.index("restore")] if "restore" in after else after
        assert window.count("pressed_on") == 1, ("not one pressed project after prepare", i, window)
        assert "launch" in window[window.index("pressed_on") + 1:], ("no launch after the pressed project", i)

    # the timing passes rank the unprepared copy, after the last preparation
    ranks = [i for i, k in enumerate(kinds) if k == "ranked"]
    assert len(ranks) == 2, [events[i] for i in ranks]
    assert min(ranks) > preps[-1], ("ranked before the last preparation", ranks, preps[-1])

    # every action a scenario sends names the project its preparation raised
    for n, i in enumerate(preps):
        end = preps[n + 1] if n + 1 < len(preps) else ranks[0]
        span = events[i:end]
        (pressed,) = [e[1] for e in span if e[0] == "pressed_on"]
        sent = [f for e in span if e[0] == "log" for f in e[1] if f.kind == "action"]
        assert sent, ("scenario sent no action", n, events[i][1], pressed)
        for f in sent:
            assert f.path.lstrip("/") == action_path(f.action, pressed), (n, pressed, f.action, f.path)

    for a in ACTION_NAMES:
        assert any("no answers" in f and "running" in f and a in f for f in report.forms_faults), \
            (a, report.forms_faults)
    assert report.passed is False
