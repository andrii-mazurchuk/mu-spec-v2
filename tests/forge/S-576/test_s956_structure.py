"""S-956 by declaration and by AST: WRITE_TOOLS, BIND_KINDS, ISSUE_ALLOCATORS, ROOT_LINE_TOOLS,
AMENDMENT_REFUSAL_REASONS, and what the write handler modules import, call and read.

The modules are read as source text from the repository (never executed) for the AST checks, and imported
inside each test for the declared tables, so one missing module fails only the tests that need it. The
AST scans cover the modules this unit declares under mu_spec.writes (its write set); other units' modules
in the package (actions, bind, ship, reasonform) are theirs to judge.
"""

import ast
import inspect
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]

TOOLS = {
    "post_request": ("mu_spec.writes.requests", "PostRequestHandler", "inbox", False),
    "resolve_request": ("mu_spec.writes.requests", "ResolveRequestHandler", "inbox", False),
    "create_project": ("mu_spec.writes.projects", "CreateProjectHandler", "create", False),
    "fork_project": ("mu_spec.writes.projects", "ForkProjectHandler", "fork", False),
    "submit_amendment": ("mu_spec.writes.amendments", "SubmitAmendmentHandler", "project", True),
    "split_slice": ("mu_spec.writes.slices", "SplitSliceHandler", "project", False),
    "submit_proposal": ("mu_spec.writes.slices", "SubmitProposalHandler", "project", False),
    "raise_issue": ("mu_spec.writes.issues", "RaiseIssueHandler", "project", False),
    "close_issue": ("mu_spec.writes.issues", "CloseIssueHandler", "project", False),
    "declare_module": ("mu_spec.writes.modules", "DeclareModuleHandler", "project", False),
    "record_audit": ("mu_spec.writes.audit", "record_audit", "own", False),
}
BIND_KINDS = ("project", "create", "fork", "inbox", "own")
OWN_MODULES = (
    "mu_spec.writes", "mu_spec.writes.amendments", "mu_spec.writes.audit", "mu_spec.writes.issues",
    "mu_spec.writes.modules", "mu_spec.writes.projects", "mu_spec.writes.requests", "mu_spec.writes.slices",
)
FORBIDDEN_ATTRS = ("ship", "assets", "prompts", "append_inbox", "append_issues", "allocating_issues")
ENGINE_NAME_TABLES = ("CONTRACTS_NAMES", "UNITS_NAMES", "GRAPH_NAMES")


def source_path(module: str) -> Path:
    parts = module.split(".")
    pkg = ROOT.joinpath(*parts)
    return pkg / "__init__.py" if pkg.is_dir() else ROOT.joinpath(*parts[:-1], parts[-1] + ".py")


def tree_of(module: str) -> ast.Module:
    path = source_path(module)
    assert path.is_file(), f"{module}: no source at {path}"
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def imported_modules(tree: ast.Module) -> set[str]:
    """Every module an import statement anywhere in tree names, 'from a import b' giving a and a.b."""
    out: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            out.add(node.module)
            out.update(f"{node.module}.{a.name}" for a in node.names)
    return out


def top_level_names(tree: ast.Module) -> set[str]:
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            for t in node.targets:
                names.update(n.id for n in ast.walk(t) if isinstance(n, ast.Name))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            names.update((a.asname or a.name).split(".")[0] for a in node.names)
    return names


def test_write_tools_table():
    """S-956#1: set(WRITE_TOOLS) is the 11 names, each a DECLS name; each (module, symbol) top-level by AST.

    Fails on a tool missing or added, on a tool the discovery declarations do not list, on a symbol that is
    nested, imported from elsewhere or absent, and on a row naming another module, symbol or bind kind than
    the contract's table.
    """
    from mu_spec.tools.schemas import DECLS
    from mu_spec.writes import WRITE_TOOLS

    assert set(WRITE_TOOLS) == set(TOOLS), (sorted(set(WRITE_TOOLS) ^ set(TOOLS)))
    assert len(WRITE_TOOLS) == 11
    declared = {s.name for s in DECLS}
    assert set(WRITE_TOOLS) <= declared, sorted(set(WRITE_TOOLS) - declared)
    for tool, row in WRITE_TOOLS.items():
        assert tuple(row) == TOOLS[tool], (tool, row, TOOLS[tool])
        module, symbol = row[0], row[1]
        tree = tree_of(module)
        defined = [n for n in tree.body if isinstance(n, (ast.ClassDef, ast.FunctionDef)) and n.name == symbol]
        assert defined, f"{tool}: {symbol} is not a top-level def or class of {module}"
        want = ast.FunctionDef if row[2] == "own" else ast.ClassDef
        assert isinstance(defined[-1], want), (tool, symbol, type(defined[-1]).__name__)


def test_handler_classes_built_from_runtime():
    """S-956#1: each class symbol is importable from its module and constructed as Cls(runtime)."""
    import importlib

    from mu_spec.writes import WRITE_TOOLS

    for tool, (module, symbol, kind, _) in WRITE_TOOLS.items():
        obj = getattr(importlib.import_module(module), symbol)
        if kind == "own":
            assert list(inspect.signature(obj).parameters) == ["runtime", "args"], (tool, inspect.signature(obj))
            continue
        assert inspect.isclass(obj), (tool, obj)
        params = list(inspect.signature(obj).parameters)
        assert params == ["runtime"], (tool, params)


