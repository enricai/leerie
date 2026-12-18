"""Failure mode 2, never converging (see `test_never_converging.py`): a
repair round handed its item on a reading that breaks a passing test is
never given the case back in the round — keeping it could only undo the
item's change, which nothing but a later read would see (#1336); it is
rolled back, the next round is told of the case, and the item is still
closed by it (#892, #1023); when every round breaks it, the item
legitimately stays open. A round handed only sides a check measures is
given its breaks back in the round (#1314):
tests/test_redrive_hand_back_measured_sides.py.
"""
from __future__ import annotations

from tests.scenarios import harness
from tests.scenarios.test_never_converging import (
    _ITEM, _redrive_calls, _redrive_rounds, run_scenarios)

pytestmark = harness.MARKS


def _a_breaking_round_is_rolled_back_and_the_item_closed(record):
    ends = _redrive_rounds(record, "end")
    assert [e["outcome"] for e in ends] == ["rolled_back", "kept"], ends
    [rollback] = [e for e in record.rounds if e["event"] == "rollback"]
    assert rollback["begin"] == _redrive_rounds(record, "begin")[0]["seq"]
    assert record.outcome == "done", record.report["outcome_reasons"]
    assert record.items == {_ITEM: "met"}
    assert record.transitions(_ITEM)[-1] == ("unmet", "met")
    # The round was never resumed with the case; the next round, a fresh
    # session, was told of it.
    calls = _redrive_calls(record)
    assert ["--resume" in c["argv"] for c in calls] == [False, False]
    assert "tests/test_label.py" not in calls[0]["prompt"]
    assert "tests/test_label.py" in calls[1]["prompt"]


def _an_item_only_a_breaking_change_delivers_stays_open(record):
    ends = _redrive_rounds(record, "end")
    assert ends
    assert all(e["outcome"] == "rolled_back" for e in ends), ends
    assert len(_redrive_rounds(record, "begin")) == len(ends)
    assert record.outcome == "unconverged", record.report["outcome_reasons"]
    assert record.items == {_ITEM: "unmet"}
    assert record.transitions(_ITEM) == [(None, "unmet")]


def test_a_breaking_repair_round_is_rolled_back(leerie, tmp_path):
    records = run_scenarios(leerie, tmp_path, ("broke_once", "broke_always"))
    _a_breaking_round_is_rolled_back_and_the_item_closed(records["broke_once"])
    _an_item_only_a_breaking_change_delivers_stays_open(
        records["broke_always"])
