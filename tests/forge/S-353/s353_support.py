"""S-353 (S-943): shared helpers of the replay check's tests: scratch pristine stores, log lines, bodies.

Nothing here imports unitcheck.replay at module top; every helper that needs it imports it when called, so a
missing module fails only the tests that use it.
"""

import datetime
import json
import re
from pathlib import Path
from urllib.parse import quote

AT = datetime.datetime(2026, 11, 25, 12, 0, tzinfo=datetime.timezone.utc)  # noqa: UP017 -- one fixed record time
W = "declare_module"  # a plain state-changing tool on a project: POST /projects/{project}/modules
LS = " "

SI_AM = {"entries": "entries", "entries.layer": "layer", "entries.title": "title",
         "entries.derives_from": "derives_from", "entries.depends_on": "depends_on"}
SI_RI = {"target": "target", "kind": "kind", "claim": "claim"}
SI_PR = {"type": "type", "title": "title", "body": "body"}


def stored_inputs_table(replay):
    """The STORED_INPUTS these tests run under: the module's own, with the three completable tools' listings
    replaced by ones the fixtures below store."""
    table = {k: dict(v) for k, v in dict(replay.STORED_INPUTS).items()}
    table.update({"submit_amendment": SI_AM, "raise_issue": SI_RI, "post_request": SI_PR})
    return table


def tool_spec(name):
    from mu_spec.declarations import TOOLS

    (spec,) = [t for t in TOOLS if t.name == name]
    return spec


def path_of(tool, p):
    return tool_spec(tool).path.replace("{project}", quote(p, safe=""))


def action_path(name, p):
    from mu_spec.declarations import ACTIONS

    (spec,) = [a for a in ACTIONS if a.name == name]
    return "/" + spec.path.replace("{project}", quote(p, safe="")).lstrip("/")


def dumps(v):
    from unitcheck.replay import BODY_SEPARATORS, ENSURE_ASCII

    return json.dumps(v, separators=BODY_SEPARATORS, ensure_ascii=ENSURE_ASCII)


def entries():
    e0 = {"layer": "S", "title": "first", "derives_from": ["A-1"]}
    e1 = {"layer": "S", "title": "second", "derives_from": ["A-1"], "depends_on": ["#0"]}
    e2 = {"layer": "S", "title": "x" * 3000, "derives_from": ["A-1"], "depends_on": ["#1"]}
    return e0, e1, e2


IDS = ("S-10", "S-11", "S-12")


def stored_entries(second_depends=("S-10",)):
    """The stored entries IDS name, as the amendment body's entries were stored, each with its id and a time."""
    e0, e1, e2 = entries()
    return [dict(e0, id="S-10", at=1.5), dict(e1, id="S-11", depends_on=list(second_depends), at=1.5),
            dict(e2, id="S-12", depends_on=["S-11"], at=1.5)]


def amendment_text(key=None):
    doc = {"in_response_to": "msg-1", "actor": "a", "entries": list(entries())}
    if key is not None:
        doc["idempotency_key"] = key
    return dumps(doc)


def clip(text):
    """The text as a mutation record holds it: cut at CLIP_AT with CLIP_MARK, or whole."""
    from unitcheck.replay import CLIP_AT, CLIP_MARK

    return text[:CLIP_AT] + CLIP_MARK if len(text) > CLIP_AT else text


def L(pos, project, tool, body_text, result_text, admitted=True, path=None):
    """A LogLine of a 'tool' call, its body and result held as a record holds them."""
    from unitcheck.replay import CLIP_AT, LogLine
    from unitcheck.runs import Call

    body = clip(body_text)
    return LogLine(position=pos, project=project,
                   call=Call("tool", tool, "POST", path or path_of(tool, project), body.encode("utf-8"), project),
                   admitted=admitted, cut=len(body_text) > CLIP_AT, result=clip(result_text))


def line_bytes(doc):
    return json.dumps(doc).encode("utf-8") + b"\n"


def write_log(projects_dir, records):
    """projects_dir's log: each record (project, path, status, body, result) a mutation record whose facts hold
    the seven LINE_KEYS and no method; None an event record."""
    from mu_spec.codec import EVENT_KINDS, MUTATION_KIND, encode_log_line, log_path, new_log_record, with_seq

    event_kind = min(k for k in EVENT_KINDS if k != MUTATION_KIND)
    out = b""
    for seq, rec in enumerate(records, 1):
        if rec is None:
            record = new_log_record(event_kind, None, [], {}, AT)
        else:
            project, path, status, body, result = rec
            route = re.sub(r"\W+", "_", path).strip("_")
            facts = {"route": route, "path": path, "actor": "x", "status": status, "body": body,
                     "result": result, "was": None}
            record = new_log_record(MUTATION_KIND, project, [], facts, AT)
        out += encode_log_line(with_seq(record, seq))
    log_path(projects_dir).write_bytes(out)


def write_record(projects_dir, project):
    from mu_spec.codec import ProjectRecord, encode_record, record_path

    path = record_path(projects_dir, project)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(encode_record(ProjectRecord(project, {"name": project})))
    return path.parent


def write_entries(projects_dir, project, docs):
    from mu_spec.codec import record_path

    spec_dir = record_path(projects_dir, project).parent / "spec"
    spec_dir.mkdir(parents=True, exist_ok=True)
    (spec_dir / "_unassigned.jsonl").write_bytes(b"".join(line_bytes(d) for d in docs))


def pristine(base, projects, records, inbox=b'{"id": "msg-0"}\n', issues=b'{"id": "iss-0"}\n'):
    """A scratch pristine store root: a record per project, an inbox, an issue log and the log of records."""
    from mu_spec.codec import inbox_path, issues_path

    from mu_spec.outside import PROJECTS_SUBDIR

    projects_dir = Path(base) / PROJECTS_SUBDIR
    projects_dir.mkdir(parents=True)
    for p in projects:
        write_record(projects_dir, p)
    inbox_path(projects_dir).write_bytes(inbox)
    issues_path(projects_dir).write_bytes(issues)
    write_log(projects_dir, records)
    return Path(base)


def files(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in Path(root).rglob("*") if p.is_file()}


def standalone(word, text):
    return re.search(r"(?<![\w-])" + re.escape(word) + r"(?![\w-])", text) is not None
