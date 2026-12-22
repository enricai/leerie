"""Two probes conflict on an exact line only when their inputs lie on one
side of it (DESIGN §8 *A confirmed probe's reading is the task's to settle*,
point 8; #1424).

Measured on a measurement run (leerie 0.113.410): all three
`probe_tradeoff_judge` draws on a pair found opposite outcomes on a line the
task states, exactly, on the new probe's side, and the kept probe was
withdrawn as evidence. The kept probe's input lay on one side of the
property the judge named and the new probe's on the other, so the code that
decides the line passes both. Now the judge places each probe's own input on
the property, with a quote code finds in that probe's file, and a pair is
opposed — decided by its line, withdrawing a kept probe, settling a line —
only with both inputs on one side when the line is exact.

Through the real `_run_delivery_detection` / `_falsify_items` path where a
verdict is formed, only `claude_p` stubbed. Synthetic text.
"""
from __future__ import annotations

import pytest

from tests.test_opposite_probes_never_both_enforced import _stated
from tests.test_probe_tradeoff import (KEPT_CASE, NEW_QUOTE, _detect, _pair,
                                       _stub, _watched_run)
from tests.test_probe_tradeoff_agreement import _answer, _draws_stub

# The #1424 shape: stated, exact, on the new probe's side, every draw — but
# the kept probe's input lies on the other side of the property.
APART = _stated("new") | {"kept_input_has_property": False}


class TestInputsOnTwoSidesOfAnExactLine:
    def test_no_kept_probe_is_withdrawn(self, leerie, tmp_path, monkeypatch):
        st, caps, _h = _watched_run(leerie, tmp_path, monkeypatch)
        _stub(leerie, monkeypatch, st, _answer(APART))
        gate, _row0, smp = _detect(leerie, st, caps)
        assert smp["confirmed"] is True
        assert smp["tradeoff"]["withdrew"] == []
        # The kept probe is still the run's regression watch.
        (watched,) = leerie._ratchet_watch(st)[3]
        assert watched["sample"]["case_name"] == KEPT_CASE
        (v,) = st.data["probe_tradeoffs"]
        assert "withdrew" not in v
        (p,) = v["pairs"]
        assert (p["status"], p["withdraws_kept"], p["same_side"]) == (
            "holds", False, False)
        assert [u["item_index"] for u in gate["unmet_final"]] == [0]
        assert all("withdrawn" not in line
                   for line in leerie._pr_probe_tradeoff_lines(st.data))

    def test_one_side_still_withdraws_it(self, leerie, tmp_path,
                                         monkeypatch):
        """The control: the same answer with both inputs on one side is the
        #910 conflict, and the kept probe goes."""
        st, caps, _h = _watched_run(leerie, tmp_path, monkeypatch)
        _stub(leerie, monkeypatch, st, _answer(_stated("new")))
        _gate, _row0, smp = _detect(leerie, st, caps)
        (p,) = st.data["probe_tradeoffs"][0]["pairs"]
        assert (p["status"], p["same_side"], p["withdraws_kept"]) == (
            "holds", True, True)
        assert smp["tradeoff"]["withdrew"] == [3]
        assert leerie._ratchet_watch(st) == {}

    def test_a_majority_decides_the_sides(self, leerie, tmp_path,
                                          monkeypatch):
        """One draw of three puts the inputs on one side: no majority does,
        so the pair is not opposed (DESIGN §8 point 7)."""
        st, caps, _h = _watched_run(leerie, tmp_path, monkeypatch)
        _draws_stub(leerie, monkeypatch, st, [
            _answer(_stated("new")), _answer(APART), _answer(APART)])
        _gate, _row0, smp = _detect(leerie, st, caps)
        assert smp["tradeoff"]["withdrew"] == []
        (p,) = st.data["probe_tradeoffs"][0]["pairs"]
        assert p["withdraws_kept"] is False
        assert [d["same_side"] for d in p["draws"]] == [True, False, False]
        assert p["same_side"] is False


class TestTheStatus:
    @pytest.mark.parametrize("over, status", [
        # Exact line, inputs on two sides: both pass on one tree.
        ({"line_stated": True, "line_exact": True, "line_side": "new",
          "same_side": False}, "holds"),
        ({"line_stated": True, "line_exact": True, "line_side": "kept",
          "same_side": False}, "holds"),
        ({"line_stated": False, "line_exact": True, "same_side": False},
         "holds"),
        # The same lines with both inputs on one side conflict.
        ({"line_stated": True, "line_exact": True, "line_side": "kept",
          "same_side": True}, "yields"),
        ({"line_stated": False, "line_exact": True, "same_side": True},
         "pulls"),
        # A line estimated, not decided: the sides are estimates, it pulls
        # (the #793 shape).
        ({"line_stated": True, "line_exact": False, "line_side": "new",
          "same_side": False}, "pulls"),
    ])
    def test_sides_decide_only_an_exact_line(self, leerie, over, status):
        assert leerie._probe_tradeoff_status(_pair(**over), []) == status


class TestTheInputQuotes:
    def test_an_opposed_pair_quotes_each_input_from_its_probe(self, leerie):
        new_src = f"def test_x():\n    {NEW_QUOTE}\n"
        kept_src = "def test_y():\n    assert add(-2, -3) == -5\n"
        assert leerie._probe_tradeoff_check(_pair(), new_src, kept_src,
                                            []) == []
        fails = leerie._probe_tradeoff_check(
            _pair(kept_input_quote="add(9, 9)"), new_src, kept_src, [])
        assert fails == ["kept_input_quote not found in its probe: "
                         "add(9, 9)"]
        assert leerie._probe_tradeoff_check(
            _pair(new_input_quote=""), new_src, kept_src, []) == [
                "no new_input_quote"]
        # Outcomes not opposite: no input is placed, none is quoted.
        assert leerie._probe_tradeoff_check(
            _pair(opposite_outcomes=False, new_input_quote="",
                  kept_input_quote=""), new_src, kept_src, []) == []


class TestASettledLine:
    def test_a_pair_that_does_not_conflict_settles_no_line(self, leerie):
        """A pair whose inputs lie on two sides of a stated exact line
        states no side for a pair linked to it."""
        class St:
            data = {"probe_tradeoffs": [{"pairs": [
                {**_pair(line_stated=True, line_exact=True, line_side="kept",
                         same_side=False), "id": "a", "failures": []}]}]}
        b = {**_pair(same_side=True), "id": "b", "failures": [],
             "same_line_as": "a"}
        assert leerie._probe_tradeoff_line_settled(St(), b) is None
        St.data["probe_tradeoffs"][0]["pairs"][0]["same_side"] = True
        assert leerie._probe_tradeoff_line_settled(St(), b) == ("a", "kept")
