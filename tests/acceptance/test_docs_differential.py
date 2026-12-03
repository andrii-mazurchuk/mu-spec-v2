"""The docs tools answer as on the running unit: list_docs, get_doc of every name its answer carries,
and get_doc of an unknown name give the same status and body bytes (T-582).

A differential test: neither unit is imported by this process. The inputs come from S-519's
acceptance_inputs fixture; each unit is started alone by the start check's runner through the shared
launch, on a copy restored from the staged store, and reached only through S-519's call at the routes
GET /tools lists. Modules under test are imported inside the test, so a module not yet written fails
only the tests that need it.
"""

import http.client
import json
import re
import sys
from urllib.parse import urlencode

START_VARIANT = "hhhhhh"  # every value healthy, reached on HEALTHY_PORT
UNKNOWN_NAME = "no-such-doc-zz"
NO_ANSWER = ("no answer",)


def values(doc: object):
    """Every string value at any depth of doc, keys excluded, in order of appearance."""
    if isinstance(doc, str):
        yield doc
    elif isinstance(doc, dict):
        for v in doc.values():
            yield from values(v)
    elif isinstance(doc, list):
        for v in doc:
            yield from values(v)


class Tools:
    """The started unit's tools, as its GET /tools lists them: '{x}' filled, other arguments as the
    JSON body of a POST tool or the query string of a GET tool."""

    def __init__(self, call, fill, port: int):
        self.call, self.fill, self.port = call, fill, port
        status, raw = call(port, "GET", "/tools", None)
        assert status == 200, f"GET /tools answered {status}: {raw!r}"
        self.tools = {t["name"]: t for t in json.loads(raw)["tools"]}

    def params(self, name: str) -> list[str]:
        return re.findall(r"\{(\w+)\}", self.tools[name]["path"])

    def __call__(self, name: str, args: dict) -> tuple:
        """(status, body bytes), or NO_ANSWER when the connection closes before a status line."""
        spec = self.tools[name]
        params = self.params(name)
        path = self.fill(spec["path"], {p: str(args[p]) for p in params})
        rest = {k: v for k, v in args.items() if k not in params}
        method = spec["method"].upper()
        body = rest
        if method == "GET":
            if rest:
                path += "?" + urlencode(rest)
            body = None
        try:
            return self.call(self.port, method, path, body)
        except http.client.RemoteDisconnected:
            return NO_ANSWER


def page_argument(tool: Tools) -> str:
    """get_doc's one path parameter, or its one required input property."""
    found = tool.params("get_doc")
    if not found:
        found = list(tool.tools["get_doc"].get("input_schema", {}).get("required", []))
    assert len(found) == 1, f"get_doc names no single page argument: {tool.tools['get_doc']!r}"
    return found[0]


def test_docs_match_running_unit(request, tmp_path):
    # S-519's session fixture, looked up in the test; its helpers are taken from the conftest module
    # that defined it, whatever name pytest imported that module under
    inputs = request.getfixturevalue("acceptance_inputs")
    conftest = sys.modules[type(inputs).__module__]
    call, fill = conftest.call, conftest.fill

    from startcheck.ownenv import own_env
    from startcheck.runner import UnitCommand, restore, start, stop
    from unitcheck.session import open_session

    root = tmp_path / "check"
    root.mkdir()
    env = own_env()
    session = open_session(env)
    installs = {"running": inputs.running_install, "rebuilt": inputs.rebuilt_install}

    N = None
    seen = {}
    try:
        for label in ("running", "rebuilt"):
            restore(str(root), inputs.staged_store, inputs.pristine_prompts)
            unit = start(UnitCommand(label, installs[label]), START_VARIANT, str(root), env, session.launcher())
            try:
                if unit.outcome != "listening" or unit.port is None:
                    raise AssertionError((label, unit.outcome, unit.stderr))
                tool = Tools(call, fill, unit.port)
                listed = tool("list_docs", {})
                if N is None:
                    assert listed != NO_ANSWER and listed[0] == 200, f"running list_docs: {listed!r}"
                    N = list(dict.fromkeys(values(json.loads(listed[1])))) + [UNKNOWN_NAME]
                key = page_argument(tool)
                seen[label] = [("list_docs", listed)] + [(f"get_doc {n!r}", tool("get_doc", {key: n})) for n in N]
            finally:
                stop(unit)
    finally:
        session.close()

    run, reb = seen["running"], seen["rebuilt"]

    # 2. preconditions on the running unit
    assert run[0][1][0] == 200, run[0]
    gets = [a for _, a in run[1:]]
    assert any(a != NO_ANSWER and a[0] == 200 for a in gets), f"no get_doc of {N!r} answered 200"
    assert gets[-1] != NO_ANSWER and gets[-1][0] == 404, run[-1]

    # 1. every recorded answer has the same status and body bytes
    differ = [f"{name}: running={x!r} rebuilt={y!r}" for (name, x), (_, y) in zip(run, reb, strict=True) if x != y]
    assert not differ, "\n".join(differ)
