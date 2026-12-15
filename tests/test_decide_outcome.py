"""The run outcome is decided once (DESIGN §6): `_decide_outcome` is the only
writer of `outcome`, consults unfinished work before the empty-branch check,
and every no-work exit reaches it through `_finish_no_work_run`."""
from __future__ import annotations

import ast
import json
import subprocess
from pathlib import Path

import pytest

LEERIE_PY = Path(__file__).resolve().parent.parent / "orchestrator" / "leerie.py"


@pytest.fixture
def st(leerie, tmp_path):
    s = leerie.State(tmp_path / ".leerie", "fix-001-abcdef")
    s.data = {"task": "x", "subtask_status": {"a": "complete"}}
    s.save()
    # The run branch whose tree ships: a delivery verdict counts only on it
    # (DESIGN §6 *A delivery verdict counts only on the tree it was
    # measured on*); the params below write SHIP for that tree.
    repo = s.repo_root
    for args in (["init", "-q", "-b", "leerie/runs/fix-001-abcdef"],
                 ["config", "user.email", "t@t"],
                 ["config", "user.name", "t"],
                 ["commit", "-q", "--allow-empty", "-m", "base"]):
        subprocess.run(["git", *args], cwd=repo, check=True,
                       capture_output=True)
    # The run branch lives in the run's own repository (DESIGN §6 *The
    # run's own repository*), where `_shipping_tree` reads it.
    run_repo = leerie._ensure_run_repo(s)
    subprocess.run(["git", "-C", str(run_repo), "branch",
                    "leerie/runs/fix-001-abcdef", "refs/leerie/user-head"],
                   check=True, capture_output=True)
    return s


def _ship(st, extra: dict) -> dict:
    tree = subprocess.run(["git", "rev-parse",
                           "leerie/runs/fix-001-abcdef^{tree}"],
                          cwd=st.repo_root,
                          check=True, capture_output=True,
                          text=True).stdout.strip()
    return json.loads(json.dumps(extra).replace("SHIP", tree))


def _run_json(st):
    return json.loads((st.run_dir / "run.json").read_text())


@pytest.mark.parametrize("any_commits,expected", [(True, "done"),
                                                  (False, "no_work")])
def test_clean_run(leerie, st, any_commits, expected):
    assert leerie._decide_outcome(st, any_commits=any_commits) == expected
    assert st.data["outcome"] == expected
    assert st.data["outcome_reasons"] == []
    assert _run_json(st)["outcome"] == expected


@pytest.mark.parametrize("extra,reason_word", [
    ({"test_id_diff": {"new": ["t :: x"]}}, "newly failing"),
    ({"acceptance": {"gate": {"final": [
        {"index": 0, "passed": True}, {"index": 1, "passed": False}]}}},
     "1 held-out acceptance set(s)"),
    ({"acceptance": {"gate": {"final": [
        {"index": 0, "passed": False, "unmeasured": True}],
        "residual": {"failing_sets": 2, "total_sets": 3}}}},
     "2 held-out acceptance set(s)"),
    ({"delivery_gate": {"unmet_before": [{"item": "i"}],
                        "unmet_after": [{"item": "i"}],
                        "judged_after": {"tree": "SHIP"}}},
     "1 required item(s)"),
    ({"delivery_gate": {"unmet_before": [{"item": "i"}],
                        "judged_before": {"tree": "SHIP"}}},
     "1 required item(s)"),
    ({"delivery_gate": {"unmet_final": [], "final_tree": "0" * 40}},
     "not read on the tree that ships"),
])
@pytest.mark.parametrize("any_commits", [True, False])
def test_unfinished_work_is_unconverged_before_the_empty_branch_check(
        leerie, st, extra, reason_word, any_commits):
    st.data.update(_ship(st, extra))
    assert leerie._decide_outcome(st, any_commits=any_commits) == "unconverged"
    assert any(reason_word in r for r in st.data["outcome_reasons"]), \
        st.data["outcome_reasons"]
    assert _run_json(st)["outcome"] == "unconverged"


@pytest.mark.parametrize("any_commits,expected", [(True, "done"),
                                                  (False, "unconverged")])
def test_an_unconverged_subtask_with_items_read_vetoes_an_empty_branch(
        leerie, st, any_commits, expected):
    """DESIGN §6 *A subtask that did not converge is reported, not a veto*:
    with commits and a delivery verdict of the tree that ships, that tree
    decides; on an empty branch the unfinished work is never `no_work`."""
    st.data.update(_ship(st, {"delivery_gate": {
        "unmet_final": [], "final_tree": "SHIP",
        "items": [{"item_index": 0, "verdict": "met", "by": []}]}}))
    st.data["subtask_status"] = {"a": "complete", "b": "unconverged"}
    assert leerie._decide_outcome(st, any_commits=any_commits) == expected
    assert st.data["outcome_reasons"] == (
        [] if any_commits else ["1 subtask(s) unconverged: b"])
    assert _run_json(st)["outcome"] == expected


