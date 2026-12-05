"""mu_spec/rules/contracts.py is the one owner of the amendment preview's contract check, by AST (T-636).

A plain unit test: it parses the package's source with ast and imports from the package only
mu_spec.rules.contracts, for its declared tuples, mu_spec.rules.units, for UNITS_NAMES, and
mu_spec.rules.graph, for GRAPH_NAMES; no acceptance input, no unit launched. The helpers top_defs,
top_classes, top_assigned, imports and public are those of test_rules_graph_one_owner, imported from its
file, which self-checks them on snippets. The modules are the .py files under the package directory, each
named by its dotted name (a package's __init__.py by the package's name). The source sweep is the
repository's own entry, sweeps.source.sweep (S-627), never re-implemented here. Modules under test are
imported inside the test, so a module not yet written fails only the tests that need it.
"""

import ast
import sys
from collections import Counter

from tests.test_rules_graph_structure import (
    imports,
    package_dir,
    package_modules,
    parse,
    public,
    top_assigned,
    top_classes,
    top_defs,
    under,
)

ENGINE = "mu_spec.rules.contracts"
ALLOWED = ("mu_spec.codec", "mu_spec.order", "mu_spec.rules.graph", "mu_spec.rules.units")
NEVER = ("mu_spec.github", "mu_spec.ship", "mu_spec.store", "mu_spec.measure", "mu_spec.writer", "mu_spec.registry")
NAMES = ('shipped_units', 'keyed_by_lineage', 'render_ticket', 'contract_of', 'contracts', 'would_ship')
CALLERS = ('mu_spec.writes.amendments',)
DECLARED = {"SHIP_KINDS", "WOULD_SHIP_FIELDS", "CONTRACTS_NAMES", "CONTRACTS_CALLERS"}


def _would_ship_calls(tree: ast.Module, module: str, package: bool = False) -> list[ast.Call]:
    """The calls in tree whose function is a name resolving to would_ship of the engine: a name a
    from-import of the engine binds to it, or an attribute would_ship of a name bound to the engine."""
    parts = module.split(".") if package else module.split(".")[:-1]

    def resolved(n: ast.ImportFrom) -> str:
        if not n.level:
            return n.module or ""
        base = parts[: len(parts) - (n.level - 1)] if n.level - 1 <= len(parts) else []
        return ".".join(base + ([n.module] if n.module else []))

    direct: set[str] = set()   # local names bound to the engine's would_ship
    aliases: set[str] = set()  # local names bound to the engine module itself
    dotted: set[str] = set()   # `import mu_spec.rules.contracts` spelled out in full
    for n in ast.walk(tree):
        if isinstance(n, ast.ImportFrom):
            m = resolved(n)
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
                        dotted.add(ENGINE)

    def names_engine(e: ast.expr) -> bool:
        if isinstance(e, ast.Name):
            return e.id in aliases
        spelled = []
        while isinstance(e, ast.Attribute):
            spelled.append(e.attr)
            e = e.value
        if isinstance(e, ast.Name):
            spelled.append(e.id)
            return ".".join(reversed(spelled)) in dotted
        return False

    out = []
    for n in ast.walk(tree):
        if not isinstance(n, ast.Call):
            continue
        f = n.func
        by_name = isinstance(f, ast.Name) and f.id in direct
        by_attribute = isinstance(f, ast.Attribute) and f.attr == "would_ship" and names_engine(f.value)
        if by_name or by_attribute:
            out.append(n)
    return out


