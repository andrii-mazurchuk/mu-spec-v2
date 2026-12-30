"""S-950 by AST: mu_spec.rules.contracts's public names, its imports, its one caller, and that no other
mu_spec module defines a CONTRACTS_NAMES def (the Ship part's ticket_of, render_ticket and contract_of
allowed). Parsing only, except the engine's declared tuples and the repository's source sweep; modules
under test are imported inside each test.
"""

import ast
import importlib.util
import shutil
import sys
from collections import Counter
from pathlib import Path

from tests.ast_support import imports, public, top_assigned, top_classes, top_defs

ENGINE = "mu_spec.rules.contracts"
CALLER = "mu_spec.writes.amendments"
ALLOWED = ("mu_spec.codec", "mu_spec.order", "mu_spec.rules.graph", "mu_spec.rules.units")
NAMES = ("shipped_units", "keyed_by_lineage", "preview_ticket", "preview_contract", "contracts", "would_ship")
PART_NAMES = ("ticket_of", "render_ticket", "contract_of")
LISTS = {"SHIP_KINDS", "WOULD_SHIP_FIELDS", "SHIP_PART_NAMES", "CONTRACTS_NAMES", "CONTRACTS_CALLERS"}


def _under(name: str, module: str) -> bool:
    return name == module or name.startswith(module + ".")


def _pkg() -> Path:
    spec = importlib.util.find_spec("mu_spec")
    assert spec is not None and spec.submodule_search_locations, "mu_spec is not a package"
    return Path(next(iter(spec.submodule_search_locations)))


def _modules(top: Path) -> dict[str, Path]:
    out = {}
    for path in sorted(top.rglob("*.py")):
        parts = ["mu_spec", *path.relative_to(top).with_suffix("").parts]
        if parts[-1] == "__init__":
            parts = parts[:-1]
        out[".".join(parts)] = path
    return out


def _parse(path: Path) -> ast.Module:
    return ast.parse(path.read_bytes(), filename=str(path))


def _clashes(top: Path) -> list[tuple[str, str]]:
    """(module, name) for every module but the engine defining a CONTRACTS_NAMES name at top level."""
    return sorted((m, n) for m, p in _modules(top).items() if m != ENGINE for n in top_defs(_parse(p)) & set(NAMES))


def _append(copy: Path, rel: str, text: str) -> None:
    path = copy / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    for d in path.relative_to(copy).parents:
        init = copy / d / "__init__.py"
        if d != Path(".") and not init.exists():
            init.write_text("")
    old = path.read_text(encoding="utf-8") if path.exists() else ""
    path.write_text(old + ("\n" if old and not old.endswith("\n") else "") + text + "\n", encoding="utf-8")


def _calls_would_ship(tree: ast.Module, module: str) -> bool:
    """True when tree calls the engine's would_ship: a name a from-import binds to it, or the attribute
    would_ship of a name bound to the engine module."""
    package = module.split(".")[:-1]
    direct, aliases, dotted = set(), set(), False
    for n in ast.walk(tree):
        if isinstance(n, ast.ImportFrom):
            base = package[: len(package) - (n.level - 1)] if n.level else []
            m = ".".join(base + ([n.module] if n.module else [])) if n.level else (n.module or "")
            for a in n.names:
                if m == ENGINE and a.name == "would_ship":
                    direct.add(a.asname or a.name)
                elif f"{m}.{a.name}" == ENGINE:
                    aliases.add(a.asname or a.name)
        elif isinstance(n, ast.Import):
            for a in n.names:
                if a.name == ENGINE:
                    if a.asname:
                        aliases.add(a.asname)
                    else:
                        dotted = True
    for n in ast.walk(tree):
        if not isinstance(n, ast.Call):
            continue
        f = n.func
        if isinstance(f, ast.Name) and f.id in direct:
            return True
        if isinstance(f, ast.Attribute) and f.attr == "would_ship":
            v = f.value
            if isinstance(v, ast.Name) and v.id in aliases:
                return True
            if dotted and ast.unparse(v) == ENGINE:
                return True
    return False


