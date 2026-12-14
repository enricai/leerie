"""A view that cannot be made stops the run, and a view that cannot be
moved is made afresh, never measured stale (DESIGN §8 *Every measurement
reads the committed view*, *A view moves to the next tip when the install's
inputs are unchanged*, *A view is held only by the measurement that asks
for it*; #1200).

`_committed_view`: a `git worktree add` that fails stops the run with the
pool tree it took given back; a take that raises leaves no pending entry in
the measurement's scope, so the next ask of that scope takes a tree rather
than waiting forever on a take nothing will finish.

`_move_view`: every way a move can refuse is one row of `_REFUSALS`. Each
row makes the one step it names fail, once, when `_move_view` itself calls
it, and moves a kept tree (the held-out evaluation tree, a detached
worktree; a falsifier lane, a ref-less clone) to a new commit whose install
inputs are unchanged. A refused move is a rebuild: the tree is at the new
commit with an install made afresh (a new file), never the old install
moved under a commit it was not checked against. The control row, no
refusal, keeps the install's file.

Real git, the run's own repository and the real `_prepare_eval_tree` /
`_falsifier_kept_checkout`; only the refusing step is stubbed.
"""
from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.conftest import in_view_leases
from tests.test_committed_view import _pool, _repo
from tests.test_eval_tree_reuse import _commit, _count
from tests.test_eval_tree_reuse import _prepare as _prepare_eval
from tests.test_falsifier_checkout_reuse import (  # noqa: F401  (fixture)
    _dep, _like_a_fresh_clone, env)
from tests.test_falsifier_checkout_reuse import _prepare as _prepare_lane
from tests.test_run_repo import _git

pytestmark = pytest.mark.real_planning_worktree


# --- _committed_view ---------------------------------------------------------

def test_a_view_whose_add_fails_stops_the_run_and_gives_its_tree_back(
        leerie, tmp_path, monkeypatch, capsys):
    """The add fails: the run stops naming the view, and the pool tree the
    take held is free again — a later ask in the same measurement takes it
    and gets a view at the tip."""
    run = _repo(leerie, tmp_path, monkeypatch)
    staging, st = run["staging"], run["st"]
    tip = _git(staging, "rev-parse", "HEAD")
    real = leerie._measurement_tree_at
    taken: list[dict] = []

    async def add_fails(st_, sha, **kw):
        monkeypatch.setattr(leerie, "_measurement_tree_at", real)
        e = leerie._take_measurement_tree(st_, sha)
        taken.append(e)
        return e, subprocess.CompletedProcess(["git"], 128, "",
                                              "fatal: no space\n")
    monkeypatch.setattr(leerie, "_measurement_tree_at", add_fails)
    seen: dict = {}

    async def measure():
        try:
            await leerie._committed_view(st, str(staging))
        except SystemExit:
            seen["stopped"] = True
        seen["after_stop"] = [(e["path"], e["lessees"])
                              for e in _pool(leerie, st)]
        return await asyncio.wait_for(
            leerie._committed_view(st, str(staging)), 120)

    view = asyncio.run(in_view_leases(leerie, measure()))
    err = capsys.readouterr().err
    assert seen["stopped"] is True
    assert "cannot be made" in err and "fatal: no space" in err, err
    assert [p for p, _ in seen["after_stop"]] == [taken[0]["path"]]
    assert [n for _, n in seen["after_stop"]] == [0]
    assert view == taken[0]["path"]
    assert _git(view, "rev-parse", "HEAD") == tip


class _TakeFailed(RuntimeError):
    pass


def test_a_take_that_raises_leaves_the_scope_able_to_ask_again(
        leerie, tmp_path, monkeypatch):
    """The take raises: the same exception reaches the caller, and the
    scope's record of that take is gone — the next ask in the same
    measurement takes a tree rather than waiting on a take that never
    completes."""
    run = _repo(leerie, tmp_path, monkeypatch)
    staging, st = run["staging"], run["st"]
    tip = _git(staging, "rev-parse", "HEAD")
    real = leerie._measurement_tree_at

    async def raises(st_, sha, **kw):
        monkeypatch.setattr(leerie, "_measurement_tree_at", real)
        raise _TakeFailed("the pool is gone")
    monkeypatch.setattr(leerie, "_measurement_tree_at", raises)
    seen: dict = {}

    async def measure():
        try:
            await leerie._committed_view(st, str(staging))
        except _TakeFailed as e:
            seen["raised"] = str(e)
        return await asyncio.wait_for(
            leerie._committed_view(st, str(staging)), 120)

    view = asyncio.run(in_view_leases(leerie, measure()))
    assert seen["raised"] == "the pool is gone"
    assert view == leerie._helper_worktree_path(st, "measure-1")
    assert _git(view, "rev-parse", "HEAD") == tip
    assert [(e["path"], e["lessees"]) for e in _pool(leerie, st)] == [
        (view, 0)]


# --- _move_view --------------------------------------------------------------

def _called_by_move() -> bool:
    """True when the stub's caller is `_move_view` itself (frame 2: the
    stub's own frame is 1)."""
    return sys._getframe(2).f_code.co_name == "_move_view"


