"""S-930 against the running unit: its numbering, its next issue identifier, and the bytes both units write.

Through S-868's harness (tests.acceptance.differential): each unit is started alone on its own
restored copy of the acceptance store, reached only over HTTP, and its store is read from disk after
the calls. Numbering is learnt from the running unit's own refusals over a copy with a line that does
not parse ('line {n}: not valid JSON: {detail}', '{location}:{n} is not valid JSON: {detail}',
'{location}:{n} is not an emission: {detail}'). Written bytes are compared with every stored 'at'
number set equal. The codec is imported inside each test.
"""

import json
import os
import re
import shutil
import sys
from pathlib import Path

import pytest

ACTOR = "s930"
BAD = b"{bad"
AT_NUMBER = re.compile(rb'("at"\s*:\s*)-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?')
ENTRY_REFUSAL = re.compile(r"^line (\d+): not valid JSON: (.*)$", re.S)
LOG_REFUSAL = re.compile(r"^(.*):(\d+) is not (valid JSON|an emission): (.*)$", re.S)


def masked(data: bytes | None) -> bytes | None:
    """data with every 'at' number written as 0."""
    return None if data is None else AT_NUMBER.sub(rb"\g<1>0", data)


def read(path: Path) -> bytes | None:
    return path.read_bytes() if path.is_file() else None


def decode(raw: bytes) -> object:
    try:
        return json.loads(raw)
    except ValueError:
        return None


def ok(answer) -> bool:
    return 200 <= answer.status < 300


def field(answer, name: str) -> object:
    doc = decode(answer.body)
    return doc.get(name) if isinstance(doc, dict) else None


def project_reads(u) -> list[str]:
    tools = json.loads(u.request("GET", "/tools").body)["tools"]
    return [t["name"] for t in tools if t["method"] == "GET" and re.findall(r"\{([^{}]+)\}", t["path"]) == ["project"]]


def errors(u, project: str) -> list[str]:
    """The 'error' texts of every project-only read of project that is refused."""
    out = []
    for name in project_reads(u):
        e = field(u.tool(name, project=project), "error")
        if isinstance(e, str):
            out.append(e)
    return out


def act(u, name: str, project: str, body: dict):
    acts = json.loads(u.request("GET", "/actions").body)["actions"]
    found = [a for a in acts if a.get("name") == name]
    assert len(found) == 1, f"{u.label}: GET /actions declares no single action {name!r}"
    return u.request(found[0]["method"], "/" + found[0]["path"].lstrip("/").replace("{project}", project), body)


def chosen(codec, store: Path):
    """The first project holding both project logs, a top-level and a nested FILE_LINES file."""
    for d in sorted(p for p in store.iterdir() if p.is_dir()):
        if not all((d / n).is_file() for n in codec.PROJECT_LOGS):
            continue
        rels = [p.relative_to(d).as_posix() for p in sorted(d.rglob("*")) if p.is_file()]
        lines = [r for r in rels if codec.stored_form(r) == codec.FILE_LINES]
        top = next((r for r in lines if "/" not in r), None)
        nested = next((r for r in lines if "/" in r), None)
        if top and nested:
            return d.name, top, nested
    pytest.fail(f"no project of {store} holds both project logs and top-level and nested entry files", pytrace=False)


def corrupt(path: Path) -> bytes:
    """Two blank lines and a line that does not parse appended; the new bytes."""
    data = path.read_bytes() + b"\n\n" + BAD + b"\n"
    path.write_bytes(data)
    return data


def held_bad(lines):
    bad = [ln for ln in lines if ln.doc is None]
    assert len(bad) == 1, f"the codec holds {len(bad)} unparsed lines, not the one planted"
    return bad[0]


def test_numbering_as_the_running_unit(acceptance_inputs, tmp_path):
    """S-930#6, S-930#9, S-930#5: entry-file, cut-log and Ship-log lines are numbered as the running unit numbers them,
    with its parser detail, and the running unit reads the entry files stored_form holds."""
    from mu_spec import codec
    from tests.acceptance.differential import unit_session_over

    staged = Path(acceptance_inputs.staged_store) / "projects"
    project, top, nested = chosen(codec, staged)
    cut, ship = codec.PROJECT_LOGS
    plans = {"A": [top], "B": [nested, cut], "C": [ship]}
    failures = []
    for label, rels in plans.items():
        src = tmp_path / f"src-{label}"
        shutil.copytree(staged, src)
        planted = {rel: corrupt(src / project / rel) for rel in rels}
        with unit_session_over(acceptance_inputs, "running", str(tmp_path / f"chk-{label}"), str(src)) as u:
            said = errors(u, project)
        for rel, data in planted.items():
            if rel in codec.PROJECT_LOGS:
                hits = [m for m in map(LOG_REFUSAL.match, said) if m and m.group(1).replace("\\", "/").endswith("/" + rel)]
                if not hits:
                    failures.append(f"{rel}: the running unit gave no '{{location}}:{{n}}' refusal: {said}")
                    continue
                n, detail = int(hits[0].group(2)), hits[0].group(4)
                line = held_bad(codec.decode_project_log(str(src / project / rel), data).lines)
            else:
                hits = [m for m in map(ENTRY_REFUSAL.match, said) if m]
                if not hits:
                    failures.append(f"{rel}: the running unit gave no 'line {{n}}' refusal, so it does not read it: {said}")
                    continue
                n, detail = int(hits[0].group(1)), hits[0].group(2)
                line = held_bad(codec.decode_stored_file(rel, str(src / project / rel), data).lines)
            if line.n != n:
                failures.append(f"{rel}: the codec numbers the planted line {line.n}, the running unit {n}")
            if line.detail != detail:
                failures.append(f"{rel}: the codec's detail {line.detail!r}, the running unit's {detail!r}")
            if line.raw != BAD:
                failures.append(f"{rel}: the planted line's raw is {line.raw!r}")
    assert not failures, "\n".join(failures)


