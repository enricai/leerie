"""A workspace of one repository behaves as stage 1 did, after planning and
execution learned several (DESIGN §6 *The workspace*; IMPLEMENTATION §0.5
*Stage 2: planning across repositories*).

Every expectation is spelled out as a literal rather than rebuilt from the
helper under test, so a change to a path, a branch name or a displayed path
at one repository fails here whatever the two-repository code does. The
run's sibling directory names are also pinned by tests/test_run_layout.py.
"""
from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path

import pytest

from tests.conftest import fake_claude_on_path
from tests.conftest import run_git_at as _git
from tests.test_resume_planning_reentry import _args, _caps

pytestmark = pytest.mark.real_planning_worktree

ALIAS = "solo"
RUN_ID = "abcdef0123456789"
SID = "feat-001"
RUN_BRANCH = "leerie/runs/abcdef0123456789"
SUBTASK_BRANCH = "leerie/subtasks/abcdef0123456789/feat-001"
SUBTASK_TREE = "abcdef012345-feat-001"
RUN_BRANCH_REF = "refs/heads/leerie/runs/abcdef0123456789"
SUBTASK_BRANCH_REF = "refs/heads/leerie/subtasks/abcdef0123456789/feat-001"


@pytest.fixture()
def one_repo(leerie, tmp_path, monkeypatch):
    """The user's one repository, under the workspace contract the launcher
    gives a run of one."""
    repo = tmp_path / ALIAS
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@x")
    _git(repo, "config", "user.name", "t")
    (repo / "app.py").write_text("x = 1\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    monkeypatch.setenv("LEERIE_REPO_ALIASES", ALIAS)
    monkeypatch.setenv("LEERIE_REPO_ALIAS", ALIAS)
    monkeypatch.setenv("LEERIE_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.chdir(repo)
    fake_claude_on_path(tmp_path, monkeypatch)
    monkeypatch.setattr(leerie, "_CURRENT_RUN_ID", None, raising=False)
    return repo


class _ReachedContainmentGate(Exception):
    pass


def _fresh_run(leerie, monkeypatch, repo: Path, state_root: Path):
    """The state a fresh run seeds, made by the real `_run_phases` and
    stopped at the containment gate, before any worker."""
    st = leerie.State(state_root, RUN_ID, repo_root=repo)

    def gate(*_a, **_k):
        raise _ReachedContainmentGate()
    monkeypatch.setattr(leerie, "_enforce_and_record_cgroup_containment",
                        gate)
    with pytest.raises(_ReachedContainmentGate):
        asyncio.run(leerie._run_phases(
            _args(resume=False, task="a trivial task"), _caps(leerie),
            st.leerie_root, st, "both", "quiet", {}, {}))
    return st


def test_run_directory_paths_are_the_alias_siblings(leerie, one_repo,
                                                    tmp_path):
    run = tmp_path / "run"
    assert leerie._run_repo_path(run) == run / "repo.solo"
    assert leerie._run_worktrees(run) == run / "worktrees.solo"
    assert leerie._run_tree_repos(run) == run / "tree-repos.solo"
    assert leerie._run_clone_gits(run) == run / "clone-gits.solo"
    assert leerie._staging_path(run) == run / "worktrees.solo" / "staging"
    # A run of one keeps its run-directory entries unsuffixed.
    assert leerie._run_repo_settings(run) == run / "repo-settings"


def test_branch_names_are_the_stage_1_forms(leerie, one_repo):
    assert leerie._compute_run_branch(RUN_ID) == RUN_BRANCH
    assert leerie._compute_subtask_branch(RUN_ID, SID) == SUBTASK_BRANCH


def test_setup_run_and_new_worktree_make_those_paths_and_branches(
        leerie, one_repo, tmp_path, monkeypatch):
    state_root = tmp_path / "state"
    st = _fresh_run(leerie, monkeypatch, one_repo, state_root)
    assert list(st.data["repos"]) == [ALIAS]
    assert st.data["repos"][ALIAS]["root"] == str(one_repo)
    st.repo_set("working_branch", "main")
    run = state_root / "runs" / RUN_ID

    asyncio.run(leerie._ensure_run_repo_or_die(st))
    setup = asyncio.run(leerie._run_script("setup-run.sh", RUN_ID, "main",
                                           st=st))
    assert setup.returncode == 0, setup.stderr
    made = asyncio.run(leerie._run_script("new-worktree.sh", SID, RUN_ID,
                                          st=st))
    assert made.returncode == 0, made.stderr

    run_repo = run / "repo.solo"
    staging = run / "worktrees.solo" / "staging"
    subtask = run / "worktrees.solo" / SUBTASK_TREE
    assert Path(made.stdout.strip()).resolve() == subtask.resolve()
    assert leerie._subtask_worktree_path(run, SID) == subtask
    assert _git(staging, "symbolic-ref", "HEAD") == RUN_BRANCH_REF
    assert _git(subtask, "symbolic-ref", "HEAD") == SUBTASK_BRANCH_REF
    assert sorted(_git(run_repo, "for-each-ref", "--format=%(refname)",
                       "refs/heads/leerie").splitlines()) \
        == [RUN_BRANCH_REF, SUBTASK_BRANCH_REF]
    for name, tree in (("staging", staging), (SUBTASK_TREE, subtask)):
        common = _git(tree, "rev-parse", "--path-format=absolute",
                      "--git-common-dir")
        assert Path(common).resolve() \
            == (run / "tree-repos.solo" / name).resolve()
    # One alias, one set of siblings, none under a bare or a second name.
    siblings = {p.name for p in run.iterdir()
                if p.name.split(".")[0] in
                ("repo", "worktrees", "tree-repos", "clone-gits")}
    assert {"repo.solo", "tree-repos.solo", "worktrees.solo"} <= siblings
    assert siblings <= {"repo.solo", "tree-repos.solo", "worktrees.solo",
                        "clone-gits.solo"}
    assert (run / "working-branch").read_text() == "main\n"
    # The user's checkout gains no branch of the run's.
    assert subprocess.run(
        ["git", "-C", str(one_repo), "for-each-ref",
         "--format=%(refname)", "refs/heads"],
        check=True, capture_output=True, text=True).stdout.split() \
        == ["refs/heads/main"]
    # Nothing on the way added a second entry, in memory or on disk.
    st.save()
    on_disk = json.loads((run / "state.json").read_text())
    assert list(on_disk["repos"]) == [ALIAS]
    assert list(st.data["repos"]) == [ALIAS]


def test_the_only_repository_a_run_of_one_can_name_is_its_alias(leerie,
                                                                one_repo):
    """At one repository there is no `repo` field to choose: every worker is
    sent the unrewritten schema, and the aliases the enum of a larger
    workspace is built from are this one."""
    assert leerie._repo_aliases() == (ALIAS,)
    assert leerie._multi_repo() is False
    for key in leerie.REPO_SCOPED_FIELDS:
        assert leerie._workspace_schema(key, leerie._repo_aliases()) \
            is leerie.SCHEMAS[key]
    planner = leerie._workspace_schema("planner", leerie._repo_aliases())
    assert "repo" not in planner["properties"]["subtasks"]["items"][
        "properties"]
    assert "repo_merge_order" not in planner["properties"]
    assert leerie._subtask_repo({"id": SID}) == ALIAS
    with pytest.raises(SystemExit):
        with leerie._bound_repo("other"):
            pass


def test_displayed_paths_carry_no_alias_prefix(leerie, one_repo, tmp_path):
    assert leerie._shown_path("src/a.ts", ALIAS) == "src/a.ts"
    assert leerie._shown_paths(["src/a.ts"], ALIAS) == ["src/a.ts"]
    assert leerie._repo_path_label(ALIAS, "src/a.ts") == "src/a.ts"

    (tmp_path / "subtasks").mkdir()
    (tmp_path / "subtasks" / f"{SID}.json").write_text(json.dumps(
        {"id": SID, "owned_region": {"file": "src/a.ts"}}))
    region = leerie._format_owned_region_section(tmp_path, SID)
    assert "of src/a.ts " in region
    assert "solo:" not in region

    section = leerie._format_pr_end_state_section({
        "plan_snapshot": {"subtasks": {SID: {}}},
        "risk_register": {SID: [{
            "gap": "unverified_external", "resource": "a live service",
            "detail": "d", "where_paths": ["src/a.ts"]}]}})
    assert "`src/a.ts`" in section
    assert "solo:" not in section


def test_a_merge_order_of_one_needs_no_extra_step(leerie, one_repo,
                                                  tmp_path):
    """The planner is neither asked for `repo_merge_order` nor faulted for
    leaving it out, and the resolved order is the one alias."""
    subtasks = {
        "feat-001": {"id": "feat-001", "depends_on": [],
                     "success_criteria_seed": "done"},
        "feat-002": {"id": "feat-002", "depends_on": ["feat-001"],
                     "success_criteria_seed": "done"}}
    plan = {"domain": "feature-implementation",
            "subtasks": list(subtasks.values())}
    issues = leerie.check_planner_output(plan, one_repo,
                                         "feature-implementation")
    assert not [i for i in issues if i.startswith("MERGE_ORDER_INVALID")]
    preds = leerie._build_predecessor_graph(subtasks, quiet=True)[0]
    assert leerie._resolve_repo_merge_order(
        [plan], subtasks, preds, leerie._repo_aliases()) == [ALIAS]
