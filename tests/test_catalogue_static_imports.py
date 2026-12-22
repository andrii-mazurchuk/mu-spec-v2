"""mu_spec.tools.catalogue binds its 16 handler modules by static import, never by computed name (S-681).

T-708 pins that HANDLER_MODULES holds exactly the modules the four handler tables name, each under its
own __name__; that every TOOLS handler is resolved from those module objects; that the catalogue's
source names no importlib, no __import__ and no sys.modules; that the source sweep passes it and
reports a copy that gains `import importlib`; and that a copy whose HANDLER_MODULES lacks one module
fails its own import-time check with an AssertionError naming it. Modules under test are imported
inside the test, so a module not yet written fails only the tests that need it.
"""

import ast
import os
import shutil
import subprocess
import sys
from pathlib import Path

CATALOGUE = "mu_spec.tools.catalogue"
DOCS = "mu_spec.docs"
DROPPED = "mu_spec.reads.units"
SHIP_TOOLS = ("auto_ship", "check_ship_access", "get_emission")


def copy_package(root: Path, dest: Path) -> Path:
    """dest holding a copy of root/mu_spec, without bytecode caches; the catalogue file of the copy."""
    shutil.copytree(root / "mu_spec", dest / "mu_spec", ignore=shutil.ignore_patterns("__pycache__"))
    return dest / "mu_spec" / "tools" / "catalogue.py"


def sys_names(tree: ast.Module) -> set[str]:
    """Every name bound to the sys module by `import sys` or `import sys as x`."""
    return {
        alias.asname or alias.name
        for node in ast.walk(tree) if isinstance(node, ast.Import)
        for alias in node.names if alias.name == "sys"
    }


def computed_import_uses(source: str) -> list[str]:
    """Every importlib import, __import__ name, `from sys import modules` and sys.modules read."""
    tree = ast.parse(source)
    bound_sys = sys_names(tree)
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found += [f"import {a.name}" for a in node.names if a.name.split(".")[0] == "importlib"]
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if module.split(".")[0] == "importlib" or any(a.name == "importlib" for a in node.names):
                found.append(f"from {module} import ...")
            if node.level == 0 and module == "sys" and any(a.name == "modules" for a in node.names):
                found.append("from sys import modules")
        elif isinstance(node, ast.Name) and node.id == "__import__":
            found.append("name __import__")
        elif (isinstance(node, ast.Attribute) and node.attr == "modules"
              and isinstance(node.value, ast.Name) and node.value.id in bound_sys):
            found.append(f"{node.value.id}.modules")
    return found


def handler_modules_binding(source: str) -> list[ast.stmt]:
    """The top-level statements binding the name HANDLER_MODULES."""
    out = []
    for stmt in ast.parse(source).body:
        if isinstance(stmt, ast.Assign):
            targets = stmt.targets
        elif isinstance(stmt, ast.AnnAssign):
            targets = [stmt.target]
        else:
            continue
        if any(isinstance(t, ast.Name) and t.id == "HANDLER_MODULES" for t in targets):
            out.append(stmt)
    return out


def import_catalogue(cwd: Path) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    return subprocess.run([sys.executable, "-s", "-c", f"import {CATALOGUE}"], cwd=cwd, env=env,
                          check=False, capture_output=True, text=True, timeout=300)


def test_handler_modules_static(tmp_path):
    from mu_spec.docs import DOC_TOOLS
    from mu_spec.reads import READ_HANDLERS
    from mu_spec.tools import catalogue
    from mu_spec.tools.catalogue import HANDLER_MODULES, SHIP_MODULE, TOOLS
    from mu_spec.writes import WRITE_TOOLS
    from sweeps.source import Failure, sweep

    named = ({m for m, _ in READ_HANDLERS.values()} | {v[0] for v in WRITE_TOOLS.values()}
             | {DOCS, SHIP_MODULE})

    # 1. exactly the 16 modules the four tables name, each under its own name
    assert len(named) == 16, sorted(named)
    assert len(HANDLER_MODULES) == 16, sorted(HANDLER_MODULES)
    assert set(HANDLER_MODULES) == named
    for name, module in HANDLER_MODULES.items():
        assert module.__name__ == name, f"HANDLER_MODULES[{name!r}] is {module.__name__}"

    # 2. every read, doc and Ship handler is resolved from those module objects
    by_name = {d.schema.name: d for d in TOOLS}
    for tool, (module, fn) in READ_HANDLERS.items():
        assert by_name[tool].handler is getattr(HANDLER_MODULES[module], fn), tool
    for tool, fn in DOC_TOOLS.items():
        assert by_name[tool].handler is getattr(HANDLER_MODULES[DOCS], fn), tool
    ship = HANDLER_MODULES[SHIP_MODULE].TOOL_HANDLERS
    for tool in SHIP_TOOLS:
        assert by_name[tool].handler is ship[tool], tool

    # 3. the catalogue's source imports nothing by computed name
    path = Path(catalogue.__file__).resolve()
    assert computed_import_uses(path.read_text(encoding="utf-8")) == []

    # 4. the source sweep passes the catalogue, and reports a copy that gains `import importlib`
    root = path.parents[2]
    assert [f for f in sweep(root) if f.subject == CATALOGUE] == []
    swept = tmp_path / "swept"
    mutated = copy_package(root, swept)
    text = mutated.read_text(encoding="utf-8")
    mutated.write_text(text + ("" if text.endswith("\n") else "\n") + "import importlib\n",
                       encoding="utf-8", newline="")
    assert Failure("forbidden", CATALOGUE) in sweep(swept)

    # 5. a copy imports as written; dropping one module from HANDLER_MODULES fails its import-time check
    control = tmp_path / "control"
    copy_package(root, control)
    done = import_catalogue(control)
    assert done.returncode == 0, done.stderr

    mutant = tmp_path / "mutant"
    target = copy_package(root, mutant)
    source = target.read_text(encoding="utf-8")
    binding = handler_modules_binding(source)
    assert len(binding) == 1, f"{len(binding)} top-level statements bind HANDLER_MODULES"
    lines = source.splitlines(keepends=True)
    end = binding[0].end_lineno
    newline = "\r\n" if lines[end - 1].endswith("\r\n") else "\n"
    drop = f"HANDLER_MODULES = {{k: v for k, v in HANDLER_MODULES.items() if k != {DROPPED!r}}}{newline}"
    if not lines[end - 1].endswith(("\n", "\r")):
        lines[end - 1] += newline
    target.write_text("".join(lines[:end] + [drop] + lines[end:]), encoding="utf-8", newline="")
    failed = import_catalogue(mutant)
    assert failed.returncode != 0, "the copy lacking mu_spec.reads.units imported"
    assert "AssertionError" in failed.stderr, failed.stderr
    assert DROPPED in failed.stderr, failed.stderr
