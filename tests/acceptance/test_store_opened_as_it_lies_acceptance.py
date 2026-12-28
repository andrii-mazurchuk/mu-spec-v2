"""Every stored project is listed and its stored files are left as they lie (B-54, T-934).

same_store_same_tools through the differential harness (S-868): the running unit and the rebuilt unit
are each started alone on their own copy of the acceptance store, list the projects, read each one
through every GET tool whose path takes the project alone, and the files under each listed project are
then compared with the staged store. Outside tests/acceptance/inprocess: it starts units and imports no
mu_spec module itself.

The harness is imported inside the test, so while it is absent only this test fails, and fails, never
skips.
"""

import json
import re
from pathlib import Path

from tests.acceptance.conftest import STAGED_PROJECTS

PLACEHOLDER = re.compile(r"\{([^}]*)\}")


def listing(raw: bytes) -> list:
    doc = json.loads(raw)
    lists = [v for v in doc.values() if isinstance(v, list)] if isinstance(doc, dict) else [doc]
    assert len(lists) == 1 and isinstance(lists[0], list), f"the answer holds no single listing: {raw!r}"
    return lists[0]


def names(raw: bytes) -> list[str]:
    return [p if isinstance(p, str) else p["name"] for p in listing(raw)]


def project_reads(raw: bytes) -> list[str]:
    """The names of the GET tools whose path holds '{project}' as its only placeholder, in listed order."""
    doc = json.loads(raw)
    assert isinstance(doc, dict) and isinstance(doc.get("tools"), list), f"GET /tools holds no tools: {raw[:300]!r}"
    return [t["name"] for t in doc["tools"]
            if t.get("method") == "GET" and PLACEHOLDER.findall(t.get("path", "")) == ["project"]]


def changed_files(staged: Path, held: Path) -> list[str]:
    """Each file under staged whose copy under held differs byte for byte or is missing, relative and sorted."""
    out = []
    for f in sorted(p for p in staged.rglob("*") if p.is_file()):
        rel = f.relative_to(staged)
        other = held / rel
        if not other.is_file() or other.read_bytes() != f.read_bytes():
            out.append(rel.as_posix())
    return out


def test_every_stored_project_listed_with_store_untouched(acceptance_inputs, tmp_path):
    from tests.acceptance.differential import differential, same

    since: dict[str, float] = {}
    changed: dict[str, list[str]] = {}
    staged = Path(acceptance_inputs.staged_store) / STAGED_PROJECTS

    def seq(u):
        since[u.label] = u.since
        a = u.tool("list_projects")
        answers = [a]
        projects = names(a.body) if a.status == 200 else []
        discovery = u.request("GET", "/tools")
        assert discovery.status == 200, f"{u.label}: GET /tools answered {discovery.status}"
        reads = project_reads(discovery.body)
        for p in projects:
            answers += [u.tool(t, project=p) for t in reads]
        changed[u.label] = [f"{p}/{rel}" for p in projects
                            for rel in changed_files(staged / p, Path(u.store_root) / p)]
        return answers

    running, rebuilt = differential(acceptance_inputs, str(tmp_path), seq)

    # 1. Every answer of list_projects and of each project's reads is the same on both units.
    assert same(running, rebuilt, since["running"], since["rebuilt"]) == []
    # 2. The rebuilt unit lists every project the running unit lists.
    assert rebuilt[0].status == 200, (rebuilt[0].status, rebuilt[0].body[:300])
    assert running[0].status == 200, (running[0].status, running[0].body[:300])
    missing = sorted(set(names(running[0].body)) - set(names(rebuilt[0].body)))
    assert missing == [], missing
    # 3. Opening and reading wrote nothing into any project's stored files.
    assert changed["rebuilt"] == []
