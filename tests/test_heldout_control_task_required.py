"""A held-out control case a change breaks is judged against the task before
any repair restores it (DESIGN §8 *A held-out control case a change breaks is
judged against the task before any repair restores it*, *A repair note names
a control case as what it is*; issue #1068).

A control case pins base behaviour the report did not ask to change. In the
run behind #1068 the task required the very change that broke one; the gate
handed it to the repair as "the REPORT'S contract", the repair removed the
required behaviour, and the run ended `unconverged` on the defect it made.

Real path throughout: a real git repository, the real run repository and
staging worktree, the real held-out evaluation (pytest in the sandbox), the
real `_run_acceptance_gate`. Only `claude_p` is stubbed, answering by schema.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

from tests.test_acceptance_gate import (  # noqa: F401  (autouse fixtures)
    DEFECT_TEST, FIXED, _caps, _clear_deps_memo, _confirm_at_once, _git,
    _no_set_audit, _repo, _st, _staging)

TASK = "Make add return the sum of its two arguments."
DEFECT = "acc/test_defect_1.py"
CONTROL = "acc/test_control_1.py"
# Base behaviour (add subtracts): passes on the base, and the change the task
# asks for (add sums) cannot keep it.
CONTROL_TEST = ("from calc import add\n\n"
                "def test_add_keeps_subtracting():\n"
                "    assert add(1, 1) == 0\n")
MODELS = {"conformer": "sonnet"}
EFFORTS = {"conformer": "low"}


def _setup(leerie, tmp_path):
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head, working_branch="main",
             base_sha=head, task=TASK)
    staging = _staging(st, repo)
    # The integrated tree: the change the task asks for.
    (staging / "calc.py").write_text(FIXED)
    _git(staging, "commit", "-qam", "implement: add sums")
    d = st.run_dir / "acceptance" / "set-1"
    (d / "acc").mkdir(parents=True)
    (d / DEFECT).write_text(DEFECT_TEST)
    (d / CONTROL).write_text(CONTROL_TEST)
    st.data["acceptance"] = {"sets": [{
        "index": 1, "valid": True, "dir": str(d),
        "defect_files": [DEFECT], "control_files": [CONTROL],
        "cases": {DEFECT: ["test_add_sums"],
                  CONTROL: ["test_add_keeps_subtracting"]}}]}
    st.save()
    return st


def _gate(leerie, monkeypatch, st, answer: dict) -> list[dict]:
    calls: list[dict] = []

    async def fake_claude_p(**kw):
        calls.append(kw)
        if kw["schema_key"] == "task_contradiction_judge":
            return dict(answer)
        return {}
    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    asyncio.run(leerie._run_acceptance_gate(
        st.run_dir, st, _caps(leerie, 5), MODELS, EFFORTS))
    return calls


EXCLUSIVE = {"same_behaviour": True, "mutually_exclusive": True,
             "task_quote": TASK, "term": "add",
             "explanation": "the case pins subtraction; the task asks a sum"}
BOTH = {"same_behaviour": True, "mutually_exclusive": False,
        "task_quote": TASK, "term": "add", "explanation": "both can hold"}


def test_a_control_case_the_task_requires_breaking_is_not_repaired(
        leerie, tmp_path, monkeypatch):
    st = _setup(leerie, tmp_path)
    calls = _gate(leerie, monkeypatch, st, EXCLUSIVE)
    kinds = [c["schema_key"] for c in calls]
    # Judged once, and no repair round ever ran: nothing restored the
    # subtraction the task removes.
    assert kinds == ["task_contradiction_judge"], kinds
    judge = calls[0]
    # The pinned file is the control file as the set holds it, with the
    # line the runner's failure named, and the held-out addendum.
    assert "def test_add_keeps_subtracting():" in judge["user_prompt"]
    assert ("Failing line (line 4): assert add(1, 1) == 0"
            in judge["user_prompt"])
    assert ("The pinned file is a held-out control test"
            in judge["system_prompt"])
    acc = st.data["acceptance"]
    (s_,) = acc["sets"]
    (row,) = s_["task_required"]
    assert row["file"] == CONTROL
    assert row["case"].endswith("test_add_keeps_subtracting")
    assert (row["line"], row["task_quote"], row["term"]) == (4, TASK, "add")
    gate = acc["gate"]
    # Measured failing, kept as measured, but no work and no fixer note.
    assert [r["failing_files"] for r in gate["final"]] == [[CONTROL]]
    assert leerie._acceptance_work_fails(gate["final"], acc["sets"]) is False
    assert leerie._redrive_failing(gate["final"], acc["sets"], {1})[0] == {}
    # The tree that ships still sums.
    staging = leerie._staging_path(st.run_dir)
    assert (staging / "calc.py").read_text() == FIXED
    # The PR says what was changed and why.
    lines = leerie._pr_heldout_task_required_lines(st.data)
    assert any("test_add_keeps_subtracting" in ln and "line 4" in ln
               and TASK in ln for ln in lines), lines
    # ...in the end-state section the PR carries, under its own heading.
    body = leerie._format_pr_end_state_section(st.data)
    _, sep, section = body.partition("## Held-out controls the task changes")
    assert sep, body
    section = section.split("\n## ", 1)[0]
    assert "test_add_keeps_subtracting" in section and TASK in section


def test_a_control_case_both_can_hold_is_repaired_as_a_control(
        leerie, tmp_path, monkeypatch):
    st = _setup(leerie, tmp_path)
    calls = _gate(leerie, monkeypatch, st, BOTH)
    assert calls[0]["schema_key"] == "task_contradiction_judge"
    repairs = [c for c in calls if c["schema_key"] == "conformer"]
    assert repairs, "a regression is repaired as before"
    (s_,) = st.data["acceptance"]["sets"]
    assert not s_.get("task_required")
    assert leerie._acceptance_work_fails(
        st.data["acceptance"]["gate"]["final"],
        st.data["acceptance"]["sets"]) is True
    up = repairs[0]["user_prompt"]
    head, sep, controls = up.partition("These are CONTROL cases")
    assert sep, up
    # Named under its own paragraph, never as the report's contract.
    assert "  - acc.test_control_1.test_add_keeps_subtracting" in controls
    assert "test_add_keeps_subtracting" not in head
    assert "REPORT'S contract" not in head.split("ACCEPTANCE FAILURES")[-1]


def test_the_pr_lists_every_repositorys_task_required_controls(
        leerie, monkeypatch):
    """At several repositories each holds its own held-out record, and set
    indices are per repository: the PR section reads every one and names a
    set with its repository, as the operator-accepted section does."""
    monkeypatch.setenv(leerie.REPO_ALIASES_ENV, "api,web")

    def acc(case: str, quote: str) -> dict:
        return {"acceptance": {"sets": [{
            "index": 1, "control_files": [CONTROL],
            "task_required": [{"file": CONTROL,
                               "case": f"{CONTROL} :: {case}",
                               "task_quote": quote, "term": "add",
                               "line": 4}]}]}}
    state = {"repos": {"api": acc("api keeps subtracting", "api sums."),
                       "web": acc("web keeps subtracting", "web sums.")}}
    lines = leerie._pr_heldout_task_required_lines(state)
    rows = [ln for ln in lines if ln.startswith("- ")]
    assert len(rows) == 2, lines
    assert ("api/1" in rows[0] and "api keeps subtracting" in rows[0]
            and "api sums." in rows[0])
    assert ("web/1" in rows[1] and "web keeps subtracting" in rows[1]
            and "web sums." in rows[1])


def test_the_repair_note_separates_defect_and_control_cases(leerie):
    sets = [{"index": 1, "control_files": [CONTROL],
             "cases": {DEFECT: ["sums two numbers"],
                       CONTROL: ["keeps a lone lookup result"]}}]
    res = [{"index": 1, "passed": False,
            "failing_files": [DEFECT, CONTROL],
            "failing_cases": {DEFECT: [f"{DEFECT} :: sums two numbers"],
                              CONTROL: [f"{CONTROL} :: keeps a lone "
                                        "lookup result"]}}]
    text = leerie._format_acceptance_failures_section(res, sets, {1}, 1,
                                                      "the contract")
    head, sep, tail = text.partition("These are CONTROL cases")
    assert sep
    assert "The defect cases encode the REPORT'S contract" in head
    assert "  - sums two numbers" in head
    assert "keeps a lone lookup result" not in head
    assert "  - keeps a lone lookup result" in tail
    assert "sums two numbers" not in tail
    # Without a control case the wording is as it was.
    only = leerie._format_acceptance_failures_section(
        [{"index": 1, "passed": False, "failing_files": [DEFECT],
          "failing_cases": {DEFECT: res[0]["failing_cases"][DEFECT]}}], sets,
        {1}, 1, "the contract")
    assert "They encode the REPORT'S contract" in only
    assert "CONTROL" not in only
