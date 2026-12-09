"""A sample's own word never skips the item's decided readings (DESIGN §8,
#1010).

Measured (#1010): a person answered `no` to a falsifier sample's contested
reading of an item. After the resume, a new sample of the same item asserted
the same behaviour but typed `reading_settled: true`, so it was never matched
against the person's answer. B* confirmed its probe, the item read unmet, and
the re-drive committed the behaviour the person had declined. Now once an
item has any decided reading, every confirmed sample of it is the resolver's
question, shown those readings, whatever its own `reading_settled` — through
the real `_run_delivery_detection` path, only `claude_p` stubbed."""
from __future__ import annotations

import json

import pytest

from tests.test_delivery_detection import ITEMS
from tests.test_falsifier_reading_settled import (_answer, _detect,
                                                  _one_run, _reading_qs,
                                                  _same, _stub)

# The person's earlier question about item 0, asked on another commit.
Q0 = "intent-reading-i0-s0-0123456789ab"
DECLINED_CASE = "test_add_withholds_the_sum_when_a_read_failed"


def _decided_by_a_person(st, item_text: str = ITEMS[0]["item"],
                         answer: str = "no") -> None:
    st.data.setdefault("intent_questions", {})[Q0] = {
        "source": "reading",
        "question": "Does the task require the behaviour this probe asserts?",
        "context": {"name": "i0", "sha": "0123456789ab" * 3,
                    "item_index": 0, "item_text": item_text,
                    "settled_readings": [],
                    "sample": {"case_name": DECLINED_CASE,
                               "assertion_quote": "assert add(2, 3) != 5",
                               "reason": "a read failed"}},
        "verdict": {**_answer("no", status="unsettled"),
                    "trusted": True}}
    st.data.setdefault("answers", {})[Q0] = answer
    st.save()


def _resolver_calls(calls: list[dict]) -> list[dict]:
    return [c for c in calls if c["schema_key"] == "intent_resolver"]


class TestASelfSettledSampleIsMatchedAgainstTheDecidedReadings:
    def test_a_persons_no_decides_a_later_self_settled_sample(
            self, leerie, tmp_path, monkeypatch):
        """The issue's shape: the item's reading was answered `no` by a
        person; a new sample types its reading settled with no conflict and
        B* confirms its probe. The resolver is shown the person's reading,
        names it, and the person's `no` decides: item 0 is not unmet."""
        st, caps, head = _one_run(leerie, tmp_path, monkeypatch)
        _decided_by_a_person(st)
        calls = _stub(leerie, monkeypatch, st,
                      {"reading_settled": True, "conflicts_with": []},
                      _same(_answer("yes", status="unsettled",
                                    task_asks="all"), Q0))
        gate, row0, smp = _detect(leerie, st, caps)
        assert smp["gates"]["fails_under_bstar"] is True
        assert smp["confirmed"] is False
        q1 = f"intent-reading-i0-s0-{head[:12]}"
        assert smp["reading"] == {
            "reading_settled": True, "conflicts": [], "stated_by": [],
            "qid": q1, "decision": "no"}
        assert row0["falsifier"]["confirmed"] is False
        assert 0 not in [u["item_index"] for u in gate["unmet_final"]]
        qs = _reading_qs(st)
        assert qs[q1]["context"]["settled_readings"] == [Q0]
        assert qs[q1]["verdict"]["same_reading_as"] == Q0
        assert leerie._intent_decision(st, q1) == "no"
        assert leerie._intent_decided_by(st, q1) == "user"
        (asked,) = _resolver_calls(calls)
        assert f"[{Q0}] decided no by user." in asked["user_prompt"]
        assert DECLINED_CASE in asked["user_prompt"]
        # The question says why a self-settled sample is asked at all.
        assert ("the falsifier judged its reading settled, while the item "
                "already has readings decided" in qs[q1]["question"])

    def test_a_reversal_of_a_persons_no_is_asked_not_applied(
            self, leerie, tmp_path, monkeypatch):
        """The resolver names the person's reading and answers `yes`,
        settled and trusted: two settled answers disagree, so the run asks a
        person (unattended, exit 10) instead of confirming the sample."""
        st, caps, head = _one_run(leerie, tmp_path, monkeypatch)
        _decided_by_a_person(st)
        _stub(leerie, monkeypatch, st,
              {"reading_settled": True, "conflicts_with": []},
              _same(_answer("yes", task_asks="all"), Q0))
        with pytest.raises(SystemExit) as ex:
            _detect(leerie, st, caps)
        assert ex.value.code == leerie.EXIT_NEEDS_ANSWERS
        q1 = f"intent-reading-i0-s0-{head[:12]}"
        v1 = _reading_qs(st)[q1]["verdict"]
        assert v1["reverses"] == {"qid": Q0, "decision": "no"}
        assert leerie._intent_decision(st, q1) is None
        pending = json.loads(
            (st.path.parent / "pending-questions.json").read_text())
        assert [p["id"] for p in pending["questions"]] == [q1]

    def test_a_different_reading_is_answered_on_its_own(
            self, leerie, tmp_path, monkeypatch):
        """The resolver, shown the person's reading, finds this sample asks
        another thing: its own settled `yes` confirms it, and item 0 reads
        unmet."""
        st, caps, head = _one_run(leerie, tmp_path, monkeypatch)
        _decided_by_a_person(st)
        _stub(leerie, monkeypatch, st,
              {"reading_settled": True, "conflicts_with": []},
              _same(_answer("yes", task_asks="all"), ""))
        gate, _row0, smp = _detect(leerie, st, caps)
        assert smp["confirmed"] is True
        assert smp["reading"]["decision"] == "yes"
        assert [u["item_index"] for u in gate["unmet_final"]] == [0]

    def test_another_items_decided_reading_asks_nothing(
            self, leerie, tmp_path, monkeypatch):
        """A reading decided for another item is not this item's: the
        self-settled sample is confirmed as before, no question asked."""
        st, caps, _h = _one_run(leerie, tmp_path, monkeypatch)
        _decided_by_a_person(st, item_text=ITEMS[3]["item"])
        _stub(leerie, monkeypatch, st,
              {"reading_settled": True, "conflicts_with": []}, None)
        gate, _row0, smp = _detect(leerie, st, caps)
        assert smp["confirmed"] is True and "reading" not in smp
        assert [u["item_index"] for u in gate["unmet_final"]] == [0]
        assert list(_reading_qs(st)) == [Q0]
