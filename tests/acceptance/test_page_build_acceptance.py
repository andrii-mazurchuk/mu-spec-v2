"""A fresh build of the dashboard equals the committed page, and a check that cannot build or builds differently twice fails (B-40).

dashboard_build_reproducible through the page_build harness (tests.page_world, S-863): each test calls
check_build in process, on the repository's own root or on a fixture repository in a scratch folder,
with the pinned builder on PATH. T-952 builds the committed source against the committed page and a page
one byte off, T-953 hides the builder and breaks the build, T-954 builds a page that stamps the clock.
No unit, store or network is started, and no test carries a skip marker.

The harness module and the check are imported inside the tests, so while either is not yet written it
fails the tests that need it, and fails them, never skips them.
"""

import pytest


@pytest.fixture(scope="session")
def acceptance_inputs():
    """Nothing: page_build needs no install and no store, so the conftest's autouse staging is not run."""
    return


def test_fresh_build_equals_committed_page_and_one_byte_off_differs(tmp_path):
    from pagebuild.check import check_build
    from tests.page_world import committed_inputs, fixture_repo, repo_root, verdict_text

    root = repo_root()
    files = committed_inputs()
    page = (root / "mu_spec" / "dashboard.html").read_bytes()
    same = fixture_repo(tmp_path / "same", files, page=page)
    off = fixture_repo(tmp_path / "off", files, page=page + b"\n")

    v_root = check_build(root)
    v_same = check_build(same)
    v_off = check_build(off)

    # 1. The committed source, freshly built, equals the committed page.
    assert v_root.kind == "pass", verdict_text(v_root)
    # 2. A fixture holding the same source and the committed page unchanged passes too.
    assert v_same.kind == "pass", verdict_text(v_same)
    # 3. The same source with a page one byte longer is named as differing.
    assert v_off.kind == "page_differs", verdict_text(v_off)
    assert "mu_spec/dashboard.html" in v_off.message, verdict_text(v_off)


def test_no_builder_or_failed_build_fails_never_passes(tmp_path, monkeypatch):
    from pagebuild.check import check_build
    from tests.page_world import (
        committed_inputs,
        fixture_repo,
        hide_builder,
        repo_root,
        verdict_text,
    )

    files = committed_inputs()
    page = (repo_root() / "mu_spec" / "dashboard.html").read_bytes()
    current = fixture_repo(tmp_path / "current", files, page=page)
    broken = fixture_repo(
        tmp_path / "broken",
        {**files, "build.ts": b'console.error("boom"); process.exit(3);\n'},
        page=page,
    )

    # 1. No builder on PATH: a named failure, even though the page is current.
    hide_builder(monkeypatch, tmp_path)
    v = check_build(current)
    assert v.kind == "builder_missing", verdict_text(v)
    assert "bun" in v.message, verdict_text(v)

    # 2. Builder restored, build exits non-zero: build_failed, not a page verdict.
    monkeypatch.undo()
    w = check_build(broken)
    assert w.kind == "build_failed", verdict_text(w)
    assert w.message.startswith("build failed: "), verdict_text(w)

    # 3. Neither passes.
    assert v.kind != "pass" and w.kind != "pass"


def test_builds_that_differ_are_not_reproducible(tmp_path):
    from pagebuild.check import check_build
    from tests.page_world import fixture_repo, verdict_text

    stamp = (
        b'import { mkdirSync, writeFileSync } from "node:fs";\n'
        b'mkdirSync("out", { recursive: true });\n'
        b'writeFileSync("out/dashboard.html", String(Date.now()));\n'
    )
    repo = fixture_repo(tmp_path / "stamp", {"build.ts": stamp, "index.html": b"x"}, page=b"0")

    v = check_build(repo)

    # The two builds are compared before the committed page, which also differs here.
    assert v.kind == "not_reproducible", verdict_text(v)
    assert v.message == "build not reproducible: two fresh builds differ"
