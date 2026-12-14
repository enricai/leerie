"""The run repository's sealed config and the clone git directory leerie
makes for itself (DESIGN §6 *A repository per committing tree (I6)*, *Leerie's
git never takes a tree's repository from the tree*; #1200 item 4).

Real git throughout, driving `_ensure_run_repo` and `_make_clone_git_dir`:
the sealed keys win over the user's own `gc.*`, a seal that cannot be written
leaves no run repository at all, and the clone git directory is made from
`src` and `rev` alone, whatever the tree's own `.git` names.
"""
from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path

import pytest

from tests.test_run_repo import RUN_ID, _git, env  # noqa: F401

pytestmark = pytest.mark.real_planning_worktree

# DESIGN §6 *A repository per committing tree (I6)* / §8 *The settings are
# leerie's*: no `info/refs` from an automatic gc, and no pruning while the
# run lives.
SEALED = {
    "repack.updateServerInfo": "false",
    "gc.auto": "0",
    "gc.pruneExpire": "never",
    "gc.worktreePruneExpire": "never",
    "maintenance.auto": "false",
}

# The user's own values, each the opposite of the seal: carried first, so
# only a seal applied after the carry leaves the sealed value standing.
USER_OWN = {
    "repack.updateServerInfo": "true",
    "gc.auto": "1",
    "gc.pruneExpire": "now",
    "gc.worktreePruneExpire": "now",
    "maintenance.auto": "true",
}


def _all(cfg: Path, key: str) -> list[str]:
    r = subprocess.run(["git", "config", "-f", str(cfg), "--get-all", key],
                       capture_output=True, text=True, check=False)
    return r.stdout.split()


def test_the_seal_wins_over_the_users_own_settings(leerie, env):
    repo, _state, st = env
    for key, value in USER_OWN.items():
        _git(repo, "config", key, value)
    run_repo = leerie._ensure_run_repo(st)
    cfg = run_repo / "config"
    got = {key: _all(cfg, key) for key in SEALED}
    assert got == {key: [value] for key, value in SEALED.items()}
    # The user's own repository keeps its own values.
    assert {k: _git(repo, "config", "--get", k) for k in USER_OWN} == USER_OWN


def test_a_seal_that_cannot_be_written_leaves_no_run_repository(
        leerie, env, monkeypatch, capsys):
    _repo, _state, st = env
    real = leerie._git_sync
    tried: list[str] = []

    def refuse(args, **kw):
        if args[:2] == ["config", "-f"] and args[3:4] == ["gc.pruneExpire"]:
            tried.append(args[3])
            return subprocess.CompletedProcess(["git", *args], 1, "",
                                               "error: could not lock config")
        return real(args, **kw)
    monkeypatch.setattr(leerie, "_git_sync", refuse)
    with pytest.raises(leerie.RunRepoError, match="git config gc.pruneExpire"):
        leerie._ensure_run_repo(st)
    assert tried == ["gc.pruneExpire"]
    dest = leerie._run_repo_path(st.run_dir)
    assert not dest.exists()
    assert sorted(p.name for p in st.run_dir.iterdir()
                  if p.name.startswith(f".{dest.name}.tmp")) == []
    assert "run_repo" not in leerie._repo_record(st.data)
    # The entry every caller goes through stops the run on it.
    with pytest.raises(SystemExit):
        asyncio.run(leerie._ensure_run_repo_or_die(st))
    assert "git config gc.pruneExpire" in capsys.readouterr().err
    assert not dest.exists()


# --------------------------------------------- the clone's own git directory

def _commit(repo: Path, name: str, text: str) -> str:
    (repo / name).write_text(text)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", name)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture()
def clone_site(leerie, env, tmp_path):
    """`src` (the user repository as the objects' source), a tree under a
    run's worktrees directory, and where its leerie-owned git dir goes."""
    repo, _state, st = env
    rev = _commit(repo, "b.py", "b = 1\n")
    wt = leerie._run_worktrees(st.run_dir) / "falsifier-lane0"
    wt.mkdir(parents=True)
    return repo, wt, rev, leerie._clone_git_dir(wt)


