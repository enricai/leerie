"""Workspace epoch (DESIGN §6 *The workspace*): what it names, equality, its
stored form, and discard of stale verdicts. A rollback is a re-drive group's,
in its own repository (`_roll_back_round`, bound): no whole-change step
commits, so none rolls the workspace back.

Two real git repositories stand as the run's staging worktrees
(`<run>/worktrees.<alias>/staging`).
"""
from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.conftest import run_git_cwd_first_stdout

ALIASES = ("api", "web")


def _commit(tree, name):
    (Path(tree) / name).write_text(name)
    run_git_cwd_first_stdout(tree, "add", "-A")
    run_git_cwd_first_stdout(tree, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm",
         name)
    return run_git_cwd_first_stdout(tree, "rev-parse", "HEAD")


@pytest.fixture
def ws(leerie, tmp_path, monkeypatch):
    monkeypatch.setenv("LEERIE_REPO_ALIASES", ",".join(ALIASES))
    monkeypatch.setenv("LEERIE_REPO_ALIAS", ALIASES[0])
    st = SimpleNamespace(run_dir=tmp_path, run_id="r1")
    for a in ALIASES:
        t = leerie._staging_path(tmp_path, a)
        t.mkdir(parents=True)
        run_git_cwd_first_stdout(t, "init", "-q", "-b", "main")
        _commit(t, "base")
    return SimpleNamespace(st=st, leerie=leerie,
                           tree=lambda a: leerie._staging_path(tmp_path, a))


def test_epoch_now_names_every_repository(ws):
    now = ws.leerie._workspace_epoch_sync(ws.st)
    assert set(now) == set(ALIASES)
    assert now == asyncio.run(ws.leerie._workspace_epoch(ws.st))
    assert now["api"] == run_git_cwd_first_stdout(ws.tree("api"), "rev-parse", "HEAD")


def test_epoch_equality(ws):
    L = ws.leerie
    now = L._workspace_epoch_sync(ws.st)
    assert L._epoch_equal(now, dict(now))
    assert not L._epoch_equal({}, {})
    assert not L._epoch_equal(now, {"api": now["api"]})  # missing alias
    assert not L._epoch_equal(now, {**now, "web": "0" * 40})
    # A moved tip in one repository alone makes the epochs unequal.
    _commit(ws.tree("web"), "more")
    assert not L._epoch_equal(now, L._workspace_epoch_sync(ws.st))


def test_n1_stored_form_is_a_bare_sha(leerie, monkeypatch):
    monkeypatch.delenv("LEERIE_REPO_ALIASES", raising=False)
    monkeypatch.setenv("LEERIE_REPO_ALIAS", "solo")
    assert leerie._epoch_store({"solo": "abc"}) == "abc"
    assert leerie._epoch_load("abc") == {"solo": "abc"}
    assert leerie._epoch_equal("abc", {"solo": "abc"})
    # No repository stands for the workspace: the primary-SHA reader is gone.
    assert not hasattr(leerie, "epoch_primary_sha")


def test_a_recorded_epoch_is_unequal_once_any_repo_moves(ws):
    L = ws.leerie
    recorded = L._epoch_store(L._workspace_epoch_sync(ws.st))
    assert L._epoch_equal(recorded, L._workspace_epoch_sync(ws.st))
    _commit(ws.tree("web"), "moved")  # not the primary repository
    assert not L._epoch_equal(recorded, L._workspace_epoch_sync(ws.st))
    assert not L._epoch_equal(None, L._workspace_epoch_sync(ws.st))


def test_two_epochs_missing_the_same_repository_are_not_equal(ws):
    # `web`'s HEAD could not be read at either moment: both epochs leave it
    # out, and neither is the workspace (IMPLEMENTATION *Epoch conversion*).
    L = ws.leerie
    now = L._workspace_epoch_sync(ws.st)
    partial = {"api": now["api"]}
    assert not L._epoch_equal(partial, dict(partial))
    assert L._epoch_equal(now, dict(now))


def test_a_shipping_tree_set_missing_a_repository_could_not_be_read(ws):
    L = ws.leerie
    trees = {"api": "1" * 40, "web": "2" * 40}
    assert L._of_shipping(dict(trees), trees) is True
    assert L._of_shipping({"api": "1" * 40}, {"api": "1" * 40}) is None
    assert L._of_shipping({"api": "1" * 40}, trees) is False


