"""The I2 bracket and the install snapshot on their failing paths (#1200;
DESIGN §6½ *Leerie's own commands leave a worker's tree as they found it*,
§8 *The settings are leerie's*, §8 *A view moves to the next tip when the
install's inputs are unchanged*).

Real git, a real run repository and its worktrees (`_ensure_run_repo`):

- `_leaves_tree_as_found` when putting the settings back fails: the bracket
  still puts the tracked file back and removes the new untracked one, never
  raises, and the settings it could not put back are what the checker reads
  next (`_settings_dirt`) — the bracket is not where settings are enforced,
  the checker and the worker's exit are.
- `_restore_settings`: an `info/` that cannot be removed raises; a changed
  `config` and `info/` are both put back and named.
- `_not_as_found`, `_install_snapshot` and `_install_difference`, called
  directly with values asserted (they ran only through callers).
"""
from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest

from tests.conftest import run_git_out
from tests.test_run_settings import BRANCH, SUB, _St

_git = run_git_out


@pytest.fixture()
def run_trees(tmp_path, monkeypatch, leerie):
    """A run repository (settings copied by `_ensure_run_repo`) with staging
    and a subtask worktree. No XDG directory is pointed anywhere."""
    gcfg = tmp_path / "home-gitconfig"
    gcfg.write_text("")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(gcfg))
    user = tmp_path / "user"
    user.mkdir()
    _git(user, "init", "-q", "-b", "main")
    _git(user, "config", "user.email", "t@x")
    _git(user, "config", "user.name", "t")
    (user / "app.py").write_text("ANSWER = 1\n")
    (user / ".gitignore").write_text("node_modules/\n")
    _git(user, "add", "-A")
    _git(user, "commit", "-qm", "base")
    run_dir = tmp_path / "runs" / "r17settings0"
    run_dir.mkdir(parents=True)
    repo = leerie._ensure_run_repo(_St(user, run_dir))
    _git(repo, "branch", BRANCH, "main")
    _git(repo, "branch", SUB, BRANCH)
    staging = leerie._staging_path(run_dir)
    sub = leerie._run_worktrees(run_dir) / "sub"
    _git(repo, "worktree", "add", "-q", str(staging), BRANCH)
    _git(repo, "worktree", "add", "-q", str(sub), SUB)
    return repo, staging, sub


# --- the bracket when the settings cannot be put back ----------------------

def test_a_failed_settings_restore_leaves_the_rest_as_found_for_the_checker(
        leerie, run_trees, monkeypatch):
    repo, staging, _sub = run_trees
    copy = (repo / "config").read_bytes()
    calls: list[str] = []

    def refuse(tree):
        calls.append(str(tree))
        raise OSError("cannot write config")
    monkeypatch.setattr(leerie, "_restore_settings", refuse)

    async def command() -> dict:
        async with leerie._leaves_tree_as_found(staging, "install/build",
                                                "t") as rec:
            (staging / "app.py").write_text("ANSWER = 2\n")
            (staging / "made.txt").write_text("new\n")
            _git(staging, "config", "core.hooksPath", ".husky/_")
        return rec
    rec = asyncio.run(command())
    assert calls == [str(staging)]
    # The tracked file and the untracked one are as found.
    assert (staging / "app.py").read_text() == "ANSWER = 1\n"
    assert not (staging / "made.txt").exists()
    assert rec["put_back"] == ["app.py"] and rec["removed"] == ["made.txt"]
    # The setting stays, and the checker names it.
    assert (repo / "config").read_bytes() != copy
    assert leerie._settings_dirt(staging) == [
        f"{leerie._SETTINGS_LINE}changed: {repo / 'config'} differs from "
        f"leerie's copy {repo.parent / 'repo-settings' / 'config'}"]


def test_info_that_cannot_be_removed_is_raised(leerie, run_trees,
                                               monkeypatch):
    repo, staging, _sub = run_trees
    (repo / "info" / "exclude").write_text("*.py\n")
    real = leerie._rmtree_owned
    monkeypatch.setattr(leerie, "_rmtree_owned",
                        lambda p: False if Path(p) == repo / "info"
                        else real(p))
    with pytest.raises(OSError, match="cannot remove"):
        leerie._restore_settings(staging)
    assert (repo / "info" / "exclude").read_text() == "*.py\n"


def test_a_changed_config_and_info_are_both_put_back(leerie, run_trees):
    repo, _staging, sub = run_trees
    s = repo.parent / "repo-settings"
    config, exclude = (s / "config").read_bytes(), (
        s / "info" / "exclude").read_bytes()
    _git(sub, "config", "core.fileMode", "false")
    (repo / "info" / "exclude").write_text("*.py\n")
    (repo / "info" / "attributes").write_text("* filter=x\n")
    assert leerie._restore_settings(sub) == ["config", "info"]
    assert (repo / "config").read_bytes() == config
    assert (repo / "info" / "exclude").read_bytes() == exclude
    assert not (repo / "info" / "attributes").exists()
    assert leerie._settings_dirt(sub) == []
    assert leerie._restore_settings(sub) == []


