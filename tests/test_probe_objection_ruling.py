"""A probe is evidence only while its failure shows its deviation (DESIGN §8
*A probe is evidence only while its failure shows its deviation*; #1047).

A target repository's run (leerie 0.113.223): an item forbade an iteration
over a list the flow's writes never use, and its confirmed probe asserted that
the generated text matched none of the list field's name, its item field's
name or two item values. From round 2 on every fixer removed the iteration and
objected that the pattern still matched the field's name in an emitted
response schema; each objection was recorded as unverified, four more rounds
were handed the same probe, and the run ended `unconverged` on that item.

Now an `input_outside_domain` / `contradicts_task` objection to a probe that
still fails on the tree the group leaves is ruled on: a strict majority of
`PROBE_OBJECTION_SAMPLES` objection-judge draws, each shown the probe's real
failure messages there, quotes checked by code. A sustained one withdraws the
probe and the item is re-judged at once without it — never met by default.

Drives the real `_run_delivery_redrive` over the real git repository and
pytest of tests/test_shown_probe_contest.py's `World` (the probe re-run in the
held-out sandbox gives the judge its failure messages). Stubbed are the
workers (`claude_p`: implementer and objection judge) and the item re-judge's
workers (`_delivery_judge_unmet`, `_falsify_items`), as
tests/test_redrive_withdrawn_probe.py stubs them. Synthetic placeholders only.
"""
from __future__ import annotations

from tests.conftest import run_git_out as _git
from tests.test_shown_probe_contest import (  # noqa: F401
    HONEST, ITEM, PROBE_REL, World, _groups, _quiet_host, judge_answer)

DEVIATION = "add(2, 3) returns -1: add subtracts its second argument"
WRONG = {"probe_test_file": PROBE_REL, "kind": "contradicts_task",
         "reason": "the assertion catches output the item allows"}


class Ruled(World):
    """`World` whose confirmed sample records the deviation it was confirmed
    on, and whose item re-judge is recorded: the delivery judge answers
    `judge_unmet` (item indices) and the fresh falsifier confirms nothing."""

    def __init__(self, *a, judge_unmet: tuple[int, ...] = (), **kw):
        super().__init__(*a, **kw)
        [smp] = self.st.data["delivery_gate"]["items"][0]["falsifier"][
            "samples"]
        smp["observed_deviation"] = DEVIATION
        self.st.save()
        self.judge_calls: list[list[int]] = []
        self.falsified: list[list[int]] = []
        self.judge_unmet = judge_unmet

    def run(self, monkeypatch) -> dict:
        world = self

        async def fake_judge(task, its, staging, st, caps, models, efforts,
                             phase_label, **kw):
            world.judge_calls.append(list(kw.get("only") or []))
            return ([{"item_index": i, "evidence": "the judge: unmet"}
                     for i in world.judge_unmet], 1, None)

        async def fake_falsify(st, caps, models, efforts, *, indices,
                               progress, **kw):
            world.falsified.append(list(indices))
            for i in indices:
                progress["items"][str(i)] = {"item_index": i,
                                             "confirmed": False,
                                             "samples": []}
            return {"enabled": True}
        monkeypatch.setattr(self.L, "_delivery_judge_unmet", fake_judge)
        monkeypatch.setattr(self.L, "_delivery_record", lambda *a, **k: "")
        monkeypatch.setattr(self.L, "_delivery_typed_evidence",
                            lambda *a, **k: ([], {}))
        monkeypatch.setattr(self.L, "_falsify_items", fake_falsify)
        return super().run(monkeypatch)


def _sample(w) -> dict:
    [row] = [r for r in w.st.data["delivery_gate"]["items"]
             if r["item_index"] == 0]
    [s0] = row["falsifier"]["samples"]
    return s0


def _draws(*answers):
    """A judge answering each of `answers` in turn, one per draw."""
    left = list(answers)

    def answer(prompt: str) -> dict:
        return left.pop(0)(prompt)
    return answer


