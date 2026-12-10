"""A line is settled once per item and kept probe, not once per probe file
(DESIGN §8, #925).

Measured (#925, leerie 0.113.162–0.113.184): every fresh falsifier sample of
one item wrote a new probe file, so `probe_tradeoff_judge` was asked afresh
about the same item, kept probe and separating property, shown none of its
earlier answers. Two answers found the line stated in the item's own words
(verified quote) and the intent resolver settled the item's reading `yes`;
the last two draws, on the tree that shipped, said `pulls`, both samples B*
confirmed failing were dropped as trade-offs, and the run ended `done` with
the item `met`.

Through the real `_run_delivery_detection` / `_falsify_items` and the
re-drive's `_redrive_falsify_met`, only `claude_p` stubbed. Item 0 is the
probed item, item 3's probe the one the run kept. Each pass writes a probe
whose source differs, so each is a fresh draw, never the cached verdict.
"""
from __future__ import annotations

import asyncio
import subprocess

from tests.test_delivery_detection import (EFFORTS, MODELS, PROBE_SRC, _claim,
                                           _demonstrate, _falsifier_stub)
from tests.test_falsifier_reading_settled import _answer
from tests.test_probe_tradeoff import (PROPERTY, _detect, _judge_calls,
                                       _one_verdicts_draws, _pair,
                                       _watched_run)

# The task's words state the line, exactly, on the kept probe's side.
STATED_KEPT = _pair(line_stated=True, line_exact=True, line_side="kept",
                    task_quote="add(2, 3) returns 5", same_line_as="")


def _src(n: int) -> str:
    return PROBE_SRC + f"\n# sample {n}\n"


def _stub(leerie, monkeypatch, st, judge: dict, *, src: str,
          contested: bool = False, resolver: dict | None = None) -> list:
    """Item 0's sample demonstrates with probe source `src` (its reading
    contested when `contested`); every other item's concedes. The trade-off
    judge answers `judge`, the intent resolver `resolver`."""
    def behave(kw, n):
        if "falsifier-i0-" in kw["sid"]:
            return {**_demonstrate(kw, n, src=src),
                    "reading_settled": not contested,
                    "conflicts_with": [], "stated_by": []}
        return _claim(verdict="could_not_demonstrate", probe_path="",
                      reading_settled=True, conflicts_with=[], stated_by=[])
    calls = _falsifier_stub(leerie, monkeypatch, st, behave)
    inner = leerie.claude_p

    async def with_judges(**kw):
        if kw["schema_key"] == "probe_tradeoff_judge":
            calls.append(kw)
            return judge
        if kw["schema_key"] == "intent_resolver":
            calls.append(kw)
            return resolver
        return await inner(**kw)
    monkeypatch.setattr(leerie, "claude_p", with_judges)
    return calls


def _recheck(leerie, st, caps) -> dict:
    """The re-drive's re-check of item 0, met so far, on staging: a fresh
    `_falsify_items` pass."""
    out = {0: {"unmet": False, "by": [], "evidence": ""}}
    asyncio.run(leerie._redrive_falsify_met(
        st, caps, MODELS, EFFORTS, leerie._staging_path(st.run_dir), out))
    return out[0]


def _pulls_naming(pid: str) -> dict:
    return {"pairs": [_pair(same_line_as=pid, line_side="neither")],
            "explanation": "they pull"}


class TestALineFoundStatedStaysStated:
    """A line found stated and exact on the new probe's side is settled by
    #910's withdrawal: the kept probe leaves the watched set, and no later
    sample is compared with it. A line found stated on the KEPT probe's
    side withdraws nothing, so later samples meet it again: they are
    decided on the settled side, never on a later draw's `pulls`."""

    def test_a_later_draw_saying_pulls_is_decided_on_the_settled_side(
            self, leerie, tmp_path, monkeypatch):
        st, caps, _h = _watched_run(leerie, tmp_path, monkeypatch)
        _stub(leerie, monkeypatch, st,
              {"pairs": [STATED_KEPT], "explanation": "stated"}, src=_src(1))
        _gate, _row0, smp = _detect(leerie, st, caps)
        assert smp["tradeoff"]["status"] == "yields"
        (first,) = st.data["probe_tradeoffs"]
        (p1,) = first["pairs"]
        assert p1["id"] == f"{first['key']}-k0"
        assert first["item_text"] == leerie._item_text_parts(
            st.data["required_items"][0])[0]

        calls = _stub(leerie, monkeypatch, st, _pulls_naming(p1["id"]),
                      src=_src(2))
        row = _recheck(leerie, st, caps)
        call = _one_verdicts_draws(leerie, calls)
        prompt = call["user_prompt"]
        # The judge was shown the earlier answer, with its quote.
        assert (f"[{p1['id']}] separating property: {PROPERTY}; "
                "line_stated: true; line_exact: true; task_quote: "
                "\"add(2, 3) returns 5\"; explanation: stated") in prompt
        assert "set same_line_as to the id" in prompt
        assert row["unmet"] is False
        assert row["falsifier"]["samples"][0]["tradeoff"]["status"] \
            == "yields"
        second = st.data["probe_tradeoffs"][1]
        assert second["key"] != first["key"]
        (p2,) = second["pairs"]
        assert (p2["status"], p2["drawn_status"], p2["line_settled_by"],
                p2["same_line_as"], p2["failures"]) == (
            "yields", "pulls", p1["id"], p1["id"], [])
        assert second["status"] == "yields"

        # A third draw names the second answer, not the first: the same
        # line, so still settled by the first.
        _stub(leerie, monkeypatch, st, _pulls_naming(p2["id"]), src=_src(3))
        _recheck(leerie, st, caps)
        (p3,) = st.data["probe_tradeoffs"][2]["pairs"]
        assert (p3["status"], p3["line_settled_by"]) == ("yields", p1["id"])

    def test_a_reused_verdict_is_decided_on_a_line_settled_since(
            self, leerie, tmp_path, monkeypatch):
        """A sample whose probe is byte-identical to an earlier one reuses
        that verdict without a call. When the earlier draw said `pulls` and
        a later answer on the same line settled it, the reused verdict is
        decided on that answer: the cache is no way back to a draw the line
        overruled."""
        st, caps, _h = _watched_run(leerie, tmp_path, monkeypatch)
        _stub(leerie, monkeypatch, st, _pulls_naming(""), src=_src(1))
        _detect(leerie, st, caps)
        first = st.data["probe_tradeoffs"][0]
        (p1,) = first["pairs"]
        assert p1["status"] == "pulls"

        _stub(leerie, monkeypatch, st,
              {"pairs": [{**STATED_KEPT, "same_line_as": p1["id"]}],
               "explanation": "stated"}, src=_src(2))
        _recheck(leerie, st, caps)

        calls = _stub(leerie, monkeypatch, st, _pulls_naming(""),
                      src=_src(1))
        row = _recheck(leerie, st, caps)
        assert _judge_calls(calls) == []
        assert len(st.data["probe_tradeoffs"]) == 2
        t = row["falsifier"]["samples"][0]["tradeoff"]
        assert (t["key"], t["status"]) == (first["key"], "yields")
        (p1,) = st.data["probe_tradeoffs"][0]["pairs"]
        (p2,) = st.data["probe_tradeoffs"][1]["pairs"]
        assert (p1["status"], p1["drawn_status"], p1["line_settled_by"]) \
            == ("yields", "pulls", p2["id"])
        assert st.data["probe_tradeoffs"][0]["status"] == "yields"