def test_next_issue_id_as_the_running_unit(acceptance_inputs, tmp_path):
    """S-930#31: next_issue_id of the copy's issue log is the identifier the running unit's next raise_issue gives."""
    from mu_spec import codec
    from tests.acceptance.differential import unit_session

    staged = Path(acceptance_inputs.staged_store) / "projects"
    want = codec.next_issue_id(codec.decode_issues(codec.issues_path(staged).read_bytes()))
    with unit_session(acceptance_inputs, "running", str(tmp_path / "chk")) as u:
        projects = field(u.tool("list_projects"), "projects")
        assert isinstance(projects, list) and projects, "list_projects names no project"
        project = projects[0] if isinstance(projects[0], str) else projects[0]["name"]
        rows = field(u.tool("get_spine", project=project), "spine")
        assert isinstance(rows, list) and rows, f"get_spine of {project} holds no row"
        raised = u.tool("raise_issue", project=project, target=rows[0]["id"], kind="additive", claim="s930", actor=ACTOR)
        after = read(codec.issues_path(Path(u.store_root)))
    assert ok(raised), f"raise_issue answered {raised.status}: {raised.body!r}"
    assert field(raised, codec.ISSUE_ID_KEY) == want, f"the running unit gave {raised.body[:200]!r}, the codec {want!r}"
    before = codec.issues_path(staged).read_bytes()
    assert after.startswith(before), "the running unit rewrote the issue log"
    added = codec.decode_issues(after[len(before):])
    assert [ln.doc[codec.ISSUE_ID_KEY] for ln in added.lines] == [want]


# ---------------------------------------------------------------- what both units write

NEW = "s930-new"


def _writes_sequence(codec, record):
    def seq(u):
        store = Path(u.store_root)
        steps = []

        def snap(step, answer):
            steps.append({
                "step": step,
                "status": answer.status,
                "body": answer.body,
                "proposal": read(store / NEW / codec.PROPOSAL_NAME),
                "manifest": read(codec.record_path(store, NEW)),
                "issues": read(codec.issues_path(store)) or b"",
            })
            return answer

        posted = snap("post_request", u.tool("post_request", type="initiate", title="s930", project=NEW, actor=ACTOR))
        m = field(posted, "message_id")
        snap("create_project", u.tool("create_project", project=NEW, in_response_to=m, actor=ACTOR))
        a1 = snap("amend I", u.tool("submit_amendment", project=NEW, in_response_to=m, actor=ACTOR,
                                    entries=[{"layer": "I", "title": "i"}]))
        (i,) = field(a1, "created") or ["I-missing"]
        a2 = snap("amend B", u.tool("submit_amendment", project=NEW, in_response_to=m, actor=ACTOR,
                                    entries=[{"layer": "B", "title": "b0", "derives_from": [i]},
                                             {"layer": "B", "title": "b1", "derives_from": [i]}]))
        b0, b1 = (field(a2, "created") or ["B-missing", "B-missing"])[:2]
        snap("submit_proposal 1", u.tool("submit_proposal", project=NEW, actor=ACTOR, note="p1", proposal={"x": [b0, b1]}))
        snap("reject", act(u, "reject", NEW, {"note": "no"}))
        snap("submit_proposal 2", u.tool("submit_proposal", project=NEW, actor=ACTOR, note="p2",
                                         proposal={"x": [b0], "y": [b1]}))
        snap("ratify", act(u, "ratify", NEW, {}))
        r1 = snap("raise_issue 1", u.tool("raise_issue", project=NEW, target=b0, kind="additive", claim="c1", actor=ACTOR))
        snap("close_issue", u.tool("close_issue", project=NEW, iid=field(r1, "id"), status="rejected", note="not a fault",
                                   actor=ACTOR))
        r2 = snap("raise_issue 2", u.tool("raise_issue", project=NEW, target=b1, kind="additive", claim="c2", actor=ACTOR))
        snap("amend citing the issue", u.tool("submit_amendment", project=NEW, in_response_to=field(r2, "id"), actor=ACTOR,
                                              entries=[{"layer": "B", "title": "b2", "derives_from": [i]}],
                                              closes_issue=True))
        record[u.label] = steps
        return []

    return seq


