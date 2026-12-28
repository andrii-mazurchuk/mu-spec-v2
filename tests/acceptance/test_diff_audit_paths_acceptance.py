"""The diff audit answers the same whether the touched paths exist, change or sit beside a git folder (T-951, B-18).

diff_audit_from_given_paths through S-868's differential harness, tests.acceptance.differential: the
running unit, then the rebuilt unit, each started alone on its own restored copy of the acceptance
store and never imported by this process. Each unit audits the same touched paths three times: before
they exist, once they exist under its label folder and its check root beside a git folder, and once
their contents changed. The three answers must agree, and both units must agree call by call. Modules
under test are imported inside the test, so a module not yet written fails only the test that needs it.
"""

import json
from pathlib import Path

PATHS = ("mu_spec/rules.py", "lib/x_missing.py", "docs/none.md")
FIRST_TEXT = "print('x')\n"
CHANGED_TEXT = "changed\n"
GIT_HEAD = "ref: refs/heads/main\n"


def decode(raw: bytes) -> object:
    try:
        return json.loads(raw)
    except ValueError:
        return None


def project_names(answer) -> list[str]:
    """The project names of a list_projects answer, in code point order."""
    assert answer.status == 200, f"list_projects answered {answer.status}: {answer.body!r}"
    doc = decode(answer.body)
    lists = [v for v in doc.values() if isinstance(v, list)] if isinstance(doc, dict) else [doc]
    assert len(lists) == 1 and isinstance(lists[0], list), f"list_projects holds no single listing: {answer.body!r}"
    return sorted(p if isinstance(p, str) else p["name"] for p in lists[0])


def write_all(folders: list[Path], text: str) -> None:
    for folder in folders:
        for rel in PATHS:
            target = folder / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(text.encode("utf-8"))


def test_audit_ignores_disk_and_git(acceptance_inputs, tmp_path):
    from tests.acceptance.differential import differential, masked, same

    sinces: dict[str, float] = {}

    def seq(u) -> list:
        sinces[u.label] = u.since
        x = project_names(u.tool("list_projects"))[0]
        paths = list(PATHS)
        a1 = u.tool("audit_diff", project=x, touched=paths)

        d = Path(u.store_root).parent.parent  # <check_root>/<label>, outside the state directory
        c = d.parent  # the session's check root
        write_all([d, c], FIRST_TEXT)
        (d / ".git").mkdir(parents=True, exist_ok=True)
        (d / ".git" / "HEAD").write_bytes(GIT_HEAD.encode("utf-8"))
        a2 = u.tool("audit_diff", project=x, touched=paths)

        write_all([d, c], CHANGED_TEXT)
        a3 = u.tool("audit_diff", project=x, touched=paths)

        # 1. The paths existing, a git folder appearing and the contents changing change nothing.
        assert a1.status == 200, f"{u.label}: audit_diff answered {a1.status}: {a1.body!r}"
        assert a1.status == a2.status == a3.status, (u.label, a1.status, a2.status, a3.status)
        assert masked(a1, u.since) == masked(a2, u.since), f"{u.label}: the paths on disk or .git changed the audit"
        assert masked(a2, u.since) == masked(a3, u.since), f"{u.label}: the files' contents changed the audit"
        return [a1, a2, a3]

    running, rebuilt = differential(acceptance_inputs, str(tmp_path), seq)

    # 2. Both units give the same answers, call by call.
    assert same(running, rebuilt, sinces["running"], sinces["rebuilt"]) == []