def test_bind_kinds_and_dry_run():
    """S-956#2: every bind kind is a BIND_KINDS member; only submit_amendment takes dry_run.

    Fails on an undeclared bind kind, on BIND_KINDS other than the five, and on dry_run set for another tool
    or left off submit_amendment.
    """
    from mu_spec.writes import BIND_KINDS as declared
    from mu_spec.writes import WRITE_TOOLS

    assert tuple(declared) == BIND_KINDS
    for tool, (_, _, kind, _) in WRITE_TOOLS.items():
        assert kind in declared, (tool, kind)
    assert [t for t, row in WRITE_TOOLS.items() if row[3] is True] == ["submit_amendment"]
    assert all(row[3] is False for t, row in WRITE_TOOLS.items() if t != "submit_amendment")


def test_allocators_root_lines_and_refusal_reasons():
    """S-956#3: ISSUE_ALLOCATORS <= ROOT_LINE_TOOLS <= WRITE_TOOLS; only RaiseIssueHandler allocates;
    AMENDMENT_REFUSAL_REASONS' keys are CATALOGUE keys.

    Fails on an allocator that names no root lines, a root-lines tool that is no write tool, on
    allocates_issue True on any handler but raise_issue's or missing there, on the table's contents other
    than the contract's, and on a refusal key the catalogue does not hold.
    """
    import importlib

    from mu_spec.refusals import CATALOGUE
    from mu_spec.writer import INBOX_FILE, ISSUES_FILE
    from mu_spec.writes import (
        AMENDMENT_REFUSAL_REASONS,
        ISSUE_ALLOCATORS,
        ROOT_LINE_TOOLS,
        WRITE_TOOLS,
    )

    assert set(ISSUE_ALLOCATORS) <= set(ROOT_LINE_TOOLS) <= set(WRITE_TOOLS)
    assert tuple(ISSUE_ALLOCATORS) == ("raise_issue",)
    assert {k: tuple(v) for k, v in ROOT_LINE_TOOLS.items()} == {
        "create_project": (INBOX_FILE,), "fork_project": (INBOX_FILE,),
        "submit_amendment": (INBOX_FILE, ISSUES_FILE), "raise_issue": (ISSUES_FILE,),
        "close_issue": (ISSUES_FILE,),
    }
    allocating = []
    for (module, symbol, kind, _) in WRITE_TOOLS.values():
        if kind == "own":
            continue
        cls = getattr(importlib.import_module(module), symbol)
        if getattr(cls, "allocates_issue", False) is True:
            allocating.append(symbol)
    assert allocating == ["RaiseIssueHandler"], allocating
    assert dict(AMENDMENT_REFUSAL_REASONS) == {
        "AMENDMENT_BROKEN_EDGE": "broken edge", "AMENDMENT_BREAKS_SLICES": "slice structure"}
    assert set(AMENDMENT_REFUSAL_REASONS) <= set(CATALOGUE)


def test_amendments_use_contracts_engine():
    """S-956#8: by AST, mu_spec.writes.amendments imports mu_spec.rules.contracts and calls would_ship; no
    module of this unit defines a top-level CONTRACTS_NAMES, UNITS_NAMES or GRAPH_NAMES.

    Fails on a private port of the contract check (no import of the engine, or would_ship never called) and
    on a module copying an engine's name table.
    """
    tree = tree_of("mu_spec.writes.amendments")
    assert "mu_spec.rules.contracts" in imported_modules(tree), sorted(imported_modules(tree))
    called = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and (
        (isinstance(n.func, ast.Name) and n.func.id == "would_ship")
        or (isinstance(n.func, ast.Attribute) and n.func.attr == "would_ship"))]
    assert called, "mu_spec.writes.amendments never calls would_ship"
    defined = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "would_ship"]
    assert not defined, "mu_spec.writes.amendments defines its own would_ship"
    for module in OWN_MODULES:
        held = top_level_names(tree_of(module)) & set(ENGINE_NAME_TABLES)
        assert not held, (module, sorted(held))


def test_graph_engine_and_runtime_reads():
    """S-956#15: by AST, amendments and slices import mu_spec.rules.graph; no module of this unit reads an
    attribute named ship, assets, prompts, append_inbox, append_issues or allocating_issues.

    Fails on a handler porting its own graph facts and on a handler reaching the Ship part, the install
    assets, the prompts, or writing the store-root files or taking the issue hold itself.
    """
    for module in ("mu_spec.writes.amendments", "mu_spec.writes.slices"):
        found = imported_modules(tree_of(module))
        assert "mu_spec.rules.graph" in found, (module, sorted(found))
    for module in OWN_MODULES:
        tree = tree_of(module)
        read = sorted({(n.attr, n.lineno) for n in ast.walk(tree)
                       if isinstance(n, ast.Attribute) and n.attr in FORBIDDEN_ATTRS})
        assert not read, (module, read)
        named = sorted({(n.id, n.lineno) for n in ast.walk(tree)
                        if isinstance(n, ast.Name) and n.id in ("append_inbox", "append_issues",
                                                                 "allocating_issues")})
        assert not named, (module, named)
        assert not {m for m in imported_modules(tree) if m == "mu_spec.measure"
                    or m.startswith("mu_spec.measure.")}, module
