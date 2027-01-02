"""S-974: pagebuild.manifest -- read_manifest, stage and pinned_version, judged from the contract."""

import shutil
from pathlib import Path

import pytest

R = b"\nbun-version\nmanifest.txt\n"


def _mod():
    import pagebuild.manifest as m
    return m


def _snapshot(root: Path) -> dict:
    """Every name under root (files and folders) mapped to its bytes (None for a folder)."""
    snap = {}
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root).as_posix()
        snap[rel] = None if p.is_dir() else p.read_bytes()
    return snap


def _manifest_dir(tmp_path: Path, data: bytes | None, name: str = "m") -> Path:
    d = tmp_path / name
    d.mkdir()
    if data is not None:
        (d / "manifest.txt").write_bytes(data)
    return d


def _refusal(tmp_path: Path, data: bytes | None):
    m = _mod()
    d = _manifest_dir(tmp_path, data)
    before = _snapshot(d)
    with pytest.raises(m.ManifestError) as info:
        m.read_manifest(d)
    assert _snapshot(d) == before
    return info.value


# ---------------------------------------------------------------- read_manifest


SEVEN = ("build.ts", "bun-version", "index.html", "manifest.txt", "src/B.ts", "src/a.ts", "src/main.ts")


def test_reads_seven_in_file_order(tmp_path):
    """S-974#1: the byte-ordered manifest returns its seven entries in file order, as a tuple."""
    m = _mod()
    data = "".join(e + "\n" for e in SEVEN).encode("utf-8")
    d = _manifest_dir(tmp_path, data)
    got = m.read_manifest(d)
    assert isinstance(got, tuple)
    assert got == SEVEN


def test_case_insensitive_sort_refused(tmp_path):
    """S-974#1: the same seven in case-insensitive order (src/a.ts before src/B.ts) is refused as unordered."""
    m = _mod()
    ci = tuple(sorted(SEVEN, key=str.lower))
    assert ci != SEVEN  # the two orders really differ
    err = _refusal(tmp_path, "".join(e + "\n" for e in ci).encode("utf-8"))
    assert err.reason == "unordered"
    assert err.reason in m.REASONS


def test_manifest_absent(tmp_path):
    """S-974#2: no manifest in the folder: manifest_absent, entry None."""
    err = _refusal(tmp_path, None)
    assert err.reason == "manifest_absent"
    assert err.entry is None


def test_not_utf8_before_carriage_return(tmp_path):
    """S-974#2: b'\\xff\\r\\n' is not_utf8 (checked before carriage_return)."""
    err = _refusal(tmp_path, b"\xff\r\n")
    assert err.reason == "not_utf8"


def test_carriage_return_before_line_checks(tmp_path):
    """S-974#2: CRLF manifest whose first line is ../x: carriage_return with entry None, not the
    unsafe_path a splitlines() parser would report."""
    err = _refusal(tmp_path, b"../x\r\nbun-version\r\nmanifest.txt\r\n")
    assert err.reason == "carriage_return"
    assert err.entry is None


def test_splitlines_reading_would_give_unsafe_path(tmp_path):
    """S-974#2: the same lines with LF endings (what splitlines() sees) give unsafe_path, entry ../x."""
    err = _refusal(tmp_path, b"../x\nbun-version\nmanifest.txt\n")
    assert err.reason == "unsafe_path"
    assert err.entry == "../x"


def test_no_final_newline(tmp_path):
    """S-974#3: bun-version\\nmanifest.txt (no final newline): no_final_newline."""
    err = _refusal(tmp_path, b"bun-version\nmanifest.txt")
    assert err.reason == "no_final_newline"


def test_blank_line(tmp_path):
    """S-974#3: build.ts\\n then R leaves an empty line: blank_line."""
    err = _refusal(tmp_path, b"build.ts\n" + R)
    assert err.reason == "blank_line"


@pytest.mark.parametrize("line", ["../x", "./x", "/x", "C:/x", "a\\b", "a//b"])
def test_unsafe_path(tmp_path, line):
    """S-974#4: each unsafe line then R: unsafe_path, entry that line."""
    err = _refusal(tmp_path, line.encode("utf-8") + R)
    assert err.reason == "unsafe_path"
    assert err.entry == line


def test_duplicate_not_unordered(tmp_path):
    """S-974#5: bun-version then R repeats bun-version: duplicate, entry bun-version, not unordered."""
    err = _refusal(tmp_path, b"bun-version" + R)
    assert err.reason == "duplicate"
    assert err.entry == "bun-version"


def test_unordered(tmp_path):
    """S-974#5: manifest.txt\\nbun-version\\n: unordered."""
    err = _refusal(tmp_path, b"manifest.txt\nbun-version\n")
    assert err.reason == "unordered"


def test_self_unlisted(tmp_path):
    """S-974#6: bun-version\\n alone: self_unlisted."""
    err = _refusal(tmp_path, b"bun-version\n")
    assert err.reason == "self_unlisted"


