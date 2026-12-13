"""A walk over a whole tree takes each entry one step from its parent's
descriptor, never again from the anchor (DESIGN §6 *Leerie never writes
through a path confined code shaped*; issue #1171).

Each entry reached from the anchor makes a walk cost entries x depth: one
`_rmtree_owned` of a tree's private temporary directory held the orchestrator
for 644 s, 443 of them on CPU, re-opening the same parents. These pin the
three walks that did — the removal's bit restore, `_restore_write_bits`'
untracked half and `_copytree_beneath` — by counting the descriptors each
opens on a deep chain: linear in its depth, and the same result as before
(nothing left, every bit given, the same copy), never through a link."""
from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from tests.conftest import run_git_cwd_kw

DEPTH = 200
# Opens per directory a linear walk may make (the walk's own, `fwalk`'s and
# `shutil.rmtree`'s); a walk from the anchor makes about DEPTH / 2 per
# directory, 50 times this at DEPTH 200.
PER_LEVEL = 8


def _chain(root: Path, depth: int, mode: int) -> list[Path]:
    """`root/d/d/...` `depth` deep, each directory then given `mode`,
    deepest first so every one is still reachable while it is set."""
    dirs, d = [], root
    for _ in range(depth):
        d = d / "d"
        dirs.append(d)
    d.mkdir(parents=True)
    (d / "leaf").write_text("x")
    for p in reversed(dirs):
        p.chmod(mode)
    return dirs


def _opens(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    n = [0]
    real = os.open

    def counting(*a, **k):
        n[0] += 1
        return real(*a, **k)
    monkeypatch.setattr(os, "open", counting)
    return n


def _give_back(root: Path) -> None:
    """Every directory under `root` searchable and writable again, so
    pytest's own cleanup of tmp_path can remove what a failed run left."""
    if not root.exists():
        return
    for d, dirs, _ in os.walk(root):
        for name in dirs:
            p = Path(d) / name
            if not p.is_symlink():
                p.chmod(0o700)


def test_removing_a_deep_read_only_tree_is_linear(leerie, tmp_path,
                                                 monkeypatch):
    """Read-only directories and ones without a read bit give up their
    contents, and the descriptors opened grow with the depth, not its
    square (origin/main: 20502 at depth 200)."""
    top = tmp_path / "top"
    top.mkdir()
    _chain(top, DEPTH, 0o500)
    (top / "d").chmod(0o300)            # no read bit: unlistable as found
    top.chmod(0o500)
    n = _opens(monkeypatch)
    try:
        gone = leerie._rmtree_owned(top)
    finally:
        monkeypatch.undo()
        if top.exists():
            top.chmod(0o700)
            _give_back(top)
    assert gone is True
    assert not os.path.lexists(top)
    assert n[0] <= PER_LEVEL * DEPTH, n[0]


def test_the_removal_never_chmods_through_a_link(leerie, tmp_path):
    """A link inside the tree to a read-only directory outside it: the
    link is removed, the directory it names keeps its mode and contents."""
    top, outside = tmp_path / "top", tmp_path / "outside"
    (outside / "inner").mkdir(parents=True)
    (outside / "inner" / "f").write_text("keep")
    (outside / "inner").chmod(0o500)
    top.mkdir()
    deep = _chain(top, 5, 0o700)[-1]
    (deep / "lnk").symlink_to(outside)
    try:
        assert leerie._rmtree_owned(top) is True
        assert stat.S_IMODE((outside / "inner").stat().st_mode) == 0o500
        assert (outside / "inner" / "f").read_text() == "keep"
    finally:
        (outside / "inner").chmod(0o700)


def test_write_bits_come_back_on_a_deep_untracked_tree_linearly(
        leerie, tmp_path, monkeypatch):
    """A killed test's untracked directory, and the chain under it, left
    read-only: every directory gets the owner's write and search bits back,
    in descriptors linear in the depth (origin/main: one walk from the
    tree's root per directory). One without its read bit git does not list
    (`--no-empty-directory`), so it never reaches this walk."""
    tree = tmp_path / "tree"
    tree.mkdir()
    run_git_cwd_kw("init", "-q", cwd=tree)
    (tree / "tracked").write_text("t")
    run_git_cwd_kw("add", "tracked", cwd=tree)
    run_git_cwd_kw("-c", "user.email=t@x", "-c", "user.name=t", "commit",
                   "-qm", "c", cwd=tree)
    left = tree / "left"
    left.mkdir()
    dirs = _chain(left, DEPTH, 0o500)
    left.chmod(0o500)
    n = _opens(monkeypatch)
    try:
        leerie._restore_write_bits(tree)
    finally:
        monkeypatch.undo()
        modes = [stat.S_IMODE(os.lstat(left).st_mode)]
        left.chmod(0o700)
        modes += [stat.S_IMODE(os.lstat(d).st_mode) for d in dirs]
        _give_back(left)
    assert [m & 0o700 for m in modes] == [0o700] * (DEPTH + 1)
    assert n[0] <= PER_LEVEL * DEPTH + 50, n[0]


@pytest.mark.parametrize("confined", [False, True])
def test_a_deep_copy_is_linear_and_unchanged(leerie, tmp_path, monkeypatch,
                                            confined):
    """A copy of a deep tree holds every file with its mode, every link as
    a link, and drops exactly what `ignore` names given the source's own
    path; the descriptors opened grow with the depth (origin/main: 20911
    plain and 41823 confined at depth 200)."""
    repo = tmp_path / "repo"
    src = repo / "src"
    deep = src
    for i in range(DEPTH):
        deep = deep / f"d{i}"
    deep.mkdir(parents=True)
    (deep / "leaf").write_text("leaf")
    (src / "run.sh").write_text("#!/bin/sh\n")
    (src / "run.sh").chmod(0o755)
    (src / ".git").mkdir()
    (src / ".git" / "HEAD").write_text("ref")
    (src / "d0" / "skip").mkdir()
    (src / "d0" / "skip" / "f").write_text("f")
    (src / "lnk").symlink_to("../../outside")
    seen: list[str] = []

    def ignore(d: str, names: list[str]) -> list[str]:
        seen.append(d)
        if Path(d) == src:
            return [".git"]
        return ["skip"] if Path(d) == src / "d0" else []
    out = tmp_path / "out"
    out.mkdir()
    kw = {"src_anchor": repo, "limit": 1 << 20} if confined else {}
    n = _opens(monkeypatch)
    try:
        leerie._copytree_beneath(src, out, out / "copy", ignore=ignore, **kw)
    finally:
        monkeypatch.undo()
    copy = out / "copy"
    leaf = copy.joinpath(*[f"d{i}" for i in range(DEPTH)], "leaf")
    assert leaf.read_text() == "leaf"
    assert stat.S_IMODE((copy / "run.sh").stat().st_mode) == 0o755
    assert os.readlink(copy / "lnk") == "../../outside"
    assert not os.path.lexists(copy / ".git")
    assert not os.path.lexists(copy / "d0" / "skip")
    assert seen[:2] == [str(src), str(src / "d0")]
    assert n[0] <= PER_LEVEL * DEPTH, n[0]


def test_a_confined_copy_refuses_a_link_on_the_way(leerie, tmp_path):
    repo = tmp_path / "repo"
    (repo / "real").mkdir(parents=True)
    (repo / "real" / "f").write_text("f")
    (repo / "via").symlink_to(repo / "real")
    with pytest.raises(OSError):
        leerie._copytree_beneath(repo / "via", tmp_path, tmp_path / "copy",
                                 src_anchor=repo, limit=1 << 20)
    assert not os.path.lexists(tmp_path / "copy" / "f")