def _once(hits: list[str], name: str) -> bool:
    """The step refuses on its first call from `_move_view` only: the
    rebuild after a refusal runs the same helpers (the fresh add writes a
    measurement id too) and must succeed."""
    if hits:
        return False
    hits.append(name)
    return True


def _fail_step(leerie, monkeypatch, name: str, hits: list[str], make):
    """Replace `leerie.<name>` by a stub that, called by `_move_view` for
    the first time, returns `make(real, *a, **k)`; else the real step."""
    real = getattr(leerie, name)

    def stub(*a, **k):
        if _called_by_move() and _once(hits, name):
            return make(real, *a, **k)
        return real(*a, **k)
    monkeypatch.setattr(leerie, name, stub)


_REAL_RUN = subprocess.run


def _fail_git(leerie, monkeypatch, hits: list[str], words: tuple[str, ...],
              make):
    """`subprocess.run` of a git command naming every word in `words`, when
    `_move_view` runs it, returns or raises `make(argv)` once."""
    real = _REAL_RUN

    def run(argv, *a, **k):
        if (_called_by_move() and all(w in argv for w in words)
                and _once(hits, " ".join(words))):
            out = make(argv)
            if isinstance(out, BaseException):
                raise out
            return out
        return real(argv, *a, **k)
    monkeypatch.setattr(leerie.subprocess, "run", run)


def _raise(exc: BaseException):
    def make(*a, **k):
        raise exc
    return make


def _const(value):
    return lambda *a, **k: value


def _git_result(rc: int, out: bytes | str = b""):
    return lambda argv: subprocess.CompletedProcess(argv, rc, out, b"")


def _measure_id_write_fails(leerie, monkeypatch, hits):
    real = Path.write_text

    def write_text(self, *a, **k):
        if (self.name == leerie._MEASURE_ID_FILE and _called_by_move()
                and _once(hits, "measure id")):
            raise OSError("read-only file system")
        return real(self, *a, **k)
    monkeypatch.setattr(Path, "write_text", write_text)


def _a_submodule_holds_files(leerie, monkeypatch, hits):
    """`src` read as a submodule's path (a gitlink) of the tip: it holds a
    file, which neither the checkout nor the clean would ever touch."""
    _fail_step(leerie, monkeypatch, "_tree_entries", hits,
               lambda real, *a, **k: (real(*a, **k)[0], ["src"]))


# Every refusal of `_move_view`, by the step that refuses: (row id, the kind
# of kept tree it moves, how the step is made to fail).
_REFUSALS = [
    ("not_a_run_tree", "worktree", lambda lr, mp, h: _fail_step(
        lr, mp, "_admin_dir_of", h, _const(None))),
    ("tip_unlisted", "worktree", lambda lr, mp, h: _fail_step(
        lr, mp, "_tree_entries", h, _const(None))),
    ("dot_git_kept", "worktree", lambda lr, mp, h: _fail_step(
        lr, mp, "_rmtree_owned", h, _const(False))),
    ("measure_id_unwritten", "worktree", _measure_id_write_fails),
    ("git_pointer_unwritten", "worktree", lambda lr, mp, h: _fail_step(
        lr, mp, "_write_beneath", h, _raise(OSError("no space")))),
    # The checkout is made, but git reports it failed: only the exit code
    # says so, so nothing later in the move (HEAD, status) refuses for it.
    ("checkout_fails", "worktree", lambda lr, mp, h: _fail_git(
        lr, mp, h, ("checkout", "--detach"), lambda argv: (
            subprocess.CompletedProcess(argv, 1, b"", b"error: unlink")
            if _REAL_RUN(argv, capture_output=True).returncode == 0
            else None))),
    ("checkout_times_out", "worktree", lambda lr, mp, h: _fail_git(
        lr, mp, h, ("checkout", "--detach"),
        lambda argv: subprocess.TimeoutExpired(argv, 300))),
    ("clean_fails", "worktree", lambda lr, mp, h: _fail_git(
        lr, mp, h, ("clean",), _git_result(1))),
    ("install_not_intact", "worktree", lambda lr, mp, h: _fail_step(
        lr, mp, "_install_difference", h, _const("node_modules/x: gone"))),
    ("submodule_path_holds_files", "worktree", _a_submodule_holds_files),
    ("head_not_tip", "worktree", lambda lr, mp, h: _fail_git(
        lr, mp, h, ("rev-parse", "HEAD"), _git_result(0, "0" * 40 + "\n"))),
    ("status_not_clean", "worktree", lambda lr, mp, h: _fail_git(
        lr, mp, h, ("status", "--porcelain"), _git_result(0, b" M x\0"))),
    ("status_unreadable", "worktree", lambda lr, mp, h: _fail_git(
        lr, mp, h, ("status", "--porcelain"), lambda argv: OSError("EIO"))),
    ("clone_git_dir_unmade", "clone", lambda lr, mp, h: _fail_step(
        lr, mp, "_make_clone_git_dir", h, _const(False))),
    ("clone_unshape_fails", "clone", lambda lr, mp, h: _fail_step(
        lr, mp, "_unshape_clone", h, _const(False))),
    ("clone_write_bits_fail", "clone", lambda lr, mp, h: _fail_step(
        lr, mp, "_restore_write_bits", h, _raise(OSError("EPERM")))),
    ("clone_xattrs_kept", "clone", lambda lr, mp, h: _fail_step(
        lr, mp, "_strip_output_xattrs", h, _const(False))),
    ("clone_times_unkept", "clone", lambda lr, mp, h: _fail_step(
        lr, mp, "_keep_unchanged_times", h, _const(False))),
    ("clone_dot_git_unmade", "clone", lambda lr, mp, h: _fail_step(
        lr, mp, "_ref_less_clone", h, _const("fatal: no space"))),
]