def test_the_clone_git_dir_never_takes_the_trees_repository(
        leerie, clone_site, tmp_path):
    src, wt, rev, gd = clone_site
    # Another repository, at another commit, that the tree's `.git` names.
    other = tmp_path / "other"
    other.mkdir()
    _git(other, "init", "-q", "-b", "main")
    _git(other, "config", "user.email", "o@o")
    _git(other, "config", "user.name", "o")
    other_head = _commit(other, "evil.txt", "evil\n")
    other_index = _git(other, "ls-files")
    (wt / ".git").write_text(f"gitdir: {other / '.git'}\n")
    for f in ("app.py", "b.py"):
        (wt / f).write_text((src / f).read_text())

    assert leerie._make_clone_git_dir(src, wt, rev) is True
    at = ["git", "--git-dir", str(gd)]
    head = subprocess.run([*at, "rev-parse", "HEAD"], capture_output=True,
                          text=True, check=True).stdout.strip()
    listed = subprocess.run([*at, "ls-files"], capture_output=True,
                            text=True, check=True).stdout.split()
    assert head == rev
    assert listed == sorted(_git(src, "ls-tree", "-r", "--name-only",
                                 rev).split())
    assert (gd / "objects" / "info" / "alternates").read_text() == \
        f"{(src / '.git' / 'objects').resolve()}\n"
    # The repository the tree named is untouched.
    assert _git(other, "rev-parse", "HEAD") == other_head
    assert _git(other, "ls-files") == other_index
    assert (wt / ".git").read_text() == f"gitdir: {other / '.git'}\n"


def _failing_git(leerie, monkeypatch, verb: str, how: str) -> list[str]:
    real = subprocess.run
    hit: list[str] = []

    def run(argv, *a, **k):
        if argv[:1] == ["git"]:
            # Every git verb, in order: the refusal is the last one run.
            hit.append(next((w for w in ("init", "read-tree", "update-index")
                             if w in argv), "other"))
        if argv[:1] == ["git"] and verb in argv:
            if how == "timeout":
                raise subprocess.TimeoutExpired(argv, k.get("timeout") or 1)
            return subprocess.CompletedProcess(argv, 1, "", "refused")
        return real(argv, *a, **k)
    monkeypatch.setattr(leerie.subprocess, "run", run)
    return hit


@pytest.mark.parametrize("case", ["unknown_rev", "init_fails",
                                  "read_tree_times_out"])
def test_a_clone_git_dir_that_cannot_be_made_is_refused(
        leerie, clone_site, monkeypatch, case):
    src, wt, rev, _gd = clone_site
    if case == "unknown_rev":
        rev = "0" * 40
        hit = _failing_git(leerie, monkeypatch, "no-such-verb", "fail")
    elif case == "init_fails":
        hit = _failing_git(leerie, monkeypatch, "init", "fail")
    else:
        hit = _failing_git(leerie, monkeypatch, "read-tree", "timeout")
    assert leerie._make_clone_git_dir(src, wt, rev, refresh=False) is False
    # Refused at the step that failed: nothing after it ran.
    assert hit == {"unknown_rev": ["init", "read-tree"],
                   "init_fails": ["init"],
                   "read_tree_times_out": ["init", "read-tree"]}[case]


def test_a_refused_clone_git_dir_is_no_clone(leerie, clone_site,
                                             monkeypatch):
    """Through `_ref_less_clone`: the clone was made, but its leerie-owned
    git directory could not be, so the checkout and that directory are
    removed and the caller gets the reason (it falls back or fails)."""
    src, wt, rev, gd = clone_site
    wt.rmdir()
    real = leerie._make_clone_git_dir
    real_run = subprocess.run
    calls: list[str] = []

    def init_fails(s, w, r, **kw):
        calls.append(r)
        hit = _failing_git(leerie, monkeypatch, "init", "fail")
        try:
            return real(s, w, r, **kw)
        finally:
            monkeypatch.setattr(leerie.subprocess, "run", real_run)
            assert hit == ["init"]
    monkeypatch.setattr(leerie, "_make_clone_git_dir", init_fails)
    why = leerie._ref_less_clone(src, wt, rev)
    assert calls == [rev]
    assert why != ""
    assert not wt.exists() and not gd.exists()
