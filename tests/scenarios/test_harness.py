"""The scenario harness: a whole run of leerie's real `main()` with only the
`claude` CLI scripted, and the inverse run, told apart by the run's own
records."""
from __future__ import annotations

import os
import pickle

import pytest

from tests.scenarios import harness
from tests.scenarios.synthetic_repos import LANGUAGES, build_repo

pytestmark = harness.MARKS


def _last_measurement_passed(record) -> bool:
    """Whether the run's last measurement of the project's tests passed."""
    measured = [c for c in record.commands if c["purpose"] == "measure"]
    assert measured, record.commands
    return measured[-1]["rc"] == 0


def test_delivering_and_delivering_nothing_record_opposite_values(
        leerie, tmp_path):
    """One delivering run per language, and one whose implementer commits
    nothing useful; side by side, as `harness.run_together` says."""
    cases = {**{language: (language, True) for language in LANGUAGES},
             "nothing": ("python", False)}
    runs = {}
    for name, (language, delivers) in cases.items():
        (tmp_path / name).mkdir()
        repo = build_repo(tmp_path / name / "repo", language)
        runs[name] = {"repo": repo, "script": harness.one_subtask_script(
            repo, delivers=delivers)}
    records = harness.run_together(leerie, tmp_path, runs)

    for language in LANGUAGES:
        record = records[language]
        assert record.unanswered == [], language
        assert record.outcome == "done", record.report["outcome_reasons"]
        assert record.items == {"item:0": "met"}, language
        assert record.transitions("item:0")[-1][1] == "met", language
        assert record.report["items"]["item:0"]["met_read_on_shipped_tree"]
        events = [e["event"] for e in record.rounds]
        assert events.count("begin") == events.count("end"), language
        assert _last_measurement_passed(record), language

    record = records["nothing"]
    assert record.unanswered == []
    assert record.outcome == "unconverged", record.report["outcome_reasons"]
    assert record.items == {"item:0": "unmet"}
    assert record.transitions("item:0")[-1][1] == "unmet"
    assert not _last_measurement_passed(record)
    # Every round that opened also ended.
    events = [e["event"] for e in record.rounds]
    assert events.count("begin") >= 1
    assert events.count("begin") == events.count("end")


def test_run_together_reports_a_child_that_raised_or_died(
        leerie, monkeypatch, tmp_path):
    """A child that dies leaves no record, an earlier call's included, and a
    failed child is raised only once every child has been reaped."""
    def fake_run(leerie, monkeypatch, home, *, dies):
        if dies:
            os._exit(3)
        raise ValueError("boom")

    reaped = []
    real_waitpid = os.waitpid

    def waitpid(pid, options):
        result = real_waitpid(pid, options)
        reaped.append(pid)
        return result

    monkeypatch.setattr(harness, "run_leerie", fake_run)
    monkeypatch.setattr(os, "waitpid", waitpid)
    with pytest.raises(AssertionError, match="ValueError: boom"):
        harness.run_together(leerie, tmp_path, {
            "raises": {"dies": False}, "dies": {"dies": True}})
    assert len(reaped) == 2

    (tmp_path / "dies" / "record.pickle").write_bytes(pickle.dumps("stale"))
    with pytest.raises(AssertionError, match="and no record"):
        harness.run_together(leerie, tmp_path, {"dies": {"dies": True}})
