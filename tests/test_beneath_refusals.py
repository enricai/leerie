"""Leerie never writes or removes through a path confined code shaped
(DESIGN §6 *Leerie never writes through a path confined code shaped*;
enricai/leerie#1199): the refusals of `_write_beneath` and `_remove_beneath`,
in-process, over every shape confined code can leave on the path.

One table of shapes, each planted in a fresh anchor beside a directory
outside it that holds a file the shape would reach. For each shape the table
says what each primitive must do: refuse (`OSError`, with the errno), leave
alone (no error, nothing removed) or act on the anchor's own entry only. In
every case nothing outside the anchor changes, and `_write_beneath` leaves
no temporary file behind.
"""
from __future__ import annotations

import errno
import os
from pathlib import Path

import pytest


def _plant(root: Path) -> tuple[Path, Path]:
    """`root/anchor` with every shape, and `root/outside` with what a shape
    would reach: `outside/keep/f`."""
    anchor, outside = root / "anchor", root / "outside"
    (outside / "keep").mkdir(parents=True)
    (outside / "keep" / "f").write_text("outside\n")
    anchor.mkdir()
    (anchor / "link-to-outside").symlink_to(outside)
    (anchor / "a-file").write_text("file\n")
    (anchor / "a-dir" / "sub").mkdir(parents=True)
    (anchor / "a-dir" / "sub" / "g").write_text("g\n")
    (anchor / "deep").mkdir()
    (anchor / "deep" / "in").symlink_to(outside)
    return anchor, outside


def _outside_state(outside: Path) -> dict[str, str]:
    return {str(p.relative_to(outside)): p.read_text()
            for p in sorted(outside.rglob("*")) if p.is_file()}


# (path below the anchor, what _write_beneath does, what _remove_beneath
# does). "refuse:<ERRNO>": raises OSError with it. "skip": no error and
# nothing at all changes. "own": acts on the anchor's own entry.
SHAPES = [
    pytest.param("link-to-outside/keep/f", "refuse:ENOTDIR", "skip",
                 id="link-on-the-way"),
    pytest.param("deep/in/keep/f", "refuse:ENOTDIR", "skip",
                 id="link-deeper-on-the-way"),
    pytest.param("a-file/x", "refuse:ENOTDIR", "skip",
                 id="file-on-the-way"),
    pytest.param("../outside/keep/f", "refuse:EINVAL", "refuse:EINVAL",
                 id="escapes-the-anchor"),
    pytest.param("a-dir", "refuse:EISDIR", "own", id="directory-at-the-name"),
    pytest.param("link-to-outside", "own", "own", id="link-at-the-name"),
]


@pytest.mark.parametrize("rel,write,remove", SHAPES)
def test_write_beneath_never_writes_outside_the_anchor(
        leerie, tmp_path, rel, write, remove):
    anchor, outside = _plant(tmp_path)
    before = _outside_state(outside)
    target = anchor / rel
    if write.startswith("refuse:"):
        with pytest.raises(OSError) as ex:
            leerie._write_beneath(anchor, target, b"leerie\n")
        assert ex.value.errno == getattr(errno, write.split(":")[1])
    else:
        leerie._write_beneath(anchor, target, b"leerie\n")
        # The anchor's own entry is now leerie's regular file; a link that
        # stood there was replaced, never written through.
        assert not target.is_symlink() and target.read_bytes() == b"leerie\n"
    assert _outside_state(outside) == before
    assert outside.is_dir() and not outside.is_symlink()
    leftovers = [p for p in anchor.rglob(".leerie-*")]
    assert leftovers == []


@pytest.mark.parametrize("rel,write,remove", SHAPES)
def test_remove_beneath_never_removes_outside_the_anchor(
        leerie, tmp_path, rel, write, remove):
    anchor, outside = _plant(tmp_path)
    before = _outside_state(outside)
    anchor_before = sorted(str(p) for p in anchor.rglob("*"))
    target = anchor / rel
    if remove.startswith("refuse:"):
        with pytest.raises(OSError) as ex:
            leerie._remove_beneath(anchor, target)
        assert ex.value.errno == getattr(errno, remove.split(":")[1])
        assert sorted(str(p) for p in anchor.rglob("*")) == anchor_before
    elif remove == "skip":
        leerie._remove_beneath(anchor, target)
        assert sorted(str(p) for p in anchor.rglob("*")) == anchor_before
    else:
        leerie._remove_beneath(anchor, target)
        assert not os.path.lexists(target)
    assert _outside_state(outside) == before


def test_remove_beneath_raises_what_is_not_a_link_refusal(leerie, tmp_path):
    """Only a link or a non-directory on the way is "nothing to remove"; any
    other failure (here a directory it may not enter) is raised, never
    taken for a removal that happened."""
    if os.geteuid() == 0:
        pytest.skip("root enters a directory whatever its mode")
    anchor, _outside = _plant(tmp_path)
    shut = anchor / "shut"
    (shut / "x").mkdir(parents=True)
    shut.chmod(0)
    try:
        with pytest.raises(PermissionError):
            leerie._remove_beneath(anchor, shut / "x")
    finally:
        shut.chmod(0o755)
    assert (shut / "x").is_dir()


def test_write_beneath_makes_no_missing_directory_unless_asked(leerie,
                                                               tmp_path):
    anchor, _outside = _plant(tmp_path)
    with pytest.raises(FileNotFoundError):
        leerie._write_beneath(anchor, anchor / "new" / "f", b"x", make=False)
    assert not (anchor / "new").exists()
    leerie._write_beneath(anchor, anchor / "new" / "f", b"x")
    assert (anchor / "new" / "f").read_bytes() == b"x"
