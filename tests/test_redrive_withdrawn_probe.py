"""A probe the task does not ask for is withdrawn (DESIGN §8 *A probe the task
does not ask for is withdrawn*; §11 source (c); #682).

A target repository's run: a re-drive round made an item's confirmed falsifier
probe pass and broke cases of a test the run itself wrote. The intent resolver
settled `no` with verified quotes — the probe expects the old behaviour the
task removes — and leerie, reading only `yes`, swung for the probe anyway,
contested it, and ended `unconverged` on an item whose only failing evidence
was that probe.

The resolver's typed fact tells the two readings of its `no` apart:
`task_asks` `none` (the task asks for none of what the probe asserts)
withdraws the probe — no keep-both swing, no contest, the item re-judged
without it — while `all` (both sides required) keeps the keep-both swing.

Re-drive tests drive the real `_run_delivery_redrive` over a real git
repository and a real pytest (`RunWritten`, `tests/test_shown_probe_contest.py`'s
`World`); stubbed are the workers (`claude_p`: implementer, contradiction
judge, intent resolver) and the item re-judge's workers
(`_delivery_judge_unmet`, `_falsify_items`), as
`tests/test_redrive_recheck_vote.py` stubs them.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from tests.conftest import run_git_out as _git
from tests.test_contradiction_judge import EXCLUSIVE, _intent
from tests.test_delivery_detection import _facts_for, _placed
from tests.test_redrive_run_written_contradiction import (SPECIAL_CASE,
                                                          RunWritten, _fix)
from tests.test_shown_probe_contest import PIN_REL, PIN_SRC, _groups


@pytest.fixture(autouse=True)
def _quiet(leerie, monkeypatch):
    # As tests/test_redrive_run_written_contradiction.py: a quiet host for
    # B*, and the facts script's read of a pytest file, which it cannot parse.
    monkeypatch.setattr(leerie, "_host_cpu_psi", lambda *a, **k: 0.0)
    monkeypatch.setattr(leerie, "_probe_case_facts_placed", _placed(
        lambda tree, src, case: _facts_for(Path(src).read_text())))
    yield


# The one outcome reason the world leaves open whatever the re-drive does.
WORLD_GAP = ("the tests were not measured on the tree that ships (no "
             "failing-test-ID diff was taken of it)")


def _resolver(task_asks: str, base_has_it: bool = False) -> dict:
    """The resolver's settled, trusted `no` with its two typed facts."""
    return {**_intent("no"), "task_asks": task_asks,
            "base_has_it": base_has_it}


class Rejudged(RunWritten):
    """`RunWritten` whose item re-judge is recorded: the delivery judge
    answers `judge_unmet` (item indices) and the falsifier confirms
    nothing."""

    def __init__(self, *a, judge_unmet: tuple[int, ...] = (), **kw):
        super().__init__(*a, **kw)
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


def _row(w) -> dict:
    [row] = [r for r in w.st.data["delivery_gate"]["items"]
             if r["item_index"] == 0]
    return row


def test_an_exclusive_probe_the_task_does_not_ask_for_is_withdrawn(
        leerie, tmp_path, monkeypatch):
    """#682's shape: exclusive, the resolver's `no` stating the task asks
    for none of what the probe asserts. The group rolls back (the run's
    test stands), the probe is neither contested nor swung for, the
    falsifier sample the group was handed stops being confirmed evidence,
    and the item is re-judged at once without it — read met by the judge
    and a fresh falsifier, it leaves the unmet list."""
    w = Rejudged(leerie, tmp_path, [EXCLUSIVE], rounds=1)
    w.intent = _resolver("none")
    w.edits = [_fix]
    rec = w.run(monkeypatch)
    [g] = _groups(rec)
    assert g["rolled_back"] is True
    assert g["probe_withdrawn"] == [0]
    assert "probe_conflict" not in g and "keep_both_scheduled" not in g
    assert rec["contested_probes"] == []
    assert rec.get("keep_both_open", []) == []
    assert "rollback_pass" not in g
    [v] = rec["contradiction_verdicts"]
    [wd] = rec["withdrawn_probes"]
    assert (wd["item_index"], wd["qid"], wd["round"], wd["group"]) == (
        0, v["intent_qid"], 1, 0)
    # Re-judged without the probe: the judge read item 0, the fresh
    # falsifier confirmed nothing, and the item is met.
    assert w.judge_calls == [[0]]
    assert w.falsified == [[0]]
    assert w.st.data["delivery_gate"]["unmet_final"] == []
    assert _row(w)["verdict"] == "met"
    # The run's test was never bent to the probe, and staging is back.
    assert _git(w.staging, "rev-parse", "HEAD") == w.head
    assert _git(w.staging, "show", f"HEAD:{PIN_REL}") == PIN_SRC.rstrip("\n")
    assert len(w.resolved) == 1 and len(w.calls) == 1
    # M1 of tests/test_redrive_run_written_contradiction.py, the same world
    # with a `no` stating no facts, ends `unconverged` on the contest. Here
    # the only reason left is the world's own gap: it never takes a
    # failing-test-ID diff of the tree that ships.
    leerie._decide_outcome(w.st, any_commits=True)
    assert w.st.data["outcome_reasons"] == [WORLD_GAP]


