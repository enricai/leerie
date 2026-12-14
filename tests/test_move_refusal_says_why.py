"""A kept tree's move that refuses says what it found (DESIGN §8 *A move that
refuses says what it found*; #1221).

#1221: a kept measurement tree, taken again at the very commit it was just
installed at with no command run in it between, refused the move
(`move_refused`) and reinstalled from nothing — and the run's telemetry could
not say which step refused or what it found, so the cause could not be told.
A refusal now names its step, and for the install's outputs the first entry
not as the install left it and each fact of it that differs, recorded value
first.

Real git, the run's own repository and the real `_prepare_eval_tree` (the
held-out evaluation tree, a kept tree moved by `_reuse_or_rebuild_kept_tree`
and `_move_view`), as `tests/test_eval_tree_reuse.py` drives it.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.test_eval_tree_reuse import _commit, _count, env  # noqa: F401
from tests.test_eval_tree_reuse import _prepare

pytestmark = pytest.mark.real_planning_worktree


def _dep(wt: Path) -> Path:
    return wt / "node_modules" / "dep" / "index.js"


def _said(capsys, wt: Path, tip: str) -> list[str]:
    out = capsys.readouterr()
    return [ln.rsplit("] ", 1)[-1].strip()
            for ln in (out.out + out.err).splitlines()
            if f"kept tree {wt.name}: not moved to" in ln
            and tip[:12] in ln]


def test_a_same_commit_take_with_nothing_changed_keeps_the_install(
        leerie, env, capsys):
    """The issue's expected outcome: taken again at the same commit with
    nothing run in it, the tree keeps its install — the same file, the
    install not run again — and nothing is said of a refusal."""
    st, staging, caps = env
    tip = _commit(leerie, staging, {"src/a.txt": "2"})
    status, wt = _prepare(leerie, st, caps, tip)
    assert status == "ok"
    before = os.lstat(_dep(wt))
    capsys.readouterr()
    status, wt2 = _prepare(leerie, st, caps, tip)
    assert (status, wt2) == ("ok", wt)
    assert os.path.samestat(before, os.lstat(_dep(wt)))
    assert _count(wt) == 1
    assert _said(capsys, wt, tip) == []


@pytest.mark.parametrize("change", ["rewritten", "chmod", "removed"])
def test_a_same_commit_refusal_names_the_entry_and_what_changed(
        leerie, env, capsys, change):
    """Something other than leerie's setup changed a file the install made
    in the kept tree; taken again at the same commit, the move refuses and
    the run log says so once: the tree, the commit, the entry, and each
    fact recorded then found."""
    st, staging, caps = env
    tip = _commit(leerie, staging, {"src/a.txt": "2"})
    status, wt = _prepare(leerie, st, caps, tip)
    assert status == "ok"
    dep = _dep(wt)
    was = os.lstat(dep)
    if change == "rewritten":
        dep.write_text('{"name": "y"}\n')
    elif change == "chmod":
        dep.chmod(0o600)
    else:
        dep.unlink()
    now = None if change == "removed" else os.lstat(dep)
    capsys.readouterr()
    status, wt2 = _prepare(leerie, st, caps, tip)
    assert (status, wt2) == ("ok", wt)
    # Made afresh: the install ran in a new tree and wrote its file again.
    assert dep.read_text() == '{"name": "x"}\n'
    if change == "removed":
        how = "gone"
    else:
        facts = []
        if was.st_mode != now.st_mode:
            facts.append(f"mode {was.st_mode:o} -> {now.st_mode:o}")
        if was.st_size != now.st_size:
            facts.append(f"size {was.st_size} -> {now.st_size}")
        facts.append(f"change time {was.st_ctime_ns} -> {now.st_ctime_ns}")
        how = ", ".join(facts)
    assert _said(capsys, wt, tip) == [
        f"kept tree {wt.name}: not moved to {tip[:12]} — the install's "
        f"outputs are not as it left them: node_modules/dep/index.js: "
        f"{how}; made afresh"]


def test_a_file_that_lost_its_other_link_says_so(leerie, tmp_path):
    """A file the install linked from a store (more than one link: its
    modification time is recorded) that has lost the store's link is told
    as that, by its link count — the change a store another tree's install
    rewrote would make, with no byte of the file changed."""
    tree = tmp_path / "t"
    dep = tree / "node_modules" / "dep" / "index.js"
    dep.parent.mkdir(parents=True)
    dep.write_text("dep\n")
    store = tmp_path / "store-copy"
    os.link(dep, store)
    snap = leerie._install_snapshot(tree, ["node_modules"])
    was = os.lstat(dep)
    store.unlink()
    now = os.lstat(dep)
    assert leerie._install_difference(tree, snap) == (
        "node_modules/dep/index.js: links many -> one, change time - -> "
        f"{now.st_ctime_ns}, modification time {was.st_mtime_ns} -> -")


def test_only_what_the_install_made_is_compared(leerie, tmp_path):
    """An entry the install did not make is removed, never named; a
    directory's recorded facts are its kind, mode and inode."""
    tree = tmp_path / "t"
    (tree / "node_modules" / "dep").mkdir(parents=True)
    (tree / "node_modules" / "dep" / "index.js").write_text("dep\n")
    snap = leerie._install_snapshot(tree, ["node_modules"])
    (tree / "node_modules" / ".cache").mkdir()
    assert leerie._install_difference(tree, snap) is None
    assert not (tree / "node_modules" / ".cache").exists()
    d = tree / "node_modules" / "dep"
    was = os.lstat(d)
    d.chmod(0o700)
    assert leerie._install_difference(tree, snap) == (
        f"node_modules/dep: mode {was.st_mode:o} -> "
        f"{os.lstat(d).st_mode:o}")
