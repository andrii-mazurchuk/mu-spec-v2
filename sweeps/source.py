"""The source sweep: decidable AST checks over every mu_spec module (S-401).

Development and test only; it sits beside mu_spec, never inside it, so it is not itself swept and the
serving unit never reaches it. sweep(root) parses each .py file under root/mu_spec with ast, never
importing or running it, and checks that no module starts a process or evaluates text (save the
dashboard worker's one spawn of the package's own code), that each outside input is reached only from
its named modules, and S-527's measurement rules 1 to 4. Every finding is a Failure in the list.
"""

from __future__ import annotations

import ast
import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from mu_spec.measure import ADMISSION_MODULES, MEASURE_IMPORTERS

PACKAGE = "mu_spec"
MEASURE = "mu_spec.measure"
WORKER = "mu_spec.dash.worker"
CODEC = "mu_spec.codec"


@dataclass(frozen=True)
class Failure:
    rule: str       # one label from RULE_LABELS
    subject: str    # a dotted module name; a package name for a floor miss on a package; for a transitive import, the chain of module names joined by ' -> ', importer first, the forbidden module last


GITHUB_HOLDERS: tuple[str, ...] = (
    'mu_spec.registry',      # builds the client and the Ship part (build_runtime)
    'mu_spec.ship.part',     # holds the client through the sender; the Ship part itself
    'mu_spec.ship.sender',   # the one caller of GitHubClient.request
    'mu_spec.ship.plan',     # imports GitHubUnreachable from mu_spec.github
    'mu_spec.ship.access',   # imports GitHubUnreachable from mu_spec.github
    'mu_spec.actions',       # reads runtime.ship; never imports mu_spec.github
    'mu_spec.dash.assemble', # reads runtime.ship.marker once and hands the marker on; never imports mu_spec.github
)
PROCESS_EXEMPT: Mapping[str, str] = {
    'mu_spec.dash.worker': 'import multiprocessing',   # the dashboard's one worker process, spawned from the package's own code
}
FORBIDDEN_EVERYWHERE = (
    'import subprocess', 'import multiprocessing', 'import pty', 'import runpy', 'import code', 'import codeop', 'import pickle', 'import marshal',
    'import importlib', 'import builtins', 'import ctypes',
    'os.system', 'os.popen', 'os.exec*', 'os.spawn*', 'os.fork', 'os.forkpty', 'os.posix_spawn*', 'os.startfile',
    'name:eval', 'name:exec', 'name:compile', 'name:__import__', 'name:breakpoint', 'name:__builtins__',
)
NO_REBIND = ('eval', 'exec', 'compile', '__import__', 'breakpoint', 'open')
PURE_PATHS = ('PurePath', 'PurePosixPath', 'PureWindowsPath')
ONLY_IN = {
    'environment: os.environ, os.environb, os.getenv, os.putenv':                                  ('mu_spec.outside',),
    'time: time.time, time.time_ns, time.monotonic, time.perf_counter, time.localtime, time.gmtime, time.ctime, time.strftime, datetime.datetime.now, datetime.datetime.utcnow, datetime.datetime.today, datetime.date.today': ('mu_spec.outside',),
    'waiting: time.sleep':                                                                         ('mu_spec.ship.part',),
    'files: name:open, io.open, os.open, os.listdir, os.scandir, os.walk, os.stat, os.lstat, os.replace, os.rename, os.remove, os.unlink, os.rmdir, os.fsync, os.makedirs, os.mkdir, os.getcwd, os.chdir, os.truncate, os.utime, os.chmod, os.path.exists, os.path.isfile, os.path.isdir, os.path.getsize, os.path.realpath, os.path.abspath, import shutil, import tempfile, import glob, import fileinput': ('mu_spec.store', 'mu_spec.outside'),
    'concrete paths: from pathlib import except PurePath, PurePosixPath, PureWindowsPath':         ('mu_spec.store', 'mu_spec.outside', 'mu_spec.codec'),
    'path holders: .state_dir, .prompts_dir, .root, .directory':                                   ('mu_spec.store', 'mu_spec.outside', 'mu_spec.registry'),
    'outbound: import http.client, import urllib.request, socket.create_connection':              ('mu_spec.github',),
    'github: import mu_spec.github, name:GitHubClient, .github, .ship@load':                       GITHUB_HOLDERS + ('mu_spec.github',),
}
CODEC_DISK_METHODS = ('.open', '.exists', '.stat', '.lstat', '.is_file', '.is_dir', '.iterdir', '.glob', '.rglob', '.read_bytes', '.read_text', '.write_bytes', '.write_text', '.mkdir', '.touch', '.unlink', '.resolve', '.cwd', '.chmod')   # forbidden in mu_spec.codec only

