"""The acceptance sweep: decidable AST checks that hold the inprocess subtree apart (S-519).

sweep_acceptance(root) parses each .py file under root/tests/acceptance with ast, never importing or
running it, names each by its dotted module name from root, and checks the five rules on that set
alone: only the subtree imports the rebuilt package, the subtree reaches no launch and no running
unit, nothing touches sys.path, only the conftest's two input reads touch the environment, and each
acceptance fixture is defined by its one owner. Standard library only: it imports no other sweeps
module, so it stands before every product and sweep unit. Every finding is an AcceptanceFailure.
"""

from __future__ import annotations

import ast
import os
from collections.abc import Mapping
from dataclasses import dataclass


@dataclass(frozen=True)
class AcceptanceFailure:
    rule: str       # one label from ACCEPTANCE_RULE_LABELS
    subject: str    # the dotted name of the module the breach sits in, or the floor module's name for a floor miss


ACCEPTANCE_RULE_LABELS: tuple[str, ...] = (
    'import-rebuilt',     # rule 1
    'inprocess-reach',    # rule 2
    'sys-path',           # rule 3
    'environment',        # rule 4
    'fixture-owner',      # rule 5
    'floor',              # a missing floor module
)
ACCEPTANCE_FLOOR: tuple[str, ...] = ('tests.acceptance.conftest', 'tests.acceptance.inprocess.conftest')
LAUNCH_PACKAGE = 'startcheck'     # the shared launch's package (startcheck.runner and startcheck.ownenv among it)
FIXTURE_OWNERS: Mapping[str, str] = {
    'acceptance_inputs': 'tests.acceptance.conftest',
    'rebuilt_package': 'tests.acceptance.inprocess.conftest',
    'written_store': 'tests.acceptance.inprocess.conftest',
}

ACCEPTANCE_DIR = ('tests', 'acceptance')
CONFTEST = 'tests.acceptance.conftest'
SUBTREE_PREFIX = 'tests.acceptance.inprocess.'
INPUT_VARS = ('MU_SPEC_REFERENCE_INSTALL', 'MU_SPEC_ACCEPTANCE_STORE')   # tests.acceptance.conftest's INPUT_VARS
ENVIRONMENT_NAMES = ('os.environ', 'os.environb', 'os.getenv')
REACH_NAMES = ('call', 'compare_reads')


def _under(name: str, package: str) -> bool:
    """Whether the dotted name is package or a module under it, matched by whole parts."""
    return name == package or name.startswith(package + '.')


def _modules(root: str) -> dict[str, str]:
    """{dotted module name: file path} of every .py file under root/tests/acceptance."""
    os.listdir(root)   # OSError when root cannot be read
    top = os.path.join(root, *ACCEPTANCE_DIR)
    found: dict[str, str] = {}
    if not os.path.isdir(top):
        return found

    def fail(error: OSError) -> None:
        raise error

    for folder, dirs, files in os.walk(top, onerror=fail):
        dirs.sort()
        parts = os.path.relpath(folder, root).replace(os.sep, '/').split('/')
        for file in sorted(files):
            if not file.endswith('.py'):
                continue
            stem = file[:-3]
            name = '.'.join(parts if stem == '__init__' else parts + [stem])
            found[name] = os.path.join(folder, file)
    return found


def _absolute(module: str, node: ast.ImportFrom, is_package: bool) -> str:
    """The absolute module a from-import names, a relative one resolved against the importing module."""
    if not node.level:
        return node.module or ''
    base = module.split('.') if is_package else module.split('.')[:-1]
    base = base[:len(base) - (node.level - 1)] if node.level > 1 else base
    return '.'.join(base + ([node.module] if node.module else []))


def _bindings(tree: ast.Module, module: str, is_package: bool) -> dict[str, str]:
    """{bound name: qualified name} for every import in the module."""
    bound: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    bound[alias.asname] = alias.name
                else:
                    first = alias.name.split('.')[0]
                    bound[first] = first
        elif isinstance(node, ast.ImportFrom):
            source = _absolute(module, node, is_package)
            for alias in node.names:
                if alias.name != '*':
                    bound[alias.asname or alias.name] = f'{source}.{alias.name}'
    return bound


def _qualified(node: ast.AST, bound: Mapping[str, str]) -> str | None:
    """The qualified name of a dotted reference (a Name followed by attribute accesses), else None."""
    attrs: list[str] = []
    while isinstance(node, ast.Attribute):
        attrs.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return None
    return '.'.join([bound.get(node.id, node.id)] + attrs[::-1])


