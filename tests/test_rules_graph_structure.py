"""mu_spec/rules/graph.py is the one owner of the graph, gate and wave engine, by AST (T-632).

A plain unit test: it parses the package's source with ast and imports from the package only
mu_spec.rules.graph, for GRAPH_NAMES and GRAPH_CALLERS; no acceptance input, no unit launched. The
modules are the .py files under the package directory find_spec('mu_spec') locates, each named by its
dotted name (a package's __init__.py by the package's name). The source sweep is the repository's own
entry, sweeps.source.sweep (S-627), never re-implemented here. The helpers are module-level so other
structure tests can import them from this file; each is self-checked on snippets before any product
module is judged. Modules under test are imported inside the test, so a module not yet written fails
only the tests that need it.
"""

import ast
import importlib.util
import sys
from collections import Counter
from collections.abc import Iterable
from pathlib import Path

ENGINE = "mu_spec.rules.graph"
ALLOWED = ("mu_spec.codec", "mu_spec.order")
NAMES = ('GraphView', 'view_of', 'with_entries', 'split_view', 'Graph', 'tests_of_dependents', 'supersession_facts',
         'repoint_modules', 'new_edge_findings', 'slice_findings', 'gate_report', 'gates_delta', 'live_ids',
         'retired_map', 'waves', 'same_wave_edges')
CALLERS = ('mu_spec.writes.amendments', 'mu_spec.writes.slices', 'mu_spec.reads.graph', 'mu_spec.reads.units',
           'mu_spec.rules.units')
DECLARED = {"GRAPH_NAMES", "GRAPH_CALLERS"}

_DEF_KINDS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


def top_defs(tree: ast.Module) -> set[str]:
    """The names of the def and class statements among the module's direct children."""
    return {n.name for n in tree.body if isinstance(n, _DEF_KINDS)}


def top_classes(tree: ast.Module) -> set[str]:
    """The names of the class statements among the module's direct children."""
    return {n.name for n in tree.body if isinstance(n, ast.ClassDef)}


def _names(target: ast.expr):
    if isinstance(target, ast.Name):
        yield target.id
    elif isinstance(target, (ast.Tuple, ast.List)):
        for t in target.elts:
            yield from _names(t)
    elif isinstance(target, ast.Starred):
        yield from _names(target.value)


def top_assigned(tree: ast.Module) -> set[str]:
    """The names bound by the plain, annotated and augmented assignments among the module's direct
    children; names bound by imports are not counted."""
    out: set[str] = set()
    for n in tree.body:
        if isinstance(n, ast.Assign):
            for t in n.targets:
                out.update(_names(t))
        elif isinstance(n, (ast.AnnAssign, ast.AugAssign)):
            out.update(_names(n.target))
    return out


def imports(tree: ast.AST, module: str, package: bool = False) -> set[str]:
    """Every module name an import at any depth names, relative ones resolved against module's
    package (module itself when package is true); for `from m import n` both m and m.n."""
    parts = module.split(".") if package else module.split(".")[:-1]
    out: set[str] = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            out.update(a.name for a in n.names)
        elif isinstance(n, ast.ImportFrom):
            if n.level:
                base = parts[: len(parts) - (n.level - 1)] if n.level - 1 <= len(parts) else []
                m = ".".join(base + ([n.module] if n.module else []))
            else:
                m = n.module or ""
            out.add(m)
            out.update(f"{m}.{a.name}" for a in n.names if a.name != "*")
    return out


def public(names: Iterable[str]) -> set[str]:
    """The members not beginning with '_'."""
    return {n for n in names if not n.startswith("_")}


def under(name: str, module: str) -> bool:
    return name == module or name.startswith(module + ".")


def package_dir() -> Path:
    spec = importlib.util.find_spec("mu_spec")
    assert spec is not None and spec.submodule_search_locations, "mu_spec is not a package"
    return Path(next(iter(spec.submodule_search_locations)))


def package_modules(top: Path) -> dict[str, Path]:
    """Dotted name -> file for every .py file under the mu_spec package directory top."""
    out = {}
    for path in sorted(top.rglob("*.py")):
        rel = path.relative_to(top).with_suffix("").parts
        dotted = ["mu_spec", *rel]
        if dotted[-1] == "__init__":
            dotted = dotted[:-1]
        out[".".join(dotted)] = path
    return out


def parse(path: Path) -> ast.Module:
    return ast.parse(path.read_bytes(), filename=str(path))