ONLY_IN_LABEL = 'only-in:{group}'   # {group}: the text of an ONLY_IN key before its first ':'; 8 labels
RULE_LABELS: tuple[str, ...] = (
    'forbidden',        # a FORBIDDEN_EVERYWHERE use outside its PROCESS_EXEMPT lift
    'rebind',           # a NO_REBIND binding
    'process-form',     # a breach of the worker form rules 1 to 3 in mu_spec.dash.worker
    'codec-disk',       # a CODEC_DISK_METHODS attribute in mu_spec.codec
    'measure-1', 'measure-2', 'measure-3', 'measure-4',   # S-527's measurement rules 1 to 4
    'floor',            # a missing floor member: this entry's floor or S-527's
) + tuple(ONLY_IN_LABEL.format(group=k.split(':', 1)[0]) for k in ONLY_IN)

FLOOR_MODULES: tuple[str, ...] = (
    'mu_spec.outside', 'mu_spec.order', 'mu_spec.refusals', 'mu_spec.codec', 'mu_spec.github', 'mu_spec.store',
    'mu_spec.keys', 'mu_spec.tools.schemas', 'mu_spec.tools.catalogue', 'mu_spec.measure', 'mu_spec.diffaudit',
    'mu_spec.writer', 'mu_spec.registry',
)
# S-527's measurement floor: four modules, and three packages each holding a module besides its __init__
MEASURE_FLOOR_MODULES = ('mu_spec.refusals', 'mu_spec.keys', 'mu_spec.writer', 'mu_spec.registry')
MEASURE_FLOOR_PACKAGES = ('mu_spec.rules', 'mu_spec.writes', 'mu_spec.reads')
MEASURE_NOT_IMPORTED_BY_MEASURE = ('mu_spec.writer', 'mu_spec.registry', 'mu_spec.store')


def sweep(root: str | os.PathLike) -> list[Failure]:
    """Every rule over the modules under root/mu_spec; [] when every rule holds. OSError when root cannot be read."""
    sources, packages = read_package(root)
    return check(sources, packages)


def read_package(root: str | os.PathLike) -> tuple[dict[str, bytes], set[str]]:
    """Dotted module name -> source bytes for every .py file under root/mu_spec, and the names given by
    an __init__.py; nothing is imported."""
    base = os.fspath(root)
    with os.scandir(base):
        pass
    top = os.path.join(base, PACKAGE)
    sources: dict[str, bytes] = {}
    packages: set[str] = set()
    if not os.path.isdir(top):
        return sources, packages
    for directory, dirs, files in os.walk(top):
        dirs.sort()
        rel = os.path.relpath(directory, top)
        parts = [PACKAGE] + ([] if rel == os.curdir else rel.split(os.sep))
        for file in sorted(files):
            if not file.endswith('.py'):
                continue
            stem = file[:-3]
            name = '.'.join(parts if stem == '__init__' else parts + [stem])
            if stem == '__init__':
                packages.add(name)
            with open(os.path.join(directory, file), 'rb') as handle:
                sources[name] = handle.read()
    return sources, packages


def check(sources: Mapping[str, str | bytes], packages: Iterable[str] = ()) -> list[Failure]:
    """Every rule over the given modules (dotted name -> source; packages: the names held as an
    __init__), sorted by (rule, subject), one per pair."""
    packages = set(packages)
    modules = {name: _Module(name, ast.parse(text, filename=name), name in packages) for name, text in sources.items()}
    found: set[tuple[str, str]] = set()
    for module in modules.values():
        found.update(module.failures())
    found.update(_measure_failures(modules))
    found.update(('floor', member) for member in _floor_misses(modules))
    return [Failure(rule, subject) for rule, subject in sorted(found)]


# --- entries -------------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Entry:
    form: str       # 'import', 'except', 'name', 'attr', 'dotted'
    target: str     # the module, name, attribute or dotted name
    load_only: bool = False
    excepted: tuple[str, ...] = ()


def _entry(text: str) -> _Entry:
    if text.startswith('import '):
        return _Entry('import', text[len('import '):].strip())
    if text.startswith('from '):
        module, rest = text[len('from '):].split(' import except ', 1)
        return _Entry('except', module.strip(), excepted=tuple(n.strip() for n in rest.split(',')))
    if text.startswith('name:'):
        return _Entry('name', text[len('name:'):])
    if text.startswith('.'):
        attr = text[1:]
        if attr.endswith('@load'):
            return _Entry('attr', attr[:-len('@load')], load_only=True)
        return _Entry('attr', attr)
    return _Entry('dotted', text)


