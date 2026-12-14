"""Failure mode 2, never converging (see `test_never_converging.py`),
`resume`: a run killed after the final conformer's round was recorded resumes
with that round, and does not sample the conformer again on a tree that did
not change (#1179).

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


def _after_the_round(key: str, sid: str, cwd: str) -> bool:
    # The observability reading follows the final pass.
    return key == "observability_judge"


def _within_the_round(key: str, sid: str, cwd: str) -> bool:
    return key == "conformer" and sid.startswith("final-conformer")


def _final_conformer_calls(record) -> int:
    return sum(c["key"] == "conformer" and c["cwd"].endswith("/staging")
               for c in record.calls)


def test_a_recorded_final_round_is_not_sampled_again(leerie, tmp_path):
    records = {}
    for name, stop in (("recorded", _after_the_round),
                       ("unrecorded", _within_the_round)):
        run = _run(tmp_path, name)
        stopped_run.run_until(leerie, tmp_path / name, stop, **run)
        records[name] = stopped_run.resumed(leerie, tmp_path / name, **run)

    for name, record in records.items():
        assert record.unanswered == [], name
        harness.assert_done(name, record)
    # Each record holds the calls of its resume only.
    assert _final_conformer_calls(records["recorded"]) == 0
    assert _final_conformer_calls(records["unrecorded"]) == 1