def test_version_unlisted(tmp_path):
    """S-974#6: manifest.txt\\n alone: version_unlisted."""
    err = _refusal(tmp_path, b"manifest.txt\n")
    assert err.reason == "version_unlisted"


CASES_1_TO_6 = [
    "".join(e + "\n" for e in SEVEN).encode("utf-8"),
    "".join(e + "\n" for e in sorted(SEVEN, key=str.lower)).encode("utf-8"),
    None,
    b"\xff\r\n",
    b"../x\r\nbun-version\r\nmanifest.txt\r\n",
    b"bun-version\nmanifest.txt",
    b"build.ts\n" + R,
    b"../x" + R, b"./x" + R, b"/x" + R, b"C:/x" + R, b"a\\b" + R, b"a//b" + R,
    b"bun-version" + R,
    b"manifest.txt\nbun-version\n",
    b"bun-version\n",
    b"manifest.txt\n",
]


@pytest.mark.parametrize("data", CASES_1_TO_6)
def test_read_leaves_folder_unchanged(tmp_path, data):
    """S-974#7: each read_manifest call of items 1-6 leaves the folder's names and bytes unchanged."""
    m = _mod()
    d = _manifest_dir(tmp_path, data)
    before = _snapshot(d)
    try:
        m.read_manifest(d)
    except m.ManifestError:
        pass
    assert _snapshot(d) == before


# ---------------------------------------------------------------- stage and pinned_version


LISTED = {
    "build.ts": b"x",
    "bun-version": b"1.2.3\n",
    "manifest.txt": b"build.ts\nbun-version\nmanifest.txt\nsrc/main.ts\n",
    "src/main.ts": b"a\nb\rc",
}


def _source(tmp_path: Path) -> Path:
    src = tmp_path / "src"
    for rel, data in LISTED.items():
        p = src / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    (src / "extra.ts").write_bytes(b"extra")
    (src / "src" / "x.ts").write_bytes(b"unlisted")
    return src


def _files(root: Path) -> dict:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def _staged(tmp_path: Path):
    m = _mod()
    src = _source(tmp_path)
    before = _snapshot(src)
    entries = m.read_manifest(src)
    assert entries == ("build.ts", "bun-version", "manifest.txt", "src/main.ts")
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    assert m.stage(src, entries, scratch) is None
    return m, src, before, entries, scratch


def test_stage_copies_exactly_listed_bytes(tmp_path):
    """S-974#8: stage into an empty scratch gives exactly the four listed files, bytes equal
    (no unlisted extra.ts or src/x.ts, the lone CR in src/main.ts kept)."""
    _, src, _, _, scratch = _staged(tmp_path)
    assert _files(scratch) == LISTED

    # The discriminating power of the assertion above: a tree copy adds the two unlisted files,
    # and a text-mode copy does not preserve src/main.ts.
    tree = tmp_path / "tree"
    shutil.copytree(src, tree)
    assert set(_files(tree)) - set(LISTED) == {"extra.ts", "src/x.ts"}
    text = tmp_path / "text.ts"
    text.write_text((src / "src" / "main.ts").read_text())
    assert text.read_bytes() != LISTED["src/main.ts"]


def test_pinned_version_after_stage(tmp_path):
    """S-974#9: after 8, pinned_version(scratch) is '1.2.3' with no newline, and src is unchanged."""
    m, src, before, _, scratch = _staged(tmp_path)
    v = m.pinned_version(scratch)
    assert v == "1.2.3"
    assert "\n" not in v
    assert _snapshot(src) == before


def test_stage_into_non_empty_scratch(tmp_path):
    """S-974#10: the same stage again, scratch now non-empty: ValueError."""
    m, src, before, entries, scratch = _staged(tmp_path)
    staged = _files(scratch)
    with pytest.raises(ValueError):
        m.stage(src, entries, scratch)
    assert _snapshot(src) == before
    assert _files(scratch) == staged


def test_stage_missing_listed_file(tmp_path):
    """S-974#11: stage of ('build.ts','src/gone.ts','src/main.ts') into an empty folder raises
    listed_file_missing naming src/gone.ts."""
    m = _mod()
    src = _source(tmp_path)
    before = _snapshot(src)
    scratch = tmp_path / "s1"
    scratch.mkdir()
    with pytest.raises(m.ManifestError) as info:
        m.stage(src, ("build.ts", "src/gone.ts", "src/main.ts"), scratch)
    assert info.value.reason == "listed_file_missing"
    assert info.value.entry == "src/gone.ts"
    assert _snapshot(src) == before
    assert not (scratch / "extra.ts").exists()


def test_stage_listed_folder(tmp_path):
    """S-974#11: stage of ('src',), a folder, into an empty folder raises listed_file_missing, entry src."""
    m = _mod()
    src = _source(tmp_path)
    before = _snapshot(src)
    scratch = tmp_path / "s2"
    scratch.mkdir()
    with pytest.raises(m.ManifestError) as info:
        m.stage(src, ("src",), scratch)
    assert info.value.reason == "listed_file_missing"
    assert info.value.entry == "src"
    assert _snapshot(src) == before
    assert not (scratch / "src" / "x.ts").exists()
