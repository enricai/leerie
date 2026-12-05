"""A subtask names exactly one repository, and no plan operation makes it
span two (DESIGN §6 *The workspace*)."""
from __future__ import annotations

import asyncio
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
        {"children": [_sub("c-1", "svc-a"), _sub("c-2", "svc-b")]}, parent,
        roots={"svc-a": "/nonexistent/a", "svc-b": "/nonexistent/b"})
    assert len(issues) == 1 and issues[0].startswith("SPLIT_REPO_MISMATCH: c-1")


def test_cross_repo_merges_are_reported_and_refused(leerie, two_repos):
    merged = {"merged_subtasks": [{"into": "bugfix-001", "from": "bugfix-002"}]}
    assert any(i.startswith("CROSS_REPO_MERGE") for i in
               leerie.check_reconciler_output(merged, _plans(), roots={}))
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


class _SplitState:
    def __init__(self, run_dir):
        # The judgment cwd of a run of several repositories is beneath it.
        self.run_dir = run_dir
        self.data = {"worker_count": 0, "planning_worktree": "/nonexistent",
                     "repos": {a: {"root": f"/nonexistent/{a}"}
                               for a in ("svc-a", "svc-b")}}

    def save(self):
        pass

    def bump_workers(self, caps):
        self.data["worker_count"] += 1


@pytest.mark.parametrize("retry_repo,calls,leaf_ids", [
    ("svc-b", 2, ["c-1"]),
    ("svc-a", 3, ["bugfix-001"]),
])
def test_splitter_repo_mismatch_is_fed_back_then_refused(
        leerie, two_repos, monkeypatch, tmp_path, retry_repo, calls,
        leaf_ids):
    """The splitter first answers the wrong repo, then `retry_repo`."""
    prompts = []

    async def fake_claude_p(*args, schema_key, sid="", user_prompt="", **kw):
        if schema_key == "fit_judge":
            return {"score": 0.1 if sid.endswith("-d0") else 0.9}
        prompts.append(user_prompt)
        repo = "svc-a" if len(prompts) == 1 else retry_repo
        return {"children": [_sub("c-1", repo)]}

    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    parent = _sub("bugfix-001", "svc-b")
    leaves = asyncio.run(leerie._recursive_decompose(
        parent, 0, _SplitState(tmp_path), {**leerie.DEFAULT_CAPS,
                                   "judgment_check_rounds": 3},
        {}, {}, tmp_path))
    assert len(prompts) == calls
    assert "SPLIT_REPO_MISMATCH" in prompts[1]
    assert [leaf["id"] for leaf in leaves] == leaf_ids
    assert all(leaf["repo"] == "svc-b" for leaf in leaves)


def test_splitter_off_repo_child_is_fed_back_then_stops_the_run(
        leerie, two_repos, monkeypatch, tmp_path):
    prompts = []

    async def fake_claude_p(*args, schema_key, user_prompt="", **kw):
        if schema_key == "fit_judge":
            return {"score": 0.1}
        prompts.append(user_prompt)
        return {"children": [_sub("c-1", "svc-b",
                                  files_likely_touched=["../svc-a/x.py"])]}

    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    with pytest.raises(SystemExit):
        asyncio.run(leerie._recursive_decompose(
            _sub("bugfix-001", "svc-b"), 0, _SplitState(tmp_path),
            {**leerie.DEFAULT_CAPS, "judgment_check_rounds": 2},
            {}, {}, tmp_path))
    assert len(prompts) == 2
    assert "OFF_REPO_PATH" in prompts[1]


def _edge_plans(*subs, order=("svc-b", "svc-a")):
    return [{"domain": "bug-fixing", "subtasks": list(subs),
             "repo_merge_order": list(order)}]


def test_merge_order_is_checked_and_resolved(leerie, two_repos, tmp_path):
    plans = _edge_plans(
        _sub("bugfix-001", "svc-a"),
        _sub("bugfix-002", "svc-b", depends_on=["bugfix-001"]))
    schema = leerie._workspace_schema("planner", ("svc-a", "svc-b"))
    assert "repo_merge_order" in schema["required"]
    issues = leerie.check_planner_output(plans[0], tmp_path, "bug-fixing")
    assert any(i.startswith("MERGE_ORDER_INVALID") for i in issues)
    subtasks, waves = leerie._schedule(plans)
    assert waves == [["bugfix-001"], ["bugfix-002"]]
    preds = leerie._build_predecessor_graph(subtasks)[0]
    assert leerie._resolve_repo_merge_order(
        plans, subtasks, preds, ("svc-a", "svc-b")) == ["svc-a", "svc-b"]


def test_repo_cycle_dies_with_acyclic_subtasks(leerie, two_repos):
    plans = _edge_plans(
        _sub("bugfix-001", "svc-a"),
        _sub("bugfix-002", "svc-b", depends_on=["bugfix-001"]),
        _sub("bugfix-003", "svc-a", depends_on=["bugfix-002"]))
    subtasks, _ = leerie._schedule(plans)
    preds = leerie._build_predecessor_graph(subtasks)[0]
    with pytest.raises(SystemExit):
        leerie._resolve_repo_merge_order(
            plans, subtasks, preds, ("svc-a", "svc-b"))


def test_declared_order_breaks_ties_between_independent_repos(
        leerie, two_repos):
    plans = _edge_plans(
        _sub("bugfix-001", "svc-a"), _sub("bugfix-002", "svc-b"))
    subtasks, _ = leerie._schedule(plans)
    preds = leerie._build_predecessor_graph(subtasks)[0]
    assert leerie._resolve_repo_merge_order(
        plans, subtasks, preds, ("svc-a", "svc-b")) == ["svc-b", "svc-a"]


def test_one_repository_orders_itself(leerie):
    assert leerie._resolve_repo_merge_order([], {}, {}, ("app",)) == ["app"]
