"""The written-store capture: its refusals before starting, and the store it captures on POSIX (T-744).

record_written_store is a build script, not a test module; this test judges it without ever running a
capture on Windows. The reference install comes from the acceptance fixture's acceptance_inputs.
Modules under test are imported inside the test, so a module not yet written fails only the tests
that need it. The test never skips: on win32 it judges the platform refusal, elsewhere the capture.
"""

import ast
import socket
import sys
from pathlib import Path

import pytest


def _files(folder: Path) -> list[str]:
    """The sorted '/'-joined relative paths of the regular files under folder."""
    return sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file())


def _one_line(err: str) -> bool:
    return err.endswith("\n") and err.count("\n") == 1


def test_record_written_store(acceptance_inputs, tmp_path, monkeypatch, capsys):
    import importlib

    from startcheck.runner import reach_port
    from startcheck.variants import HEALTHY_PORT, OVERRIDE_VARIANTS

    rws = importlib.import_module("tests.acceptance.record_written_store")

    install = acceptance_inputs.running_install
    tgt = tmp_path / "t"
    source = Path(rws.__file__).resolve()
    committed = source.parent / "inprocess" / rws.WRITTEN_SUBDIR
    real_start = rws.start
    calls = []

    def rec(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError("record_written_store started a unit it should have refused before")

    # argument counts other than one or two refuse before anything starts
    monkeypatch.setattr(rws, "start", rec)
    capsys.readouterr()
    for argv in ([], ["a", "b", "c"]):
        assert rws.main(argv) == 2, argv
        err = capsys.readouterr().err
        assert _one_line(err), (argv, err)
    assert calls == []

    # the variant, the calls and the attributes line
    assert rws.CAPTURE_VARIANT == "hhhhhhh"
    assert rws.CAPTURE_VARIANT in OVERRIDE_VARIANTS
    assert reach_port(rws.CAPTURE_VARIANT) == HEALTHY_PORT
    assert rws.CAPTURE_CALLS == ("post_request", "create_project", "submit_amendment")
    attributes = (source.parents[2] / ".gitattributes").read_bytes().decode("utf-8")
    lines = [line.removesuffix("\r") for line in attributes.split("\n")]
    assert rws.WRITTEN_ATTRIBUTES_LINE in lines

    # import and environment hygiene, by AST of the module's source
    tree = ast.parse(source.read_text(encoding="utf-8"))
    faults = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            faults += [a.name for a in node.names if a.name == "mu_spec" or a.name.startswith("mu_spec.")]
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if module == "mu_spec" or module.startswith("mu_spec."):
                faults.append(f"from {module} import")
        elif isinstance(node, ast.Name) and node.id in ("environ", "getenv"):
            faults.append(f"Name {node.id} at line {node.lineno}")
        elif isinstance(node, ast.Attribute):
            if node.attr in ("environ", "getenv"):
                faults.append(f"Attribute {node.attr} at line {node.lineno}")
            if node.attr == "path" and isinstance(node.value, ast.Name) and node.value.id == "sys":
                faults.append(f"sys.path at line {node.lineno}")
    assert faults == []

    if sys.platform == "win32":
        assert rws.main([install, str(tgt)]) == 2
        err = capsys.readouterr().err
        assert err.startswith(rws.POSIX_ONLY_TEXT.split("{")[0]), err
        assert calls == []
        assert not tgt.exists()
    else:
        monkeypatch.setattr(rws, "start", real_start)
        status = rws.main([install, str(tgt)])
        err = capsys.readouterr().err
        assert status == 0, err
        assert (tgt / rws.WRITTEN_PROJECT).is_dir()
        assert (tgt / "inbox.jsonl").is_file()
        with_cr = [name for name in _files(tgt) if b"\r" in (tgt / name).read_bytes()]
        assert with_cr == []
        assert _files(tgt) == _files(committed)
        with pytest.raises(ConnectionRefusedError):
            socket.create_connection(("127.0.0.1", HEALTHY_PORT), timeout=5).close()