def _defs_problems(tree: ast.Module, names: tuple[str, ...]) -> list[str]:
    """Step 2's defs check: the public defs and classes are exactly names, none of them defined twice."""
    problems = []
    defs = public(top_defs(tree))
    if defs != set(names):
        problems.append(f"extra {sorted(defs - set(names))!r}, missing {sorted(set(names) - defs)!r}")
    counts = Counter(n.name for n in tree.body if isinstance(n, _DEF_KINDS))
    twice = sorted(n for n in names if counts[n] > 1)
    if twice:
        problems.append(f"defined twice {twice!r}")
    return problems


def _assigned_problems(tree: ast.Module) -> list[str]:
    """Step 2's assignment check: the public assigned names are exactly GRAPH_NAMES and GRAPH_CALLERS."""
    assigned = public(top_assigned(tree))
    return [] if assigned == DECLARED else [f"public assignments {sorted(assigned)!r}"]


def test_rules_graph_one_owner():
    # the helpers, each self-checked on snippets first
    assert top_defs(ast.parse("def a(): pass\nclass B: pass\ndef _c(): pass\nif True:\n    def d(): pass")) == {
        "a", "B", "_c"}
    assert top_defs(ast.parse("async def e(): pass\nx = 1")) == {"e"}
    assert top_classes(ast.parse("def a(): pass\nclass B: pass\nclass _C: pass\nif True:\n    class D: pass")) == {
        "B", "_C"}
    assert top_assigned(ast.parse("X = 1\nY: int = 2\nZ += 1\n_W = 3\nimport os\nfrom a import b")) == {
        "X", "Y", "Z", "_W"}
    assert top_assigned(ast.parse("if True:\n    D = 4\ndef f(): pass\nclass G: pass")) == set()
    assert "mu_spec.codec" in imports(ast.parse("from ..codec import ProjectRecord"), ENGINE)
    assert "mu_spec.rules.graph" in imports(ast.parse("import mu_spec.rules.graph as g"), "x")
    assert "mu_spec.rules.graph" in imports(ast.parse("from mu_spec.rules import graph"), "x")
    assert "mu_spec.store" in imports(ast.parse("def f():\n    import mu_spec.store"), "x")
    assert "mu_spec.rules.graph" in imports(ast.parse("from .graph import waves"), "mu_spec.rules", package=True)
    assert public(["a", "_b", "C", "__d"]) == {"a", "C"}

    from mu_spec.rules.graph import GRAPH_CALLERS, GRAPH_NAMES
    from sweeps.source import sweep

    # 1. the declared lists
    assert GRAPH_NAMES == NAMES, GRAPH_NAMES
    assert len(GRAPH_NAMES) == 16 and len(set(GRAPH_NAMES)) == 16
    assert GRAPH_CALLERS == CALLERS, GRAPH_CALLERS
    assert len(GRAPH_CALLERS) == 5

    # 2. graph.py's public defs and classes are exactly GRAPH_NAMES, each once; its public assignments the two lists
    top = package_dir()
    modules = package_modules(top)
    assert ENGINE in modules and modules[ENGINE].name == "graph.py", sorted(modules)
    G = parse(modules[ENGINE])
    assert _defs_problems(G, GRAPH_NAMES) == []
    assert _assigned_problems(G) == []

    # 3. the engine imports only the standard library, mu_spec.codec and mu_spec.order
    bad = sorted(n for n in imports(G, ENGINE)
                 if not any(under(n, a) for a in ALLOWED) and n.split(".")[0] not in sys.stdlib_module_names)
    assert bad == [], f"{ENGINE} imports {bad!r}"

    # 4. no other module defines a GRAPH_NAMES name
    for m, path in modules.items():
        if m == ENGINE:
            continue
        clash = sorted(top_defs(parse(path)) & set(GRAPH_NAMES))
        assert clash == [], f"{m} defines {clash!r}"

    # 5. every caller exists and imports the engine
    for c in GRAPH_CALLERS:
        assert c in modules, f"{c} is not a module of the package"
        named = imports(parse(modules[c]), c, package=modules[c].name == "__init__.py")
        assert any(under(n, ENGINE) for n in named), f"{c} never imports {ENGINE}"

    # 6. fixture copies of graph.py's source, parsed only, prove the step 2 checks bite
    source = modules[ENGINE].read_text(encoding="utf-8").rstrip("\n") + "\n\n\n"
    helper = ast.parse(source + "def helper():\n    pass\n")
    assert _defs_problems(helper, GRAPH_NAMES) != []
    limit = ast.parse(source + "LIMIT = 3\n")
    assert _assigned_problems(limit) != []
    private = ast.parse(source + "def _helper():\n    pass\n_LIMIT = 3\n")
    assert _defs_problems(private, GRAPH_NAMES) == []
    assert _assigned_problems(private) == []

    # 7. the source sweep passes
    assert sweep(top.parent) == []
