"""mu_spec/rules/graph.py is the one owner of the graph, gate and wave engine, by AST (T-627).

A plain unit test: it parses the package's source with ast and imports from the package only
mu_spec.rules.graph, for GRAPH_NAMES and GRAPH_CALLERS; no acceptance input, no unit launched. The
modules are the .py files under the package directory find_spec('mu_spec') locates, each named by its
dotted name (a package's __init__.py by the package's name). The source sweep is the repository's own
entry, sweeps.source.sweep (S-627), never re-implemented here. Each helper is self-checked on snippets
before any product module is judged. Modules under test are imported inside the test, so a module not
yet written fails only the tests that need it.
"""

import ast
import importlib.util
import sys
from pathlib import Path

ENGINE = "mu_spec.rules.graph"
ALLOWED = ("mu_spec.codec", "mu_spec.order")
NAMES = ('GraphView', 'view_of', 'with_entries', 'split_view', 'Graph', 'tests_of_dependents', 'supersession_facts',
         'repoint_modules', 'new_edge_findings', 'slice_findings', 'gate_report', 'gates_delta', 'waves',
         'same_wave_edges')
CALLERS = ('mu_spec.writes.amendments', 'mu_spec.writes.slices', 'mu_spec.reads.graph', 'mu_spec.reads.units')


def top_defs(tree: ast.Module) -> set[str]:
    """The names of the def and class statements among the module's direct children."""
    kinds = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
    return {n.name for n in tree.body if isinstance(n, kinds)}


def _names(target: ast.expr):
    if isinstance(target, ast.Name):
        yield target.id
    elif isinstance(target, (ast.Tuple, ast.List)):
        for t in target.elts:
            yield from _names(t)
    elif isinstance(target, ast.Starred):
        yield from _names(target.value)


def top_assigned(tree: ast.Module) -> set[str]:
    """The names bound by the assignments and annotated assignments among the module's direct children."""
    out: set[str] = set()
    for n in tree.body:
        if isinstance(n, ast.Assign):
            for t in n.targets:
                out.update(_names(t))
        elif isinstance(n, ast.AnnAssign):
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


def test_rules_graph_one_owner():
    # the helpers, each self-checked on snippets first
    assert top_defs(ast.parse("def a(): pass\nclass B: pass\ndef _c(): pass\nif True:\n    def d(): pass")) == {
        "a", "B", "_c"}
    assert top_defs(ast.parse("async def e(): pass\nx = 1")) == {"e"}
    assert top_assigned(ast.parse("A = 1\nB: int = 2\n_c = 3\nif True:\n    D = 4\nimport e\ndef f(): pass")) == {
        "A", "B", "_c"}
    assert "mu_spec.codec" in imports(ast.parse("from ..codec import ProjectRecord"), ENGINE)
    assert "mu_spec.rules.graph" in imports(ast.parse("import mu_spec.rules.graph as g"), "x")
    assert "mu_spec.rules.graph" in imports(ast.parse("from mu_spec.rules import graph"), "x")
    assert "mu_spec.store" in imports(ast.parse("def f():\n    import mu_spec.store"), "x")
    assert "mu_spec.rules.graph" in imports(ast.parse("from .graph import waves"), "mu_spec.rules", package=True)

    from mu_spec.rules.graph import GRAPH_CALLERS, GRAPH_NAMES

    from sweeps.source import sweep

    # 1. the declared lists
    assert GRAPH_NAMES == NAMES, GRAPH_NAMES
    assert len(set(GRAPH_NAMES)) == 14
    assert GRAPH_CALLERS == CALLERS, GRAPH_CALLERS

    # 2. graph.py's public defs and classes are exactly GRAPH_NAMES; its public assignments the two lists
    top = package_dir()
    modules = package_modules(top)
    assert ENGINE in modules and modules[ENGINE].name == "graph.py", sorted(modules)
    G = parse(modules[ENGINE])
    public = {n for n in top_defs(G) if not n.startswith("_")}
    assert public == set(GRAPH_NAMES), (sorted(public - set(GRAPH_NAMES)), sorted(set(GRAPH_NAMES) - public))
    assigned = {n for n in top_assigned(G) if not n.startswith("_")}
    assert assigned <= {"GRAPH_NAMES", "GRAPH_CALLERS"}, sorted(assigned)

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

    # 6. the source sweep passes
    assert sweep(top.parent) == []