# --- the bracket's postcondition -------------------------------------------

def test_not_as_found_lists_what_is_still_changed(leerie, run_trees):
    _repo, staging, _sub = run_trees
    before = leerie._tracked_content(staging, write=True)
    untracked = leerie._untracked_files(staging)
    assert before == {} and untracked == set()
    assert leerie._not_as_found(staging, before, untracked) == []
    (staging / "app.py").write_text("ANSWER = 3\n")
    (staging / "new.txt").write_text("x\n")
    (staging / "node_modules").mkdir()
    (staging / "node_modules" / "ignored.js").write_text("x\n")
    assert leerie._not_as_found(staging, before, untracked) == [
        "app.py", "new.txt"]
    # Nothing promised without a snapshot.
    assert leerie._not_as_found(staging, None, None) == []
    assert leerie._not_as_found(staging, None, untracked) == ["new.txt"]
    assert leerie._not_as_found(staging, before, None) == ["app.py"]


@pytest.mark.parametrize("mark", ["gitlink", "unhashed"])
def test_a_path_the_restore_leaves_is_not_held_against_the_tree(
        leerie, run_trees, mark):
    """A submodule's checkout and a path git could not hash are left by
    the restore, so the postcondition does not count them."""
    _repo, staging, _sub = run_trees
    (staging / "app.py").write_text("ANSWER = 4\n")
    tag = (leerie._GITLINK + "0" * 40 if mark == "gitlink"
           else leerie._UNHASHED)
    assert leerie._not_as_found(staging, {"app.py": tag}, set()) == []
    assert leerie._not_as_found(staging, {}, set()) == ["app.py"]


# --- the install snapshot --------------------------------------------------

def _install(tree: Path) -> None:
    dep = tree / "node_modules" / "dep"
    dep.mkdir(parents=True)
    (dep / "index.js").write_text("dep 1\n")
    (tree / "node_modules" / ".bin").mkdir()


def test_an_extra_entry_is_removed_and_the_install_is_intact(leerie,
                                                             run_trees):
    _repo, staging, _sub = run_trees
    _install(staging)
    snap = leerie._install_snapshot(staging, ["node_modules"])
    assert snap is not None and snap[0] == ("node_modules",)
    assert leerie._snapshot_known(snap) == {
        "node_modules", "node_modules/dep", "node_modules/dep/index.js",
        "node_modules/.bin"}
    (staging / "node_modules" / ".cache").mkdir()
    (staging / "node_modules" / ".cache" / "x").write_text("tool cache\n")
    (staging / "node_modules" / "dep" / "report.txt").write_text("r\n")
    assert leerie._install_difference(staging, snap) is None
    assert not (staging / "node_modules" / ".cache").exists()
    assert not (staging / "node_modules" / "dep" / "report.txt").exists()
    assert (staging / "node_modules" / "dep" / "index.js").read_text() == \
        "dep 1\n"


@pytest.mark.parametrize("change", ["rewritten", "removed", "chmod"])
def test_an_entry_the_install_made_that_changed_is_not_intact(
        leerie, run_trees, change):
    _repo, staging, _sub = run_trees
    _install(staging)
    snap = leerie._install_snapshot(staging, ["node_modules"])
    f = staging / "node_modules" / "dep" / "index.js"
    was = os.lstat(f)
    if change == "rewritten":
        f.write_text("dep 2\n")
    elif change == "removed":
        f.unlink()
    else:
        f.chmod(0o600)
    # The entry and how it differs, each fact recorded then found (DESIGN §8
    # *A move that refuses says what it found*; #1221).
    said = leerie._install_difference(staging, snap)
    if change == "removed":
        assert said == "node_modules/dep/index.js: gone"
        return
    now = os.lstat(f)
    mode = (f"mode {was.st_mode:o} -> {now.st_mode:o}, "
            if change == "chmod" else "")
    assert said == (f"node_modules/dep/index.js: {mode}change time "
                    f"{was.st_ctime_ns} -> {now.st_ctime_ns}")


def test_an_output_that_cannot_be_read_has_no_snapshot(leerie, run_trees):
    _repo, staging, _sub = run_trees
    _install(staging)
    locked = staging / "node_modules" / "dep"
    locked.chmod(0)
    try:
        assert leerie._install_snapshot(staging, ["node_modules"]) is None
    finally:
        locked.chmod(0o755)
    # An output that is not there is an install that made nothing.
    snap = leerie._install_snapshot(staging, ["absent"])
    assert snap is not None and leerie._snapshot_known(snap) == set()
    assert leerie._install_difference(staging, snap) is None