@pytest.mark.parametrize("extra", [
    {"delivery_gate": {"unmet_before": [{"item": "i"}], "unmet_after": [],
                       "judged_after": {"tree": "SHIP"}}},
    {"test_id_diff": {"new": [], "resource_affected": ["t :: flaky"],
                      "tree_sha": "SHIP"}},
    {"subtask_status": {"a": "accepted_external"}},
])
def test_resolved_signals_do_not_unconverge(leerie, st, extra):
    st.data.update(_ship(st, extra))
    assert leerie._decide_outcome(st, any_commits=True) == "done"


def test_an_unmeasured_held_out_set_is_not_done(leerie, st):
    """No verdict is not a pass (DESIGN §6 *The run outcome is decided
    once*, "`done` rests on measurements that ran"; it was `done` before
    review round 19)."""
    st.data.update(_ship(st, {"acceptance": {"gate": {"final": [
        {"index": 0, "passed": False, "unmeasured": True}]}}}))
    assert leerie._decide_outcome(st, any_commits=True) == "unconverged"
    assert any("gave no verdict on the tree that ships" in r
               for r in st.data["outcome_reasons"])


def test_decide_outcome_is_the_only_writer_of_outcome():
    # A write belongs to the outermost function it is in: the decider's own
    # `_on_loop` step is the decider (DESIGN §14 *The run's state is the
    # loop's*).
    tree = ast.parse(LEERIE_PY.read_text())
    outermost = [n for top in tree.body
                 for n in (top.body if isinstance(top, ast.ClassDef) else [top])]
    writers = set()
    for fn in outermost:
        for node in ast.walk(fn):
            if (isinstance(node, ast.Subscript)
                    and isinstance(node.ctx, ast.Store)
                    and isinstance(node.slice, ast.Constant)
                    and node.slice.value == "outcome"
                    and isinstance(node.value, ast.Attribute)
                    and node.value.attr == "data"):
                writers.add(getattr(fn, "name", f"line {fn.lineno}"))
    assert writers == {"_decide_outcome"}


def test_finish_no_work_run_with_unconverged_work_is_not_no_work(leerie, st):
    """The post-execution empty-branch exit reaches the decider: a run whose
    branch is empty because its work did not converge is NOT reported as
    "no work required"."""
    st.data["subtask_status"] = {"a": "unconverged"}
    leerie._finish_no_work_run(st, {"<finalize>": "empty"},
                               reset_plan_state=False)
    assert st.data["outcome"] == "unconverged"
    assert st.data["no_work_required"] is False
    assert _run_json(st)["outcome"] == "unconverged"
    assert _run_json(st)["no_push"] is True


def test_finish_no_work_run_planning_time_is_no_work(leerie, st):
    leerie._finish_no_work_run(st, {"backend": "already there"})
    assert st.data["outcome"] == "no_work"
    assert st.data["no_work_required"] is True
    assert st.data["current_phase"] == "done: no work required"


def test_phase_finalize_normal_path_decides_with_commits(leerie):
    """Structure paired with the value tests above: the normal finalize path
    calls the decider with `any_commits=True` before recording finished_at."""
    import ast
    from tests.source_calls import first_call, source_tree
    decide = first_call(leerie.phase_finalize, "_decide_outcome", "st",
                        any_commits="True")
    (finished,) = [n.lineno for n in ast.walk(source_tree(
        leerie.phase_finalize)) if isinstance(n, ast.Assign)
        and ast.unparse(n.targets[0]) == "st.data['finished_at']"]
    assert decide.at[0] < finished


