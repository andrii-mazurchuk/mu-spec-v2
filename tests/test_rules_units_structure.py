"""mu_spec/rules/units.py is the one owner of the work-unit engine, by AST (T-816).

A plain unit test: it parses the package's source with ast and imports from the package only
mu_spec.rules.units, for UNITS_NAMES, UNITS_CALLERS and the four field names, and mu_spec.rules.graph,
for GRAPH_NAMES; no acceptance input, no unit launched. The helpers top_defs, top_classes,
top_assigned, imports and public are those of test_rules_graph_one_owner, taken from tests.ast_support
(the AST test-support module, which self-checks them), never from another test module. The modules are
the .py files under the package directory, each named by its dotted name (a package's __init__.py by
the package's name). The source sweep is the repository's own entry, sweeps.source.sweep (S-627),
never re-implemented here. Modules under test are imported inside the test, so a module not yet written
fails only the tests that need it.
"""

import ast
import importlib.util
import sys
from collections import Counter
from pathlib import Path

ENGINE = "mu_spec.rules.units"
ALLOWED = ("mu_spec.codec", "mu_spec.order", "mu_spec.refusals", "mu_spec.rules.graph")
NEVER = ("mu_spec.measure", "mu_spec.store", "mu_spec.writer", "mu_spec.registry", "mu_spec.github")
NAMES = ('live_units', 'resolved_cut', 'unit_waves', 'drift', 'retired_citations', 'work_unit_answer', 'cut_line',
         'unit_cycle', 'dead_end_body')
CALLERS = ('mu_spec.reads.units', 'mu_spec.ship.part')
FIELDS = ('key', 'anchor', 'entries', 'modules', 'slices', 'tests', 'size')
DECLARED = {"UNIT_KEY_FIELD", "UNIT_FIELDS", "CUT_SEQ_FIELD", "GATE_SOUND_FIELD", "UNITS_NAMES", "UNITS_CALLERS"}


def _under(name: str, module: str) -> bool:
    return name == module or name.startswith(module + ".")


def _package_dir() -> Path:
    spec = importlib.util.find_spec("mu_spec")
    assert spec is not None and spec.submodule_search_locations, "mu_spec is not a package"
    return Path(next(iter(spec.submodule_search_locations)))


def _package_modules(top: Path) -> dict[str, Path]:
    """Dotted name -> file for every .py file under the mu_spec package directory top."""
    out = {}
    for path in sorted(top.rglob("*.py")):
        rel = path.relative_to(top).with_suffix("").parts
        dotted = ["mu_spec", *rel]
        if dotted[-1] == "__init__":
            dotted = dotted[:-1]
        out[".".join(dotted)] = path
    return out


def _parse(path: Path) -> ast.Module:
    return ast.parse(path.read_bytes(), filename=str(path))


def test_rules_units_one_owner():
    from mu_spec.rules.graph import GRAPH_NAMES
    from mu_spec.rules.units import (
        CUT_SEQ_FIELD,
        GATE_SOUND_FIELD,
        UNIT_FIELDS,
        UNIT_KEY_FIELD,
        UNITS_CALLERS,
        UNITS_NAMES,
    )
    from sweeps.source import sweep
    from tests.ast_support import imports, public, top_assigned, top_classes, top_defs

    # 1. the declared lists and field names
    assert UNITS_NAMES == NAMES, UNITS_NAMES
    assert len(UNITS_NAMES) == 9 == len(set(UNITS_NAMES))
    assert UNITS_CALLERS == CALLERS, UNITS_CALLERS
    assert sorted(set(UNITS_NAMES) & set(GRAPH_NAMES)) == []
    assert UNIT_KEY_FIELD == "key", UNIT_KEY_FIELD
    assert UNIT_FIELDS == FIELDS, UNIT_FIELDS
    assert len(UNIT_FIELDS) == 7 == len(set(UNIT_FIELDS))
    assert UNIT_FIELDS[0] == UNIT_KEY_FIELD
    assert CUT_SEQ_FIELD == "seq", CUT_SEQ_FIELD
    assert GATE_SOUND_FIELD == "sound", GATE_SOUND_FIELD

    # 2. units.py's public defs are exactly UNITS_NAMES, each once; no public class; the six assignments
    top = _package_dir()
    modules = _package_modules(top)
    assert ENGINE in modules and modules[ENGINE].name == "units.py", sorted(modules)
    U = _parse(modules[ENGINE])
    defs = public(top_defs(U))
    assert defs == set(UNITS_NAMES), (sorted(defs - set(UNITS_NAMES)), sorted(set(UNITS_NAMES) - defs))
    counts = Counter(n.name for n in U.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)))
    assert sorted(n for n in UNITS_NAMES if counts[n] != 1) == [], dict(counts)
    assert public(top_classes(U)) == set(), sorted(public(top_classes(U)))
    assert public(top_assigned(U)) == DECLARED, sorted(public(top_assigned(U)))

    # 3. the engine imports only the standard library and its four mu_spec modules
    named = imports(U, ENGINE)
    bad = sorted(n for n in named
                 if not any(_under(n, a) for a in ALLOWED) and n.split(".")[0] not in sys.stdlib_module_names)
    assert bad == [], f"{ENGINE} imports {bad!r}"
    assert sorted(n for n in named if any(_under(n, m) for m in NEVER)) == []

    # 4. no other module defines a UNITS_NAMES name
    for m, path in modules.items():
        if m == ENGINE:
            continue
        clash = sorted(top_defs(_parse(path)) & set(UNITS_NAMES))
        assert clash == [], f"{m} defines {clash!r}"

    # 5. every caller exists and imports the engine
    for c in UNITS_CALLERS:
        assert c in modules, f"{c} is not a module of the package"
        # a package's __init__.py resolves its relative imports against the package itself
        found = imports(_parse(modules[c]), c + ".__init__" if modules[c].name == "__init__.py" else c)
        assert any(_under(n, ENGINE) for n in found), f"{c} never imports {ENGINE}"

    # 6. the source sweep passes
    assert sweep(top.parent) == []