class TestAReadingSettledYesIsNotATradeoff:
    def test_a_draw_matching_a_yes_reading_holds(self, leerie, tmp_path,
                                                 monkeypatch):
        """The resolver settled item 0's reading `yes` on an earlier sample;
        a later sample's draw, naming that reading as the same line, says
        `pulls`. The task was settled to require it: the item stays
        unmet."""
        st, caps, _h = _watched_run(leerie, tmp_path, monkeypatch)
        _stub(leerie, monkeypatch, st,
              {"pairs": [_pair(opposite_outcomes=False, same_line_as="")],
               "explanation": "same direction"},
              src=_src(1), contested=True,
              resolver=_answer("yes", task_asks="all"))
        _gate, _row0, smp = _detect(leerie, st, caps)
        qid = smp["reading"]["qid"]
        assert smp["reading"]["decision"] == "yes"
        # A later commit: a re-check on the same one replays the answered
        # sample instead of drawing a new one.
        staging = leerie._staging_path(st.run_dir)
        subprocess.run(["git", "-C", str(staging), "commit", "-q",
                        "--allow-empty", "-m", "a later round"], check=True)

        # The later sample is asked against the item's decided reading too
        # (DESIGN §8 *A sample's own word never skips the item's decided
        # readings*, #1010): the resolver names it as the same reading.
        calls = _stub(leerie, monkeypatch, st, _pulls_naming(qid),
                      src=_src(2),
                      resolver={**_answer("yes", task_asks="all"),
                                "same_reading_as": qid})
        row = _recheck(leerie, st, caps)
        (q2,) = [k for k, q in st.data["intent_questions"].items()
                 if k != qid and q.get("source") == "reading"]
        assert st.data["intent_questions"][q2]["verdict"][
            "same_reading_as"] == qid
        assert leerie._intent_decision(st, q2) == "yes"
        call = _one_verdicts_draws(leerie, calls)
        assert (f"READINGS OF ITEM 0 ALREADY DECIDED yes" in
                call["user_prompt"])
        assert f"[{qid}] case \"test_add_returns_the_sum\"" in \
            call["user_prompt"]
        assert row["unmet"] is True
        (p2,) = st.data["probe_tradeoffs"][1]["pairs"]
        assert (p2["status"], p2["drawn_status"], p2["line_settled_by"]) \
            == ("holds", "pulls", qid)


class TestOnlyASettledLineDecides:
    def test_a_line_found_unstated_still_pulls(self, leerie, tmp_path,
                                               monkeypatch):
        """Matched to an earlier answer that also found the line unstated:
        the trade-off stands, as before."""
        st, caps, _h = _watched_run(leerie, tmp_path, monkeypatch)
        _stub(leerie, monkeypatch, st, _pulls_naming(""), src=_src(1))
        _gate, _row0, smp = _detect(leerie, st, caps)
        assert smp["confirmed"] is False
        (p1,) = st.data["probe_tradeoffs"][0]["pairs"]
        _stub(leerie, monkeypatch, st, _pulls_naming(p1["id"]), src=_src(2))
        row = _recheck(leerie, st, caps)
        assert row["unmet"] is False
        (p2,) = st.data["probe_tradeoffs"][1]["pairs"]
        assert p2["status"] == "pulls" and "line_settled_by" not in p2

    def test_an_id_the_judge_was_not_shown_decides_nothing(
            self, leerie, tmp_path, monkeypatch):
        st, caps, _h = _watched_run(leerie, tmp_path, monkeypatch)
        _stub(leerie, monkeypatch, st, _pulls_naming("made-up-id"),
              src=_src(1))
        gate, _row0, smp = _detect(leerie, st, caps)
        assert smp["confirmed"] is True
        assert smp["tradeoff"]["status"] == "unsettled"
        (p1,) = st.data["probe_tradeoffs"][0]["pairs"]
        assert p1["failures"] == [
            "same_line_as \"made-up-id\" was not listed for this kept probe"]
        assert [u["item_index"] for u in gate["unmet_final"]] == [0]
