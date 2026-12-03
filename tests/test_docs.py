"""mu_spec.docs: the two docs tools answer from the install alone (T-581).

list_docs and get_doc give the same answer for any store and working directory, find every
DOC_ORDER page through the runtime's InstallAssets, refuse an unknown name or a page the install
lacks NO_DOCUMENT, and never read the store, the registry or the Ship part. Modules under test are
imported inside the test, so a module not yet written fails only the tests that need it.
"""

import ast
import collections.abc
import dataclasses
import importlib.util
import json
import pathlib
import re

import pytest

ACTOR = "a"
UNKNOWN_NAME = "no-such-doc-zz"
FORBIDDEN = frozenset({"store", "registry", "ship"})


class FakeGitHub:
    """A GitHubClient stand-in: every method call on it is recorded as a request, none is sent."""

    def __init__(self) -> None:
        self.requests = []

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)

        def request(*args, **kwargs):
            self.requests.append((name, args, kwargs))

        return request


class Boom:
    """A part no docs tool may touch: any attribute read raises."""

    def __getattr__(self, name):
        raise AssertionError(f"a docs tool read .{name} of a part it must never touch")


def plain(value: object) -> object:
    """value with every Mapping a dict and every tuple a list, recursively."""
    if isinstance(value, collections.abc.Mapping):
        return {k: plain(v) for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [plain(v) for v in value]
    return value


def set_environment(monkeypatch, **texts: str) -> None:
    """Every configuration variable absent but those given, by field name."""
    from mu_spec.outside import ENV_NAMES

    for name in ENV_NAMES.values():
        monkeypatch.delenv(name, raising=False)
    for field, text in texts.items():
        monkeypatch.setenv(ENV_NAMES[field], text)


def runtime_over(state: pathlib.Path, monkeypatch):
    from mu_spec.registry import build_runtime

    state.mkdir(parents=True, exist_ok=True)
    set_environment(monkeypatch, port="9100", state_dir=str(state))
    return build_runtime(ship_builder=lambda client: object(), github=FakeGitHub())


def request_id(body):
    if isinstance(body, collections.abc.Mapping):
        for field in ("request_id", "id"):
            if field in body:
                return body[field]
        created = body.get("created")
        if isinstance(created, (list, tuple)) and len(created) == 1:
            return created[0]
    pytest.fail(f"post_request answer names no request id: {body!r}")


def create(rt, project):
    """Project created through rt's tools: post_request initiate, then create_project citing it."""
    from mu_spec.tools.catalogue import dispatch

    o = dispatch(rt, "post_request", {"type": "initiate", "title": f"project {project}", "project": project,
                                      "actor": ACTOR})
    assert 200 <= o.status < 300, f"post_request refused: {o!r}"
    o = dispatch(rt, "create_project", {"project": project, "in_response_to": request_id(plain(o.body)),
                                        "actor": ACTOR})
    assert 200 <= o.status < 300, f"create_project refused: {o!r}"


def name_key() -> str:
    """The get_doc argument naming the page: its one path parameter, else its one required property."""
    from mu_spec.tools.schemas import BY_NAME

    spec = BY_NAME["get_doc"]
    found = re.findall(r"\{(\w+)\}", spec.path)
    if not found:
        found = list(spec.input_schema.get("required", ()))
    assert len(found) == 1, f"get_doc names no single page argument: {spec!r}"
    return found[0]


def forbidden_loads(source: str) -> list[str]:
    """Each attribute named store, registry or ship read (Load context) in source."""
    return [f"line {node.lineno}: .{node.attr}" for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load) and node.attr in FORBIDDEN]


def answer(o) -> tuple:
    return o.status, plain(o.body)


def test_docs_from_install_only(tmp_path, monkeypatch):
    from mu_spec.docs import DOC_ORDER, DOC_TOOLS, DOCS_DIR, get_doc, list_docs

    from mu_spec.refusals import CATALOGUE

    key = name_key()

    rtA = runtime_over(tmp_path / "a", monkeypatch)
    rtB = runtime_over(tmp_path / "b", monkeypatch)
    create(rtB, "p")

    W = tmp_path / "w"
    for n in DOC_ORDER:
        for decoy in (W / DOCS_DIR / n, W / DOCS_DIR / f"{n}.md"):
            decoy.parent.mkdir(parents=True, exist_ok=True)
            decoy.write_bytes(b"WRONG")

    rtA2 = dataclasses.replace(rtA, store=Boom(), registry=Boom(), ship=Boom())
    first = DOC_ORDER[0]

    class StubAssets:
        """rtA's assets, but first's page missing from the install."""

        def read(self, rel):
            p = pathlib.PurePosixPath(rel.replace("\\", "/"))
            if p.parent == pathlib.PurePosixPath(DOCS_DIR.replace("\\", "/")) and first in (p.name, p.stem):
                return None
            return rtA.assets.read(rel)

    rtA3 = dataclasses.replace(rtA2, assets=StubAssets())

    # 1. the declarations
    assert dict(DOC_TOOLS) == {"list_docs": "list_docs", "get_doc": "get_doc"}
    assert len(DOC_ORDER) >= 1
    assert len(set(DOC_ORDER)) == len(DOC_ORDER), DOC_ORDER

    # 2. the same answers over an empty store with no store parts, and over a store with a project,
    # from a working directory holding decoy pages
    monkeypatch.chdir(W)
    l2 = list_docs(rtA2, {})
    assert l2.status == 200, l2
    assert plain(l2.body) == plain(list_docs(rtB, {}).body)
    for n in DOC_ORDER:
        g = get_doc(rtA2, {key: n})
        assert g.status == 200, (n, g)
        assert plain(g.body) == plain(get_doc(rtB, {key: n}).body), n
        assert b"WRONG" not in json.dumps(plain(g.body)).encode(), (n, g)

    # 3. an unknown name
    assert answer(get_doc(rtA2, {key: UNKNOWN_NAME})) == (
        404, {"error": CATALOGUE["NO_DOCUMENT"].template.format(name=UNKNOWN_NAME)})

    # 4. a listed page the install lacks, read through the assets at call time
    assert answer(get_doc(rtA3, {key: first})) == (
        404, {"error": CATALOGUE["NO_DOCUMENT"].template.format(name=first)})
    for n in DOC_ORDER[1:]:
        g = get_doc(rtA3, {key: n})
        assert g.status == 200, (n, g)

    # 5. by AST, the module reads no store, registry or ship attribute
    assert forbidden_loads("def f(rt): return rt.store") == ["line 1: .store"]
    spec = importlib.util.find_spec("mu_spec.docs")
    assert spec is not None and spec.origin is not None
    source = pathlib.Path(spec.origin).read_text(encoding="utf-8")
    assert forbidden_loads(source) == [], forbidden_loads(source)
