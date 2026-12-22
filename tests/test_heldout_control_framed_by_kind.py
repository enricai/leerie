"""Every hand-off frames a failing held-out case by its kind, never by its
set's visibility (DESIGN §8 *A repair note names a control case as what it
is*; issue #1429, the held-back half of #1068).

In the run behind #1429 a held-back set's only failing file was a control: the
run's own change had replaced three scripts' usage line. Both acceptance
repair rounds were told "every failing test is one you are not shown … they
encode the REPORT'S contract", and the re-drive's held-back note opened with
the same sentence over the five control names. Every fixer hardened the defect
side; none restored what the change broke; the run ended unconverged.

The gate test is the real path: a real git repository, the run repository and
staging worktree, the real held-out evaluation and the real
`_run_acceptance_gate`, five valid sets so two are held back. Only `claude_p`
is stubbed.
"""
from __future__ import annotations

import asyncio

from tests.test_acceptance_gate import (  # noqa: F401  (autouse fixtures)
    DEFECT_TEST, FIXED, _caps, _clear_deps_memo, _confirm_at_once, _git,
    _no_set_audit, _repo, _st, _staging)

TASK = "Make add return the sum of its two arguments."
DEFECT = "acc/test_defect_1.py"
CONTROL = "acc/test_control_1.py"
# A control that passes on the base (add subtracts) and that the integrated
# tree (add sums) breaks.
BROKEN_CONTROL = ("from calc import add\n\n"
                  "def test_add_keeps_subtracting():\n"
                  "    assert add(1, 1) == 0\n")
KEPT_CONTROL = ("from calc import add\n\n"
                "def test_add_takes_two_numbers():\n"
                "    assert isinstance(add(1, 1), int)\n")
BOTH = {"same_behaviour": True, "mutually_exclusive": False,
        "task_quote": TASK, "term": "add", "explanation": "both can hold"}


def _five_sets(leerie, tmp_path, broken: int):
    """Five valid sets; set `broken` (held back when ≥ 4) carries the control
    the integrated tree breaks, every other set's control holds."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head, working_branch="main",
             base_sha=head, task=TASK)
    staging = _staging(st, repo)
    (staging / "calc.py").write_text(FIXED)
    _git(staging, "commit", "-qam", "implement: add sums")
    sets = []
    for i in range(1, 6):
        d = st.run_dir / "acceptance" / f"set-{i}"
        (d / "acc").mkdir(parents=True)
        (d / DEFECT).write_text(DEFECT_TEST)
        ctl, case = ((BROKEN_CONTROL, "test_add_keeps_subtracting")
                     if i == broken else
                     (KEPT_CONTROL, "test_add_takes_two_numbers"))
        (d / CONTROL).write_text(ctl)
        sets.append({"index": i, "valid": True, "dir": str(d),
                     "defect_files": [DEFECT], "control_files": [CONTROL],
                     "cases": {DEFECT: ["test_add_sums"], CONTROL: [case]}})
    st.data["acceptance"] = {"sets": sets}
    st.save()
    return st, head


def test_a_held_back_control_regression_reaches_the_repair_as_a_control(
        leerie, tmp_path, monkeypatch):
    st, base = _five_sets(leerie, tmp_path, broken=4)
    calls: list[dict] = []

    async def fake_claude_p(**kw):
        calls.append(kw)
        if kw["schema_key"] == "task_contradiction_judge":
            return dict(BOTH)
        return {}
    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    asyncio.run(leerie._run_acceptance_gate(
        st.run_dir, st, _caps(leerie, 5), {"conformer": "sonnet"},
        {"conformer": "low"}))
    gate = st.data["acceptance"]["gate"]
    # Only the held-back set 4 fails, and only on its control file.
    assert [(r["index"], r["failing_files"]) for r in gate["final"]
            if not r["passed"]] == [(4, [CONTROL])]
    repairs = [c for c in calls if c["schema_key"] == "conformer"]
    assert repairs, "a regression is repaired"
    note = repairs[0]["user_prompt"].split("ACCEPTANCE FAILURES", 1)[1]
    note = note.split("DEFECT CONTRACT:", 1)[0]
    # Its kind, never the report's contract.
    assert "REPORT'S contract" not in note
    assert "no case names follow; they are control tests." in note
    assert "are CONTROL tests, not the report's contract" in note
    # Pointed at the change that broke it: the run's diff against its base.
    assert f"`git diff {base}..HEAD`" in note
    # A held-back set is still named nothing (I3).
    assert "test_add_keeps_subtracting" not in repairs[0]["user_prompt"]


def test_held_back_defect_and_control_failures_are_each_framed_as_what_they_are(
        leerie):
    sets = [{"index": i, "cases": {DEFECT: ["d"], CONTROL: ["c"]},
             "defect_files": [DEFECT], "control_files": [CONTROL]}
            for i in (1, 4)]
    both = [{"index": 1, "passed": True, "failing_files": []},
            {"index": 4, "passed": False, "failing_files": [DEFECT, CONTROL]}]
    text = leerie._format_acceptance_failures_section(
        both, sets, {1}, 1, "SHAPE", diff_base="b0")
    assert "they are control tests and defect tests." in text
    # The contract is said of the defect tests only.
    assert "The defect cases encode the REPORT'S contract" in text
    assert "They encode the REPORT'S contract" not in text
    assert "are CONTROL tests, not the report's contract" in text
    only_defect = [{"index": 1, "passed": True, "failing_files": []},
                   {"index": 4, "passed": False, "failing_files": [DEFECT]}]
    text = leerie._format_acceptance_failures_section(
        only_defect, sets, {1}, 1, "SHAPE", diff_base="b0")
    assert "they are defect tests." in text
    assert "They encode the REPORT'S contract" in text
    assert "CONTROL" not in text


def _held_section(note: str) -> str:
    return note.split("HELD-BACK ACCEPTANCE FAILURES:", 1)[1].split(
        "DEFECT CONTRACT:", 1)[0]


def test_the_redrive_held_back_note_frames_control_cases_as_controls(leerie):
    held = [{"name": "keeps usage line a", "kind": "control"},
            {"name": "keeps usage line b", "kind": "control"}]
    note = leerie._redrive_note([], rnd=2, merged=[], held_names=held,
                                defect_shape="SHAPE", selfcheck=None,
                                diff_base="b0")
    sec = _held_section(note)
    assert "REPORT'S contract" not in sec
    assert "Fitting these names will fail the recheck" not in sec
    head, sep, controls = sec.partition("These are CONTROL cases")
    assert sep, sec
    assert "`git diff b0..HEAD`" in controls
    assert ("  - keeps usage line a" in controls
            and "  - keeps usage line b" in controls)
    assert "keeps usage line" not in head


def test_the_redrive_held_back_note_says_the_contract_only_of_defects(leerie):
    held = [{"name": "rejects an unknown flag", "kind": "defect"},
            {"name": "keeps usage line a", "kind": "control"}]
    note = leerie._redrive_note([], rnd=2, merged=[], held_names=held,
                                defect_shape="SHAPE", selfcheck=None,
                                diff_base="b0")
    sec = _held_section(note)
    contract, sep, controls = sec.partition("These are CONTROL cases")
    assert sep, sec
    # Order and placement: the defect name under the contract sentence, the
    # control name under the control paragraph, never the reverse.
    assert "The defect cases encode the REPORT'S contract" in contract
    assert "  - rejects an unknown flag" in contract
    assert "keeps usage line a" not in contract
    assert "  - keeps usage line a" in controls
    assert "rejects an unknown flag" not in controls
