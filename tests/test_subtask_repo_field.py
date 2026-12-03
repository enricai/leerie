"""A subtask names exactly one repository, and no plan operation makes it
span two (DESIGN §6 *The workspace*)."""
from __future__ import annotations

import copy

import pytest

_SITES = (("planner", "subtasks"), ("reconciler", "added_subtasks"),
          ("splitter", "children"))


@pytest.fixture
def two_repos(monkeypatch):
    monkeypatch.setenv("LEERIE_REPO_ALIASES", "svc-a,svc-b")


def _sub(sid, repo, **extra):
    return {"id": sid, "repo": repo, "title": sid, "intent": sid,
            "success_criteria_seed": "done", "files_likely_touched": ["x.py"],
            "depends_on": [], "requires": [], "provides": [], **extra}


def _plans():
    return [{"domain": "bug-fixing", "subtasks": [
        _sub("bugfix-001", "svc-a", provides=["t"]),
        _sub("bugfix-002", "svc-b", provides=["t"])]}]


@pytest.mark.parametrize("key,field", _SITES)
def test_schema_requires_repo_enum(leerie, key, field):
    before = copy.deepcopy(leerie.SCHEMAS[key])
    schema = leerie._workspace_schema(key, ("svc-a", "svc-b"))
    item = schema["properties"][field]["items"]
    assert item["properties"]["repo"] == {
        "type": "string", "enum": ["svc-a", "svc-b"]}
    assert "repo" in item["required"]
    assert leerie.SCHEMAS[key] == before
    assert leerie._workspace_schema(key, ("app",)) is leerie.SCHEMAS[key]


def test_split_children_keep_repo(leerie, two_repos):
    parent = _sub("bugfix-001", "svc-b")
    migration = leerie._migration_child(parent, ["x.py"], "bugfix-001-1",
                                        "t", "c")
    region = leerie._subfile_child(parent, "x.py", (1, 5), [], "bugfix-001-r1",
                                   "bugfix-001", 0, 2, "bugfix-001-r1", True)
    assert migration["repo"] == region["repo"] == "svc-b"


def test_splitter_child_in_another_repo_is_an_issue(leerie, two_repos):
    parent = _sub("bugfix-001", "svc-b")
    issues = leerie.check_splitter_output(
        {"children": [_sub("c-1", "svc-a"), _sub("c-2", "svc-b")]}, parent)
    assert len(issues) == 1 and issues[0].startswith("SPLIT_REPO_MISMATCH: c-1")


def test_cross_repo_merges_are_reported_and_refused(leerie, two_repos):
    merged = {"merged_subtasks": [{"into": "bugfix-001", "from": "bugfix-002"}]}
    assert any(i.startswith("CROSS_REPO_MERGE") for i in
               leerie.check_reconciler_output(merged, _plans()))
    with pytest.raises(SystemExit):
        leerie._apply_reconciler_output(_plans(), merged)
    for resolution in ("merge", "drop_a", "drop_b"):
        out = {"collisions": [{"a_sid": "bugfix-001", "b_sid": "bugfix-002",
                               "resolution": resolution}]}
        assert any(i.startswith("CROSS_REPO_MERGE") for i in
                   leerie.check_overlap_judge_output(out, _plans(), None))
    for apply in (
            lambda p: leerie._apply_overlap_merge(
                p, "bugfix-001", "bugfix-002", "a", "m"),
            lambda p: leerie._apply_overlap_drop(p, "bugfix-001", "bugfix-002"),
            lambda p: leerie._apply_multidrop(p, "bugfix-001", ["bugfix-002"])):
        with pytest.raises(SystemExit):
            apply(_plans())
    assert leerie._duplicate_provider_merge_collisions(_plans()) == []


def test_synthesised_subtask_takes_the_one_repo_or_declines(leerie, two_repos):
    prescribed = {"is_prescribed": True, "commands": ["make check"]}
    assert leerie._repair_prescribed_commands(_plans(), prescribed) is None
    plans = _plans()
    del plans[0]["subtasks"][0]
    sid = leerie._repair_prescribed_commands(plans, prescribed)
    assert plans[0]["subtasks"][-1]["id"] == sid
    assert plans[0]["subtasks"][-1]["repo"] == "svc-b"