def _group_entries(key: str) -> tuple[str, tuple[_Entry, ...]]:
    """An ONLY_IN key's group label and its entries; a 'from m import except A, B' entry keeps its list."""
    group, listed = key.split(':', 1)
    texts: list[str] = []
    for piece in (p.strip() for p in listed.split(',')):
        if texts and ' import except ' in texts[-1] and piece.isidentifier():
            texts[-1] += ', ' + piece
        else:
            texts.append(piece)
    return ONLY_IN_LABEL.format(group=group), tuple(_entry(t) for t in texts)


FORBIDDEN_ENTRIES = tuple((text, _entry(text)) for text in FORBIDDEN_EVERYWHERE)
ONLY_IN_ENTRIES = tuple((_group_entries(key), allowed) for key, allowed in ONLY_IN.items())
CODEC_DISK_ATTRS = frozenset(m[1:] for m in CODEC_DISK_METHODS)


def _parts_match(entry: str, name: str) -> bool:
    """'m.f' matches m.f and m.f.*; a trailing '*' matches any last part with that prefix."""
    want, have = entry.split('.'), name.split('.')
    if len(have) < len(want):
        return False
    for i, part in enumerate(want):
        if i == len(want) - 1 and part.endswith('*'):
            if not have[i].startswith(part[:-1]):
                return False
        elif have[i] != part:
            return False
    return True


def _under(module: str, name: str) -> bool:
    """name is module or a dotted name inside it, compared by whole parts."""
    return name == module or name.startswith(module + '.')


def _pattern_holds(patterns: Iterable[str], name: str) -> bool:
    """name is a listed module, or under a listed 'package.*'."""
    for pattern in patterns:
        if pattern.endswith('.*'):
            if name.startswith(pattern[:-1]):
                return True
        elif name == pattern:
            return True
    return False


# --- one module ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Import:
    node: ast.Import | ast.ImportFrom
    module: str                  # the imported module, or the from-module, absolute
    names: tuple[str, ...]       # for a from-import, the imported names ('*' included); () for import
    exempt: bool                 # inside an `if TYPE_CHECKING:` block


def _is_type_checking(test: ast.expr) -> bool:
    if isinstance(test, ast.Name):
        return test.id == 'TYPE_CHECKING'
    return isinstance(test, ast.Attribute) and test.attr == 'TYPE_CHECKING'


