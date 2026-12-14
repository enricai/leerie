"""Failure mode 2, never converging (see `test_never_converging.py`): a
repair round that breaks a passing test is rolled back and the item is still
closed by a later round (#892, #1023); when every round breaks it, the item
legitimately stays open.
"""
from __future__ import annotations

from tests.scenarios import harness
from tests.scenarios.test_never_converging import (_ITEM, _redrive_rounds,
                                                    run_scenarios)

pytestmark = harness.MARKS


def _a_breaking_round_is_rolled_back_and_the_item_closed(record):
    ends = _redrive_rounds(record, "end")
    assert [e["outcome"] for e in ends] == ["rolled_back", "kept"], ends
    [rollback] = [e for e in record.rounds if e["event"] == "rollback"]
    assert rollback["begin"] == _redrive_rounds(record, "begin")[0]["seq"]
    assert record.outcome == "done", record.report["outcome_reasons"]
    assert record.items == {_ITEM: "met"}
    assert record.transitions(_ITEM)[-1] == ("unmet", "met")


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
