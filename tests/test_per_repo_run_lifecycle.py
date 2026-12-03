"""Run-repository lifecycle and user-checkout guards over several
repositories (DESIGN §6 *The workspace*, *Per-repo state*, I4).
"""
from __future__ import annotations

import asyncio
import os
import subprocess
from pathlib import Path

import pytest

ALIASES = ("svc-a", "svc-b")


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(cwd), *args], check=True,
                   capture_output=True)


@pytest.fixture
def two_repos(monkeypatch):
    monkeypatch.setenv("LEERIE_REPO_ALIASES", ",".join(ALIASES))
    monkeypatch.delenv("LEERIE_REPO_ALIAS", raising=False)


@pytest.fixture
def state(leerie, tmp_path, monkeypatch, two_repos):
    monkeypatch.setattr(leerie, "_CURRENT_RUN_ID", None, raising=False)
    work = tmp_path / "work"
    for alias in ALIASES:
        repo = work / alias
        repo.mkdir(parents=True)
        _git(repo, "init", "-q", "-b", "main")
        (repo / "f.txt").write_text(f"{alias}\n")
        _git(repo, "add", "f.txt")
        _git(repo, "commit", "-q", "-m", "init")
    st = leerie.State(tmp_path / "state", "r1", repo_root=work)
    st.run_dir.mkdir(parents=True, exist_ok=True)
    st.data = {"repos": {a: {"root": str(work / a), "base_sha": ""}
                         for a in ALIASES}}
    yield st
    st.release_lock()


def test_each_repository_gets_its_own_run_repository(leerie, state):
    for alias in ALIASES:
        with leerie._bound_repo(alias):
            asyncio.run(leerie._ensure_run_repo_or_die(state))
    for alias in ALIASES:
        assert (state.run_dir / f"repo.{alias}" / "HEAD").is_file()
        assert (state.run_dir / f"repo-settings.{alias}" / "config").is_file()
        assert state.data["repos"][alias]["run_repo"] == f"repo.{alias}"
    assert "run_repo" not in state.data


def test_scratch_release_covers_every_repository(leerie, state):
    scratch = []
    for alias in ALIASES:
        for d in (leerie._run_worktrees(state.run_dir, alias)
                  / leerie.STORES_HOME_NAME,
                  leerie._run_clone_gits(state.run_dir, alias)):
            d.mkdir(parents=True)
            scratch.append(d)
    assert leerie._run_dir_aliases(state.run_dir) == list(ALIASES)
    assert leerie._release_run_dir(state.run_dir)
    assert not any(d.exists() for d in scratch)


def test_the_sentinel_reports_a_change_in_any_repository(leerie, state):
    for alias in ALIASES:
        with leerie._bound_repo(alias):
            state.data["repos"][alias]["repo_state_before_planning"] = (
                asyncio.run(leerie._snapshot_repo_state(str(state.repo_root))))
    (state.config_root / "svc-b" / "new.txt").write_text("x\n")
    asyncio.run(leerie._assert_repo_unchanged(state, "phase 1"))
    assert state.data["repos"]["svc-b"]["repo_change_warned"]
    assert not state.data["repos"]["svc-a"].get("repo_change_warned")


def test_every_user_checkout_is_denied(leerie, state):
    roots = leerie._user_checkouts(state)
    assert roots == [str(state.config_root / a) for a in ALIASES]
    for root in roots:
        assert f"Edit(/{root}/**)" in leerie._repo_write_denials(
            root, state.run_dir)


def test_unsettled_entries_are_each_repositorys(leerie, state):
    for alias in ALIASES:
        with leerie._bound_repo(alias):
            leerie._unsettle(state, "merge:feat-001", f"sha-{alias}")
    assert "unsettled" not in state.data
    for alias in ALIASES:
        assert state.data["repos"][alias]["unsettled"] == {
            "merge:feat-001": f"sha-{alias}"}
    with leerie._bound_repo("svc-a"):
        leerie._settle(state, "merge:feat-001")
    assert "unsettled" not in state.data["repos"]["svc-a"]
    assert state.data["repos"]["svc-b"]["unsettled"]
    leerie._settle_wave_entries(state)
    assert "unsettled" not in state.data["repos"]["svc-b"]


def test_one_repository_keeps_the_flat_keys_and_names(leerie, tmp_path):
    assert "," not in os.environ["LEERIE_REPO_ALIASES"]
    data: dict = {}
    assert leerie._repo_record(data) is data
    assert leerie._run_repo_settings(tmp_path) == tmp_path / "repo-settings"
