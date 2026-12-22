"""A break costs only the round that made it (DESIGN §8 *A kept group that
turns a met item's confirmed probe from passing to failing is rolled back*;
#1423).

Live (one repository, leerie 0.113.410): round 1's group regressed a met
item, round 2's group was kept on its commit, and only the end-of-pass read
of the met items found the flip: round 1 went, taking round 2 with it, and
round 2's draws stayed spent, so the round that would have been handed the
latest evidence was skipped for budget.

The replay is `tests/test_met_items_refalsified_after_kept_rounds.py`'s: a
real pytest repository and the real `_run_delivery_redrive`, only
`claude_p` stubbed, plus a third item the judge reads unmet until the second
drive, so a second round is scheduled while round 1 is kept. Synthetic
text."""
from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest

from tests.conftest import run_git_out as _git
from tests.stub_helpers import _falsifier_checked_item
from tests.test_delivery_detection import _claim
from tests.test_met_items_refalsified_after_kept_rounds import (
    BUGGY_ADD, FIXED_ADD, FIXED_MUL, ITEM0, Replay)

ITEM2 = "the calculator module documents its two operations"


def _fix_mul_undo_add(staging: Path) -> None:
    # Round 1: fixes item 1 (mul) and breaks met item 0 (add).
    (staging / "calc.py").write_text(BUGGY_ADD + "\n\n" + FIXED_MUL)
    _git(staging, "commit", "-qam", "r1")


def _touch(tag: str) -> Callable[[Path], None]:
    def edit(staging: Path) -> None:
        # Leaves add as it finds it; keeps mul fixed.
        text = (staging / "calc.py").read_text()
        add = FIXED_ADD if FIXED_ADD in text else BUGGY_ADD
        (staging / "calc.py").write_text(add + "\n\n" + FIXED_MUL
                                         + f"\n# {tag}\n")
        _git(staging, "commit", "-qam", tag)
    return edit


def _replay(leerie, tmp_path, monkeypatch, edits, *,
            falsify0_from: int = 0) -> Replay:
    r = Replay(leerie, tmp_path, monkeypatch, edit=edits,
               judge_reads_tree=True)
    st = r.st
    st.data["required_items"].append(
        {"item": ITEM2, "span": "S3", "verifiability": "tree"})
    gate = st.data["delivery_gate"]
    gate["unmet_final"].append({"item_index": 2, "item": ITEM2,
                                "evidence": "no docs", "by": ["judge"],
                                "evidence_by": {"judge": "no docs"}})
    gate["items"].append({"item_index": 2, "item": ITEM2,
                          "verdict": "unmet", "by": ["judge"]})
    st.save()
    plan = json.loads((st.run_dir / "plan.json").read_text())
    plan["subtasks"]["s1"]["claims"]["items"].append(
        {"item_index": 2, "kind": "deliverable"})
    (st.run_dir / "plan.json").write_text(json.dumps(plan))
    inner = leerie.claude_p
    drives = {"n": 0}

    async def workers(**kw):
        key = kw["schema_key"]
        if (key == "falsifier" and drives["n"] < falsify0_from
                and ITEM0 in _falsifier_checked_item(kw["user_prompt"])):
            # A sampled falsifier that misses the break on this tree.
            return _claim(verdict="could_not_demonstrate", probe_path="")
        if key == "verifiability_classifier":
            return {"items": [{"item_index": i, "verifiability": "in_tree",
                               "reason": "r"} for i in range(3)]}
        out = await inner(**kw)
        if key == "implementer":
            drives["n"] += 1
        if key == "delivery_judge":
            # Item 2 reads unmet until the second drive, and met after it
            # citing the line that drive wrote: a met and an unmet read of
            # the same lines would be a split on intent (#1094).
            lines = (r.staging / "calc.py").read_text().splitlines()
            for v in out["verdicts"]:
                if v["item_index"] != 2:
                    continue
                v["met"] = drives["n"] >= 2
                for p in v["parts"]:
                    p["status"] = "met" if v["met"] else "unmet"
                    if v["met"]:
                        p["cites"] = [{"path": "calc.py",
                                       "line_start": len(lines),
                                       "line_end": len(lines),
                                       "quote": lines[-1]}]
        return out
    monkeypatch.setattr(leerie, "claude_p", workers)
    return r


