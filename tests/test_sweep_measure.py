"""The measurement rules and floor, run through the source sweep's own entry (T-819).

The sweep under test is sweeps.source.sweep (S-627), inside which S-624's measurement rules 1 to 4
and its floor run; it is never re-implemented here. Each case copies the repository's mu_spec package
into tmp_path, writes fixture modules into the copy or removes one floor member from it, and runs the
sweep on the directory holding the copy. S-627 fixes each failure's subject: for rule 1 the module
alone for a direct import, else the shortest import chain from the admission module to mu_spec.measure;
the module the breach sits in for the other rules; the missing module or package for the floor. Modules under test are imported inside the test,
so a module not yet written fails only the tests that need it.
"""

import shutil
from pathlib import Path

import pytest

MU_SPEC = Path(__file__).resolve().parents[1] / "mu_spec"
# S-624's floor, one removal per member: M1 to M4 a module, M5 to M7 a whole package
FLOOR_MODULES = ("mu_spec.refusals", "mu_spec.keys", "mu_spec.writer", "mu_spec.registry")
FLOOR_PACKAGES = ("mu_spec.rules", "mu_spec.writes", "mu_spec.reads")

# name -> {module: source} written into a fresh copy; F5a and F5b change the measurement module itself
FIXTURES = {
    "F1": {"mu_spec.writes.f1": "import mu_spec.measure"},
    "F2": {"mu_spec.reads.f2": "from mu_spec import measure", "mu_spec.writes.f2w": "import mu_spec.reads.f2"},
    "F3": {"mu_spec.reads.f3": "class H:\n    check_order = ()"},
    "F4": {"mu_spec.util.f4": "from mu_spec.measure import score"},
    "F5a": {},
    "F5b": {"mu_spec.measure.f5": "import mu_spec.store"},
}
# name -> the (rule, subject) the sweep must report for it; F1 is checked by its whole measure list
EXPECTED = {
    "F2": ("measure-1", "mu_spec.writes.f2w -> mu_spec.reads.f2 -> mu_spec.measure"),
    "F3": ("measure-3", "mu_spec.reads.f3"),
    "F4": ("measure-2", "mu_spec.util.f4"),
    "F5a": ("measure-4", "mu_spec.measure"),
    "F5b": ("measure-4", "mu_spec.measure.f5"),
}


def copy_package(root: Path) -> Path:
    assert MU_SPEC.is_dir(), "mu_spec is absent"
    shutil.copytree(MU_SPEC, root / "mu_spec", ignore=shutil.ignore_patterns("__pycache__"))
    return root


def unchanged_holds(root: Path) -> None:
    """The precondition on the unchanged copy: each floor package holds a module besides its
    __init__, and measurement is the single module mu_spec/measure.py."""
    for package in FLOOR_PACKAGES:
        directory = root.joinpath(*package.split("."))
        inner = [p for p in directory.rglob("*.py") if p != directory / "__init__.py"]
        assert inner, f"{package} holds no module besides its __init__"
    assert (root / "mu_spec" / "measure.py").is_file(), "mu_spec/measure.py is not a file"


def place(root: Path, module: str, source: str) -> None:
    """Write source as module's file in the copy, creating each missing package with an empty __init__."""
    parts = module.split(".")
    package = root / parts[0]
    for part in parts[1:-1]:
        package = package / part
        if not package.is_dir():
            package.mkdir()
            (package / "__init__.py").write_text("", encoding="utf-8")
    (package / (parts[-1] + ".py")).write_text(source + "\n", encoding="utf-8", newline="")


def measure(failures: list) -> list:
    return [f for f in failures if f.rule.startswith("measure-")]


@pytest.mark.parametrize("name", list(FIXTURES))
def test_measure_dependency_rules(tmp_path, name):
    from sweeps.source import Failure, sweep

    root = copy_package(tmp_path)
    unchanged_holds(root)
    # 1. the unchanged copy passes
    assert sweep(root) == []

    single = root / "mu_spec" / "measure.py"
    if name == "F5a":
        text = single.read_bytes()
        single.write_bytes(text + (b"" if text.endswith(b"\n") or not text else b"\n") + b"import mu_spec.store\n")
    elif name == "F5b":
        (root / "mu_spec" / "measure").mkdir()
        single.rename(root / "mu_spec" / "measure" / "__init__.py")
    for module, source in FIXTURES[name].items():
        place(root, module, source)
    failures = sweep(root)

    # 2. the fixture fails its own rule, naming S-627's subject
    if name == "F1":
        # a direct import: rule 1 names the module alone, and a writes module breaks rule 2 too
        assert measure(failures) == [
            Failure("measure-1", "mu_spec.writes.f1"),
            Failure("measure-2", "mu_spec.writes.f1"),
        ], failures
    else:
        assert Failure(*EXPECTED[name]) in failures, failures
    if name == "F2":
        # a reads module may import measurement
        assert [f for f in failures if f.rule == "measure-2" and "mu_spec.reads.f2" in f.subject] == [], failures
    if name == "F5b":
        # the package's __init__ is mu_spec.measure, so no floor member went missing
        assert [f for f in failures if f.rule == "floor"] == [], failures


@pytest.mark.parametrize("member", FLOOR_MODULES + FLOOR_PACKAGES)
def test_measure_floor_per_member(tmp_path, member):
    from sweeps.source import Failure, sweep

    root = copy_package(tmp_path)
    unchanged_holds(root)
    # 1. the unchanged copy passes
    assert sweep(root) == []

    gone = root.joinpath(*member.split("."))
    if member in FLOOR_PACKAGES:
        shutil.rmtree(gone)
    else:
        path = gone.with_name(gone.name + ".py")
        assert path.is_file(), f"{member} is absent from the package"
        path.unlink()
    failures = sweep(root)

    # 3. the floor names the missing member
    assert Failure("floor", member) in failures, failures
    # 4. and fails by the floor alone
    assert measure(failures) == [], failures
    assert [f for f in failures if f.rule != "floor"] == [], failures