# What the run log says refused each row's move (DESIGN §8 *A move that
# refuses says what it found*; #1221): the step, and what it found.
_REASONS = {
    "not_a_run_tree": "no worktree or ref-less clone of the run repository",
    "tip_unlisted": "the tip's tracked directories could not be listed",
    "dot_git_kept": "its .git could not be removed",
    "measure_id_unwritten":
        "its measurement id could not be written: read-only file system",
    "git_pointer_unwritten": "its .git could not be written: no space",
    "checkout_fails": "git checkout exited 1: error: unlink",
    "checkout_times_out": "its checkout or clean did not finish: Command",
    "clean_fails": "git clean exited 1",
    "install_not_intact": "the install's outputs are not as it left them: "
                          "node_modules/x: gone",
    "submodule_path_holds_files": "a submodule's path holds files: src",
    "head_not_tip": "its HEAD is 000000000000",
    "status_not_clean": "a tracked path differs:  M x",
    "status_unreadable": "its status could not be read: EIO",
    "clone_git_dir_unmade": "the clone's git directory could not be made",
    "clone_unshape_fails": "what its worker left could not be undone",
    "clone_write_bits_fail": "the clone could not be readied: EPERM",
    "clone_xattrs_kept":
        "an extended attribute under its outputs could not be removed",
    "clone_times_unkept": "its unchanged files' times could not be given back",
    "clone_dot_git_unmade":
        "its .git could not be made again: fatal: no space",
}


def _move(leerie, env, kind: str, files: dict[str, str]) -> tuple[Path, str]:
    """Put the kept tree of `kind` at a new commit of `files` (install
    inputs unchanged) and return (its path, the commit)."""
    st, staging, caps = env
    tip = _commit(leerie, staging, files)
    if kind == "worktree":
        status, wt = _prepare_eval(leerie, st, caps, tip)
        assert status == "ok"
    else:
        wt = _prepare_lane(leerie, st, caps, "falsifier-lane0", tip,
                           writer="falsifier")
    return wt, tip


@pytest.mark.parametrize("row,kind,arrange",
                         _REFUSALS, ids=[r[0] for r in _REFUSALS])
def test_a_move_that_refuses_is_a_fresh_install_at_the_tip(
        pin, leerie, env, monkeypatch, capsys, row, kind, arrange):
    wt, _a = _move(leerie, env, kind, {"src/a.txt": "2"})
    old = pin(_dep(wt))
    hits: list[str] = []
    arrange(leerie, monkeypatch, hits)
    capsys.readouterr()
    wt2, b = _move(leerie, env, kind, {"src/a.txt": "3"})
    monkeypatch.undo()
    assert hits, f"{row}: the move never reached the step it refuses at"
    # Said once, naming the tree, the commit and what refused it.
    out = capsys.readouterr()
    said = [ln for ln in (out.out + out.err).splitlines()
            if f"kept tree {wt.name}: not moved to {b[:12]} — " in ln]
    assert len(said) == 1, said
    assert said[0].split(" — ", 1)[1].startswith(_REASONS[row]), said[0]
    assert said[0].endswith("; made afresh"), said[0]
    assert wt2 == wt
    assert _git(wt, "rev-parse", "HEAD") == b
    assert (wt / "src" / "a.txt").read_text() == "3"
    # Installed afresh: a new file, the install run once in the new tree.
    assert not old()
    assert _dep(wt).read_text() == '{"name": "x"}\n'
    assert _count(wt) == 1
    if kind == "clone":
        _like_a_fresh_clone(leerie, wt, b)


@pytest.mark.parametrize("kind", ["worktree", "clone"])
def test_a_move_that_succeeds_keeps_the_install(pin, leerie, env, capsys,
                                                kind):
    """The control: with no step refusing, the same move keeps the
    install's own file — so a row's new file is its refusal's doing — and
    says nothing of a refusal."""
    wt, _a = _move(leerie, env, kind, {"src/a.txt": "2"})
    old = pin(_dep(wt))
    capsys.readouterr()
    wt2, b = _move(leerie, env, kind, {"src/a.txt": "3"})
    out = capsys.readouterr()
    assert "not moved to" not in out.out + out.err
    assert wt2 == wt
    assert _git(wt, "rev-parse", "HEAD") == b
    assert (wt / "src" / "a.txt").read_text() == "3"
    assert old()

