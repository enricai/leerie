"""A trade-off rests on agreement, never on one draw (DESIGN §8 *A confirmed
probe's reading is the task's to settle*, point 7; #1025).

Measured on a finished run (leerie 0.113.223): the one `probe_tradeoff_judge`
draw on a pair returned `opposite_outcomes` true while its own explanation
said the two probes are compatible, and three other draws on the same kept
probe and the same assertion said false. Code took the one draw's fields:
the pair pulled, a confirmed failing probe was dropped from its item's
unmet evidence and from every re-drive, and the PR listed a trade-off that
does not exist. Now the judge is drawn `PROBE_TRADEOFF_SAMPLES` times and
every fact a pair is decided on is the one a strict majority of the draws
gives.

Through the real `_run_delivery_detection` / `_falsify_items` path, only
`claude_p` stubbed; each draw answers by its index (`-s<n>` in its sid).
Item 0 is the probed item, item 3 the item whose probe the run kept.
Synthetic text.
"""
from __future__ import annotations

import re

import pytest

from tests.test_delivery_detection import _claim, _demonstrate, _falsifier_stub
from tests.test_opposite_probes_never_both_enforced import TASK_QUOTE, _stated
from tests.test_probe_tradeoff import _detect, _pair, _watched_run

PULL = _pair()                                   # opposite, line unstated
COMPATIBLE = _pair(opposite_outcomes=False)      # same entry, no opposition


def _draws_stub(leerie, monkeypatch, st, answers: list) -> list:
    """Item 0's sample demonstrates; every other item's concedes. Draw `n`
    of the trade-off judge answers `answers[n]` (a dict, or an exception to
    raise); a call whose sid names no draw is answered as draw 0."""
    def behave(kw, n):
        if "falsifier-i0-" in kw["sid"]:
            return {**_demonstrate(kw, n), "reading_settled": True,
                    "conflicts_with": [], "stated_by": []}
        return _claim(verdict="could_not_demonstrate", probe_path="",
                      reading_settled=True, conflicts_with=[], stated_by=[])
    calls = _falsifier_stub(leerie, monkeypatch, st, behave)
    inner = leerie.claude_p

    async def with_judge(**kw):
        if kw["schema_key"] == "probe_tradeoff_judge":
            calls.append(kw)
            m = re.search(r"-s(\d+)$", kw["sid"])
            ans = answers[int(m.group(1)) if m else 0]
            if isinstance(ans, BaseException):
                raise ans
            return ans
        return await inner(**kw)
    monkeypatch.setattr(leerie, "claude_p", with_judge)
    return calls


def _answer(pair: dict) -> dict:
    return {"pairs": [pair], "explanation": "x"}


