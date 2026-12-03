"""Plan checks compare paths as `(repo, path)` (DESIGN §6 *The workspace*):
the same relative path in two repositories is two different files."""
from __future__ import annotations

import pytest


@pytest.fixture
def workspace(monkeypatch, tmp_path):
    """Two repositories under one base; only `a` has `src/pkg/`."""
    monkeypatch.setenv("LEERIE_REPO_ALIASES", "a,b")
    (tmp_path / "a" / "src" / "pkg").mkdir(parents=True)
    (tmp_path / "b").mkdir()
    return tmp_path


def _sub(sid: str, repo: str, *files: str, **extra: object) -> dict:
    return {"id": sid, "repo": repo, "files_likely_touched": list(files),
            "success_criteria_seed": "check", "depends_on": [], **extra}


def _plans(*subtasks: dict) -> list[dict]:
    return [{"domain": "bug-fixing", "subtasks": list(subtasks)}]


def test_equal_paths_in_two_repos_are_not_shared(leerie, workspace):
    a = _sub("bugfix-001", "a", "src/pkg/f.py", provides=["t"])
    b = _sub("bugfix-002", "b", "src/pkg/f.py", provides=["t"])
    subtasks = {s["id"]: s for s in (a, b)}
    waves, pairs = leerie._serialize_planned_overlap(
        subtasks, [["bugfix-001", "bugfix-002"]], 3)
    assert (waves, pairs) == ([["bugfix-001", "bugfix-002"]], [])
    assert leerie._duplicate_provider_merge_collisions(_plans(a, b)) == []
    issues = leerie.check_planner_output(
        _plans(a, b)[0], workspace, "bug-fixing")
    assert not [i for i in issues if i.startswith("INTRA_DOMAIN_OVERLAP")]


def test_phantom_path_is_checked_in_the_subtasks_repo(leerie, workspace):
    a = _sub("bugfix-001", "a", "src/pkg/f.py")
    b = _sub("bugfix-002", "b", "src/pkg/f.py")
    issues = [i for i in leerie.check_planner_output(
        _plans(a, b)[0], workspace, "bug-fixing")
        if i.startswith("PHANTOM_PATH")]
    assert len(issues) == 1
    assert "bugfix-002" in issues[0] and "'b:src/pkg/f.py'" in issues[0]


@pytest.mark.parametrize("repo,phantom", [("a", False), ("b", True)])
def test_phantom_artifact_is_checked_in_the_named_repo(
        leerie, workspace, repo, phantom):
    plans = _plans(_sub("bugfix-001", "a", "x.py"),
                   _sub("bugfix-002", "a", "x.py"))
    output = {"collisions": [{
        "a_sid": "bugfix-001", "b_sid": "bugfix-002", "artifact": "pkg",
        "artifact_paths": [{"repo": repo, "path": "src/pkg"}],
        "resolution": "unresolvable", "reason": "r"}]}
    issues = leerie.check_overlap_judge_output(output, plans, workspace)
    assert any(i.startswith("PHANTOM_ARTIFACT") for i in issues) is phantom


def test_layer_gap_is_not_covered_by_another_repo(
        leerie, workspace, monkeypatch):
    logged: list[str] = []
    monkeypatch.setattr(leerie, "log", logged.append)
    leerie._warn_layer_gaps(_plans(
        _sub("bugfix-001", "a", "prisma/schema.prisma"),
        _sub("bugfix-002", "b", "prisma/seed.ts")))
    assert [m for m in logged if "LAYER_GAP: a:schema.prisma" in m]


def test_splitter_reads_the_subtasks_repo(leerie, workspace):
    """Only `b`'s copy of the dense file is over the span."""
    (workspace / "a" / "dense.py").write_text("x = 1\n")
    (workspace / "b" / "dense.py").write_text("x = 1\n" * 50)
    files = ("dense.py", "small.py")
    assert leerie._peel_oversized_file(
        _sub("bugfix-001", "a", *files), workspace, 10, 8) == []
    children = leerie._peel_oversized_file(
        _sub("bugfix-002", "b", *files), workspace, 10, 8)
    assert ["dense.py"] in [c["files_likely_touched"] for c in children]
