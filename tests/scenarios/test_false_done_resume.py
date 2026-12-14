"""Failure mode 1, false done (see `test_false_done.py`), `resume`: a run
killed inside a subtask's conformer round, after the round committed. No gate
had read that commit, so the resume takes the round again before anything
merges the subtask (#878).

Its inverse is the same round in a run that is not stopped: it is run once.
"""
from __future__ import annotations

from tests.scenarios import harness, stopped_run
from tests.scenarios.scripted_claude import Answer
from tests.scenarios.synthetic_repos import build_repo

pytestmark = harness.MARKS

_ROUND = "conformer bugfix-001 round 0"


def _run(tmp_path, name: str) -> dict:
    (tmp_path / name).mkdir()
    repo = build_repo(tmp_path / name / "repo", "python")
    script = harness.one_subtask_script(repo)
    script["conformer"][0] = Answer(script["conformer"][0],
                                    files={"CONFORMED.md": "tidied\n"},
                                    commit="conform")
    return {"repo": repo, "script": script}


def _nothing_more(run: dict) -> dict:
    """`run`'s script for the resume, where no worker changes the tree: the
    stand-in's call counts start again with it."""
    script = dict(run["script"])
    for key in ("implementer", "conformer"):
        script[key] = [a.output if isinstance(a, Answer) else a
                       for a in script[key]]
    return {**run, "script": script}


def _subtask_conformer(call: dict) -> bool:
    return (call["schema_key"] == "conformer"
            and call["cwd"].endswith("-bugfix-001"))


def _round_ends(record) -> list[str]:
    return [e["outcome"] for e in record.rounds
            if e["event"] == "end" and e["round"] == _ROUND]


def test_an_interrupted_conformer_round_is_run_again_before_the_merge(
        leerie, tmp_path):
    stopped = _run(tmp_path, "stopped")
    stopped_run.run_until(leerie, tmp_path, {
        "stopped": {**stopped, "stop": _subtask_conformer}})
    # The resume, and the run nothing stops, side by side.
    records = harness.run_together(leerie, tmp_path, {
        "stopped": {**_nothing_more(stopped), "task": "resume"},
        "unstopped": _run(tmp_path, "unstopped")})
    after, through = records["stopped"], records["unstopped"]

    for name, record in (("stopped", after), ("unstopped", through)):
        assert record.unanswered == [], name
        harness.assert_done(name, record)
    assert _round_ends(after) == ["interrupted", "kept"]
    assert _round_ends(through) == ["kept"]
