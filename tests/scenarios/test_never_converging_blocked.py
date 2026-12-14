"""Failure mode 2, never converging (see `test_never_converging.py`), in the
blocked-subtask re-drive: a subtask that reported `blocked` once is run again
and settled, and one that always does is left open after its rounds are spent.
"""
from __future__ import annotations

from tests.scenarios import harness
from tests.scenarios.scripted_claude import Answer
from tests.scenarios.synthetic_repos import SyntheticRepo

pytestmark = harness.MARKS


def _blocked_run(repo: SyntheticRepo, unblocks: bool) -> dict:
    script = harness.one_subtask_script(repo)
    blocked = Answer({
        "subtask_id": harness.SUBTASK, "status": "blocked",
        "blocker": "the rounding rule needs a second look",
        "summary": "blocked"})
    if unblocks:
        script["implementer"] = [blocked, *script["implementer"]]
    else:
        script["implementer"] = [blocked] * 12
        script["delivery_judge"] = [harness.judged(repo, False)] * 12
    return {"repo": repo, "script": script}


def _redrives(record) -> list[dict]:
    return [e for e in record.rounds
            if e["event"] == "begin" and e.get("kind") == "blocked re-drive"]


def _assert_blocked(records) -> None:
    once, always = records["blocked_once"], records["blocked_always"]
    assert len(_redrives(once)) == 1
    assert once.transitions("subtask:bugfix-001")[-1][1] == "complete"
    harness.assert_done("blocked_once", once)
    # `run_pair` caps the re-drive at one round, and it is not exceeded.
    assert len(_redrives(always)) == 1
    assert always.outcome == "unconverged", always.report["outcome_reasons"]
    assert always.items == {"item:0": "unmet"}


def test_a_blocked_subtask_is_redriven_a_bounded_number_of_times(
        leerie, monkeypatch, tmp_path):
    records = harness.run_pair(
        leerie, monkeypatch, tmp_path, _blocked_run, "python",
        {"blocked_once": True, "blocked_always": False})
    _assert_blocked(records)
