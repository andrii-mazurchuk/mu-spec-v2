"""Where the write handlers' check orders are bound (T-709).

S-682 has each WRITE_TOOLS handler class bind check_order in its own class body, no class offering
one for a handler to inherit, and the package module mu_spec.writes declaring no class that binds
check_order, so that S-627's measurement rule 3 holds over it. The bindings are read by AST, the
classes by import; rule 3 is run through sweeps.source.sweep on the repository and on two copies.
Modules under test are imported inside the test, so a module not yet written fails only this test.
"""

import ast
import shutil
from importlib import import_module
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WRITES = ROOT / "mu_spec" / "writes"
BASE = "class Base:\n    check_order = ()\n"


def binds(cls_node: ast.ClassDef) -> bool:
    """Some direct child of the class body assigns the name check_order, or annotates it with a value."""
    for stmt in cls_node.body:
        if isinstance(stmt, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "check_order" for t in stmt.targets):
            return True
        if (isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name)
                and stmt.target.id == "check_order" and stmt.value is not None):
            return True
    return False


def module_tree(module: str) -> ast.Module:
    path = ROOT.joinpath(*module.split("."))
    path = path / "__init__.py" if path.is_dir() else path.with_suffix(".py")
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def copy_with(root: Path, relative: str) -> Path:
    """A copy of mu_spec under root with BASE appended to relative (written when the file is absent)."""
    shutil.copytree(ROOT / "mu_spec", root / "mu_spec", ignore=shutil.ignore_patterns("__pycache__"))
    target = root / "mu_spec" / relative
    text = target.read_text(encoding="utf-8") if target.is_file() else ""
    if text and not text.endswith("\n"):
        text += "\n"
    target.write_text(text + "\n\n" + BASE, encoding="utf-8", newline="")
    return root


def test_check_order_own_binding(tmp_path):
    from mu_spec.writes import WRITE_TOOLS
    from sweeps.source import Failure, sweep

    # 1. the package module declares no class binding check_order
    init = WRITES / "__init__.py"
    if init.is_file():
        tree = ast.parse(init.read_text(encoding="utf-8"), filename=str(init))
        bound = [n.name for n in ast.walk(tree) if isinstance(n, ast.ClassDef) and binds(n)]
        assert bound == [], f"mu_spec/writes/__init__.py binds check_order in {bound}"

    # 2. each handler class binds its own order and inherits none from a base
    handlers = {tool: entry for tool, entry in WRITE_TOOLS.items() if entry[2] != "own"}
    assert len(handlers) == 10, f"expected 10 handler classes, got {sorted(handlers)}"
    for tool, (module, symbol, _kind, _dry) in handlers.items():
        nodes = [n for n in module_tree(module).body if isinstance(n, ast.ClassDef) and n.name == symbol]
        assert nodes, f"{tool}: no top-level class {symbol} in {module}"
        assert binds(nodes[0]), f"{tool}: {module}.{symbol} does not bind check_order in its own body"
        cls = getattr(import_module(module), symbol)
        assert "check_order" in vars(cls), f"{tool}: {symbol} holds no check_order of its own"
        for base in cls.__mro__[1:]:
            if base is object:
                continue
            assert "check_order" not in vars(base), (
                f"{tool}: base {base.__module__}.{base.__qualname__} of {symbol} binds check_order"
            )

    # 3. rule 3 holds over the package module in the repository
    assert Failure("measure-3", "mu_spec.writes") not in sweep(ROOT)

    # 4. a class binding check_order in the package module breaks rule 3; in a submodule it does not
    a = copy_with(tmp_path / "a", "writes/__init__.py")
    assert Failure("measure-3", "mu_spec.writes") in sweep(a)
    b = copy_with(tmp_path / "b", "writes/amendments.py")
    found = [f for f in sweep(b) if f.rule == "measure-3"]
    assert found == [], f"a check_order class in mu_spec.writes.amendments gave {found}"
