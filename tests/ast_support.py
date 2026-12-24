"""The AST helpers the one-owner structure tests share (T-814).

A test-support module: it holds no test function and imports only the standard library. Every
structure test takes these helpers from here, never from another test module, so no test module
imports another. Each helper reads a parsed ast.Module and changes nothing; tests/test_ast_support.py
self-checks each on parsed snippets.
"""

import ast
from collections.abc import Iterable, Iterator

_DEF_KINDS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


def top_defs(tree: ast.Module) -> set[str]:
    """The names of the def and class statements among the module's direct children."""
    return {n.name for n in tree.body if isinstance(n, _DEF_KINDS)}


def top_classes(tree: ast.Module) -> set[str]:
    """The names of the class statements among the module's direct children."""
    return {n.name for n in tree.body if isinstance(n, ast.ClassDef)}


def _names(target: ast.expr) -> Iterator[str]:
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


def imports(tree: ast.AST, module: str) -> set[str]:
    """Every module name an import at any depth names, a relative one resolved against module's
    package; for `from m import n` both m and m.n."""
    package = module.split(".")[:-1]
    out: set[str] = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            out.update(a.name for a in n.names)
        elif isinstance(n, ast.ImportFrom):
            if n.level:
                base = package[: len(package) - (n.level - 1)] if n.level - 1 <= len(package) else []
                m = ".".join(base + ([n.module] if n.module else []))
            else:
                m = n.module or ""
            out.add(m)
            out.update(f"{m}.{a.name}" for a in n.names if a.name != "*")
    return out


def public(names: Iterable[str]) -> set[str]:
    """The members not beginning with '_'."""
    return {n for n in names if not n.startswith("_")}
