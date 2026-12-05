"""The planner's `repo_merge_order` is checked against the cross-repository
dependency graph, and a cross-repository `depends_on` is a pure ordering edge
(DESIGN §6 *The workspace*)."""
from __future__ import annotations

import pytest

_ALIASES = ("api", "web", "docs")


@pytest.fixture
def repos(monkeypatch):
    monkeypatch.setenv("LEERIE_REPO_ALIASES", ",".join(_ALIASES))


def _sub(sid, repo, **extra):
    return {"id": sid, "repo": repo, "title": sid, "intent": sid,
            "success_criteria_seed": "done",
            "files_likely_touched": [f"{sid}.py"],
            "depends_on": [], "requires": [], "provides": [], **extra}


def _plan(*subs, order=_ALIASES):
    return {"domain": "bug-fixing", "subtasks": list(subs),
            "repo_merge_order": list(order)}


def _chain():
    """web consumes api by `depends_on`; docs consumes web by capability."""
    return (
        _sub("bugfix-001", "api"),
        _sub("bugfix-002", "web", depends_on=["bugfix-001"],
             provides=["client"]),
        _sub("bugfix-003", "docs",
             requires=[{"tag": "client", "extent": "in_plan"}]))


def _order_issues(leerie, plan):
    return leerie._check_merge_order(plan, plan["subtasks"], _ALIASES)


def _resolve(leerie, plans, aliases=_ALIASES):
    subtasks, _ = leerie._schedule(plans)
    preds = leerie._build_predecessor_graph(subtasks)[0]
    return leerie._resolve_repo_merge_order(plans, subtasks, preds, aliases)


def test_schema_carries_merge_order_as_a_list_of_aliases(leerie):
    schema = leerie._workspace_schema("planner", _ALIASES)
    assert schema["properties"]["repo_merge_order"] == {
        "type": "array",
        "items": {"type": "string", "enum": list(_ALIASES)},
        "minItems": 3, "maxItems": 3}
    assert "repo_merge_order" in schema["required"]


def test_provider_first_order_is_accepted(leerie, repos, tmp_path):
    plan = _plan(*_chain())
    assert _order_issues(leerie, plan) == []
    assert not any(
        i.startswith("MERGE_ORDER_INVALID") for i in
        leerie.check_planner_output(plan, tmp_path, "bug-fixing"))
    assert _resolve(leerie, [plan]) == ["api", "web", "docs"]


@pytest.mark.parametrize("order,inverted", [
    # directly, over a `depends_on` edge
    (("web", "api", "docs"), [("web", "api")]),
    # directly, over a `requires`/`provides` edge
    (("api", "docs", "web"), [("docs", "web")]),
    # transitively: docs reaches api only through web
    (("docs", "api", "web"), [("docs", "web")]),
    (("docs", "web", "api"), [("docs", "web"), ("web", "api")]),
])
def test_consumer_before_provider_is_rejected(
        leerie, repos, tmp_path, order, inverted):
    plan = _plan(*_chain(), order=order)
    issues = leerie.check_planner_output(plan, tmp_path, "bug-fixing")
    found = [i for i in issues if i.startswith("MERGE_ORDER_INVALID")]
    assert len(found) == len(inverted)
    for consumer, provider in inverted:
        assert any(f"places {consumer!r} before {provider!r}" in i
                   for i in found)


@pytest.mark.parametrize("order", [
    ("api", "web"), ("api", "web", "web"), ()])
def test_order_must_list_every_repository_once(leerie, repos, order):
    issues = _order_issues(leerie, _plan(_sub("bugfix-001", "api"),
                                         order=order))
    assert len(issues) == 1 and "exactly once" in issues[0]


def test_dependency_wins_over_a_declared_consumer_first_order(leerie, repos):
    plan = _plan(*_chain(), order=("docs", "web", "api"))
    assert _resolve(leerie, [plan]) == ["api", "web", "docs"]


def test_repo_cycle_dies_although_the_subtask_graph_is_acyclic(
        leerie, repos, capsys):
    plan = _plan(
        _sub("bugfix-001", "web"),
        _sub("bugfix-002", "api", depends_on=["bugfix-001"]),
        _sub("bugfix-003", "api"),
        _sub("bugfix-004", "web", depends_on=["bugfix-003"]),
        # only consumes the cycle, so it is not named as part of it
        _sub("bugfix-005", "docs", depends_on=["bugfix-002"]))
    subtasks, waves = leerie._schedule([plan])
    assert waves == [["bugfix-001", "bugfix-003"],
                     ["bugfix-002", "bugfix-004"], ["bugfix-005"]]
    preds = leerie._build_predecessor_graph(subtasks)[0]
    capsys.readouterr()
    with pytest.raises(SystemExit):
        leerie._resolve_repo_merge_order([plan], subtasks, preds, _ALIASES)
    err = capsys.readouterr().err
    assert "dependency cycle between repositories api, web:" in err
    assert "bugfix-001 (web) -> bugfix-002 (api)" in err
    assert "bugfix-003 (api) -> bugfix-004 (web)" in err
    assert "bugfix-005" not in err


def test_intra_repo_depends_on_imposes_no_repo_order(leerie, repos):
    plan = _plan(
        _sub("bugfix-001", "api"),
        _sub("bugfix-002", "api", depends_on=["bugfix-001"]),
        _sub("bugfix-003", "web"),
        _sub("bugfix-004", "docs"),
        order=("docs", "web", "api"))
    subtasks, _ = leerie._schedule([plan])
    preds = leerie._build_predecessor_graph(subtasks)[0]
    assert leerie._repo_dependency_graph(subtasks, preds) == {
        a: set() for a in _ALIASES}
    assert _order_issues(leerie, plan) == []
    assert leerie._resolve_repo_merge_order(
        [plan], subtasks, preds, _ALIASES) == ["docs", "web", "api"]


def test_cross_repo_dependent_is_scheduled_in_a_later_wave(leerie, repos):
    plans = [
        _plan(_sub("bugfix-001", "api"), _sub("bugfix-002", "docs")),
        {"domain": "testing", "repo_merge_order": list(_ALIASES),
         "subtasks": [_sub("test-001", "web", depends_on=["bugfix-001"])]}]
    subtasks, waves = leerie._schedule(plans)
    assert waves == [["bugfix-001", "bugfix-002"], ["test-001"]]
    # ordering only: neither end of the edge changes repository or files
    assert subtasks["test-001"]["repo"] == "web"
    assert subtasks["test-001"]["files_likely_touched"] == ["test-001.py"]
    assert subtasks["bugfix-001"]["repo"] == "api"


def test_one_repository_needs_no_ordering_constraint(
        leerie, monkeypatch, tmp_path):
    monkeypatch.setenv("LEERIE_REPO_ALIAS", "app")
    monkeypatch.setenv("LEERIE_REPO_ALIASES", "app")
    schema = leerie._workspace_schema("planner", ("app",))
    assert "repo_merge_order" not in schema["properties"]
    assert "repo_merge_order" not in schema["required"]
    first = _sub("bugfix-001", "app")
    second = _sub("bugfix-002", "app", depends_on=["bugfix-001"])
    del first["repo"], second["repo"]
    plan = {"domain": "bug-fixing", "subtasks": [first, second]}
    assert not any(
        i.startswith("MERGE_ORDER_INVALID") for i in
        leerie.check_planner_output(plan, tmp_path, "bug-fixing"))
    assert _resolve(leerie, [plan], ("app",)) == ["app"]
