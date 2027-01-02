"""Shared readers for S-1028 (dashboard/src/actions.ts): the page's values printed by bun, and the
import graph of dashboard/src read from its import and export-from declarations."""

import json
import posixpath
import re
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
DASHBOARD = REPO / "dashboard"
SRC = DASHBOARD / "src"
ACTIONS = "src/actions.ts"
OUTCOME = "src/outcome.ts"
TRACKER = "src/tracker.ts"


def run_bun(script: str) -> dict:
    done = subprocess.run(
        ["bun", "-e", script], check=False, cwd=DASHBOARD, capture_output=True, text=True, encoding="utf-8",
        timeout=120,
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout.strip().splitlines()[-1])


def read_printed() -> dict:
    """PRINTED: {names, routes: {a: {method, path: ACTION_ROUTES[a].path('zz9')}}}, plus the module's keys."""
    target = SRC / "actions.ts"
    assert target.is_file(), "dashboard/src/actions.ts is absent"
    script = (
        f"const mod = await import({json.dumps(target.as_uri())});"
        "const { ACTION_NAMES, ACTION_ROUTES } = mod;"
        "const routes = {};"
        "for (const a of ACTION_NAMES) routes[a] = { method: ACTION_ROUTES[a].method,"
        " path: ACTION_ROUTES[a].path('zz9') };"
        "console.log(JSON.stringify({ names: ACTION_NAMES, routes, route_keys: Object.keys(ACTION_ROUTES),"
        " module_keys: Object.keys(mod) }));"
    )
    return run_bun(script)


# ---- the import graph

def strip_comments(text: str) -> str:
    out = []
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if c == "/" and nxt == "/":
            while i < n and text[i] != "\n":
                i += 1
        elif c == "/" and nxt == "*":
            end = text.find("*/", i + 2)
            i = n if end < 0 else end + 2
            out.append(" ")
        elif c in "\"'`":
            j = i + 1
            while j < n and text[j] != c:
                j += 2 if text[j] == "\\" else 1
            out.append(text[i:j + 1])
            i = j + 1
        else:
            out.append(c)
            i += 1
    return "".join(out)


def resolve(from_rel: str, spec: str) -> str:
    if not spec.startswith("."):
        return spec
    target = posixpath.normpath(posixpath.join(posixpath.dirname(from_rel), spec))
    if target.endswith(".js"):
        target = target[:-3] + ".ts"
    elif not target.endswith(".ts"):
        target += ".ts"
    return target


def clause_names(clause: str) -> list[str]:
    """Exported names a clause like `X, { a as b, type c }` or `* as ns` takes; '*' for a namespace."""
    names = []
    rest = clause.strip()
    braced = re.search(r"\{([^}]*)\}", rest)
    if braced:
        for part in braced.group(1).split(","):
            item = re.sub(r"^type\s+", "", part.strip())
            if item:
                names.append(re.split(r"\s+as\s+", item)[0].strip())
        rest = rest.replace(braced.group(0), "")
    for part in rest.split(","):
        item = part.strip()
        if not item:
            continue
        names.append("*" if item.startswith("*") else "default")
    return names


DECL = re.compile(
    r"(?:^|[;\s}])(import|export)\s+(?:type\s+)?([\w$\s,{}*]*?)\s*from\s*([\"'])([^\"']+)\3"
    r"|(?:^|[;\s}])import\s*([\"'])([^\"']+)\5"
)


def import_graph() -> list[dict]:
    """Edges {from, target, names, reexport}, paths relative to dashboard/ in POSIX form."""
    edges = []
    for path in sorted(SRC.rglob("*.ts")):
        frm = path.relative_to(DASHBOARD).as_posix()
        text = strip_comments(path.read_text(encoding="utf-8"))
        for m in DECL.finditer(text):
            if m.group(6) is not None:
                edges.append({"from": frm, "target": resolve(frm, m.group(6)), "names": [], "reexport": False})
            else:
                edges.append({
                    "from": frm, "target": resolve(frm, m.group(4)), "names": clause_names(m.group(2)),
                    "reexport": m.group(1) == "export",
                })
    return edges


def importers(edges: list[dict], target: str, binding: str) -> set[str]:
    return {
        e["from"] for e in edges
        if not e["reexport"] and e["target"] == target and (binding in e["names"] or "*" in e["names"])
    }