def test_a_withdrawn_probe_leaves_the_judges_unmet_standing(
        leerie, tmp_path, monkeypatch):
    """Withdrawing the probe is not a met: the judge, reading the item
    without it, still finds it unmet — the item stays unmet by the judge
    alone, and its handed sample is marked withdrawn, not confirmed. The
    judge's finding is new evidence, so it gets its own swing (rule 8),
    and that group is never handed the withdrawn probe."""
    w = Rejudged(leerie, tmp_path, [EXCLUSIVE], rounds=1, judge_unmet=(0,))
    w.intent = _resolver("none")
    w.edits = [_fix]
    rec = w.run(monkeypatch)
    g, *rest = _groups(rec)
    assert g["probe_withdrawn"] == [0] and rec["contested_probes"] == []
    assert len(w.calls) == 2 and [x["notes"] for x in rest] == [["unmet_item"]]
    # The withdrawn probe's key left the handed set (#848: no evidence, so
    # its drive did not drive the item); the judge's key was the swing's.
    assert rec["evidence_handed"] == ["0:judge"]
    assert w.probe_rel in w.calls[0]["prompt"]
    assert w.probe_rel not in w.calls[1]["prompt"]
    [u] = w.st.data["delivery_gate"]["unmet_final"]
    assert (u["item_index"], u["by"]) == (0, ["judge"])
    assert w.falsified == []
    [s0] = _row(w)["falsifier"]["samples"]
    assert s0["confirmed"] is False
    assert s0["withdrawn"]["qid"] == rec["withdrawn_probes"][0]["qid"]
    assert _row(w)["falsifier"]["confirmed"] is False


def test_a_special_case_for_a_probe_the_task_does_not_ask_for_gets_no_swing(
        leerie, tmp_path, monkeypatch):
    """`both_can_hold` by a special case (#659), the resolver's `no` with
    `task_asks` `none`: no keep-both swing is scheduled for a probe that is
    no evidence, and it is not contested."""
    w = Rejudged(leerie, tmp_path, [SPECIAL_CASE], rounds=1)
    w.intent = _resolver("none")
    w.edits = [_fix, _fix]
    rec = w.run(monkeypatch)
    [g] = _groups(rec)
    assert g["rolled_back"] is True and g["probe_withdrawn"] == [0]
    assert "keep_both_scheduled" not in g
    assert rec.get("keep_both_open", []) == []
    assert rec["contested_probes"] == []
    assert w.st.data["delivery_gate"]["unmet_final"] == []


def test_a_no_that_requires_both_keeps_the_keep_both_swing(
        leerie, tmp_path, monkeypatch):
    """The converse: the resolver's `no` stating the task asks for all of
    what the probe asserts (both sides required) withdraws nothing — the
    keep-both swing is scheduled as before and the sample stays confirmed.
    The swing spent, the probe is still not contested: its verdict says both
    can hold, no evidence of a conflict (#1524)."""
    w = Rejudged(leerie, tmp_path, [SPECIAL_CASE], rounds=1)
    w.intent = _resolver("all", base_has_it=True)
    w.edits = [_fix, _fix]
    rec = w.run(monkeypatch)
    g1, g2 = _groups(rec)
    assert g1.get("keep_both_scheduled") == [0]
    assert "probe_withdrawn" not in g1 and "probe_withdrawn" not in g2
    assert rec.get("withdrawn_probes", []) == []
    assert g2["notes"] == ["keep_both_case"]
    assert rec["contested_probes"] == []
    [s0] = _row(w)["falsifier"]["samples"]
    assert s0["confirmed"] is True and "withdrawn" not in s0


# --- the predicate, on the decision's provenance --------------------------

