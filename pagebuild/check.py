"""The reproducible-build check: two staged builds of the page, judged against each other and the committed page.

Also the publish step, the one writer of the committed page: a developer runs it before committing,
never the unit and never a test.

Development and test only; never imported by mu_spec. It never consults version control and reads
under dashboard/ only the files the manifest lists.
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import time
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from pagebuild.manifest import (
    MANIFEST_NAME,
    VERSION_NAME,
    ManifestError,
    pinned_version,
    read_manifest,
    stage,
)

BUILDER = "bun"
BUILD_COMMAND = ("bun", "run", "build.ts")   # run with cwd = the scratch folder, the same for both builds
OUT_DIR = "out"                               # S-13 writes its one page, OUT_PAGE, here
OUT_PAGE = "out/dashboard.html"               # as declared by dashboard/build.ts (S-13)
MIN_GAP_S = 2.0                  # the second build starts at least this long after the first build has FINISHED
BUILD_TIMEOUT_S = 120.0          # the build allowance, per build

PAGE_PATH = "mu_spec/dashboard.html"     # the committed page, relative to the repository root (the page-source layout)
SOURCE_DIR = "dashboard"                 # the page source tree (the page-source layout)
COMMITTED = (".gitattributes", "dashboard/manifest.txt", "dashboard/bun-version",
             "dashboard/build.ts", "dashboard/index.html", "dashboard/src/main.ts", PAGE_PATH)
    # the files the page build needs committed, each a regular file at the repository root's relative path; 7

VERDICT_KINDS = ("pass", "manifest_fault", "builder_missing", "builder_version_mismatch",
                 "build_failed", "not_one_page", "not_reproducible", "page_differs")


@dataclass(frozen=True)
class BuildVerdict:
    kind: str        # one of VERDICT_KINDS
    message: str     # one line, the template filled in


class _BuildFailed(Exception):
    pass


_BUILDER_MISSING = BuildVerdict("builder_missing", f"page builder not installed: {BUILDER}")


def _manifest_fault(error: ManifestError) -> BuildVerdict:
    entry = "-" if error.entry is None else error.entry
    return BuildVerdict("manifest_fault", f"manifest fault: {error.reason} {entry}")


def _builder(scratch: Path) -> str | BuildVerdict:
    """The builder's path when its version matches the one pinned in scratch, else the verdict saying why not."""
    builder = shutil.which(BUILDER)
    if builder is None:
        return _BUILDER_MISSING
    try:
        found = subprocess.run([builder, "--version"], capture_output=True, check=False).stdout
    except OSError:
        return _BUILDER_MISSING
    found_version = found.decode("utf-8", errors="replace").strip()
    pinned = pinned_version(scratch)
    if found_version != pinned:
        return BuildVerdict(
            "builder_version_mismatch", f"page builder version {found_version} differs from pinned {pinned}",
        )
    return builder


def _run_build(builder: str, scratch: Path) -> None:
    """Run BUILD_COMMAND in scratch; raise _BuildFailed with the message detail on failure."""
    try:
        done = subprocess.run(
            [builder, *BUILD_COMMAND[1:]], cwd=scratch, capture_output=True, timeout=BUILD_TIMEOUT_S, check=False,
        )
    except subprocess.TimeoutExpired:
        raise _BuildFailed("timed out") from None
    if done.returncode != 0:
        lines = done.stderr.decode("utf-8", errors="replace").strip().splitlines()
        raise _BuildFailed(lines[0].strip() if lines else "")


def _out_files(scratch: Path) -> list[str]:
    out = scratch / OUT_DIR
    if not out.is_dir():
        return []
    return sorted(p.relative_to(scratch).as_posix() for p in out.rglob("*") if p.is_file())


def _one_page(scratch: Path) -> bytes | BuildVerdict:
    """The bytes of the build's one page, or the not_one_page verdict."""
    files = _out_files(scratch)
    if files != [OUT_PAGE]:
        return BuildVerdict(
            "not_one_page", f"build produced {len(files)} files under {OUT_DIR}/, expected exactly one page",
        )
    return (scratch / OUT_PAGE).read_bytes()