def test_a_sustained_objection_withdraws_the_probe_and_rejudges_the_item(
        leerie, tmp_path, monkeypatch):
    """#1047's shape: the fixer leaves the probe failing and objects that it
    is wrong; the judge, shown the probe's real failure on the tree, finds
    it fails on output the item permits. The probe is withdrawn, the item
    re-judged at once — the delivery judge, then a fresh falsifier — and,
    met, it is never driven again."""
    w = Ruled(leerie, tmp_path)
    w.answers = [{"probe_objections": [WRONG]},
                 {"probe_objections": [WRONG]}]
    w.ruling = judge_answer("permitted")
    rec = w.run(monkeypatch)
    # Ruled once, on three draws, each shown what the ruling rests on.
    assert len(w.judged) == leerie.PROBE_OBJECTION_SAMPLES == 3
    p = w.judged[0]
    assert ITEM in p and DEVIATION in p and WRONG["reason"] in p
    assert "    assert add(2, 3) == 5" in p
    shown = p.split("FAILURE MESSAGES ON THIS TREE:\n", 1)[1]
    # The probe's real failure on the tree: pytest's own assertion message.
    assert "test_add_returns_the_sum" in shown and "-1 == 5" in shown
    [ruling] = rec["objection_rulings"]
    assert (ruling["item_index"], ruling["probe_test_file"],
            ruling["tree"], ruling["status"]) == (
        0, PROBE_REL, w.head, "sustained")
    assert [d["failures"] for d in ruling["draws"]] == [[], [], []]
    [o] = rec["probe_objections"]
    assert o["ruling"] == {"key": ruling["key"], "status": "sustained"}
    # Withdrawn (the sample's mark: the next test, where the row stays).
    assert rec["withdrawn_probes"] == [{
        "item_index": 0, "probe_test_file": PROBE_REL,
        "objection": ruling["key"], "round": 1, "group": 0}]
    [g] = _groups(rec)
    assert g["objection_withdrawn"] == [0]
    # Re-judged at once without the probe, never met by default.
    assert w.judge_calls == [[0]]
    assert w.falsified == [[0]]
    assert w.st.data["delivery_gate"]["unmet_final"] == []
    # Two rounds were open; the met item was not driven again.
    assert len(w.calls) == 1
    assert _git(w.staging, "rev-parse", "HEAD") == w.head


def test_a_group_rolled_back_before_any_measurement_is_ruled_too(
        leerie, tmp_path, monkeypatch):
    """A group whose fixer left its tree unclean is rolled back before any
    measurement, never reaching its verdict: it still leaves a tree, and
    its objection is ruled on there — sustained, the probe withdrawn and
    the item re-judged."""
    w = Ruled(leerie, tmp_path)
    w.edits = [lambda w: (w.staging / "stray.txt").write_text("left\n")]
    w.answers = [{"probe_objections": [WRONG]}]
    w.ruling = judge_answer("permitted")
    rec = w.run(monkeypatch)
    g = _groups(rec)[0]
    assert g["rolled_back"] is True and g["unclean_tree"]
    assert "probes_after" not in g
    [ruling] = rec["objection_rulings"]
    assert (ruling["tree"], ruling["status"]) == (w.head, "sustained")
    assert "-1 == 5" in w.judged[0].split(
        "FAILURE MESSAGES ON THIS TREE:\n", 1)[1]
    assert g["objection_withdrawn"] == [0]
    assert [x["item_index"] for x in rec["withdrawn_probes"]] == [0]
    assert w.judge_calls == [[0]] and w.falsified == [[0]]
    assert w.st.data["delivery_gate"]["unmet_final"] == []


