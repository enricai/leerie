"""Failure mode 2, never converging (see `test_never_converging.py`), in the
integration repair loop (DESIGN §6 *When integration cannot succeed*): two
subtasks change the same line, the integrator resolves the conflict, and the
integration judge rejects the merge. A repair round that satisfies the judge
keeps the subtask; a judge that never is satisfied backs it out after a
bounded number of rounds, and the other subtask still delivers the item.
"""
from __future__ import annotations

import json

from tests.scenarios import harness
from tests.scenarios.scripted_claude import Answer
from tests.scenarios.synthetic_repos import SyntheticRepo

pytestmark = harness.MARKS

_SECOND = "bugfix-002"
_DEFECT = {"kind": "dropped_change", "concrete_scenario": "a part crate",
           "location": "crates.py:3", "why_broken": "one side is gone"}


def _integration_run(repo: SyntheticRepo, repairs: bool) -> dict:
    script = harness.one_subtask_script(repo)
    plan = script["planner"][0]
    first = plan["subtasks"][0]
    script["planner"] = [dict(plan, subtasks=[
        first, dict(first, id=_SECOND,
                    # Named apart, so both are planned into one wave.
                    files_likely_touched=["NOTES.txt"])])] * 3
    done = script["implementer"][0]
    # Either subtask may get either answer: the two lines conflict both ways.
    other = repo.fixed_source.replace(
        "-(-items // per_crate)", "(items + per_crate - 1) // per_crate")
    script["implementer"] = [done, Answer(
        done.output, files={repo.source_path: other},
        commit="crate count")] + [Answer(done.output)] * 6
    script["integrator"] = [Answer(
        {"incoming_subtask": _SECOND, "status": "resolved"},
        files={repo.source_path: repo.fixed_source}, commit="resolve")]
    script["integrator"] += [Answer(
        {"incoming_subtask": _SECOND, "status": "resolved"},
        files={f"notes-{n}.txt": "repaired\n"}, commit="repair")
        for n in range(4)]
    rejected = {"merge_reviewed": True, "defects": [_DEFECT],
                "rationale": "dropped"}
    clean = {"merge_reviewed": True, "defects": [], "rationale": "both kept"}
    script["integration_judge"] = (
        [rejected] + [clean] * 6 if repairs else [rejected] * 8)
    return {"repo": repo, "script": script,
            "args": (*harness.SKIP_ACCEPTANCE, "--max-parallel", "1")}


def _gate(record) -> dict:
    state = json.loads((record.run_dir / "state.json").read_text())
    return state["integration_gate"][_SECOND]


def _repairs(record) -> list[dict]:
    return [e for e in record.rounds
            if e["event"] == "begin" and e.get("kind") == "integration repair"]


def _assert_integration(leerie, records) -> None:
    fixed, stuck = records["merge_repaired"], records["merge_rejected"]
    assert len(_repairs(fixed)) == 1
    assert _gate(fixed)["outcome"] == "repaired"
    assert fixed.transitions(f"subtask:{_SECOND}")[-1][1] == "complete"
    harness.assert_done("merge_repaired", fixed)
    # Never satisfied: the rounds are bounded, then the subtask is backed
    # out. The item stays delivered by the other subtask.
    assert (len(_repairs(stuck))
            == leerie.DEFAULT_CAPS["integration_repair_rounds"])
    assert _gate(stuck)["outcome"] == "backed_out"
    assert stuck.transitions(f"subtask:{_SECOND}")[-1][1] == "unconverged"
    harness.assert_done("merge_rejected", stuck)


def test_a_rejected_merge_is_repaired_or_backed_out(
        leerie, monkeypatch, tmp_path):
    records = harness.run_pair(
        leerie, monkeypatch, tmp_path, _integration_run, "python",
        {"merge_repaired": True, "merge_rejected": False})
    _assert_integration(leerie, records)
