"""Failure mode 2, never converging (see `test_never_converging.py`), in the
conformance loops: a defect the conformer names is an obligation a fix can
close, and one no fix closes stays open after a bounded number of rounds.

The two runs differ only in whether the conformer goes on naming the defect.
"""
from __future__ import annotations

from tests.scenarios import harness
from tests.scenarios.synthetic_repos import SyntheticRepo

pytestmark = harness.MARKS

_CASE = "crates_needed(0, 3)"


def _conformance_run(repo: SyntheticRepo, closes: bool) -> dict:
    script = harness.one_subtask_script(repo)
    clean = script["conformer"][0]
    found = dict(clean, solution_defects=[{
        "kind": "unhandled_input", "concrete_case": _CASE,
        "where": f"{repo.source_path}:3", "file": repo.source_path,
        "why_ships_a_defect": "an empty order is miscounted"}])
    script["conformer"] = (
        [found] + [clean] * 11 if closes else [found] * 12)
    return {"repo": repo, "script": script}


def _rounds(record, kind: str) -> list[dict]:
    return [e for e in record.rounds
            if e["event"] == "begin" and e.get("kind") == kind]


def _assert_conformance(leerie, records) -> None:
    once, always = records["defect_once"], records["defect_always"]
    # Named once: one re-drive closes it, and nothing reopens it.
    assert len(_rounds(once, "completeness re-drive")) == 1
    assert len(_rounds(once, "final conformer")) == 1
    assert once.transitions("subtask:bugfix-001")[-1][1] == "complete"
    harness.assert_done("defect_once", once)
    # Named on every round: it stays open, and the loops still end.
    assert always.outcome == "unconverged", always.report["outcome_reasons"]
    assert any(_CASE in r for r in always.report["outcome_reasons"])
    assert (len(_rounds(always, "final conformer"))
            <= leerie.DEFAULT_CAPS["conformance_rounds"])


def test_a_conformance_defect_is_closed_or_left_open(
        leerie, monkeypatch, tmp_path):
    records = harness.run_pair(
        leerie, monkeypatch, tmp_path, _conformance_run, "python",
        {"defect_once": True, "defect_always": False})
    _assert_conformance(leerie, records)