def test_rules_contracts_one_owner():
    # the call finder, self-checked on snippets first
    assert _would_ship_calls(ast.parse("from mu_spec.rules.contracts import would_ship\nwould_ship(a, b)"),
                             CALLERS[0])
    assert _would_ship_calls(ast.parse("from ..rules.contracts import would_ship as ws\nws(a, b)"), CALLERS[0])
    assert _would_ship_calls(ast.parse("from mu_spec.rules import contracts as c\nc.would_ship(a, b)"), CALLERS[0])
    assert _would_ship_calls(ast.parse("import mu_spec.rules.contracts as rc\nrc.would_ship(a, b)"), CALLERS[0])
    assert _would_ship_calls(ast.parse("import mu_spec.rules.contracts\nmu_spec.rules.contracts.would_ship(a)"),
                             CALLERS[0])
    assert not _would_ship_calls(ast.parse("from mu_spec.rules.contracts import contracts\n"
                                           "def would_ship(a, b):\n    return contracts(a)\nwould_ship(a, b)"),
                                 CALLERS[0])
    assert not _would_ship_calls(ast.parse("import mu_spec.rules.contracts as c\nx.would_ship(a)"), CALLERS[0])

    from mu_spec.rules.contracts import (
        CONTRACTS_CALLERS,
        CONTRACTS_NAMES,
        SHIP_KINDS,
        WOULD_SHIP_FIELDS,
    )

    from mu_spec.rules.graph import GRAPH_NAMES
    from mu_spec.rules.units import UNITS_NAMES
    from sweeps.source import sweep

    # 1. the declared tuples
    assert CONTRACTS_NAMES == NAMES, CONTRACTS_NAMES
    assert len(CONTRACTS_NAMES) == 6 == len(set(CONTRACTS_NAMES))
    assert SHIP_KINDS == ('edit', 'follow_up'), SHIP_KINDS
    assert WOULD_SHIP_FIELDS == ('key', 'number', 'ship'), WOULD_SHIP_FIELDS
    assert CONTRACTS_CALLERS == CALLERS, CONTRACTS_CALLERS
    assert sorted(set(CONTRACTS_NAMES) & set(UNITS_NAMES)) == []
    assert sorted(set(CONTRACTS_NAMES) & set(GRAPH_NAMES)) == []

    # 2. contracts.py's public defs are exactly CONTRACTS_NAMES, each once; no public class; the four assignments
    top = package_dir()
    modules = package_modules(top)
    assert ENGINE in modules and modules[ENGINE].name == "contracts.py", sorted(modules)
    C = parse(modules[ENGINE])
    defs = public(top_defs(C))
    assert defs == set(CONTRACTS_NAMES), (sorted(defs - set(CONTRACTS_NAMES)), sorted(set(CONTRACTS_NAMES) - defs))
    counts = Counter(n.name for n in C.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)))
    assert sorted(n for n in CONTRACTS_NAMES if counts[n] != 1) == [], dict(counts)
    assert public(top_classes(C)) == set(), sorted(public(top_classes(C)))
    assert public(top_assigned(C)) == DECLARED, sorted(public(top_assigned(C)))

    # 3. the engine imports only the standard library and its four mu_spec modules
    named = imports(C, ENGINE)
    bad = sorted(n for n in named
                 if not any(under(n, a) for a in ALLOWED) and n.split(".")[0] not in sys.stdlib_module_names)
    assert bad == [], f"{ENGINE} imports {bad!r}"
    assert sorted(n for n in named if any(under(n, m) for m in NEVER)) == []

    # 4. the engine defines no units or graph name, and no other module defines a CONTRACTS_NAMES name
    assert sorted(top_defs(C) & (set(UNITS_NAMES) | set(GRAPH_NAMES))) == []
    for m, path in modules.items():
        if m == ENGINE:
            continue
        clash = sorted(top_defs(parse(path)) & set(CONTRACTS_NAMES))
        assert clash == [], f"{m} defines {clash!r}"

    # 5. the amendment handler exists, imports the engine and calls its would_ship
    for c in CONTRACTS_CALLERS:
        assert c in modules, f"{c} is not a module of the package"
        package = modules[c].name == "__init__.py"
        tree = parse(modules[c])
        found = imports(tree, c, package=package)
        assert any(under(n, ENGINE) for n in found), f"{c} never imports {ENGINE}"
        assert _would_ship_calls(tree, c, package=package), f"{c} never calls {ENGINE}.would_ship"

    # 6. the source sweep passes
    assert sweep(top.parent) == []
