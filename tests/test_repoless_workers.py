"""At several repositories a worker that belongs to none, and a reader of a
multi-entry `repos` map, run with no repository bound (IMPLEMENTATION §0.5
*Stage 2: planning across repositories*)."""
from __future__ import annotations

import asyncio
import types

import pytest


@pytest.fixture
def two_repos(monkeypatch):
    monkeypatch.setenv("LEERIE_REPO_ALIASES", "alpha,beta")
    monkeypatch.delenv("LEERIE_REPO_ALIAS", raising=False)


@pytest.mark.parametrize("name,expected", [
    ("planning-cwd", True),
    ("payload-only", True),
    ("worktrees.alpha", False),
])
def test_the_runs_neutral_directories_belong_to_no_repository(
        leerie, two_repos, tmp_path, name, expected):
    assert leerie._is_repoless_cwd(tmp_path, tmp_path / name) is expected


def test_one_repository_has_no_repoless_cwd(leerie, monkeypatch, tmp_path):
    monkeypatch.setenv("LEERIE_REPO_ALIASES", "alpha")
    monkeypatch.setenv("LEERIE_REPO_ALIAS", "alpha")
    assert not leerie._is_repoless_cwd(tmp_path, tmp_path / "payload-only")


def test_the_intent_resolver_reads_from_the_neutral_cwd(
        leerie, two_repos, tmp_path):
    st = types.SimpleNamespace(data={}, run_dir=tmp_path)

    async def read():
        async with leerie._intent_reading(st) as got:
            return got

    cwd, base = asyncio.run(read())
    assert cwd == str(tmp_path / "planning-cwd")
    assert base is None


def test_a_multi_entry_map_answers_only_for_a_named_repository(
        leerie, two_repos):
    data = {"run_layout": leerie.WORKSPACE_RUN_LAYOUT,
            "repos": {"alpha": {"base_sha": "a" * 40},
                      "beta": {"base_sha": "b" * 40}}}
    assert leerie._recorded_repo_field(data, "base_sha") is None
    assert leerie._recorded_repo_field(data, "base_sha", "beta") == "b" * 40


def test_a_run_of_one_answers_with_the_entry_its_run_repo_names(leerie):
    data = {"run_layout": leerie.REPOS_MAP_LAYOUT, "run_repo": "repo.alpha",
            "repos": {"alpha": {"base_sha": "a" * 40}}}
    assert leerie._recorded_repo_field(data, "base_sha", "other") == "a" * 40
