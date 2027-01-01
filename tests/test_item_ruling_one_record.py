"""A ruling on an item is one record, shown whole wherever the item goes
(DESIGN §8, #1567).

Measured on one repository's run (leerie 0.113.476): a split ruling on a
root-cause item required two lines of a function changed and, in its
decision, found a `?? ""` default fine as written. Ten minutes later two
falsifier samples of the same item asserted that `?? ""` must go; their
reading questions were asked with no earlier decision listed, the resolver
answered `yes`, and both probes were confirmed. The fixer was handed the
ruling's lines with no decision beside them and the probe that contradicted
it, changed the `?? ""`, and the ruled lines never changed.

Now every resolver question about an item lists the item's other decided
rulings, whatever asked them; any decided ruling makes a sample of the item
the resolver's question; and the hand-off of a ruled item carries the
ruling's decision. Driven through the real `_falsify_items` and
`_delivery_judge_unmet` → `_settle_reading_splits` paths, only `claude_p`
(and, for the split path, the resolver's checkout) stubbed.
"""
from __future__ import annotations

import asyncio

from tests.test_delivery_detection import ITEMS
from tests.test_falsifier_reading_settled import (EFFORTS, MODELS, _one_run,
                                                  _reading_qs, _stub)
from tests.test_split_ruling_binds_ruled_lines import World, _split

RULING = "intent-split-0-aaaaaaaaaaaaaaaa"
DECISION = ("Yes. The gate on line 1 drops the walk; the default on line 2 "
            "is fine as written.")
GATE = "    if not signal: return None"
DEFAULT = '    value = lookup(list) or ""'


def _decided_split(leerie, st, *, answer: str = "yes",
                   lines_required: list[int] = (1,)) -> None:
    """Item 0 carries a split ruling the resolver settled: of its two lines
    it requires the first changed and finds the second fine as written."""
    st.data.setdefault("intent_questions", {})[RULING] = {
        "source": "split", "question": "split question",
        "context": {"item_index": 0, "lines": [
            {"path": "src/walk.py", "text": GATE, "sha": "a" * 40,
             "first": 4, "last": 4},
            {"path": "src/walk.py", "text": DEFAULT, "sha": "a" * 40,
             "first": 9, "last": 9}],
            "unmet_parts": [], "reads": []},
        "verdict": {"decision": DECISION, "answer": answer,
                    "task_asks": "part", "base_has_it": False,
                    "status": "settled", "trusted": True,
                    "evidence": [{"source": "task", "quote": "q",
                                  "locator": "task", "ok": True}],
                    "lines_required": list(lines_required),
                    "lines_witness": []}}
    st.save()
    assert leerie._intent_decision(st, RULING) == answer


def _faithful(leerie, monkeypatch, calls):
    """The resolver as measured on the recorded question: `no` when the
    ruling that found the default fine is in front of it, else `yes`."""
    inner = leerie.claude_p

    async def resolver(**kw):
        if kw["schema_key"] == "intent_resolver":
            calls.append(kw)
            ans = "no" if DECISION in kw["user_prompt"] else "yes"
            return {"task_asks": "none", "base_has_it": False,
                    "decision": f"{ans}: the ruling decides it",
                    "answer": ans, "status": "settled",
                    "lines_required": [], "lines_witness": [],
                    "same_reading_as": "",
                    "evidence": [{"source": "task",
                                  "quote": "make add return the sum",
                                  "locator": "task"}]}
        return await inner(**kw)
    monkeypatch.setattr(leerie, "claude_p", resolver)


def _detect(leerie, st, caps):
    asyncio.run(leerie._run_delivery_detection(
        st.run_dir, st, caps, MODELS, EFFORTS))
    gate = st.data["delivery_gate"]
    row0 = next(r for r in gate["items"] if r["item_index"] == 0)
    return gate, row0["falsifier"]["samples"][0]


class TestAProbeARulingContradictsIsNotHanded:
    def test_a_self_settled_sample_is_asked_with_the_ruling_and_dropped(
            self, leerie, tmp_path, monkeypatch):
        """The sample types its own reading settled and names no conflict —
        before, it was confirmed on its own say-so. The item's decided split
        ruling makes it the resolver's question; the question shows the
        ruling's lines, marked from its typed numbers, and its decision; the
        resolver's `no` leaves the probe unconfirmed, so no note hands it."""
        st, caps, _head = _one_run(leerie, tmp_path, monkeypatch)
        _decided_split(leerie, st)
        calls = _stub(leerie, monkeypatch, st,
                      {"reading_settled": True, "conflicts_with": []}, None)
        _faithful(leerie, monkeypatch, calls)
        gate, smp = _detect(leerie, st, caps)
        (qid,) = _reading_qs(st)
        assert smp["reading"]["qid"] == qid
        assert smp["reading"]["decision"] == "no"
        assert smp["confirmed"] is False
        assert 0 not in [u["item_index"] for u in gate["unmet_final"]]
        (asked,) = [c for c in calls if c["schema_key"] == "intent_resolver"]
        prompt = asked["user_prompt"]
        assert "RULINGS ALREADY DECIDED ON THIS ITEM" in prompt
        assert (f"  (the task requires it changed) src/walk.py:4: "
                f"{GATE.strip()}") in prompt
        assert (f"  (fine as written) src/walk.py:9: {DEFAULT.strip()}"
                in prompt)
        assert f"  answered yes by resolver: {DECISION}" in prompt
        assert "never name one in same_reading_as" in prompt
        # The split is no reading the question lists for `same_reading_as`.
        assert _reading_qs(st)[qid]["context"]["settled_readings"] == []
        notes, _records = leerie._redrive_item_notes(
            gate["unmet_final"], {}, len(ITEMS), gate["items"],
            shown_idx=[1])
        assert [n for n in notes if n.get("probe")] == []
        assert 0 not in [n["item_index"] for n in notes]

    def test_a_ruling_requiring_what_the_probe_asserts_keeps_it(
            self, leerie, tmp_path, monkeypatch):
        """The same listing, when the ruling agrees with the probe, leaves
        the probe confirmed: the record decides, not its presence."""
        st, caps, _head = _one_run(leerie, tmp_path, monkeypatch)
        _decided_split(leerie, st)
        st.data["intent_questions"][RULING]["verdict"]["decision"] = (
            "Yes. Both lines must change.")
        st.save()
        calls = _stub(leerie, monkeypatch, st,
                      {"reading_settled": True, "conflicts_with": []}, None)
        _faithful(leerie, monkeypatch, calls)
        gate, smp = _detect(leerie, st, caps)
        assert smp["confirmed"] is True
        assert smp["reading"]["decision"] == "yes"
        assert [u["item_index"] for u in gate["unmet_final"]] == [0]

    def test_no_ruling_no_question(self, leerie, tmp_path, monkeypatch):
        """An item with no decided ruling: a self-settled sample is
        confirmed as before, and the resolver is never asked."""
        st, caps, _head = _one_run(leerie, tmp_path, monkeypatch)
        _stub(leerie, monkeypatch, st,
              {"reading_settled": True, "conflicts_with": []}, None)
        gate, smp = _detect(leerie, st, caps)
        assert smp["confirmed"] is True and "reading" not in smp
        assert _reading_qs(st) == {}