class TestOneDrawRemovesNoEvidence:
    def test_one_opposed_draw_of_three_is_no_tradeoff(
            self, leerie, tmp_path, monkeypatch):
        """#1025's shape: one draw says the probes pull, two say they are
        compatible. The new probe stays confirmed unmet evidence, nothing is
        listed for a person, and every draw is recorded."""
        st, caps, _h = _watched_run(leerie, tmp_path, monkeypatch)
        calls = _draws_stub(leerie, monkeypatch, st, [
            _answer(PULL), _answer(COMPATIBLE), _answer(COMPATIBLE)])
        gate, row0, smp = _detect(leerie, st, caps)
        assert smp["confirmed"] is True
        assert smp["tradeoff"]["status"] == "holds"
        assert smp["tradeoff"]["pulls_against"] == []
        assert row0["falsifier"]["confirmed"] is True
        assert [u["item_index"] for u in gate["unmet_final"]] == [0]
        (v,) = st.data["probe_tradeoffs"]
        (p,) = v["pairs"]
        assert (p["status"], p["opposite_outcomes"], p["withdraws_kept"]) == (
            "holds", False, False)
        assert [d["status"] for d in p["draws"]] == ["pulls", "holds",
                                                     "holds"]
        assert leerie._pr_probe_tradeoff_lines(st.data) == []
        judge = [c for c in calls
                 if c["schema_key"] == "probe_tradeoff_judge"]
        assert len(judge) == leerie.PROBE_TRADEOFF_SAMPLES == 3
        assert len({c["sid"] for c in judge}) == 3
        assert len({c["user_prompt"] for c in judge}) == 1

    def test_two_opposed_draws_of_three_pull(self, leerie, tmp_path,
                                             monkeypatch):
        st, caps, _h = _watched_run(leerie, tmp_path, monkeypatch)
        _draws_stub(leerie, monkeypatch, st, [
            _answer(COMPATIBLE), _answer(PULL), _answer(PULL)])
        gate, _row0, smp = _detect(leerie, st, caps)
        assert smp["confirmed"] is False
        assert smp["tradeoff"]["status"] == "pulls"
        assert smp["tradeoff"]["pulls_against"] == [3]
        assert 0 not in [u["item_index"] for u in gate["unmet_final"]]
        assert leerie._pr_probe_tradeoff_lines(st.data) != []

    def test_one_draw_saying_the_line_is_the_new_probes_withdraws_nothing(
            self, leerie, tmp_path, monkeypatch):
        """`withdraws_kept` takes the KEPT probe out: one draw saying the
        task's words decide the line for the new probe does not."""
        st, caps, _h = _watched_run(leerie, tmp_path, monkeypatch)
        _draws_stub(leerie, monkeypatch, st, [
            _answer(_stated("new")), _answer(COMPATIBLE),
            _answer(COMPATIBLE)])
        _gate, _row0, smp = _detect(leerie, st, caps)
        assert smp["confirmed"] is True
        assert smp["tradeoff"]["status"] == "holds"
        assert "withdrew" not in smp["tradeoff"] or \
            smp["tradeoff"]["withdrew"] == []
        (v,) = st.data["probe_tradeoffs"]
        (p,) = v["pairs"]
        # Two draws agree no line is stated; the one that states it decides
        # nothing.
        assert (p["withdraws_kept"], p["line_stated"], p["line_exact"]) == (
            False, False, False)
        assert p["line_side"] != "new"
        assert sorted(leerie._ratchet_watch(st)) == [3]

    def test_two_draws_saying_the_line_is_the_new_probes_withdraw_it(
            self, leerie, tmp_path, monkeypatch):
        st, caps, _h = _watched_run(leerie, tmp_path, monkeypatch)
        _draws_stub(leerie, monkeypatch, st, [
            _answer(_stated("new")), _answer(PULL), _answer(_stated("new"))])
        _gate, _row0, smp = _detect(leerie, st, caps)
        assert smp["confirmed"] is True
        assert smp["tradeoff"]["withdrew"] == [3]
        (v,) = st.data["probe_tradeoffs"]
        (p,) = v["pairs"]
        assert (p["status"], p["withdraws_kept"], p["line_side"],
                p["task_quote"]) == ("holds", True, "new", TASK_QUOTE)
        assert leerie._ratchet_watch(st) == {}

    def test_an_opposed_pair_whose_line_no_majority_states_pulls(
            self, leerie, tmp_path, monkeypatch):
        """Every draw finds the pair opposed, but they place the line three
        ways: no line is agreed, so it pulls and settles no line."""
        st, caps, _h = _watched_run(leerie, tmp_path, monkeypatch)
        _draws_stub(leerie, monkeypatch, st, [
            _answer(_stated("new")), _answer(_stated("kept")),
            _answer(PULL)])
        _gate, _row0, smp = _detect(leerie, st, caps)
        assert smp["confirmed"] is False
        assert smp["tradeoff"]["status"] == "pulls"
        (v,) = st.data["probe_tradeoffs"]
        (p,) = v["pairs"]
        assert (p["line_stated"], p["line_exact"], p["line_side"]) == (
            False, False, "neither")
        assert leerie._probe_tradeoff_line_settled(st, p) is None

    @pytest.mark.parametrize("answers, confirmed, status", [
        # A failed draw votes for nothing: one pull is not a majority of 3.
        ([RuntimeError, PULL, COMPATIBLE], True, "holds"),
        # Two of three still agree with one draw failed.
        ([RuntimeError, PULL, PULL], False, "pulls"),
        # One draw answering verifiably decides nothing.
        ([RuntimeError, RuntimeError, PULL], True, "unsettled"),
    ])
    def test_a_failed_draw_votes_for_nothing(
            self, leerie, tmp_path, monkeypatch, answers, confirmed, status):
        st, caps, _h = _watched_run(leerie, tmp_path, monkeypatch)
        _draws_stub(leerie, monkeypatch, st, [
            leerie.WorkerError("the CLI died") if a is RuntimeError
            else _answer(a) for a in answers])
        _gate, _row0, smp = _detect(leerie, st, caps)
        assert (smp["confirmed"], smp["tradeoff"]["status"]) == (
            confirmed, status)
        (v,) = st.data["probe_tradeoffs"]
        assert "error" not in v
        assert [d is None for d in v["pairs"][0]["draws"]] == [
            a is RuntimeError for a in answers]


class TestTheAgreedFacts:
    def test_same_line_as_needs_a_majority(self, leerie):
        """One draw naming an earlier answer as the same line does not link
        the pair to it: a link reaches a settled line and decides the pair
        (DESIGN §8 point 6)."""
        a = {"pair": _pair(same_line_as="abc-k0"), "failures": []}
        b = {"pair": _pair(), "failures": []}
        pair, fails, _rec = leerie._probe_tradeoff_agree([a, b, b], 2)
        assert (pair["same_line_as"], fails) == ("", [])
        pair, _f, _rec = leerie._probe_tradeoff_agree([a, a, b], 2)
        assert pair["same_line_as"] == "abc-k0"

    def test_too_few_verified_draws_carry_the_failures(self, leerie):
        bad = {"pair": _pair(), "failures": ["new_quote not found"]}
        good = {"pair": _pair(), "failures": []}
        pair, fails, rec = leerie._probe_tradeoff_agree([bad, good, None], 2)
        assert (pair, fails) == ({}, ["new_quote not found"])
        assert [r and r["status"] for r in rec] == ["unsettled", "pulls",
                                                    None]

    def test_the_quotes_shown_are_of_a_draw_on_the_agreed_line(self, leerie):
        """No draw agrees on every fact (`same_line_as` splits), so the text
        comes from a draw on the agreed line: its task quote, not the empty
        one of a draw that found no line."""
        unstated = {"pair": _pair(same_line_as="abc-k0"), "failures": []}
        a = {"pair": _stated("new") | {"same_line_as": "abc-k1"},
             "failures": []}
        b = {"pair": _stated("new") | {"same_line_as": "abc-k2"},
             "failures": []}
        pair, fails, _rec = leerie._probe_tradeoff_agree([unstated, a, b], 2)
        assert fails == []
        assert (pair["line_stated"], pair["line_side"], pair["same_line_as"],
                pair["task_quote"]) == (True, "new", "", TASK_QUOTE)
