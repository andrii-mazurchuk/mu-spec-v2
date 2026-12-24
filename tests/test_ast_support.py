"""tests.ast_support holds the AST helpers the structure tests share, each self-checked on parsed
snippets (T-814).

A plain unit test: no acceptance input, no unit launched. The helpers are imported inside the test,
so a missing support module fails only this test at run time, not the file at collection.
"""

import ast
import sys
from pathlib import Path

SUPPORT = Path(__file__).with_name("ast_support.py")


def test_ast_helpers_self_check():
    from tests.ast_support import imports, public, top_assigned, top_classes, top_defs

    P = ast.parse

    # 1. only the direct children count: the def nested under `if` is not a top-level def
    tree = P("def a(): pass\nclass B: pass\ndef _c(): pass\nif True:\n    def d(): pass")
    assert top_defs(tree) == {"a", "B", "_c"}
    assert top_classes(tree) == {"B"}

    # 2. plain, annotated and augmented assignments count; import bindings do not
    tree = P("X = 1\nY: int = 2\nZ += 1\n_W = 3\nimport os\nfrom a import b")
    assert top_assigned(tree) == {"X", "Y", "Z", "_W"}

    # 3. a relative import resolves against the module's package; both import forms are followed
    assert "mu_spec.codec" in imports(P("from ..codec import ProjectRecord"), "mu_spec.rules.graph")
    assert "mu_spec.rules.graph" in imports(P("import mu_spec.rules.graph as g"), "x")
    assert "mu_spec.rules.graph" in imports(P("from mu_spec.rules import graph"), "x")

    # 4. public drops the underscored members
    assert public({"a", "_b"}) == {"a"}

    # 5. the support module holds no test function and imports only the standard library
    support = ast.parse(SUPPORT.read_bytes(), filename=str(SUPPORT))
    tests = sorted(n for n in top_defs(support) if n.startswith("test"))
    assert tests == [], f"tests/ast_support.py defines test functions {tests!r}"
    outside = sorted(m for m in imports(support, "tests.ast_support")
                     if m.split(".")[0] not in sys.stdlib_module_names)
    assert outside == [], f"tests/ast_support.py imports outside the standard library {outside!r}"