def test_public_names_exactly_contracts_names():
    """S-950#1: public defs exactly CONTRACTS_NAMES (6), each once, no public class; public assignments
    exactly the five lists; CONTRACTS_NAMES and SHIP_PART_NAMES disjoint."""
    from mu_spec.rules.contracts import CONTRACTS_CALLERS, CONTRACTS_NAMES, SHIP_KINDS, SHIP_PART_NAMES, WOULD_SHIP_FIELDS

    assert tuple(CONTRACTS_NAMES) == NAMES, CONTRACTS_NAMES
    assert tuple(SHIP_PART_NAMES) == PART_NAMES, SHIP_PART_NAMES
    assert tuple(SHIP_KINDS) == ("edit", "follow_up"), SHIP_KINDS
    assert tuple(WOULD_SHIP_FIELDS) == ("key", "number", "ship"), WOULD_SHIP_FIELDS
    assert tuple(CONTRACTS_CALLERS) == (CALLER,), CONTRACTS_CALLERS
    assert set(CONTRACTS_NAMES).isdisjoint(SHIP_PART_NAMES)

    tree = _parse(_modules(_pkg())[ENGINE])
    assert public(top_defs(tree)) == set(NAMES), sorted(public(top_defs(tree)) ^ set(NAMES))
    counts = Counter(n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)))
    assert [n for n in NAMES if counts[n] != 1] == [], dict(counts)
    assert public(top_classes(tree)) == set(), sorted(public(top_classes(tree)))
    assert public(top_assigned(tree)) == LISTS, sorted(public(top_assigned(tree)) ^ LISTS)


def test_imports_and_amendment_caller():
    """S-950#2: mu_spec.writes.amendments imports the engine and calls would_ship; the engine imports only
    the stdlib, mu_spec.codec, mu_spec.order, mu_spec.rules.graph and mu_spec.rules.units, nothing under
    mu_spec.ship."""
    modules = _modules(_pkg())
    engine = imports(_parse(modules[ENGINE]), ENGINE)
    bad = sorted(n for n in engine
                 if not any(_under(n, a) for a in ALLOWED) and n.split(".")[0] not in sys.stdlib_module_names)
    assert bad == [], f"{ENGINE} imports {bad!r}"
    assert [n for n in engine if _under(n, "mu_spec.ship")] == []

    assert CALLER in modules, f"{CALLER} is not a module of the package"
    tree = _parse(modules[CALLER])
    assert any(_under(n, ENGINE) for n in imports(tree, CALLER)), f"{CALLER} never imports {ENGINE}"
    assert _calls_would_ship(tree, CALLER), f"{CALLER} never calls {ENGINE}.would_ship"


def test_call_finder_self_check():
    """S-950#2: the would_ship call finder tells a call of the engine's would_ship from a local one."""
    assert _calls_would_ship(ast.parse("from mu_spec.rules.contracts import would_ship\nwould_ship(a, b)"), CALLER)
    assert _calls_would_ship(ast.parse("from ..rules.contracts import would_ship as w\nw(a, b)"), CALLER)
    assert _calls_would_ship(ast.parse("from mu_spec.rules import contracts as c\nc.would_ship(a, b)"), CALLER)
    assert not _calls_would_ship(ast.parse("def would_ship(a, b):\n    return a\nwould_ship(1, 2)"), CALLER)
    assert not _calls_would_ship(ast.parse("from mu_spec.rules.contracts import contracts\nx.would_ship(1)"), CALLER)


def test_no_other_module_defines_a_contracts_name(tmp_path):
    """S-950#3: no other mu_spec module defines a CONTRACTS_NAMES def; a copy where mu_spec/ship/plan.py
    defines ticket_of and mu_spec/ship/render.py render_ticket and contract_of passes; the source sweep
    passes."""
    from sweeps.source import sweep

    top = _pkg()
    assert ENGINE in _modules(top), f"{ENGINE} is not a module of the package"
    assert _clashes(top) == []

    one = tmp_path / "one" / "mu_spec"
    shutil.copytree(top, one)
    _append(one, "ship/plan.py", "def ticket_of(u):\n    return u")
    _append(one, "ship/render.py", "def render_ticket(a):\n    return a\n\ndef contract_of(t):\n    return t")
    assert _clashes(one) == []

    # the check bites: a CONTRACTS_NAMES def under the Ship part is found
    two = tmp_path / "two" / "mu_spec"
    shutil.copytree(top, two)
    _append(two, "ship/render.py", "def preview_ticket(s, a):\n    return a")
    assert _clashes(two) == [("mu_spec.ship.render", "preview_ticket")]

    assert sweep(top.parent) == []