def test_a_withdrawn_probe_leaves_the_judges_unmet_standing(
        leerie, tmp_path, monkeypatch):
    """Withdrawing is not a met: the judge, reading the item without the
    probe, still finds it unmet — the item stays unmet by the judge, and
    the next round is driven on that evidence, never handed the probe."""
    w = Ruled(leerie, tmp_path, judge_unmet=(0,))
    w.answers = [{"probe_objections": [WRONG]}, {}]
    w.ruling = judge_answer("permitted")
    rec = w.run(monkeypatch)
    assert [g.get("objection_withdrawn") for g in _groups(rec)] == [[0],
                                                                    None]
    # The sample is no evidence, and says what withdrew it.
    [ruling] = rec["objection_rulings"]
    s0 = _sample(w)
    assert s0["confirmed"] is False
    assert s0["withdrawn"] == {"objection": ruling["key"], "round": 1,
                               "group": 0}
    [u] = w.st.data["delivery_gate"]["unmet_final"]
    assert (u["item_index"], u["by"]) == (0, ["judge"])
    assert w.falsified == []
    assert len(w.calls) == 2
    assert PROBE_REL in w.calls[0]["prompt"]
    assert PROBE_REL not in w.calls[1]["prompt"]


def test_an_objection_short_of_a_majority_is_overruled(
        leerie, tmp_path, monkeypatch):
    """One `permitted` of three is no ruling against the probe: overruled,
    nothing withdrawn, the item driven again on the same probe."""
    w = Ruled(leerie, tmp_path)
    w.answers = [{"probe_objections": [WRONG]}, {}]
    w.ruling = _draws(judge_answer("permitted"), judge_answer("deviation"),
                      judge_answer("deviation"))
    rec = w.run(monkeypatch)
    [ruling] = rec["objection_rulings"]
    assert ruling["status"] == "overruled"
    assert [d["fails_on"] for d in ruling["draws"]] == [
        "permitted", "deviation", "deviation"]
    assert _sample(w)["confirmed"] is True and "withdrawn" not in _sample(w)
    assert "withdrawn_probes" not in rec
    assert w.judge_calls == [] and w.falsified == []
    assert len(w.calls) == 2 and PROBE_REL in w.calls[1]["prompt"]
    assert [u["item_index"] for u in
            w.st.data["delivery_gate"]["unmet_final"]] == [0]


def test_a_permitted_whose_quote_is_not_in_the_failure_is_not_counted(
        leerie, tmp_path, monkeypatch):
    """Three `permitted`, but two quote a failure the probe never gave: code
    counts one checked answer, short of a majority."""
    w = Ruled(leerie, tmp_path)
    w.answers = [{"probe_objections": [WRONG]}, {}]
    invented = judge_answer("permitted", failure_quote="no such failure")
    w.ruling = _draws(judge_answer("permitted"), invented, invented)
    rec = w.run(monkeypatch)
    [ruling] = rec["objection_rulings"]
    assert ruling["status"] == "overruled"
    assert [d["failures"] for d in ruling["draws"]] == [
        [], ["failure_quote is not in the failure messages"],
        ["failure_quote is not in the failure messages"]]
    assert _sample(w)["confirmed"] is True
    assert len(w.calls) == 2


def test_breaks_existing_test_and_a_passing_probe_are_never_ruled(
        leerie, tmp_path, monkeypatch):
    """A `breaks_existing_test` objection is the contradiction judge's
    question, and a probe the group made pass shows no deviation to rule
    on: neither reaches the objection judge."""
    w = Ruled(leerie, tmp_path, pinned=False)
    breaks = {**WRONG, "kind": "breaks_existing_test"}
    w.edits = [lambda w: w.commit({"calc.py": HONEST})]
    w.answers = [{"probe_objections": [breaks, WRONG]}]
    rec = w.run(monkeypatch)
    [g] = _groups(rec)
    assert g["probes_after"] == {"0": "pass"}
    assert w.judged == []
    assert "objection_rulings" not in rec
    assert all("ruling" not in o for o in rec["probe_objections"])
