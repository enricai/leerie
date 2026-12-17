"""`_output_entries` reads each entry once, from the listing that yielded it
(issue #1338).

An install's outputs hold tens of thousands of entries, and the walk runs
after every install recipe, on every kept-tree move and around CI-prerequisite
batches. Listing names and then `lstat`ing each again by its path from the
tree cost 2.2-5.1 s a walk on real trees, twice the scandir walk's, for the
same list. These pin both halves: the same entries in the same states (the
snapshot every move compares against is unchanged), and an `lstat` by path
only for the outputs themselves."""
from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest


def _reference(leerie, tree: Path, outputs, known=None):
    """The walk as it was before #1338: `os.listdir` per directory, then an
    `os.lstat` of every entry by its path from `tree`."""
    out = []
    todo = [o.rstrip("/") for o in outputs]
    while todo:
        rel = todo.pop()
        p = tree / rel
        if known is not None and rel not in known:
            if not leerie._rmtree_owned(p):
                return None
            continue
        try:
            s = os.lstat(p)
        except FileNotFoundError:
            continue
        except OSError:
            return None
        out.append((rel, leerie._output_state(s)))
        if stat.S_ISDIR(s.st_mode):
            try:
                todo.extend(f"{rel}/{n}" for n in os.listdir(p))
            except OSError:
                return None
    return sorted(out)


def _install(t: Path) -> None:
    """Every kind of entry an install leaves: nested directories, a file
    hard-linked from a store, links to a directory, to a file and to
    nothing, a special file, and an output that is a single file."""
    (t / "nm/pkg/lib").mkdir(parents=True)
    (t / "nm/pkg/lib/index.js").write_text("x")
    (t / "nm/pkg/package.json").write_text("{}")
    store = t / "store"
    store.mkdir()
    (store / "blob").write_text("shared")
    os.link(store / "blob", t / "nm/pkg/linked")
    os.symlink("pkg", t / "nm/alias")
    os.symlink("pkg/package.json", t / "nm/file-link")
    os.symlink("nowhere", t / "nm/dangling")
    os.mkfifo(t / "nm/fifo")
    (t / "out.bin").write_bytes(b"\0")


OUTPUTS = ("nm/", "out.bin", "never-made")


def test_same_entries_in_the_same_states(leerie, tmp_path):
    _install(tmp_path)
    got = leerie._output_entries(tmp_path, OUTPUTS)
    assert got == _reference(leerie, tmp_path, OUTPUTS)
    states = dict(got)
    assert sorted(states) == [
        "nm", "nm/alias", "nm/dangling", "nm/fifo", "nm/file-link", "nm/pkg",
        "nm/pkg/lib", "nm/pkg/lib/index.js", "nm/pkg/linked",
        "nm/pkg/package.json", "out.bin"]
    # Links are entries of their own, never followed: `nm/alias` is a link,
    # not the directory it names, and nothing under it is listed.
    assert states["nm/alias"] == leerie._output_state(
        os.lstat(tmp_path / "nm/alias"))
    assert not states["nm/alias"].startswith("d")
    # A file shared with a store keeps its modification time.
    assert ":m" in states["nm/pkg/linked"]
    assert states["nm/pkg"] == leerie._output_state(
        os.lstat(tmp_path / "nm/pkg"))


def test_an_entry_not_known_is_removed_and_left_out(leerie, tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    for t in (a, b):
        t.mkdir()
        _install(t)
    known = {r for r, _ in leerie._output_entries(a, OUTPUTS)} - {
        "nm/pkg/lib", "nm/fifo"}
    got = leerie._output_entries(a, OUTPUTS, known)
    want = _reference(leerie, b, OUTPUTS, known)
    assert [r for r, _ in got] == [r for r, _ in want]
    assert "nm/pkg/lib/index.js" not in dict(got)
    for t in (a, b):
        assert not os.path.lexists(t / "nm/pkg/lib")
        assert not os.path.lexists(t / "nm/fifo")
    assert got == leerie._output_entries(a, OUTPUTS)


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a mode-0 directory")
def test_an_unreadable_directory_is_none(leerie, tmp_path):
    _install(tmp_path)
    os.chmod(tmp_path / "nm/pkg", 0)
    try:
        assert leerie._output_entries(tmp_path, OUTPUTS) is None
        assert _reference(leerie, tmp_path, OUTPUTS) is None
    finally:
        os.chmod(tmp_path / "nm/pkg", 0o755)


def test_only_an_output_is_read_by_its_path(leerie, tmp_path, monkeypatch):
    _install(tmp_path)
    for i in range(50):
        (tmp_path / f"nm/pkg/f{i}").write_text("y")
    by_path: list[str] = []
    real = os.lstat

    def lstat(p, *a, **k):
        by_path.append(os.fspath(p))
        return real(p, *a, **k)

    monkeypatch.setattr(os, "lstat", lstat)
    got = leerie._output_entries(tmp_path, OUTPUTS)
    monkeypatch.setattr(os, "lstat", real)
    assert len(got) == 61
    assert sorted(by_path) == sorted(
        os.path.join(tmp_path, o.rstrip("/")) for o in OUTPUTS)