@pytest.fixture(scope="module")
def writes(acceptance_inputs, tmp_path_factory):
    """{label: [step snapshot, ...]} for the same calls on the running and then the rebuilt unit."""
    from mu_spec import codec
    from tests.acceptance.differential import differential

    record: dict = {}
    differential(acceptance_inputs, str(tmp_path_factory.mktemp("s930_writes")), _writes_sequence(codec, record))
    running = record["running"]
    for s in running:
        assert 200 <= s["status"] < 300, f"running unit: {s['step']} answered {s['status']}: {s['body'][:300]!r}"
    return record


def _compare(writes, key: str, steps: tuple[str, ...]) -> list[str]:
    running, rebuilt = writes["running"], writes["rebuilt"]
    assert [s["step"] for s in rebuilt] == [s["step"] for s in running], "the rebuilt unit did not run every step"
    failures = []
    for a, b in zip(running, rebuilt):
        if a["step"] not in steps:
            continue
        if a["status"] != b["status"]:
            failures.append(f"{a['step']}: status {a['status']} (running) vs {b['status']} (rebuilt): {b['body'][:200]!r}")
        if masked(a[key]) != masked(b[key]):
            failures.append(f"{a['step']}: {key} bytes differ: {a[key]!r} (running) vs {b[key]!r} (rebuilt)")
    return failures


def test_proposal_states_equal_running(writes):
    """S-930#7: the proposal states written for submit_proposal, ratify and reject equal the running unit's bytes."""
    steps = ("submit_proposal 1", "reject", "submit_proposal 2", "ratify")
    for s in writes["running"]:
        if s["step"] in steps[:1]:
            assert s["proposal"] is not None, "the running unit wrote no proposal state at the codec's PROPOSAL_NAME"
    failures = _compare(writes, "proposal", steps)
    assert not failures, "\n".join(failures)


def test_records_equal_running(writes):
    """S-930#27: the manifest the rebuilt unit writes equals the running unit's bytes after every step."""
    steps = tuple(s["step"] for s in writes["running"])
    assert writes["running"][-1]["manifest"] is not None, "the running unit's record is not at record_path"
    failures = _compare(writes, "manifest", steps)
    assert not failures, "\n".join(failures)


def test_issue_log_appends_equal_running(writes):
    """S-930#38: raise_issue, close_issue and an issue-citing submit_amendment append equal issue-log bytes."""
    running, rebuilt = writes["running"], writes["rebuilt"]
    steps = ("raise_issue 1", "close_issue", "raise_issue 2", "amend citing the issue")
    failures = []
    for i in range(1, min(len(running), len(rebuilt))):
        a0, a1, b0, b1 = running[i - 1], running[i], rebuilt[i - 1], rebuilt[i]
        if a1["step"] not in steps:
            continue
        assert a1["issues"].startswith(a0["issues"]), f"running unit: {a1['step']} rewrote the issue log"
        added_a = a1["issues"][len(a0["issues"]):]
        assert added_a, f"running unit: {a1['step']} appended nothing to the issue log"
        if not b1["issues"].startswith(b0["issues"]):
            failures.append(f"{a1['step']}: the rebuilt unit rewrote the issue log")
            continue
        added_b = b1["issues"][len(b0["issues"]):]
        if masked(added_a) != masked(added_b):
            failures.append(f"{a1['step']}: appended {added_a!r} (running) vs {added_b!r} (rebuilt)")
    assert not failures, "\n".join(failures)


@pytest.mark.skipif(sys.platform != "win32", reason="S-930#29 is judged on win32")
def test_cut_logs_equal_on_win32(acceptance_inputs, tmp_path):
    """S-930#29: on win32, cut_units on both units over equal copies leaves byte-equal cut logs once 'at' is equal."""
    from mu_spec import codec
    from tests.acceptance.differential import differential

    record: dict = {}

    def seq(u):
        store = Path(u.store_root)
        out = {}
        projects = field(u.tool("list_projects"), "projects") or []
        for p in sorted(x if isinstance(x, str) else x["name"] for x in projects):
            before = read(store / p / codec.CUT_LOG_NAME)
            answer = act(u, "cut_units", p, {"note": "s930"})
            out[p] = (answer.status, before, read(store / p / codec.CUT_LOG_NAME))
        record[u.label] = out
        return []

    differential(acceptance_inputs, str(tmp_path), seq)
    running, rebuilt = record["running"], record["rebuilt"]
    grown = [p for p, (status, before, after) in running.items() if 200 <= status < 300 and after != before]
    assert grown, f"no cut_units grew a cut log on the running unit: {running}"
    assert any(b"\r\n" in running[p][2][len(running[p][1] or b""):] for p in grown), "the running unit's cut line is not CRLF-ended"
    failures = []
    for p, (status, _before, after) in running.items():
        r_status, _r_before, r_after = rebuilt.get(p, (None, None, None))
        if status != r_status:
            failures.append(f"{p}: cut_units status {status} (running) vs {r_status} (rebuilt)")
        if masked(after) != masked(r_after):
            failures.append(f"{p}: cut logs differ once 'at' is set equal")
    assert not failures, "\n".join(failures)