@pytest.mark.parametrize("statuses,expected", [
    ({"feat-001": "complete"}, "done"),
    ({"feat-001": "complete", "feat-002": "unconverged"}, "unconverged"),
])
def test_phase_finalize_records_the_outcome_in_run_json(
        leerie, monkeypatch, tmp_path, statuses, expected):
    """Executes the consumer: a branch with commits finalizes `done`, or
    `unconverged` when a subtask did not converge and final delivery
    detection did not read the required items (DESIGN §6 *A subtask that did not converge is
    reported, not a veto*) — the run.json field the host launcher reads to
    open a draft PR; `pr_end_state` names the subtask."""
    import asyncio
    import subprocess

    async def _fake_run_script(name, *args, **_kw):
        return subprocess.CompletedProcess(["bash", name, *args], 0, "", "")

    async def _fake_run_proc(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 0, "3\n", "")

    async def _noop(*a, **k):
        return None

    monkeypatch.setattr(leerie, "_run_script", _fake_run_script)
    monkeypatch.setattr(leerie, "_run_proc", _fake_run_proc)
    monkeypatch.setattr(leerie, "capture_repo_deps", _noop)
    leerie_root = tmp_path / ".leerie"
    (leerie_root / "runs" / "r1").mkdir(parents=True)
    s = leerie.State(leerie_root, "r1", repo_root=tmp_path)
    s.data.update({"waves": [sorted(statuses)], "completed_waves": 1,
                   "subtask_status": dict(statuses),
                   "unconverged_subtasks": {
                       "feat-002": {"reason": "re-drive budget spent"}},
                   "working_branch": "main"})
    try:
        asyncio.run(leerie.phase_finalize(
            s.leerie_root, s, no_push=True, no_verify=False,
            caps=dict(leerie.DEFAULT_CAPS), models={}, efforts={}))
    finally:
        s.release_lock()
    assert s.data["outcome"] == expected
    rj = json.loads((s.run_dir / "run.json").read_text())
    assert rj["outcome"] == expected
    if "feat-002" in statuses:
        assert ("- **feat-002**: re-drive budget spent"
                in rj["pr_end_state"])
        assert leerie._PR_UNCONVERGED_NOT_IN_PR in rj["pr_end_state"]
    assert s.data["finished_at"]


def test_residual_solution_defects_are_unconverged(leerie, st):
    st.data["conformance"] = {"_final": {"blocked": False, "residual_defects": [
        {"kind": "unhandled_path", "where": "src/x.ts:8",
         "concrete_case": "late results", "why_ships_a_defect": "w"}]}}
    assert leerie._decide_outcome(st, any_commits=True) == "unconverged"
    assert st.data["outcome_reasons"] == [
        "1 solution defect(s) the final conformance left unfixed after its "
        "last round (0 of them driven by the delivery re-drive, none "
        "re-verified): [unhandled_path] src/x.ts:8: late results"]


def _heldout_sets(broken: tuple[int, ...]) -> list[dict]:
    return [{"index": i, "files": [f"t{i}.py"],
             "cases": {f"t{i}.py": [f"c{i}"]},
             **({"broken": True} if i in broken else {})} for i in range(4)]


def _heldout_results(failing: tuple[int, ...]) -> list[dict]:
    return [{"index": i, "passed": i not in failing,
             "failing_files": [f"t{i}.py"] if i in failing else []}
            for i in range(4)]


# (final verdict's failing sets, residual's failing sets, broken sets, the
# count the outcome must state — 0 for none).
@pytest.mark.parametrize("final_fails,residual_fails,broken,count", [
    # The residual is the only failure: sets a later remeasure did not
    # re-run still fail, and alone they keep the run from `done`.
    ((), (0, 1), (), 2),
    # A fresh failing count on the final verdict is what is stated, not the
    # older residual's.
    ((3,), (0, 1, 2), (), 1),
    # A set the audit typed broken is not unfinished work (DESIGN §8 *A set
    # typed broken is not handed on*): left out of the residual when it is
    # read.
    ((), (0, 1), (0, 1), 0),
    ((), (0, 1), (0,), 1),
], ids=["residual_only", "final_count_wins", "residual_all_broken",
        "residual_partly_broken"])
@pytest.mark.parametrize("any_commits", [True, False])
def test_a_recorded_held_out_residual_keeps_the_run_from_done(
        leerie, st, final_fails, residual_fails, broken, count, any_commits):
    """A held-out residual — failing sets the final verdict holds no fresh
    failure for — is unfinished work: the run is never `done` (or
    `no_work`) while one is recorded (DESIGN §6 *The run outcome is decided
    once*; #1204). The residual is the real producer's
    (`_acceptance_residual_of`), and the final verdict is fully measured, so
    no unmeasured set blocks `done` in its place."""
    sets = _heldout_sets(broken)
    residual = leerie._acceptance_residual_of(
        _heldout_results(residual_fails), sets)
    assert residual["failing_sets"] == len(residual_fails)
    st.data["acceptance"] = {"sets": sets, "gate": {
        "final": _heldout_results(final_fails), "residual": residual}}
    outcome = leerie._decide_outcome(st, any_commits=any_commits)
    want = [f"{count} held-out acceptance set(s) still fail"] if count else []
    assert st.data["outcome_reasons"] == want
    expected = ("unconverged" if count
                else "done" if any_commits else "no_work")
    assert outcome == expected
    assert _run_json(st)["outcome"] == expected
