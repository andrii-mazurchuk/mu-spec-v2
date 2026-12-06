"""The in-process subtree: checks over the stored copy that import the rebuilt package (S-655).

Only modules under tests/acceptance/inprocess import mu_spec. rebuilt_package, autouse for the
subtree, fails every check unless every home in mu_spec's __path__ is the rebuilt install at the
repository root, so a mu_spec with or without __init__.py is found the same way.
written_store hands a check that asks for it a session copy of the committed store the running unit
wrote (WRITTEN_SUBDIR beside this file); it launches nothing and reads no environment.
"""

import os
import shutil
from pathlib import Path
from typing import Sequence  # noqa: UP035 -- the import list S-655 declares

import pytest

WRITTEN_SUBDIR = "written"  # tests/acceptance/inprocess/written: a committed store root the running unit wrote; data only
WRITTEN_PROJECT = "written-fixture"  # the one project the capture creates
WRITTEN_TITLE = "written fixture"  # the request's and the entry's title
WRITTEN_BODY = 'café ñ → " \\ \nend'  # e-acute, n-tilde, a right arrow, a double quote, a backslash, a newline, then 'end'
WRITTEN_MISSING_TEXT = "{path!r} holds no project {project!r}: the store the running unit wrote has not been captured"
WRITTEN_CR_TEXT = "{path!r} holds a CR byte in {file!r}: the store the running unit wrote was not captured on the node's POSIX platform"

NOT_REBUILT_TEXT = "mu_spec was imported from {found!r}, not from the rebuilt install {expected!r}"


def package_homes(locations: Sequence[str]) -> tuple[str, ...]:
    """For each entry of a package's __path__, in order: the absolute directory that holds it."""
    return tuple(os.path.dirname(os.path.abspath(entry)) for entry in locations)


@pytest.fixture(scope="session", autouse=True)
def rebuilt_package(acceptance_inputs: "AcceptanceInputs") -> None:  # noqa: F821
    # __path__, never __file__: a namespace mu_spec (no __init__.py) has no __file__, one portion per home
    expected = acceptance_inputs.rebuilt_install
    try:
        import mu_spec
    except ImportError:
        homes: tuple[str, ...] = ()
    else:
        homes = package_homes(list(mu_spec.__path__))
    if not homes or any(os.path.normcase(h) != os.path.normcase(expected) for h in homes):
        pytest.fail(NOT_REBUILT_TEXT.format(found=os.pathsep.join(homes), expected=expected), pytrace=False)


@pytest.fixture(scope="session")
def written_store(acceptance_inputs: "AcceptanceInputs", tmp_path_factory) -> str:  # noqa: F821
    folder = Path(__file__).resolve().parent / WRITTEN_SUBDIR
    if not (folder / WRITTEN_PROJECT).is_dir():
        pytest.fail(WRITTEN_MISSING_TEXT.format(path=str(folder), project=WRITTEN_PROJECT), pytrace=False)
    files = sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file())
    for name in files:
        if b"\r" in (folder / name).read_bytes():
            pytest.fail(WRITTEN_CR_TEXT.format(path=str(folder), file=name), pytrace=False)
    copy = tmp_path_factory.mktemp("written_store") / WRITTEN_SUBDIR
    shutil.copytree(folder, copy)
    return str(copy.resolve())
