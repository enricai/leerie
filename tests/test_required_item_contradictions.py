"""A classifier item whose own fields contradict each other is refused,
never interpreted (DESIGN §8 *An item whose own fields contradict each other
is refused*, #1393).

The observed instance: a "no regressions" item typed `verifiability:
execution` with no `check` and no `part_checks`. Every reader that needs the
check read it as an ordinary judged item, so its met was a reading of the
run's own new test, made before any regression run of that commit. The class:
an item's fields that must agree (`execution` and `check`; `part_checks` and
`parts`; a sweep's `part` and `parts`) were checked nowhere, and each reader
quietly skipped what it could not use.

Substance discipline: the real `phase_classify` loop is executed; what it
persists and what it sends back are asserted by value.
"""
from __future__ import annotations

import copy
import json

import pytest

from tests.test_requirement_coverage import TASK, _clean, _run_classify, _units

NO_REGRESSIONS = "existing tests do not newly fail"
MIXED = {"item": "fix the root cause; no regressions", "span": "S3",
         "verifiability": "tree",
         "parts": ["fix the root cause", NO_REGRESSIONS],
         "part_checks": [{"part": NO_REGRESSIONS, "verifiability": "execution",
                          "check": "test_id_diff"}]}
WHOLE = {"item": "no regressions", "span": "S3", "verifiability": "execution",
         "check": "test_id_diff"}
# The recorded contradiction: the mixed item typed wholly `execution`, with
# neither `check` nor parts.
CONTRADICTED = {"item": "fix the root cause; no regressions", "span": "S3",
                "verifiability": "execution", "parts": [], "part_checks": []}


def _labels(leerie, *items):
    return [x.split(" — ")[0] for x in leerie._required_item_contradictions(
        {"required_items": list(items)})]


class TestRules:
    def test_consistent_items_pass(self, leerie):
        tree = {"item": "x", "span": "S1", "verifiability": "tree"}
        external = {"item": "x", "span": "S1", "verifiability": "external"}
        assert _labels(leerie, MIXED, WHOLE, tree, external, "old string") == []

    @pytest.mark.parametrize("item", [
        CONTRADICTED,                                         # execution, no check
        {**MIXED, "check": "test_id_diff"},                   # check on tree
        {**WHOLE, "parts": [NO_REGRESSIONS],
         "part_checks": MIXED["part_checks"]},                # part_checks on execution
        {**MIXED, "parts": ["fix the root cause"]},           # part_checks names no part
        {**MIXED, "sweeps": [{"pattern": "call", "paths": ["src/**"],
                              "part": "not a part"}]},        # sweep names no part
    ], ids=["exec-no-check", "check-on-tree", "part-checks-on-exec",
            "part-check-not-a-part", "sweep-not-a-part"])
    def test_each_contradiction_is_named_by_item(self, leerie, item):
        ok = {"item": "x", "span": "S1", "verifiability": "tree"}
        assert _labels(leerie, ok, item) == [
            "ITEM_CONTRADICTION: required_items[1]"]

    def test_the_message_names_both_repairs(self, leerie):
        (msg,) = leerie._required_item_contradictions(
            {"required_items": [CONTRADICTED]})
        assert "no `check`" in msg
        assert "`check: test_id_diff`" in msg
        assert "type it `tree`" in msg and "`part_checks`" in msg

    def test_a_sweep_may_name_the_item_text(self, leerie):
        sw = {**MIXED, "sweeps": [{"pattern": "call", "paths": ["src/**"],
                                   "part": MIXED["item"]}]}
        assert _labels(leerie, sw) == []


class TestReadersReadTheTypingAsWritten:
    def test_check_alone_decides_a_test_id_diff_item(self, leerie):
        assert leerie._test_id_diff_item(WHOLE) is True
        assert leerie._test_id_diff_item(CONTRADICTED) is False
        assert leerie._test_id_diff_item(MIXED) is False

    def test_every_part_check_is_a_test_outcome_part(self, leerie):
        assert leerie._test_outcome_parts(MIXED) == [NO_REGRESSIONS]
        assert leerie._test_outcome_only_item(
            {**MIXED, "parts": [NO_REGRESSIONS]}) is True


def _answer(leerie, item):
    a = _clean(leerie, _units(leerie))
    a["required_items"][0] = {**copy.deepcopy(item),
                              "span": a["required_items"][0]["span"]}
    return a


class TestPhaseClassify:
    def test_a_contradiction_is_re_asked_and_never_persisted(
            self, leerie, tmp_path, monkeypatch):
        st, calls = _run_classify(
            leerie, tmp_path, monkeypatch,
            [_answer(leerie, CONTRADICTED), _answer(leerie, MIXED)])
        assert len(calls) == 2
        assert ("ITEM_CONTRADICTION: required_items[0] — it has "
                "`verifiability: execution` and no `check`."
                ) in calls[1]["user_prompt"]
        kept = st.data["required_items"][0]
        assert kept["verifiability"] == "tree"
        assert kept["part_checks"] == MIXED["part_checks"]
        # The accepted "no regressions" part is the diff's, never a read.
        assert leerie._test_outcome_parts(kept) == [NO_REGRESSIONS]

    def test_a_whole_test_outcome_repair_is_a_test_id_diff_item(
            self, leerie, tmp_path, monkeypatch):
        st, _ = _run_classify(
            leerie, tmp_path, monkeypatch,
            [_answer(leerie, {**CONTRADICTED, "item": "no regressions"}),
             _answer(leerie, WHOLE)])
        assert leerie._test_id_diff_item(st.data["required_items"][0]) is True

    def test_a_contradiction_left_after_the_rounds_stops_the_run(
            self, leerie, tmp_path, monkeypatch):
        died: list[str] = []

        def fake_die(msg, code=1):
            died.append(msg)
            raise SystemExit(code)
        monkeypatch.setattr(leerie, "die", fake_die)
        with pytest.raises(SystemExit):
            _run_classify(leerie, tmp_path, monkeypatch,
                          [_answer(leerie, CONTRADICTED)])
        assert len(died) == 1
        assert "ITEM_CONTRADICTION: required_items[0]" in died[0]
        assert "resume" in died[0]
        (state,) = (tmp_path / ".leerie").rglob("state.json")
        assert "required_items" not in json.loads(state.read_text())