class _Module:
    def __init__(self, name: str, tree: ast.Module, is_package: bool) -> None:
        self.name = name
        self.tree = tree
        self.is_package = is_package
        self.parents: dict[ast.AST, ast.AST] = {}
        for node in ast.walk(tree):
            for child in ast.iter_child_nodes(node):
                self.parents[child] = node
        self.imports: list[_Import] = []
        for stmt in tree.body:
            self._collect_imports(stmt, exempt=False)
        self.bindings: dict[str, set[str]] = {}
        for imp in self.imports:
            node = imp.node
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.asname:
                        self.bindings.setdefault(alias.asname, set()).add(alias.name)
                    else:
                        top = alias.name.split('.')[0]
                        self.bindings.setdefault(top, set()).add(top)
            else:
                for alias in node.names:
                    if alias.name != '*':
                        bound = alias.asname or alias.name
                        self.bindings.setdefault(bound, set()).add(f'{imp.module}.{alias.name}')
        self.name_ids = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
        self.attrs = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
        self.load_attrs = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute) and isinstance(n.ctx, ast.Load)}
        self.refs = list(self._references())
        self.qualified_by_head: dict[str, set[str]] = {}
        for _, names in self.refs:
            for q in names:
                self.qualified_by_head.setdefault(q.split('.')[0], set()).add(q)

    def _collect_imports(self, stmt: ast.AST, exempt: bool) -> None:
        if isinstance(stmt, ast.If) and _is_type_checking(stmt.test):
            for inner in stmt.body:
                self._collect_imports(inner, True)
            for inner in stmt.orelse:
                self._collect_imports(inner, exempt)
            return
        if isinstance(stmt, ast.Import):
            for alias in stmt.names:
                self.imports.append(_Import(stmt, alias.name, (), exempt))
            return
        if isinstance(stmt, ast.ImportFrom):
            self.imports.append(_Import(stmt, self._absolute(stmt), tuple(a.name for a in stmt.names), exempt))
            return
        for child in ast.iter_child_nodes(stmt):
            self._collect_imports(child, exempt)

    def _absolute(self, node: ast.ImportFrom) -> str:
        if not node.level:
            return node.module or ''
        parts = self.name.split('.')
        # a module's package is its name less the last part; a package __init__'s is its own name
        base = parts if self.is_package else parts[:-1]
        base = base[:len(base) - (node.level - 1)] if node.level > 1 else base
        return '.'.join(base + ([node.module] if node.module else []))

    # references ----------------------------------------------------------------------------------

    def qualified(self, node: ast.AST) -> set[str] | None:
        """The qualified names of a dotted reference (an ast.Name followed by attributes), else None."""
        attrs: list[str] = []
        while isinstance(node, ast.Attribute):
            attrs.append(node.attr)
            node = node.value
        if not isinstance(node, ast.Name):
            return None
        tail = '.'.join(reversed(attrs))
        heads = self.bindings.get(node.id) or {node.id}
        return {f'{head}.{tail}' if tail else head for head in heads}

    def _references(self) -> Iterable[tuple[ast.AST, set[str]]]:
        """Every maximal dotted reference with its qualified names."""
        for node in ast.walk(self.tree):
            if not isinstance(node, (ast.Name, ast.Attribute)):
                continue
            parent = self.parents.get(node)
            if isinstance(parent, ast.Attribute) and parent.value is node:
                continue
            names = self.qualified(node)
            if names is not None:
                yield node, names

    def imported_names(self) -> Iterable[tuple[_Import, str]]:
        """Every non-exempt import as dotted names: 'm' for `import m`, 'm.n' for `from m import n`."""
        for imp in self.imports:
            if imp.exempt:
                continue
            if not imp.names:
                yield imp, imp.module
            for n in imp.names:
                yield imp, f'{imp.module}.{n}'

    # matching ------------------------------------------------------------------------------------

    def matches(self, entry: _Entry) -> bool:
        if entry.form == 'import':
            for imp in self.imports:
                if imp.exempt:
                    continue
                if _under(entry.target, imp.module):
                    return True
                if imp.names and any(n != '*' and _under(entry.target, f'{imp.module}.{n}') for n in imp.names):
                    return True
            return False
        if entry.form == 'except':
            for imp in self.imports:
                if imp.exempt or imp.module != entry.target:
                    continue
                if not imp.names or any(n not in entry.excepted for n in imp.names):
                    return True
            return False
        if entry.form == 'name':
            return entry.target in self.name_ids
        if entry.form == 'attr':
            return entry.target in (self.load_attrs if entry.load_only else self.attrs)
        if any(_parts_match(entry.target, q) for q in self.qualified_by_head.get(entry.target.split('.')[0], ())):
            return True
        for imp, dotted in self.imported_names():
            if imp.names:
                if dotted.endswith('.*'):
                    if entry.target.startswith(imp.module + '.'):
                        return True
                elif _parts_match(entry.target, dotted):
                    return True
        return False

    # rules ---------------------------------------------------------------------------------------

    def failures(self) -> Iterable[tuple[str, str]]:
        lifted = PROCESS_EXEMPT.get(self.name)
        for text, entry in FORBIDDEN_ENTRIES:
            if text != lifted and self.matches(entry):
                yield 'forbidden', self.name
                break
        if self._rebinds():
            yield 'rebind', self.name
        if lifted is not None and self._process_form_breached():
            yield 'process-form', self.name
        if self.name == CODEC and self.attrs & CODEC_DISK_ATTRS:
            yield 'codec-disk', self.name
        for (label, entries), allowed in ONLY_IN_ENTRIES:
            if self.name not in allowed and any(self.matches(e) for e in entries):
                yield label, self.name

    def _rebinds(self) -> bool:
        for node in ast.walk(self.tree):
            bound: list[str] = []
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                bound.append(node.name)
            elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                bound.append(node.id)
            elif isinstance(node, ast.arg):
                bound.append(node.arg)
            elif isinstance(node, ast.alias):
                bound.append(node.asname or node.name.split('.')[0])
            elif isinstance(node, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)) and node.name:
                bound.append(node.name)
            elif isinstance(node, ast.MatchMapping) and node.rest:
                bound.append(node.rest)
            if any(b in NO_REBIND for b in bound):
                return True
        return False

    def _process_form_breached(self) -> bool:
        # 1. only the plain `import multiprocessing`
        for imp in self.imports:
            node = imp.node
            if isinstance(node, ast.ImportFrom) and _under('multiprocessing', imp.module):
                return True
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if _under('multiprocessing', alias.name) and (alias.name != 'multiprocessing' or alias.asname):
                        return True
        # 2. multiprocessing.get_context('spawn') is the only reference into multiprocessing
        for ref, names in self.refs:
            if not any(_under('multiprocessing', q) for q in names):
                continue
            if names != {'multiprocessing.get_context'}:
                return True
            call = self.parents.get(ref)
            if not (isinstance(call, ast.Call) and call.func is ref and not call.keywords and len(call.args) == 1
                    and isinstance(call.args[0], ast.Constant) and call.args[0].value == 'spawn'):
                return True
        # 3. every .Process(...) runs a function of the package itself, by keyword target only
        own = {s.name for s in self.tree.body if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef))}
        for imp in self.imports:
            if isinstance(imp.node, ast.ImportFrom) and _under(PACKAGE, imp.module):
                own.update(a.asname or a.name for a in imp.node.names if a.name != '*')
        for call in ast.walk(self.tree):
            if not isinstance(call, ast.Call):
                continue
            targets = [k for k in call.keywords if k.arg == 'target']
            is_process = isinstance(call.func, ast.Attribute) and call.func.attr == 'Process'
            if is_process and (call.args or len(targets) != 1 or any(k.arg is None for k in call.keywords)):
                return True
            for k in targets:
                if not (isinstance(k.value, ast.Name) and k.value.id in own):
                    return True
        return False

    def mu_spec_imports(self) -> list[str]:
        """The dotted names of every non-exempt import of a mu_spec name (static resolution)."""
        return [dotted for _, dotted in self.imported_names() if _under(PACKAGE, dotted)]


