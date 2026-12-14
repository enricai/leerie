"""Every point that enforces the off-repo check fires (DESIGN §6 *The
workspace*, *Every path that crosses a worker boundary names its repo*).

A path a worker hands back outside the repository it belongs to is a gating
`OFF_REPO_PATH` issue: the producing worker's check loop sends it back, and
one still there when the rounds are spent stops the run — the subtask is
never dropped, since its work would vanish from the plan. The rule is
enforced at many points: the path test itself, each worker's mechanical
check, each worker loop's stop once its rounds are spent, the planner-sample
ranking, and the merged plan's stop before scheduling (on a resume too).
A mutation that silences any one of them leaves the others standing, so each
point gets its own row here, driven through the real code that holds it.

One row per enforcement point; the row's driver executes the point and
asserts it reported or stopped.
"""
from __future__ import annotations

import ast
import asyncio
import types
from collections.abc import Callable
from pathlib import Path

import pytest

from tests import test_resume_planning_reentry as reentry


# ---------------------------------------------------------------------------
# shared shapes
# ---------------------------------------------------------------------------

def _workspace(tmp_path: Path,
               monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """Two repositories, svc-a and svc-b, side by side."""
    monkeypatch.setenv("LEERIE_REPO_ALIASES", "svc-a,svc-b")
    roots = {}
    for alias in ("svc-a", "svc-b"):
        (tmp_path / alias / "src").mkdir(parents=True)
        roots[alias] = str(tmp_path / alias)
    return roots


def _sub(sid: str, path: str, repo: str = "svc-a", **extra) -> dict:
    return {"id": sid, "repo": repo, "title": sid, "intent": sid,
            "success_criteria_seed": "done", "size": "small",
            "files_likely_touched": [path], "depends_on": [],
            "requires": [], "provides": [], **extra}


# A peer repository's file, written relative to svc-a: the escape every
# multi-repository row hands the point under test.
PEER = "../svc-b/src/x.py"


def _off_repo(issues: list[str]) -> list[str]:
    return [i for i in issues if i.startswith("OFF_REPO_PATH:")]


def _phase_state(leerie, tmp_path: Path):
    """A one-repository run state, as phase_plan/phase_reconcile read it."""
    st = leerie.State(tmp_path / ".leerie", "run-offrepo")
    st.run_dir.mkdir(parents=True, exist_ok=True)
    st.data = {"task": "t", "worker_count": 0,
               "categories": ["feature-implementation"],
               "answers": {"source_of_truth": "codebase"},
               "skip_repo_map": True, "skip_coverage_check": True}
    st.save()
    return st


def _models(leerie) -> tuple[dict, dict]:
    return ({k: leerie.MODEL_DEFAULT for k in leerie.WORKER_TYPES},
            {k: None for k in leerie.WORKER_TYPES})


# ---------------------------------------------------------------------------
# drivers: one per enforcement point
# ---------------------------------------------------------------------------

def drive_off_repo_paths(leerie, tmp_path, monkeypatch, capsys) -> None:
    roots = _workspace(tmp_path, monkeypatch)
    assert leerie._off_repo_paths(
        "svc-a", ["src/a.py", PEER], roots, []) == [PEER]


def drive_off_repo_issues(leerie, tmp_path, monkeypatch, capsys) -> None:
    roots = _workspace(tmp_path, monkeypatch)
    issues = leerie._off_repo_issues([_sub("feat-001", PEER)], roots, [])
    assert len(issues) == 1 and issues[0].startswith(
        "OFF_REPO_PATH: feat-001"), issues


def drive_die_on_off_repo(leerie, tmp_path, monkeypatch, capsys) -> None:
    with pytest.raises(SystemExit):
        leerie._die_on_off_repo(["OFF_REPO_PATH: feat-001 — x"], "here")


def drive_check_splitter_output(leerie, tmp_path, monkeypatch, capsys) -> None:
    roots = _workspace(tmp_path, monkeypatch)
    issues = leerie.check_splitter_output(
        {"children": [_sub("feat-002", PEER)]}, _sub("feat-001", "src/a.py"),
        roots=roots)
    assert len(_off_repo(issues)) == 1, issues


def drive_check_planner_output(leerie, tmp_path, monkeypatch, capsys) -> None:
    roots = _workspace(tmp_path, monkeypatch)
    issues = leerie.check_planner_output(
        {"subtasks": [_sub("feat-001", PEER)]}, Path(roots["svc-a"]),
        "new-features", roots, [])
    assert len(_off_repo(issues)) == 1, issues


def drive_check_reconciler_output(leerie, tmp_path, monkeypatch,
                                  capsys) -> None:
    roots = _workspace(tmp_path, monkeypatch)
    issues = leerie.check_reconciler_output(
        {"added_subtasks": [_sub("feat-001", PEER)]}, [], roots=roots,
        inspect_dirs=[])
    assert len(_off_repo(issues)) == 1, issues


def drive_repo_path_issues(leerie, tmp_path, monkeypatch, capsys) -> None:
    roots = _workspace(tmp_path, monkeypatch)
    result = {"artifacts": [{"repo": "svc-a", "path": "src/a.py"},
                            {"repo": "svc-a", "path": PEER}]}
    issues = leerie._repo_path_issues("artifact_registry", result, roots)
    assert len(_off_repo(issues)) == 1 and "artifacts[1]" in issues[0], issues


def drive_planning_path_issues(leerie, tmp_path, monkeypatch, capsys) -> None:
    roots = _workspace(tmp_path, monkeypatch)
    st = types.SimpleNamespace(data={
        "repos": {a: {"root": r} for a, r in roots.items()},
        "inspect_dirs": []})
    result = {"artifacts": [{"repo": "svc-a", "path": PEER}]}
    issues = leerie._planning_path_issues("artifact_registry", result, st)
    assert len(_off_repo(issues)) == 1, issues


def drive_select_best_planner_sample(leerie, tmp_path, monkeypatch,
                                     capsys) -> None:
    """A sample with a path off its repository loses to one without, even
    when the on-repo sample has more of every other gating finding — so the
    off-repo preference itself decides, not the issue count."""
    on_repo = {"subtasks": [
        _sub(f"feat-00{i}", "src/a.py", success_criteria_seed="",
             size="large") for i in (1, 2)]}
    off_repo = {"subtasks": [_sub("feat-001", "../x.py"),
                             _sub("feat-002", "src/b.py")]}
    root = tmp_path / "svc-a"
    (root / "src").mkdir(parents=True)

    def gating(sample: dict) -> int:
        return len(leerie._partition_issues_by_severity(
            leerie.check_planner_output(sample, root, "new-features"))[0])
    # Precondition: ranked on issue count alone, the off-repo sample wins.
    assert gating(off_repo) < gating(on_repo)
    assert leerie._select_best_planner_sample(
        [off_repo, on_repo], root, "new-features") is on_repo


def drive_recursive_decompose(leerie, tmp_path, monkeypatch, capsys) -> None:
    roots = _workspace(tmp_path, monkeypatch)

    class _SplitState:
        run_dir = tmp_path
        data = {"worker_count": 0, "planning_worktree": "/nonexistent",
                "repos": {a: {"root": r} for a, r in roots.items()}}

        def save(self) -> None:
            pass

        def bump_workers(self, caps) -> None:
            self.data["worker_count"] += 1

    async def fake_claude_p(*args, schema_key, **kw):
        if schema_key == "fit_judge":
            return {"score": 0.1}
        return {"children": [_sub("c-1", PEER)]}

    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    with pytest.raises(SystemExit):
        asyncio.run(leerie._recursive_decompose(
            _sub("feat-001", "src/a.py"), 0, _SplitState(),
            {**leerie.DEFAULT_CAPS, "judgment_check_rounds": 2},
            {}, {}, tmp_path))
    assert "splitter for feat-001, after 2 round(s)" in "".join(
        capsys.readouterr())


def drive_phase_plan(leerie, tmp_path, monkeypatch, capsys) -> None:
    st = _phase_state(leerie, tmp_path)
    decomposed: list[str] = []

    async def fake_claude_p(*args, **kw):
        return {"domain": "feature-implementation", "status": "ready",
                "subtasks": [{"id": "feat-001", "title": "x",
                              "success_criteria_seed": "done",
                              "size": "small",
                              "files_likely_touched": ["../x.py"]}]}

    async def fake_decompose(subtask, *args, **kw):
        decomposed.append(subtask["id"])
        return [subtask]

    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    monkeypatch.setattr(leerie, "_recursive_decompose", fake_decompose)
    models, efforts = _models(leerie)
    caps = {**leerie.DEFAULT_CAPS, "planner_samples": 1,
            "planner_check_rounds": 1}
    with pytest.raises(SystemExit):
        asyncio.run(leerie.phase_plan("t", st, caps, models, efforts))
    assert decomposed == []
    assert "phase 2: a planner's rounds are spent" in "".join(
        capsys.readouterr())


def _reconcile(leerie, tmp_path, monkeypatch, answer) -> list[str]:
    """Run phase_reconcile with every reconciler call answered by
    `answer(n)`; returns the prompts the reconciler was sent."""
    st = _phase_state(leerie, tmp_path)
    prompts: list[str] = []

    async def fake_claude_p(*args, user_prompt="", **kw):
        prompts.append(user_prompt)
        return answer(len(prompts))

    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    models, efforts = _models(leerie)
    caps = {**leerie.DEFAULT_CAPS, "judgment_check_rounds": 2}
    plans = [{"domain": "feature-implementation", "status": "ready",
              "subtasks": [{"id": "feat-001", "title": "x",
                            "files_likely_touched": ["b.py"],
                            "requires": [{"tag": "cap",
                                          "extent": "in_plan"}]}]}]
    with pytest.raises(SystemExit):
        asyncio.run(leerie.phase_reconcile(
            plans, "t", st, caps, models, efforts))
    return prompts


def _added(size: str, path: str) -> dict:
    return {"added_subtasks": [
        {"id": "feat-002", "title": "bridge", "size": size,
         "success_criteria_seed": "done", "provides": ["cap"],
         "depends_on": [], "files_likely_touched": [path]}]}


def drive_phase_reconcile(leerie, tmp_path, monkeypatch, capsys) -> None:
    """Every answer off-repo: the checked loop's rounds are spent and the
    phase stops on what is left."""
    prompts = _reconcile(leerie, tmp_path, monkeypatch,
                         lambda n: _added("small", "../x.py"))
    assert len(prompts) == 2
    assert "phase 2½: the reconciler's rounds are spent" in "".join(
        capsys.readouterr())


def drive_respawn_reconciler(leerie, tmp_path, monkeypatch, capsys) -> None:
    """A clean but oversized first answer forces the structured retry; the
    retry's off-repo answers are sent back, then stop the run."""
    prompts = _reconcile(
        leerie, tmp_path, monkeypatch,
        lambda n: _added("large", "a.py") if n == 1
        else _added("small", "../x.py"))
    assert len(prompts) == 3
    assert "OFF_REPO_PATH" in prompts[2]
    assert "reconciler retry, after 2 round(s)" in "".join(
        capsys.readouterr())


def drive_run_phases(leerie, tmp_path, monkeypatch, capsys) -> None:
    """A resume whose checkpointed merged plan carries an off-repo path: no
    planning worker runs again to answer for it, so `_run_phases` itself
    must stop before the soft drops and scheduling."""
    leerie_root = tmp_path / ".leerie"
    run_id = "test-offrepo-run-phases"
    run_dir = leerie_root / "runs" / run_id
    (run_dir / "subtasks").mkdir(parents=True)
    calls: dict = {}
    reentry._stub_common(leerie, monkeypatch, calls)
    plans = [reentry._plan("bug-fixing", {
        **reentry._subtask("bugfix-001"),
        "files_likely_touched": ["../x.py"]})]
    st = reentry._make_state(leerie, (leerie_root, run_id, run_dir), {
        "task": "test task", "worker_count": 3,
        "categories": ["bug-fixing"],
        "plans_after_classify": [],
        **{k: plans for k in (
            "plans_after_plan", "plans_after_reconcile",
            "plans_after_overlap_judge", "plans_after_adherence_gate",
            "plans_after_coverage_gate")}})
    with pytest.raises(SystemExit):
        asyncio.run(leerie._run_phases(
            reentry._args(), reentry._caps(leerie), run_dir, st, "codebase",
            "normal", reentry.MODELS, reentry.EFFORTS))
    assert "before scheduling" in "".join(capsys.readouterr())
    # Stopped ahead of every soft drop and of execution.
    assert "_filter_offtree_subtasks" not in calls
    assert "phase_execute" not in calls


# The enforcement points, keyed `<enclosing function>`; a mutation that
# silences one turns exactly its row (and any row driving through it) red.
POINTS: dict[str, Callable] = {
    "_off_repo_paths": drive_off_repo_paths,
    "_off_repo_issues": drive_off_repo_issues,
    "_die_on_off_repo": drive_die_on_off_repo,
    "check_splitter_output": drive_check_splitter_output,
    "_recursive_decompose": drive_recursive_decompose,
    "check_planner_output": drive_check_planner_output,
    "check_reconciler_output": drive_check_reconciler_output,
    "_select_best_planner_sample": drive_select_best_planner_sample,
    "phase_plan": drive_phase_plan,
    "phase_reconcile._recon_off_repo": drive_phase_reconcile,
    "phase_reconcile._respawn_reconciler": drive_respawn_reconciler,
    "phase_reconcile": drive_phase_reconcile,
    "_run_phases": drive_run_phases,
    "_repo_path_issues": drive_repo_path_issues,
    "_planning_path_issues": drive_planning_path_issues,
}


@pytest.mark.covers(
    "check:the-orchestrator-does-not-trust-a-planner-to-keep-files-likely-touched")
@pytest.mark.parametrize("point", list(POINTS))
def test_every_off_repo_point_fires(leerie, tmp_path, monkeypatch, capsys,
                                    point):
    POINTS[point](leerie, tmp_path, monkeypatch, capsys)


# The check's own helpers: a function calling one of these is a point.
_CHECK_CALLS = {"_off_repo_issues", "_die_on_off_repo"}


def _enclosing_callers(tree: ast.AST, names: set[str]) -> set[str]:
    """Dotted names of the innermost functions whose own body calls one of
    `names` (a nested function is `outer.inner`)."""
    found: set[str] = set()

    def walk(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                walk(child, f"{prefix}{child.name}.")
            else:
                if (isinstance(child, ast.Call)
                        and isinstance(child.func, ast.Name)
                        and child.func.id in names and prefix):
                    found.add(prefix[:-1])
                walk(child, prefix)

    walk(tree, "")
    return found


def test_the_table_names_every_point(leerie):
    """Converse guard (auxiliary), both ways: a new caller of the off-repo
    check's helpers is a new enforcement point and must get a row above; a
    row that is neither a caller nor one of the check's own path tests
    names a point that no longer exists."""
    tree = ast.parse(Path(leerie.__file__).read_text())
    callers = _enclosing_callers(tree, _CHECK_CALLS)
    assert callers, "no caller found: the scan is broken"
    assert callers - set(POINTS) == set()
    own = {"_off_repo_paths", "_repo_path_issues", "_planning_path_issues",
           *_CHECK_CALLS}
    defined = {n.name for n in ast.walk(tree)
               if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    assert own <= defined, sorted(own - defined)
    assert set(POINTS) - callers - own == set()