class TestAHandOffCarriesTheDecision:
    def test_a_yes_rulings_evidence_carries_its_decision(
            self, leerie, tmp_path, monkeypatch):
        w = World(leerie, tmp_path, monkeypatch)
        unmet, _d = _split(w)
        (entry,) = unmet
        assert entry["evidence"].startswith("intent ruling intent-split-0-")
        assert "src/ruled.py: from .lib import thing" in entry["evidence"]
        assert entry["evidence"].endswith(
            " — the ruling's decision: yes: only the source import")

    def test_a_persons_answer_hands_no_resolver_reasoning(
            self, leerie, tmp_path, monkeypatch):
        """The decision text is the resolver's only while its answer is the
        one that stands."""
        st, _caps, _head = _one_run(leerie, tmp_path, monkeypatch)
        _decided_split(leerie, st)
        assert leerie._ruling_decision(st, RULING) == DECISION
        st.data["answers"] = {RULING: "no"}
        assert leerie._ruling_decision(st, RULING) == ""


class TestEveryQuestionSeesTheItemsRulings:
    def test_a_split_question_is_shown_a_decided_reading(
            self, leerie, tmp_path, monkeypatch):
        """The other direction: a ruling on the item's lines asked after a
        reading was decided is shown that reading."""
        w = World(leerie, tmp_path, monkeypatch)
        w.st.data["intent_questions"] = {
            "intent-reading-i0-s0-bbbbbbbbbbbb": {
                "source": "reading", "question": "reading question",
                "context": {"item_index": 0, "item_text": "x",
                            "settled_readings": [],
                            "sample": {"case_name": "imports use the alias",
                                       "assertion_quote":
                                       "assert uses_alias(src)"}},
                "verdict": {"decision": "yes: every source import",
                            "answer": "yes", "status": "settled",
                            "trusted": True, "evidence": []}}}
        _split(w)
        assert ("[intent-reading-i0-s0-bbbbbbbbbbbb] asked whether the task "
                "requires the behaviour a probe asserts — its case \"imports "
                "use the alias\", its failing assertion: "
                "assert uses_alias(src)") in w.prompts[0]
        assert ("  answered yes by resolver: yes: every source import"
                in w.prompts[0])

    def test_a_rulings_record_marks_a_no_and_its_witness(
            self, leerie, tmp_path, monkeypatch):
        st, _caps, _head = _one_run(leerie, tmp_path, monkeypatch)
        _decided_split(leerie, st, answer="no", lines_required=[])
        st.data["intent_questions"][RULING]["verdict"]["lines_witness"] = [1]
        (rec,) = leerie._item_rulings(st, 0)
        assert f"  (shows the item unmet at other code) src/walk.py:4" in rec
        assert f"  (fine as written) src/walk.py:9" in rec
        assert leerie._item_rulings(st, 1) == []
        assert leerie._item_rulings(st, 0, {RULING}) == []

    def test_a_set_aside_is_a_ruling_on_its_lines_only_on_a_no(
            self, leerie, tmp_path, monkeypatch):
        """A set-aside's `yes` asks to resolve the finding in any way the
        task allows, no claim that its lines must change (DESIGN §8 rule
        6): it is never listed as one. Its `no` is, its lines fine."""
        st, _caps, _head = _one_run(leerie, tmp_path, monkeypatch)
        _decided_split(leerie, st, answer="yes")
        q = st.data["intent_questions"].pop(RULING)
        sid = "intent-finding-unmet-0"
        st.data["intent_questions"][sid] = {**q, "source": "set_aside"}
        assert leerie._item_rulings(st, 0) == []
        _decided_split(leerie, st, answer="no", lines_required=[])
        q = st.data["intent_questions"].pop(RULING)
        st.data["intent_questions"][sid] = {**q, "source": "set_aside"}
        (rec,) = leerie._item_rulings(st, 0)
        assert rec.startswith(f"[{sid}] asked of these lines")
        assert f"  (fine as written) src/walk.py:4: {GATE.strip()}" in rec
        assert f"  (fine as written) src/walk.py:9: {DEFAULT.strip()}" in rec
        assert "  answered no by resolver" in rec