QID = "intent-contradiction-c-i0-run-abcdef12"


def _st(leerie, tmp_path: Path, *, task_asks, answer=None, form="run"):
    st = leerie.State(tmp_path / "s", "r")
    st.data = {"intent_questions": {QID: {
        "qid": QID, "source": "contradiction", "question": "q",
        "verdict": {**_resolver(task_asks), "trusted": True}}}}
    if answer is not None:
        st.data["answers"] = {QID: answer}
    return st, {"form": form, "intent_qid": QID, "item_index": 0}


@pytest.mark.parametrize("task_asks,answer,form,expected", [
    ("none", None, "run", True),
    ("part", None, "run", False),
    ("all", None, "run", False),
    # A user's answer states no facts: it withdraws nothing, even over a
    # resolver verdict that said `none`.
    ("none", "no", "run", False),
    # A base case's question is about the pinned behaviour, not the probe.
    ("none", None, None, False),
])
def test_only_a_resolver_no_on_none_withdraws(leerie, tmp_path, task_asks,
                                              answer, form, expected):
    st, v = _st(leerie, tmp_path, task_asks=task_asks, answer=answer,
                form=form)
    assert leerie._contradiction_probe_not_required(st, v) is expected


def test_the_run_written_question_names_the_probe_as_its_statement(leerie):
    """`task_asks` is stated of the behaviour the probe asserts: the question
    names it, so the fact is about the probe, not the run's test."""
    q = leerie._contradiction_question(
        {**EXCLUSIVE, "status": "exclusive", "form": "run", "item_index": 0,
         "case": "tests/t.py :: c", "file": "tests/t.py",
         "probe_test_file": "p.py", "quotes": {}}, "item", ["item"])
    assert q.endswith("The statement this question is about — the one whose "
                      "task_asks you state — is the behaviour the probe "
                      "asserts.")


def test_a_later_recheck_reads_a_withdrawn_item_without_its_probe(
        leerie, tmp_path, monkeypatch):
    """Every re-check routes a withdrawn item the same way, from its row:
    the judge reads it and the withdrawn probe is never re-run."""
    st = leerie.State(tmp_path / "s", "r")
    st.data = {"task": "t", "required_items": ["i0"], "delivery_gate": {
        "unmet_final": [{"item_index": 0, "item": "i0", "evidence": "p",
                         "by": ["falsifier"]}],
        "items": [{"item_index": 0, "verdict": "unmet", "falsifier": {
            "confirmed": False, "samples": [{
                "confirmed": False, "withdrawn": {"qid": QID},
                "probe_saved": {"dir": str(tmp_path), "file": "p.py"}}]}}]}}
    judged: list = []

    async def fake_judge(*a, **kw):
        judged.append(list(kw["only"]))
        return [{"item_index": 0, "evidence": "e"}], 1, None

    async def no_probe_run(*a, **kw):
        raise AssertionError("a withdrawn probe is never re-run")
    monkeypatch.setattr(leerie, "_delivery_judge_unmet", fake_judge)
    monkeypatch.setattr(leerie, "_delivery_record", lambda *a, **k: "")
    monkeypatch.setattr(leerie, "_delivery_typed_evidence",
                        lambda *a, **k: ([], {}))
    monkeypatch.setattr(leerie, "_evaluate_acceptance_sets", no_probe_run)
    out = asyncio.run(leerie._redrive_recheck_items(
        tmp_path, st, dict(leerie.DEFAULT_CAPS), {}, {}, tmp_path, [0]))
    assert judged == [[0]]
    assert (out[0]["unmet"], out[0]["by"]) == (True, ["judge"])


def test_a_pass_reads_a_withdrawn_item_an_interruption_left_unread(
        leerie, tmp_path, monkeypatch):
    """An interruption between the withdrawal and its re-judge leaves the
    item unmet by the withdrawn probe; the next re-drive pass reads it
    before any round — met, nothing is left to drive."""
    w = Rejudged(leerie, tmp_path, [EXCLUSIVE], rounds=1)
    [s0] = _row(w)["falsifier"]["samples"]
    s0["confirmed"] = False
    s0["withdrawn"] = {"qid": QID, "round": 1, "group": 0}
    _row(w)["falsifier"]["confirmed"] = False
    w.st.save()
    w.run(monkeypatch)
    assert w.judge_calls[0] == [0]
    assert w.calls == [] and w.judged == []
    assert w.st.data["delivery_gate"]["unmet_final"] == []