def check_build(repo_root: Path) -> BuildVerdict:
    """Build the page twice from its manifest in fresh scratch folders and judge both builds."""
    source = repo_root / SOURCE_DIR
    try:
        entries = read_manifest(source)
    except ManifestError as error:
        return _manifest_fault(error)

    with tempfile.TemporaryDirectory(prefix="pagebuild-a-", ignore_cleanup_errors=True) as first_dir, \
            tempfile.TemporaryDirectory(prefix="pagebuild-b-", ignore_cleanup_errors=True) as second_dir:
        scratches = (Path(first_dir), Path(second_dir))
        try:
            for scratch in scratches:
                stage(source, entries, scratch)
        except ManifestError as error:
            return _manifest_fault(error)

        builder = _builder(scratches[0])
        if isinstance(builder, BuildVerdict):
            return builder

        try:
            _run_build(builder, scratches[0])
            t_end = time.monotonic()
            while (left := t_end + MIN_GAP_S - time.monotonic()) > 0:
                time.sleep(left)
            _run_build(builder, scratches[1])
        except _BuildFailed as failed:
            return BuildVerdict("build_failed", f"build failed: {failed}")
        except OSError:
            return _BUILDER_MISSING

        pages = []
        for scratch in scratches:
            page = _one_page(scratch)
            if isinstance(page, BuildVerdict):
                return page
            pages.append(page)

    if pages[0] != pages[1]:
        return BuildVerdict("not_reproducible", "build not reproducible: two fresh builds differ")
    committed = repo_root / PAGE_PATH
    if not committed.is_file() or committed.read_bytes() != pages[0]:
        return BuildVerdict("page_differs", f"committed page {PAGE_PATH} differs from a fresh build")
    return BuildVerdict("pass", "committed page equals a fresh build")


def _is_safe(entry: str) -> bool:
    if entry.startswith("/") or "\\" in entry or "\r" in entry or "\n" in entry:
        return False
    segments = entry.split("/")
    first = segments[0]
    if len(first) >= 2 and first[1] == ":" and first[0].isascii() and first[0].isalpha():
        return False
    return all(segment not in ("", ".", "..") for segment in segments)


def manifest_text(entries: Iterable[str]) -> bytes:
    """The manifest's bytes for entries: MANIFEST_NAME and VERSION_NAME added, deduplicated, byte-sorted."""
    listed = set()
    for entry in entries:
        if not _is_safe(entry):
            raise ValueError(f"manifest entry refused: {entry!r}")
        listed.add(entry)
    listed.update((MANIFEST_NAME, VERSION_NAME))
    return "".join(f"{entry}\n" for entry in sorted(listed, key=lambda e: e.encode("utf-8"))).encode("utf-8")


def publish(repo_root: Path) -> BuildVerdict:
    """Write one fresh build's page to repo_root/PAGE_PATH, then judge it with check_build."""
    source = repo_root / SOURCE_DIR
    try:
        entries = read_manifest(source)
    except ManifestError as error:
        return _manifest_fault(error)

    with tempfile.TemporaryDirectory(prefix="pagebuild-publish-", ignore_cleanup_errors=True) as scratch_dir:
        scratch = Path(scratch_dir)
        try:
            stage(source, entries, scratch)
        except ManifestError as error:
            return _manifest_fault(error)

        builder = _builder(scratch)
        if isinstance(builder, BuildVerdict):
            return builder

        try:
            _run_build(builder, scratch)
        except _BuildFailed as failed:
            return BuildVerdict("build_failed", f"build failed: {failed}")
        except OSError:
            return _BUILDER_MISSING

        page = _one_page(scratch)
        if isinstance(page, BuildVerdict):
            return page

    (repo_root / PAGE_PATH).write_bytes(page)
    return check_build(repo_root)
