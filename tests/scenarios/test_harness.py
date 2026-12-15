"""The scenario harness: a whole run of leerie's real `main()` with only the
`claude` CLI scripted, and the inverse run, told apart by the run's own
records."""
from __future__ import annotations

import os
import pickle
from pathlib import Path
from types import SimpleNamespace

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


def test_a_run_may_read_the_directory_its_world_is_built_in(
        leerie, monkeypatch, tmp_path_factory):
    """The stub `claude` and `mise` are in the directory `run_leerie` is
    given, not only in a test's own `tmp_path`: a measured command of the run
    reads it, and never the state root inside it."""
    home = tmp_path_factory.mktemp("world")
    repo = build_repo(home / "repo", "python")
    run_dir = home / "state" / "runs" / "scn000"
    granted: list[str] = []

    def main():
        run_dir.mkdir(parents=True)
        (run_dir / leerie.RUN_REPORT_NAME).write_text("{}")
        st = SimpleNamespace(run_dir=run_dir)
        granted.extend(leerie._measurement_grants(st, repo.path).ro)

    monkeypatch.setattr(
        leerie, "_measurement_grants",
        lambda st, tree, kind=leerie.MEASURE_KIND: leerie.WorkerGrants((), ()))
    monkeypatch.setattr(leerie, "main", main)
    harness.run_leerie(leerie, monkeypatch, home, repo, {})
    stub = home / "fakebin"
    assert any(stub.is_relative_to(p) for p in granted), granted
    assert not any(run_dir.is_relative_to(p) for p in granted), granted


def _record(rounds: list[dict], calls: list[dict]) -> harness.RunRecord:
    return harness.RunRecord(exit_code=None, run_dir=Path("."),
                             report={}, verdicts=[], commands=[],
                             rounds=rounds, calls=calls)


_CLOSED = [{"event": "begin"}, {"event": "end"}]
_ANSWERED = [{"key": "planner", "error": None}]
_UNANSWERED = [{"key": "planner", "error": "no scripted answer"}]


@pytest.mark.parametrize("bad, rounds, calls", [
    (None, _CLOSED, _ANSWERED),
    ("unanswered", _CLOSED, _UNANSWERED),
    ("no call on record", _CLOSED, []),
    ("a round left open", [{"event": "begin"}], _ANSWERED),
    ("no round", [], _ANSWERED),
])
def test_run_pair_takes_only_runs_it_can_read(leerie, monkeypatch, tmp_path,
                                              bad, rounds, calls):
    """`run_pair` builds one repository per run, bounds the re-drive caps the
    pairs never read past one round, and refuses a run the script did not
    fully answer, that has no call on record, or that left a round open or
    opened none."""
    made, caps_seen = {}, []

    def make(repo, flag):
        made[flag] = repo.path
        return {"flag": flag}

    def run_together(leerie_, root, runs):
        caps_seen.append({c: leerie_.DEFAULT_CAPS[c] for c in (
            "subtask_continuations", "subtask_redrive_rounds")})
        return {name: _record(rounds if run["flag"] else _CLOSED,
                              calls if run["flag"] else _ANSWERED)
                for name, run in runs.items()}

    monkeypatch.setattr(harness, "run_together", run_together)
    if bad is None:
        records = harness.run_pair(leerie, monkeypatch, tmp_path, make,
                                   "python", {"one": True, "other": False})
        assert set(records) == {"one", "other"}
    else:
        with pytest.raises(AssertionError):
            harness.run_pair(leerie, monkeypatch, tmp_path, make, "python",
                             {"one": True, "other": False})
    assert caps_seen == [{"subtask_continuations": 1,
                          "subtask_redrive_rounds": 1}]
    assert made[True] != made[False]
    assert made[True].parent.name == "one"
