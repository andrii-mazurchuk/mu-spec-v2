"""S-863: the page_build harness support module, tests/page_world.py, judged against its contract.

The module is imported inside each test, so while it is not yet written each test fails on its own.
"""

import os
import re
import shutil
from pathlib import Path
from types import SimpleNamespace


def test_fixture_repo_writes_sorted_manifest_and_version(tmp_path):
    """S-863#1: the manifest lists the files plus bun-version and manifest.txt, sorted; bun-version is 1.3.14."""
    from pagebuild.manifest import read_manifest
    from tests.page_world import fixture_repo

    root = fixture_repo(tmp_path, {'build.ts': b'x', 'index.html': b'y'})
    assert Path(root) == tmp_path
    dashboard = tmp_path / 'dashboard'
    assert read_manifest(dashboard) == ('build.ts', 'bun-version', 'index.html', 'manifest.txt')
    assert (dashboard / 'bun-version').read_bytes() == b'1.3.14\n'
    assert (dashboard / 'build.ts').read_bytes() == b'x'
    assert (dashboard / 'index.html').read_bytes() == b'y'


def test_fixture_repo_nested_relpath_and_manifest_matches_manifest_text(tmp_path):
    """S-863#1: files with '/' relpaths land under dashboard/, and the manifest is manifest_text(files)."""
    from pagebuild.check import manifest_text
    from pagebuild.manifest import read_manifest
    from tests.page_world import fixture_repo

    files = {'index.html': b'i', 'src/main.ts': b'm', 'build.ts': b'b'}
    fixture_repo(tmp_path, files)
    dashboard = tmp_path / 'dashboard'
    assert (dashboard / 'src' / 'main.ts').read_bytes() == b'm'
    assert (dashboard / 'manifest.txt').read_bytes() == manifest_text(files)
    assert read_manifest(dashboard) == (
        'build.ts', 'bun-version', 'index.html', 'manifest.txt', 'src/main.ts')


def test_fixture_repo_omitted_build_file_absent_from_manifest(tmp_path):
    """S-863#1: a build file omitted from files is missing from the manifest too."""
    from pagebuild.manifest import read_manifest
    from tests.page_world import fixture_repo

    fixture_repo(tmp_path, {'index.html': b'y'})
    assert read_manifest(tmp_path / 'dashboard') == ('bun-version', 'index.html', 'manifest.txt')
    assert not (tmp_path / 'dashboard' / 'build.ts').exists()


def test_fixture_repo_version_argument(tmp_path):
    """S-863#1: the version argument is written as version + newline."""
    from tests.page_world import fixture_repo

    fixture_repo(tmp_path, {'build.ts': b'x'}, version='9.9.9')
    assert (tmp_path / 'dashboard' / 'bun-version').read_bytes() == b'9.9.9\n'


def test_fixture_repo_page_none_writes_no_page(tmp_path):
    """S-863#2: page=None leaves no mu_spec/dashboard.html."""
    from tests.page_world import fixture_repo

    fixture_repo(tmp_path, {'build.ts': b'x', 'index.html': b'y'})
    assert not (tmp_path / 'mu_spec' / 'dashboard.html').exists()

    other = tmp_path / 'other'
    other.mkdir()
    fixture_repo(other, {'build.ts': b'x'}, page=None)
    assert not (other / 'mu_spec' / 'dashboard.html').exists()


def test_fixture_repo_page_bytes_written(tmp_path):
    """S-863#2: page=b'p' is written at mu_spec/dashboard.html with exactly those bytes."""
    from tests.page_world import fixture_repo

    fixture_repo(tmp_path, {'build.ts': b'x', 'index.html': b'y'}, page=b'p')
    assert (tmp_path / 'mu_spec' / 'dashboard.html').read_bytes() == b'p'


def test_hide_builder_path_is_one_empty_folder(monkeypatch, tmp_path):
    """S-863#3: after hide_builder, bun is not found and PATH is exactly the empty tmp/no-builder."""
    from tests.page_world import hide_builder

    monkeypatch.setenv('S863_MARKER', 'kept')
    before = {k: v for k, v in os.environ.items() if k.upper() != 'PATH'}
    hide_builder(monkeypatch, tmp_path)

    folder = tmp_path / 'no-builder'
    assert folder.is_dir()
    assert list(folder.iterdir()) == []
    assert os.environ['PATH'] == str(folder)
    assert os.pathsep not in os.environ['PATH']
    assert shutil.which('bun') is None
    after = {k: v for k, v in os.environ.items() if k.upper() != 'PATH'}
    assert after == before
    assert os.environ['S863_MARKER'] == 'kept'


def test_repo_root_and_source_check():
    """S-863#4: repo_root() is parents[1] of tests/page_world.py; its source has no mu_spec import, no os.chdir."""
    import tests.page_world
    from tests.page_world import repo_root

    module_file = Path(tests.page_world.__file__).resolve()
    assert repo_root() == module_file.parents[1]
    assert module_file.parent.name == 'tests'
    assert (repo_root() / 'dashboard').is_dir()
    assert (repo_root() / 'mu_spec').is_dir()

    source = module_file.read_text(encoding='utf-8')
    assert not re.search(r'^\s*import\s+mu_spec\b', source, re.M)
    assert not re.search(r'^\s*from\s+mu_spec\b', source, re.M)
    assert 'os.chdir' not in source


def test_repo_root_ignores_working_directory(monkeypatch, tmp_path):
    """S-863#4: repo_root() is located from __file__, never the working directory."""
    import tests.page_world
    from tests.page_world import repo_root

    monkeypatch.chdir(tmp_path)
    assert repo_root() == Path(tests.page_world.__file__).resolve().parents[1]


def test_verdict_text():
    """S-863#5: verdict_text of kind page_differs, message m is 'page_differs: m'."""
    from tests.page_world import verdict_text

    assert verdict_text(SimpleNamespace(kind='page_differs', message='m')) == 'page_differs: m'
    assert verdict_text(SimpleNamespace(kind='pass', message='ok two')) == 'pass: ok two'
