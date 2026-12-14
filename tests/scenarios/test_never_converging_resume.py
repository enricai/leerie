"""Failure mode 2, never converging (see `test_never_converging.py`),
`resume`: a run killed inside the final conformance pass, after its round's
worker result was recorded and before the round's measurement, resumes that
round from its record, and does not sample the conformer again on a tree that
did not change (#1179).

Its inverse kills the run as that conformer returns, before anything of its
answer is recorded: the resume has to ask again.
"""
from __future__ import annotations

from tests.scenarios import harness, stopped_run
from tests.scenarios.synthetic_repos import build_repo

pytestmark = harness.MARKS


def _run(tmp_path, name: str) -> dict:
    (tmp_path / name).mkdir()
    repo = build_repo(tmp_path / name / "repo", "python")
    return {"repo": repo, "script": harness.one_subtask_script(repo)}


def _after_the_rounds_worker(leerie):
    """The final pass's round, its worker's result recorded, starting its
    measurement."""
    def stop(call: dict) -> bool:
        final = (leerie._repo_record(call["st"].data).get("conformance")
                 or {}).get("_final_pass") or {}
        return (call["key"] == "post" and call["steps"] is final.get("round")
                and "worker" in call["steps"])
    return stop


def _within_the_round(call: dict) -> bool:
    return (call["schema_key"] == "conformer"
            and call["sid"].startswith("final-conformer"))


def _final_conformer_calls(record) -> int:
    return sum(c["key"] == "conformer" and c["cwd"].endswith("/staging")
               for c in record.calls)


def test_a_recorded_final_round_is_not_sampled_again(leerie, tmp_path):
    runs = {name: _run(tmp_path, name) for name in ("recorded", "unrecorded")}
    stopped_run.run_until(leerie, tmp_path, {
        "recorded": {**runs["recorded"],
                     "stop": _after_the_rounds_worker(leerie),
                     "at": "_recorded_step", "before": True},
        "unrecorded": {**runs["unrecorded"], "stop": _within_the_round}})
    records = harness.run_together(leerie, tmp_path, {
        name: {**run, "task": "resume"} for name, run in runs.items()})

    for name, record in records.items():
        assert record.unanswered == [], name
        harness.assert_done(name, record)
    # Each record holds the calls of its resume only.
    assert _final_conformer_calls(records["recorded"]) == 0
    assert _final_conformer_calls(records["unrecorded"]) == 1
