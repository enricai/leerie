"""A rollback is no verdict on a solution defect (DESIGN §8 *Delivery
re-drive* rule 8 *A rollback is no verdict on a defect*; #882).

Only a judgment of the solution defects decides whether a group fixed one;
no rule of a group's own verdict reads a defect. Before this rule a defect's
key was charged handed when its group was driven and stayed handed when
that group was rolled back for harm elsewhere — so once its owners' round
counters were spent, every later round skipped it for `budget` and the pass
never re-entered for it, with re-drive time left. In the scored audit behind
#882, two runs had groups handed their defects rolled back for harm
elsewhere, and their later rounds skipped those defects for `budget` with
3,461 and 7,728 of 14,400 re-drive seconds spent; both ended `unconverged`.

Real path, in `_run_phases` order: `_run_pr_review`, `_run_final_
conformance`, `_run_delivery_redrive` (its real clean-tree gate and
rollback, its real re-decisions), `_redecide_final_defects`,
`_run_shipping_pr_review`, `_decide_outcome`. Real git, State and run
repository; only `claude_p` is stubbed (`Workers`). The harm is a tree the
fixer leaves unclean, which the re-drive rolls back before any measurement.
"""
from __future__ import annotations

import asyncio
import json

from tests.test_defect_standing_from_shipped_tree import (
    LATE, _finalize_tail, _reported)
from tests.test_redecided_defects_are_redriven import (
    FILLER, GOOD_B, GOOD_N, _commit, _pass_and_redrive, _world)

FIXED = "\n".join([GOOD_B, FILLER, GOOD_N]) + "\n"


def _fixer(w, dirty_on: set[int]):
    """The re-drive's fixer for LATE: every attempt commits the fix; the
    attempts numbered in `dirty_on` also leave an untracked file behind."""
    n = {"i": 0}

    def fix() -> None:
        n["i"] += 1
        _commit(w, "src/b.ts", FIXED, f"s2: keep late results ({n['i']})")
        if n["i"] in dirty_on:
            (w.staging / "src" / f"junk{n['i']}.ts").write_text("dirty\n")
    return fix


def _groups(rec: dict) -> list[dict]:
    return [g for r in rec["rounds"] for g in r.get("groups") or []]


def _entry(prompt: str) -> dict:
    """The solution_defect entry the re-drive note shows its fixer."""
    arr, _ = json.JSONDecoder().raw_decode(prompt[prompt.index("\n[") + 1:])
    [e] = [x for x in arr if x.get("kind") == "solution_defect"]
    return e


def test_a_defect_whose_group_was_rolled_back_is_driven_again(
        leerie, tmp_path, monkeypatch):
    """The audit's shape: the one group handed the defect is rolled back for
    harm elsewhere, and its owner has no round left. The defect still gets
    its swing, handed on with the undone change and why, and is fixed."""
    w, wk, m, e = _world(leerie, tmp_path, monkeypatch,
                         [LATE["quote"], FILLER, GOOD_N],
                         first_review=[dict(LATE)])
    w.caps["subtask_redrive_rounds"] = 1
    wk.fixes[LATE["explanation"]] = _fixer(w, dirty_on={1})
    # The review of each tree the kept fix moves the branch to finds nothing.
    wk.reviews += [[] for _ in range(3)]
    _pass_and_redrive(leerie, w, m, e)
    key = leerie._solution_defect_key(_reported(LATE))
    first, second = wk.redrives()
    assert "previous_rollback" not in _entry(first)
    undone = _entry(second)["previous_rollback"]
    assert undone["rolled_back_because"].startswith(
        "its implementer left its tree unclean")
    assert "?? src/junk1.ts" in undone["rolled_back_because"]
    rec = w.st.data["delivery_redrive"]
    g0, g1 = [g for g in _groups(rec) if not g.get("skipped")]
    assert g0["rolled_back"] is True and g0["defect_rollback"] == [key]
    assert undone["read_it"] == f"git diff {g0['pre_sha']} " + (
        rec["defect_rollbacks"][key][0]["commit"])
    assert rec["defect_rollbacks"][key][0]["commit"] != g0["pre_sha"]
    assert not g1.get("rolled_back") and g1["extra_swing"] is True
    assert rec["defects_handed"] == [key]
    assert [len(v) for v in rec["defect_rollbacks"].values()] == [1]
    assert (w.staging / "src/b.ts").read_text() == FIXED
    out, reasons, after = _finalize_tail(leerie, w, wk, m, e)
    assert after == []
    assert w.st.data["conformance"]["_shipped"]["residual_defects"] == []
    # No solution defect is left. The run still records the unclean round
    # (DESIGN §8 *A worker leaves its tree clean*): that is its only reason.
    assert reasons == []
    assert out == "unconverged"
    [why] = w.st.data["outcome_reasons"]
    assert why.startswith("the delivery re-drive implementer at r1 g0 left "
                          "its tree unclean")


def test_a_second_rollback_of_the_same_defect_spends_it(
        leerie, tmp_path, monkeypatch):
    """The bound: each defect gets at most two drives on this path. Both
    rolled back, the run is `unconverged` on it after exactly two hands."""
    w, wk, m, e = _world(leerie, tmp_path, monkeypatch,
                         [LATE["quote"], FILLER, GOOD_N],
                         first_review=[dict(LATE)])
    w.caps["subtask_redrive_rounds"] = 1
    wk.fixes[LATE["explanation"]] = _fixer(w, dirty_on={1, 2, 3})
    _pass_and_redrive(leerie, w, m, e)
    key = leerie._solution_defect_key(_reported(LATE))
    assert len(wk.redrives()) == 2
    rec = w.st.data["delivery_redrive"]
    assert [len(v) for v in rec["defect_rollbacks"].values()] == [2]
    assert rec["defects_handed"] == [key]
    assert [g.get("defect_rollback") for g in _groups(rec)
            if g.get("rolled_back")] == [[key], None]
    assert rec["done"] is True
    out, reasons, _ = _finalize_tail(leerie, w, wk, m, e)
    assert out == "unconverged"
    [why] = reasons
    assert LATE["explanation"] in why


