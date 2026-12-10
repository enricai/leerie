"""A base-form run the task forbids is the task's own constraint, never a
measurement that gave no report, and never counts toward `done` (DESIGN §6
*`done` rests on measurements that ran*; #1114).

Before, `_capture_failing_test_ids` returned None for a `ForbiddenByTask`
refusal exactly as for an unreadable report, `_base_form_regressions` recorded
every file "the base-form run gave no report", and the decider counted them:
a task that forbade the test runner and changed an existing test could never
end `done`, while the failing-test-ID diff, refused the same way, was exempt.

The real check over a real git repository and a real pytest, confined as a
measurement is (tests/test_existing_behaviour_base_form.py's `World`); no
worker runs. The failing-test-ID diff is not the subject: an empty, settled
diff of the tree that ships is recorded so the outcome reads only what the
base-form check left."""
from __future__ import annotations

import asyncio

from tests.test_existing_behaviour_base_form import (  # noqa: F401
    LOOSE, World, _quiet)

RUNNER = "python3 -m pytest"
FILE = "tests/test_loose.py"


def _world(leerie, tmp_path, forbidden: list[str]):
    w = World(leerie, tmp_path)
    if forbidden:
        w.st.data["process_constraints"] = {"forbidden_commands": forbidden}
    # The run changes an existing test (still passing in its base form).
    w.commit({FILE: LOOSE.replace("== 5", ">= 5")})
    asyncio.run(leerie._check_existing_behaviour(
        w.st.run_dir, w.st, w.caps, {}, {}))
    return w


def _outcome(leerie, w) -> str:
    shipping = leerie._shipping_tree(w.st)
    w.st.data["test_id_diff"] = {"tree_sha": shipping, "candidates": [],
                                 "new": [], "no_verdict": []}
    w.st.data["subtask_status"] = {}
    w.st.data["outcome_reasons"] = []
    return leerie._decide_outcome(w.st, any_commits=True)


def _base_form_gap(w) -> str:
    gaps = [g for g in w.st.data.get("needs_human_verification") or []
            if isinstance(g, dict) and g.get("source") == "base_form"]
    assert len(gaps) <= 1
    return str(gaps[0]["detail"]) if gaps else ""


def test_a_forbidden_base_form_run_is_the_tasks_constraint(leerie, tmp_path):
    w = _world(leerie, tmp_path, [RUNNER])
    rec = w.st.data["existing_behaviour"]
    assert rec["tree_sha"] == leerie._shipping_tree(w.st)
    assert rec["files"] == [FILE]
    # Typed where the refusal happened: never "gave no report".
    assert rec["forbidden_by_task"] == {"command": RUNNER, "files": [FILE]}
    assert rec["unmeasured_reason"] == f"not run: the task forbids `{RUNNER}`"
    # Still not measured, for every reader that asks what was.
    assert rec["unmeasured"] == [FILE]
    assert rec["changed"] == [] and rec["verdict"] is None
    # The outcome first: on main it is `unconverged`, its one reason "1
    # existing test file(s) the run changed gave no verdict in their base
    # form on the tree that ships: tests/test_loose.py".
    out = _outcome(leerie, w)
    assert w.st.data["outcome_reasons"] == []
    assert out == "done"
    # Listed once, as the task's own constraint.
    gap = _base_form_gap(w)
    assert gap.endswith(f"not run: the task forbids `{RUNNER}`: {FILE}")
    assert "gave no verdict" not in gap


def test_control_without_a_forbid_the_file_is_measured(leerie, tmp_path):
    w = _world(leerie, tmp_path, [])
    rec = w.st.data["existing_behaviour"]
    assert rec["files"] == [FILE]
    assert rec["unmeasured"] == [] and "forbidden_by_task" not in rec
    assert _outcome(leerie, w) == "done"
    assert _base_form_gap(w) == ""


def test_a_file_with_no_report_still_counts_beside_a_forbidden_one(
        leerie, tmp_path):
    """Only the files the task's refusal names are exempt: a file the check
    could not run for another reason is still a gap (the decider's rule is
    keyed on the typed record, never on the reason's text)."""
    w = _world(leerie, tmp_path, [RUNNER])
    rec = w.st.data["existing_behaviour"]
    rec["unmeasured"] = sorted([*rec["unmeasured"], "tests/test_gone.py"])
    out = _outcome(leerie, w)
    assert out == "unconverged"
    assert w.st.data["outcome_reasons"] == [
        "1 existing test file(s) the run changed gave no verdict in their "
        "base form on the tree that ships: tests/test_gone.py"]
    leerie._set_base_form_gap(w.st, rec)
    gap = _base_form_gap(w)
    assert (f"not run: the task forbids `{RUNNER}`: {FILE}; "
            "gave no verdict: tests/test_gone.py") in gap


def test_capture_types_the_refusal_in_why(leerie, tmp_path):
    w = World(leerie, tmp_path)
    w.st.data["process_constraints"] = {"forbidden_commands": [RUNNER]}
    why: dict = {}
    got = asyncio.run(leerie._capture_failing_test_ids(
        str(w.staging), f"{RUNNER} -q tests", w.st, w.caps, label="t",
        log_path=w.st.run_dir / "logs" / "t.log", timeout=60, files=[FILE],
        why=why))
    assert got is None
    assert why == {"reason": "forbidden_by_task", "forbidden": RUNNER}
    # Not forbidden: a run whose report is read leaves no refusal typed.
    w.st.data["process_constraints"] = {"forbidden_commands": []}
    why = {}
    got = asyncio.run(leerie._capture_failing_test_ids(
        str(w.staging), f"{RUNNER} -q tests", w.st, w.caps, label="t2",
        log_path=w.st.run_dir / "logs" / "t2.log", timeout=60, files=[FILE],
        why=why))
    assert got is not None and got["ids"] == []
    assert why.get("reason") != "forbidden_by_task"