def _groups(r: Replay) -> list[dict]:
    return [g for rd in r.st.data["delivery_redrive"]["rounds"]
            for g in rd.get("groups") or [] if not g.get("skipped")]


def test_a_round_that_regresses_a_met_item_goes_before_the_next_builds(
        leerie, tmp_path, monkeypatch):
    """Round 1 fixes item 1, breaks met item 0 and leaves item 2 open. The
    read after round 1 falsifies item 0 on its commit and rolls it back
    there: round 2 starts on the commit round 1 started from, and no group is
    rolled back for being built on another."""
    r = _replay(leerie, tmp_path, monkeypatch,
                [_fix_mul_undo_add, _touch("r2"), _touch("r3")])
    r.run()
    g1, g2 = _groups(r)[:2]
    assert g1["rolled_back"] is True
    assert [c["item_index"] for c in g1["flip_regressed"]] == [0]
    assert g2["pre_sha"] == g1["pre_sha"] == r.head
    assert [g.get("rollback_reason") for g in _groups(r)
            if str(g.get("rollback_reason") or "").startswith("built on")] \
        == []


def test_a_group_rolled_back_for_another_groups_break_hands_its_draw_back(
        leerie, tmp_path, monkeypatch):
    """A flip found only after round 2 was built on round 1 (the falsifier's
    samples on round 1's commit missed the break; round 2's caught it):
    round 1 is the culprit and its draw stays spent; round 2 regressed
    nothing, so its draw is handed back, once, and a third round is driven
    on it."""
    r = _replay(leerie, tmp_path, monkeypatch,
                [_fix_mul_undo_add, _touch("r2"), _touch("r3")],
                falsify0_from=2)
    r.run()
    gs = _groups(r)
    g1, g2 = gs[:2]
    assert g1["rolled_back"] and g2["rolled_back"]
    assert g2["rollback_reason"].startswith("built on r1g0")
    draw2 = '["redrive_rounds","s1"]@2'
    assert g2["draws_handed_back"] == [draw2]
    assert g1.get("draws_handed_back") is None
    assert draw2 in r.st.data["round_refunds"]
    # The draw handed back is drawn again by the next round's group.
    g3 = gs[2]
    assert g3["charge_draws"] == [{"path": ["redrive_rounds", "s1"], "n": 2}]
    assert r.st.data["redrive_rounds"]["s1"] == 2
    # The round ceiling counts the draws that stand: rounds 1 and 3, never
    # round 2, whose draw was handed back.
    assert leerie._redrive_rounds_spent(r.st.data["delivery_redrive"]) == 2


@pytest.mark.parametrize("unfixed", [1, 2])
def test_a_zero_progress_rollback_hands_back_only_the_groups_it_does_not_name(
        leerie, tmp_path, monkeypatch, unfixed):
    """The judgment of a group's zero progress, deferred past round 2 (a
    crash cut it off), finds round 1's group fixed nothing: round 1 goes,
    with round 2 built on it. Round 2's draw is handed back unless the same
    judgment named round 2 too, which then fixed nothing itself and keeps
    its draw spent."""
    fired = {"done": False}

    def deferred(rec):
        # Nothing judged until two groups are kept; then the one finding.
        kept = leerie._redrive_kept_groups(rec)
        if fired["done"] or len(kept) < 2:
            return []
        fired["done"] = True
        return kept[:unfixed]
    monkeypatch.setattr(leerie, "_redrive_unfixed_groups", deferred)
    r = _replay(leerie, tmp_path, monkeypatch,
                [_touch("r1"), _touch("r2"), _touch("r3"), _touch("r4")])
    r.run()
    gs = _groups(r)
    g1, g2 = gs[:2]
    assert fired["done"]
    assert g1["rolled_back"] and g2["rolled_back"]
    assert g2["rollback_reason"].startswith("built on r1g0")
    draw2 = '["redrive_rounds","s1"]@2'
    if unfixed == 1:
        assert g2["draws_handed_back"] == [draw2]
        assert draw2 in r.st.data["round_refunds"]
    else:
        assert "draws_handed_back" not in g2
        assert draw2 not in (r.st.data.get("round_refunds") or {})