def test_reprieve_is_once_per_key_and_reads_only_defect_notes(leerie):
    rec = {"defects_handed": ["d1", "d2"]}
    live = [{"kind": "solution_defect", "key": "d1"},
            {"kind": "unmet_item", "item_index": 0, "key": "item-0"}]
    got = leerie._redrive_defect_rollback_reprieve(
        rec, live, rnd=1, gi=0, pre_sha="A", commit="B", reason="r1")
    assert got == ["d1"] and rec["defects_handed"] == ["d2"]
    rec["defects_handed"].append("d1")
    again = leerie._redrive_defect_rollback_reprieve(
        rec, live, rnd=2, gi=0, pre_sha="B", commit="C", reason="r2")
    assert again == [] and rec["defects_handed"] == ["d2", "d1"]
    assert rec["defect_rollbacks"] == {"d1": [
        {"round": 1, "group": 0, "pre_sha": "A", "commit": "B",
         "reason": "r1"},
        {"round": 2, "group": 0, "pre_sha": "B", "commit": "C",
         "reason": "r2"}]}


def test_a_replayed_verdict_records_its_rollback_once(leerie):
    """A resume replays a group's verdict from its record: the same group's
    rollback is not a second one, so it does not spend the key."""
    rec = {"defects_handed": ["d1"]}
    live = [{"kind": "solution_defect", "key": "d1"}]
    first = leerie._redrive_defect_rollback_reprieve(
        rec, live, rnd=1, gi=0, pre_sha="A", commit="B", reason="r1")
    rec["defects_handed"].append("d1")    # driven again, then cut off
    replay = leerie._redrive_defect_rollback_reprieve(
        rec, live, rnd=1, gi=0, pre_sha="A", commit="B", reason="r1")
    assert first == ["d1"] and replay == []
    assert [len(v) for v in rec["defect_rollbacks"].values()] == [1]
    assert rec["defects_handed"] == ["d1"]


def test_each_redecision_records_what_it_judged_and_who_moved_the_branch(
        leerie, tmp_path, monkeypatch):
    """Telemetry (#882): a re-decision after a step that followed the
    re-drive names that step as what moved the branch, and the defect it
    introduced, on its record and in the run's history of re-decisions."""
    w, wk, m, e = _world(leerie, tmp_path, monkeypatch,
                         [GOOD_B, FILLER, GOOD_N], first_review=[])
    # The pass is clean; a later step adds LATE's code, and the review of
    # the moved tree finds it.
    asyncio.run(leerie._run_final_conformance(
        w.dir, w.st, w.caps, m, e, unmet_required_items=[]))
    _commit(w, "src/b.ts", "\n".join([LATE["quote"], FILLER, GOOD_N])
            + "\n", "a later step")
    w.st.data["delivery_redrive"] = {"start_sha": "s0", "done": True,
                                     "final_sha": "f0"}
    w.st.save()
    wk.reviews.append([dict(LATE)])
    asyncio.run(leerie._redecide_final_defects(w.dir, w.st, w.caps, m, e))
    key = leerie._solution_defect_key(_reported(LATE))
    sh = w.st.data["conformance"]["_shipped"]
    head = sh["sha"]
    after = "a step after the delivery re-drive"
    assert sh["why"] == "moved" and sh["moved_by"] == after
    assert sh["new_defects"] == [key]
    [row] = w.st.data["conformance"]["_redecisions"]
    assert row == {"sha": head, "tree": sh["tree"], "of_tree": sh["of_tree"],
                   "why": "moved", "moved_by": after,
                   "residual": [key], "new_defects": [key],
                   # Its round changed nothing in its checkout (#964).
                   "change": None, "introduced_by": {}}
    assert row["of_tree"] == w.st.data["conformance"]["_final"]["tree_sha"]
    assert row["of_tree"] != row["tree"]


def test_moved_by_names_the_step(leerie):
    mb = leerie._redecision_moved_by
    assert mb(None, "c") == "a step after the final conformance"
    assert mb({"start_sha": "c"}, "c") == "a step before the delivery re-drive"
    assert mb({"start_sha": "s"}, "c") == "the delivery re-drive"
    assert mb({"start_sha": "s", "done": True, "final_sha": "c"},
              "c") == "the delivery re-drive"
    assert mb({"start_sha": "s", "done": True, "final_sha": "f"},
              "c") == "a step after the delivery re-drive"
    # #994: a resumed call starts on its earlier call's kept commit; that
    # commit is the re-drive's, not the step before it.
    kept = {"rounds": [{"round": 4, "groups": [
        {"group": 0, "pre_sha": "p", "post_sha": "c"}]}]}
    assert mb({**kept, "start_sha": "c"}, "c") == "the delivery re-drive"
    assert mb({**kept, "start_sha": "c", "done": True, "final_sha": "f"},
              "c") == "the delivery re-drive"
    # A group rolled back is no longer in the history: its commit is not
    # the re-drive's work that ships.
    rolled = {"rounds": [{"round": 4, "groups": [
        {"group": 0, "pre_sha": "p", "post_sha": "c",
         "rolled_back": True}]}]}
    assert mb({**rolled, "start_sha": "c"},
              "c") == "a step before the delivery re-drive"
