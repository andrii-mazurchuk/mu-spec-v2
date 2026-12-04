"""By AST, measurements reach read answers only through the measure functions CALLERS names (T-621).

propose_slicing, score_slicing and get_insights in mu_spec.reads.slicing each call exactly the
mu_spec.measure functions CALLERS gives them, get_insights handing the inbox to both inbox measures;
no other function of that module, and no other module under mu_spec.reads (mu_spec.reads.units
included), imports or calls a measure function. The source is parsed, never imported: the only
package module this test imports is mu_spec.measure, inside the test, so a module not yet written
fails only the tests that need it.
"""

import ast
import importlib.util
import pathlib

MEASURE = "mu_spec.measure"
SLICING = "mu_spec.reads.slicing"
UNITS = "mu_spec.reads.units"
MEASURING_TOOLS = ("propose_slicing", "score_slicing", "get_insights")
INBOX_CALLS = ("change_locality", "corrections_by_layer")


def absolute(node: ast.ImportFrom, package: str) -> str:
    """The absolute module an ImportFrom names, a relative one resolved against package."""
    if not node.level:
        return node.module or ""
    base = package.split(".")
    base = base[: len(base) - (node.level - 1)] if node.level > 1 else base
    return ".".join(base + ([node.module] if node.module else []))


def bindings(tree: ast.Module, package: str = "") -> tuple[dict[str, str], set[str]]:
    """(name -> measure function it is bound to, dotted prefixes naming mu_spec.measure) from every import."""
    direct: dict[str, str] = {}
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            source = absolute(node, package)
            for alias in node.names:
                if source == MEASURE:
                    direct[alias.asname or alias.name] = alias.name
                elif f"{source}.{alias.name}" == MEASURE:
                    modules.add(alias.asname or alias.name)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == MEASURE:
                    modules.add(alias.asname or MEASURE)
    return direct, modules


def dotted(node: ast.expr) -> str | None:
    """'a.b.c' for a Name/Attribute chain; None for anything else."""
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return None
    parts.append(node.id)
    return ".".join(reversed(parts))


def resolve(call: ast.Call, direct: dict[str, str], modules: set[str]) -> str | None:
    """The measure module's function name a call reaches, statically; None when it reaches none."""
    name = dotted(call.func)
    if name is None:
        return None
    if name in direct:
        return direct[name]
    prefix, _, last = name.rpartition(".")
    return last if prefix in modules else None


def measure_calls(tree: ast.Module, measures, package: str = "") -> dict[str, set[str]]:
    """Each top-level function name -> the MEASURES members called anywhere inside it."""
    direct, modules = bindings(tree, package)
    out: dict[str, set[str]] = {}
    for fn in tree.body:
        if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            called = {resolve(n, direct, modules) for n in ast.walk(fn) if isinstance(n, ast.Call)}
            out[fn.name] = {f for f in called if f is not None and f in measures}
    return out


def measure_imports(tree: ast.Module, package: str = "") -> bool:
    """Whether the module holds any import resolving to mu_spec.measure or a name in it."""
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            source = absolute(node, package)
            if source == MEASURE or source.startswith(MEASURE + "."):
                return True
            if any(f"{source}.{alias.name}" == MEASURE for alias in node.names):
                return True
        elif isinstance(node, ast.Import):
            if any(a.name == MEASURE or a.name.startswith(MEASURE + ".") for a in node.names):
                return True
    return False


def reads_modules() -> dict[str, tuple[ast.Module, str]]:
    """Every .py file under the reads package's directory: dotted name -> (tree, its package)."""
    spec = importlib.util.find_spec("mu_spec.reads")
    assert spec is not None and spec.submodule_search_locations, "mu_spec.reads is no package"
    out = {}
    for location in spec.submodule_search_locations:
        root = pathlib.Path(location)
        for f in sorted(root.rglob("*.py")):
            parts = list(f.relative_to(root).with_suffix("").parts)
            is_init = parts[-1] == "__init__"
            if is_init:
                parts = parts[:-1]
            name = ".".join(["mu_spec", "reads", *parts])
            package = name if is_init else name.rpartition(".")[0]
            out[name] = (ast.parse(f.read_text(encoding="utf-8")), package)
    return out


def test_measure_calls_by_ast():
    from mu_spec.measure import CALLERS, MEASURES

    # the helper resolves every import form before any product module is judged
    assert measure_calls(ast.parse("from mu_spec.measure import score as s\ndef g(r):\n    return s(r, {})"),
                         MEASURES) == {"g": {"score"}}
    assert measure_calls(ast.parse("from mu_spec import measure\ndef g(r):\n"
                                   "    return [measure.structural(r) for _ in ()]"), MEASURES) == {"g": {"structural"}}
    assert measure_calls(ast.parse("import mu_spec.measure as mm\ndef g(r):\n    return mm.candidates(r)"),
                         MEASURES) == {"g": {"candidates"}}
    assert measure_calls(ast.parse("def g(r):\n    return score(r)"), MEASURES) == {"g": set()}

    modules = reads_modules()
    assert SLICING in modules, f"{SLICING} is not among {sorted(modules)!r}"
    assert UNITS in modules, f"{UNITS} is not among {sorted(modules)!r}"

    # 1. the three measuring tools call exactly CALLERS' functions; nothing else in the module calls one
    tree, package = modules[SLICING]
    c = measure_calls(tree, MEASURES, package)
    for tool in MEASURING_TOOLS:
        assert tool in c, f"{SLICING} has no top-level def {tool}"
        assert c[tool] == set(CALLERS[tool]), (tool, sorted(c[tool]), sorted(CALLERS[tool]))
    others = {name: sorted(found) for name, found in c.items() if name not in MEASURING_TOOLS and found}
    assert others == {}, f"other functions of {SLICING} call measure functions: {others!r}"

    # 2. get_insights hands the inbox to both inbox measures
    direct, mods = bindings(tree, package)
    insights = next(n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and n.name == "get_insights")
    for node in ast.walk(insights):
        if isinstance(node, ast.Call) and resolve(node, direct, mods) in INBOX_CALLS:
            assert len(node.args) >= 2 or any(k.arg == "inbox" for k in node.keywords), (
                f"get_insights calls {resolve(node, direct, mods)} without the inbox at line {node.lineno}")

    # 3. no other module under mu_spec.reads imports or calls a measure function
    for name, (tree, package) in modules.items():
        if name == SLICING:
            continue
        assert not measure_imports(tree, package), f"{name} imports {MEASURE}"
        found = {fn: sorted(f) for fn, f in measure_calls(tree, MEASURES, package).items() if f}
        assert found == {}, f"{name} calls measure functions: {found!r}"