# --- measurement (S-527 rules 1 to 4) ------------------------------------------------------------


def _target(dotted: str, modules: Mapping[str, _Module]) -> str | None:
    """The swept module an imported dotted name resolves to: mu_spec.measure for anything inside it."""
    if _under(MEASURE, dotted):
        return MEASURE
    parts = dotted.split('.')
    for end in range(len(parts), 0, -1):
        name = '.'.join(parts[:end])
        if name in modules:
            return name
    return None


def _measure_failures(modules: Mapping[str, _Module]) -> Iterable[tuple[str, str]]:
    edges: dict[str, set[str]] = {}
    for name, module in modules.items():
        if _under(MEASURE, name):
            continue
        out = {t for t in (_target(d, modules) for d in module.mu_spec_imports()) if t and t != name}
        edges[name] = out
        if MEASURE in out and not _pattern_holds(MEASURE_IMPORTERS, name):
            yield 'measure-2', name

    # rule 1: the shortest chain from each admission module to mu_spec.measure, ties by code point order
    best: dict[str, str] = {MEASURE: MEASURE}
    frontier = {MEASURE}
    while frontier:
        layer: dict[str, str] = {}
        for name, out in edges.items():
            if name in best:
                continue
            for step in out & frontier:
                chain = f'{name} -> {best[step]}'
                if name not in layer or chain < layer[name]:
                    layer[name] = chain
        best.update(layer)
        frontier = set(layer)
    for name, out in edges.items():
        if name in best and _pattern_holds(ADMISSION_MODULES, name):
            yield 'measure-1', name if MEASURE in out else best[name]

    # rule 3: a class declaring check_order sits only in an admission module
    for name, module in modules.items():
        if _pattern_holds(ADMISSION_MODULES, name):
            continue
        if any(isinstance(n, ast.ClassDef) and _declares_check_order(n) for n in ast.walk(module.tree)):
            yield 'measure-3', name

    # rule 4: mu_spec.measure, or every module of it as a package, imports no writer, registry or store
    for name, module in modules.items():
        if _under(MEASURE, name) and any(
            _under(forbidden, d) for d in module.mu_spec_imports() for forbidden in MEASURE_NOT_IMPORTED_BY_MEASURE
        ):
            yield 'measure-4', name


def _declares_check_order(cls: ast.ClassDef) -> bool:
    for stmt in cls.body:
        if isinstance(stmt, ast.Assign) and any(isinstance(t, ast.Name) and t.id == 'check_order' for t in stmt.targets):
            return True
        if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name) and stmt.target.id == 'check_order':
            return True
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)) and stmt.name == 'check_order':
            return True
    return False


# --- floor ---------------------------------------------------------------------------------------


def _floor_misses(modules: Mapping[str, _Module]) -> list[str]:
    members = FLOOR_MODULES + GITHUB_HOLDERS + tuple(PROCESS_EXEMPT) + MEASURE_FLOOR_MODULES
    misses = [m for m in dict.fromkeys(members) if m not in modules]
    misses += [p for p in MEASURE_FLOOR_PACKAGES if not any(n.startswith(p + '.') for n in modules)]
    return misses
