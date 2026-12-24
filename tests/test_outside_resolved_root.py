"""mu_spec.outside.resolved_root: the counts read's store_root, realpath of Config.root on each call (T-833).

A plain unit test: no unit is launched and no acceptance input is read. Configurations come from
load_config over a working directory under tmp_path. The link case makes a directory symlink, or on
win32 a junction when the symlink is refused; which route was taken is never judged, only the
answer. Modules under test are imported inside the test, so a module not yet written fails only the
tests that need it.
"""

import dataclasses
import os
import pathlib
import sys

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]


def make_link(target: pathlib.Path, link: pathlib.Path) -> str:
    """A directory link at link to target; answers 'symlink' or 'junction', the way it was made."""
    try:
        os.symlink(target, link, target_is_directory=True)
        return "symlink"
    except OSError:
        if sys.platform != "win32":
            raise
    import _winapi

    _winapi.CreateJunction(str(target), str(link))
    return "junction"


def remove_link(link: pathlib.Path, how: str) -> None:
    """Remove the link only, never its target."""
    if how == "junction" or sys.platform == "win32":
        os.rmdir(link)
    else:
        os.unlink(link)


def test_resolved_root_per_call(tmp_path):
    from mu_spec.outside import load_config, resolved_root

    c = tmp_path / "cwd"
    c.mkdir()

    def cfg(env):
        return load_config(dict(env, MU_SPEC_PORT="9100"), c, None)[0]

    # 1. absent, relative, '..' and state-directory cases: an absolute str, realpath of Config.root
    for env in ({}, {"MU_SPEC_ROOT": "r"}, {"MU_SPEC_ROOT": "a/../r"}, {"HOLONIC_STATE_DIR": "st"}):
        x = cfg(env)
        v = resolved_root(x)
        assert type(v) is str, (env, v)
        assert v == os.path.realpath(x.root), (env, v)
        assert os.path.isabs(v), (env, v)
        if env == {"MU_SPEC_ROOT": "a/../r"}:
            assert v == os.path.realpath(c / "r"), v
            assert ".." not in pathlib.PurePath(v).parts, v
        if env == {"MU_SPEC_ROOT": "r"}:
            assert v != x.root_text, v

    # 2. an absent location: answered, nothing raised, nothing created
    n = tmp_path / "nope" / "deeper"
    v = resolved_root(cfg({"MU_SPEC_ROOT": str(n)}))
    assert v == os.path.realpath(n), v
    assert not (tmp_path / "nope").exists()

    # 3. a link retargeted between calls on the same Config: each call follows it as it is then
    t1 = tmp_path / "t1"
    t2 = tmp_path / "t2"
    t1.mkdir()
    t2.mkdir()
    assert os.path.realpath(t1) != os.path.realpath(t2)
    link = tmp_path / "link"
    how = make_link(t1, link)
    x = cfg({"MU_SPEC_ROOT": str(link)})
    first = resolved_root(x)
    assert first == os.path.realpath(t1), first
    assert first != str(link), first

    # 4. Config holds no field with the resolved text; asdict's own top-level values, read field by
    # field, since asdict deep-copies Config.raw, a mapping proxy, and raises on it
    resolved = os.path.realpath(t1)
    held = [(f.name, value) for f in dataclasses.fields(x)
            if (value := getattr(x, f.name)) == resolved
            or (isinstance(value, os.PathLike) and os.fspath(value) == resolved)]
    assert held == [], held

    remove_link(link, how)
    how = make_link(t2, link)
    try:
        assert resolved_root(x) == os.path.realpath(t2)
        assert resolved_root(x) == os.path.realpath(t2)
    finally:
        remove_link(link, how)
    assert t1.is_dir()
    assert t2.is_dir()

    # 5. the source sweep passes with resolved_root in mu_spec.outside
    from sweeps.source import sweep

    assert sweep(REPO_ROOT) == []
