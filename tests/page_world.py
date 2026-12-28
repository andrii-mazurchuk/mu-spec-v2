"""The page_build harness (S-863): the checkout and scratch fixture repositories that check_build judges.

A test-support module: it holds no test function, imports no mu_spec module and starts no unit. The
checkout is located from this file, never the working directory; fixture repositories are written
under a test's tmp_path only. The helpers raise nothing of their own: a ManifestError from
read_manifest, and an OSError from a write, propagate and fail the test.
"""

from collections.abc import Mapping
from pathlib import Path

import pytest

from pagebuild.check import BuildVerdict, manifest_text
from pagebuild.manifest import MANIFEST_NAME, VERSION_NAME, read_manifest

PINNED_BUN = "1.3.14"   # the committed dashboard/bun-version, without its final newline (S-719)


def repo_root() -> Path:
    """The repository checkout: the folder above tests/, holding dashboard/ and mu_spec/."""
    return Path(__file__).resolve().parents[1]


def fixture_repo(tmp: Path, files: Mapping[str, bytes], page: bytes | None = None,
                 version: str = PINNED_BUN) -> Path:
    """Write files under tmp/dashboard, then bun-version and the manifest unless files holds them,
    and page at tmp/mu_spec/dashboard.html when it is not None. Returns tmp."""
    source = tmp / "dashboard"
    for relpath, data in files.items():
        target = source / relpath
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    source.mkdir(parents=True, exist_ok=True)
    if VERSION_NAME not in files:
        (source / VERSION_NAME).write_bytes((version + "\n").encode())
    if MANIFEST_NAME not in files:
        (source / MANIFEST_NAME).write_bytes(manifest_text(files))
    if page is not None:
        (tmp / "mu_spec").mkdir(parents=True, exist_ok=True)
        (tmp / "mu_spec" / "dashboard.html").write_bytes(page)
    return tmp


def committed_inputs() -> dict[str, bytes]:
    """Every entry the checkout's committed manifest lists, with its bytes as committed."""
    source = repo_root() / "dashboard"
    return {entry: (source / entry).read_bytes() for entry in read_manifest(source)}


def hide_builder(monkeypatch: pytest.MonkeyPatch, tmp: Path) -> None:
    """Point PATH at the one empty folder tmp/no-builder, every other variable kept."""
    folder = tmp / "no-builder"
    folder.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("PATH", str(folder))


def verdict_text(v: BuildVerdict) -> str:
    """A verdict as one line for an assertion message."""
    return v.kind + ": " + v.message
