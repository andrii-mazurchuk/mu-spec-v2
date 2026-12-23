"""Where the write handlers' check orders are bound (T-756).

S-701 has each WRITE_TOOLS handler class bind check_order in its own ClassDef, in its body or on self
in a method there, and the package module mu_spec.writes declaring no class that binds it in either
form, so that S-627's measurement rule 3 holds over it. The bindings are read by AST, the orders from
instances built as Cls(runtime); rule 3 is run through sweeps.source.sweep on the repository and on
copies. Modules under test are imported inside the test, so a module not yet written fails only this
test.
"""

import ast
import shutil
from importlib import import_module
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE_BODY = "class Base:\n    check_order = ()\n"
BASE_SELF = "class Base:\n    def __init__(self, rt):\n        self.check_order = ()\n"


class FakeGitHub:
    """A GitHubClient stand-in: every method call on it is recorded as a request, none is sent."""

    def __init__(self) -> None:
        self.requests = []

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)

        def request(*args, **kwargs):
            self.requests.append((name, args, kwargs))

        return request


def _assigned(stmt: ast.AST) -> list:
    """The targets an Assign, or an AnnAssign with a value, binds; [] for anything else."""
    if isinstance(stmt, ast.Assign):
        return list(stmt.targets)
    if isinstance(stmt, ast.AnnAssign) and stmt.value is not None:
        return [stmt.target]
    return []


def binds(c: ast.ClassDef) -> bool:
    """c binds check_order in its body, or on the first parameter of a method defined in its body."""
    for child in c.body:
        if any(isinstance(t, ast.Name) and t.id == "check_order" for t in _assigned(child)):
            return True
        if isinstance(child, ast.FunctionDef):
            params = child.args.posonlyargs + child.args.args
            if not params:
                continue
            p = params[0].arg
            for node in ast.walk(child):
                if any(isinstance(t, ast.Attribute) and t.attr == "check_order"
                       and isinstance(t.value, ast.Name) and t.value.id == p for t in _assigned(node)):
                    return True
    return False


def class_of(source: str) -> ast.ClassDef:
    return next(n for n in ast.parse(source).body if isinstance(n, ast.ClassDef))


def package_bindings(root: Path) -> list:
    """Step 1: the ClassDefs anywhere in root's mu_spec/writes/__init__.py that bind check_order."""
    init = root / "mu_spec" / "writes" / "__init__.py"
    if not init.is_file():
        return []
    tree = ast.parse(init.read_text(encoding="utf-8"), filename=str(init))
    return [n.name for n in ast.walk(tree) if isinstance(n, ast.ClassDef) and binds(n)]


def module_tree(module: str) -> ast.Module:
    path = ROOT.joinpath(*module.split("."))
    path = path / "__init__.py" if path.is_dir() else path.with_suffix(".py")
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def copy_with(root: Path, relative: str, text: str) -> Path:
    """A copy of mu_spec under root with text appended to relative (written when the file is absent)."""
    shutil.copytree(ROOT / "mu_spec", root / "mu_spec", ignore=shutil.ignore_patterns("__pycache__"))
    target = root / "mu_spec" / relative
    old = target.read_text(encoding="utf-8") if target.is_file() else ""
    if old and not old.endswith("\n"):
        old += "\n"
    target.write_text(old + "\n\n" + text, encoding="utf-8", newline="")
    return root


def test_check_order_own_binding(tmp_path, monkeypatch):
    from mu_spec.registry import build_runtime
    from mu_spec.writes import WRITE_TOOLS
    from sweeps.source import Failure, sweep

    # the binds reading itself
    assert binds(class_of("class C:\n    check_order = ()\n"))
    assert binds(class_of("class C:\n    def __init__(self, rt):\n        self.check_order = ()\n"))
    assert not binds(class_of("class C:\n    def m(self, o):\n        o.check_order = ()\n"))
    assert not binds(class_of("class C:\n    check_order: tuple\n"))

    monkeypatch.setenv("HOLONIC_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("MU_SPEC_PORT", "9100")
    rt = build_runtime(ship_builder=lambda client: object(), github=FakeGitHub())

    # 1. the package module declares no class binding check_order, in either form
    bound = package_bindings(ROOT)
    assert bound == [], f"mu_spec/writes/__init__.py binds check_order in {bound}"

    # 2. each handler class binds its own order, and its instance holds a tuple of (str, callable) pairs
    handlers = {tool: entry for tool, entry in WRITE_TOOLS.items() if entry[2] != "own"}
    assert len(handlers) == 10, f"expected 10 handler classes, got {sorted(handlers)}"
    for tool, (module, symbol, _kind, _dry) in handlers.items():
        nodes = [n for n in module_tree(module).body if isinstance(n, ast.ClassDef) and n.name == symbol]
        assert nodes, f"{tool}: no top-level class {symbol} in {module}"
        assert binds(nodes[0]), f"{tool}: {module}.{symbol} does not bind check_order in its own ClassDef"
        o = getattr(import_module(module), symbol)(rt).check_order
        assert isinstance(o, tuple) and o, f"{tool}: check_order {o!r} is not a non-empty tuple"
        for step in o:
            assert isinstance(step, tuple) and len(step) == 2, f"{tool}: step {step!r} is not a pair"
            assert isinstance(step[0], str) and callable(step[1]), f"{tool}: step {step!r} is not (str, callable)"

    # 3. rule 3 holds over the package module in the repository
    assert Failure("measure-3", "mu_spec.writes") not in sweep(ROOT)

    # 4. a class binding check_order in the package module breaks rule 3 and step 1; in a submodule it does not
    a = copy_with(tmp_path / "a", "writes/__init__.py", BASE_BODY)
    assert Failure("measure-3", "mu_spec.writes") in sweep(a)
    assert package_bindings(a) != [], "step 1 passes on a package module holding Base with check_order = ()"
    b = copy_with(tmp_path / "b", "writes/amendments.py", BASE_BODY)
    found = [f for f in sweep(b) if f.rule == "measure-3"]
    assert found == [], f"a check_order class in mu_spec.writes.amendments gave {found}"
    c = copy_with(tmp_path / "c", "writes/__init__.py", BASE_SELF)
    assert package_bindings(c) != [], "step 1 passes on a package module whose Base sets self.check_order"