def _top_constants(tree: ast.Module) -> dict[str, object]:
    """{name: value} of the names bound at module top level to a constant, and to nothing else."""
    values: dict[str, object] = {}
    other: set[str] = set()
    for stmt in tree.body:
        targets: list[ast.expr] = []
        value: ast.expr | None = None
        if isinstance(stmt, ast.Assign):
            targets, value = stmt.targets, stmt.value
        elif isinstance(stmt, ast.AnnAssign) and stmt.value is not None:
            targets, value = [stmt.target], stmt.value
        for target in targets:
            if isinstance(target, ast.Name) and isinstance(value, ast.Constant):
                values[target.id] = value.value
            else:
                other.update(n.id for n in ast.walk(target) if isinstance(n, ast.Name))
    return {k: v for k, v in values.items() if k not in other}


def _input_key(node: ast.expr, constants: Mapping[str, object]) -> bool:
    """Whether node is a string constant, or a top-level Name bound to one, whose value is an INPUT_VARS member."""
    value: object
    if isinstance(node, ast.Constant):
        value = node.value
    elif isinstance(node, ast.Name) and node.id in constants:
        value = constants[node.id]
    else:
        return False
    return isinstance(value, str) and value in INPUT_VARS


def _admitted_read(node: ast.AST, parents: Mapping[ast.AST, ast.AST], constants: Mapping[str, object]) -> bool:
    """Whether an os.environ reference is os.environ.get(<input constant>) or os.environ[<input constant>]."""
    parent = parents.get(node)
    if isinstance(parent, ast.Subscript) and parent.value is node:
        return isinstance(parent.ctx, ast.Load) and _input_key(parent.slice, constants)
    if isinstance(parent, ast.Attribute) and parent.value is node and parent.attr == 'get':
        call = parents.get(parent)
        return (isinstance(call, ast.Call) and call.func is parent and len(call.args) == 1
                and not call.keywords and _input_key(call.args[0], constants))
    return False


def _breaches(module: str, tree: ast.Module, is_package: bool) -> set[str]:
    """The rule labels the module breaks."""
    bound = _bindings(tree, module, is_package)
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    constants = _top_constants(tree)
    in_subtree = module.startswith(SUBTREE_PREFIX)
    broken: set[str] = set()

    for node in ast.walk(tree):
        imported: list[str] = []
        if isinstance(node, ast.Import):
            imported = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            source = _absolute(module, node, is_package)
            imported = [source]
            names = {alias.name for alias in node.names}
            if in_subtree and source.split('.')[-1] == 'conftest' and names & set(REACH_NAMES):
                broken.add('inprocess-reach')
            if source == 'sys' and 'path' in names:
                broken.add('sys-path')
            if source == 'os' and names & {'environ', 'environb', 'getenv'}:
                broken.add('environment')
        for name in imported:
            if not in_subtree and (_under(name, 'mu_spec') or _under(name, 'importlib')):
                broken.add('import-rebuilt')
            if in_subtree and _under(name, LAUNCH_PACKAGE):
                broken.add('inprocess-reach')

        if isinstance(node, ast.Name) and node.id == '__import__' and not in_subtree:
            broken.add('import-rebuilt')
        if isinstance(node, ast.Attribute) and node.attr == 'running_install' and in_subtree:
            broken.add('inprocess-reach')
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            owner = FIXTURE_OWNERS.get(node.name)
            if owner is not None and owner != module:
                broken.add('fixture-owner')

        if not isinstance(node, (ast.Name, ast.Attribute)):
            continue
        qualified = _qualified(node, bound)
        if qualified == 'sys.path' and isinstance(node, ast.Attribute):
            parent = parents.get(node)
            grandparent = parents.get(parent) if parent is not None else None
            if (isinstance(node.ctx, (ast.Store, ast.Del))
                    or (isinstance(parent, ast.Subscript) and parent.value is node
                        and isinstance(parent.ctx, (ast.Store, ast.Del)))
                    or (isinstance(parent, ast.Attribute) and parent.value is node
                        and isinstance(grandparent, ast.Call) and grandparent.func is parent)):
                broken.add('sys-path')
        if qualified in ENVIRONMENT_NAMES and (
                module != CONFTEST or qualified != 'os.environ' or not _admitted_read(node, parents, constants)):
            broken.add('environment')
    return broken


def sweep_acceptance(root: str | os.PathLike) -> list[AcceptanceFailure]:
    """Every rule breach under root/tests/acceptance and every missing floor module; [] when every rule holds."""
    modules = _modules(os.fspath(root))
    found: set[tuple[str, str]] = set()
    for module, path in modules.items():
        with open(path, 'rb') as f:
            source = f.read()
        try:
            tree = ast.parse(source, filename=path)
        except (SyntaxError, ValueError):
            continue
        is_package = os.path.basename(path) == '__init__.py'
        found.update((rule, module) for rule in _breaches(module, tree, is_package))
    found.update(('floor', name) for name in ACCEPTANCE_FLOOR if name not in modules)
    return [AcceptanceFailure(rule, subject) for rule, subject in sorted(found)]
