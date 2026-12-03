"""Paths are shown as `alias:rel/path` in a run of several repositories and
bare with one; the structured fields stay unlabelled (DESIGN §6 *The
workspace*)."""
from __future__ import annotations

import json

import pytest


@pytest.fixture
def two_repos(monkeypatch):
    monkeypatch.setenv("LEERIE_REPO_ALIASES", "api,web")


@pytest.fixture
def one_repo(monkeypatch):
    monkeypatch.setenv("LEERIE_REPO_ALIASES", "api")
    monkeypatch.setenv("LEERIE_REPO_ALIAS", "api")


def _state():
    return {
        "plan_snapshot": {"subtasks": {"feat-001": {"repo": "web"}}},
        "risk_register": {"feat-001": [{
            "gap": "unverified_external", "resource": "a live service",
            "detail": "d", "where_paths": ["src/a.ts"]}]},
        "coverage_redrive": {"feat-001": {
            "final": "untested", "uncovered": {"src/b.ts": [3]}}},
    }


def test_helper_labels_only_relative_paths(leerie, two_repos):
    assert leerie._shown_path("src/a.ts", "web") == "web:src/a.ts"
    assert leerie._shown_path("/inspect/x", "web") == "/inspect/x"
    assert leerie._shown_path("src/a.ts", None) == "src/a.ts"


def test_one_repository_shows_bare_paths(leerie, one_repo):
    assert leerie._shown_path("src/a.ts", "api") == "src/a.ts"
    section = leerie._format_pr_end_state_section(_state())
    assert "`src/a.ts`" in section and "api:" not in section


def test_pr_section_labels_by_the_subtasks_repo(leerie, two_repos):
    section = leerie._format_pr_end_state_section(_state())
    assert "`web:src/a.ts`" in section
    assert "`web:src/b.ts`" in section


def test_owned_region_prompt_is_labelled(leerie, two_repos, tmp_path):
    (tmp_path / "subtasks").mkdir()
    (tmp_path / "subtasks" / "feat-001.json").write_text(json.dumps(
        {"repo": "web", "owned_region": {"file": "src/a.ts"}}))
    assert "web:src/a.ts" in leerie._format_owned_region_section(
        tmp_path, "feat-001")


def test_split_child_prose_is_labelled_and_fields_are_not(leerie, two_repos):
    parent = {"id": "feat-001", "repo": "web", "success_criteria_seed": "s",
              "intent": "i", "title": "t"}
    child = leerie._subfile_child(parent, "src/a.ts", (1, 5), [], "c-r1",
                                  "c", 0, 2, "c-r1", True)
    assert "web:src/a.ts" in child["success_criteria_seed"]
    assert child["files_likely_touched"] == ["src/a.ts"]
    assert child["owned_region"]["file"] == "src/a.ts"


def _plans(repo_b):
    def sub(sid, repo):
        return {"id": sid, "repo": repo, "provides": ["cap"],
                "files_likely_touched": ["src/a.test.ts"]}
    return [{"domain": "testing", "subtasks": [sub("test-001", "web")]},
            {"domain": "bug-fixing", "subtasks": [sub("bugfix-001", repo_b)]}]


def test_overlap_warnings_are_labelled(leerie, two_repos):
    plans = _plans("web")
    [own] = leerie.check_test_ownership_overlap(plans)
    assert "web:src/a.test.ts" in own
    [dup] = leerie.check_duplicate_providers(plans)
    assert "web:src/a.test.ts" in dup


def test_one_path_in_two_repositories_is_two_files(leerie, two_repos):
    plans = _plans("api")
    assert leerie.check_test_ownership_overlap(plans) == []
    [dup] = leerie.check_duplicate_providers(plans)
    assert dup.startswith("DUPLICATE_PROVIDER_NO_OVERLAP:")
