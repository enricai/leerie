"""A base-form case the B* budget left unsettled on the tree that ships leaves
that tree unmeasured, so the run is never `done` on it (DESIGN §8 *What an
existing test pins on the base holds on the tree that ships*, §9 *Which
failures are new* step 4; #532, pre-registration amendment 1).

Before, the existing tests' base-form check recorded such a case in
`existing_behaviour.unsettled` and listed it only under "Not verified": a
deleted existing case whose base form fails on the tree that ships, too slow
for one base/final pair within the budget, ended the run `done`.

The real check over a real git repository and a real pytest, confined as a
measurement is (tests/test_existing_behaviour_base_form.py's `World`); no
worker runs, since no case is confirmed changed. The failing-test-ID diff is
not the subject here: an empty, settled diff of the tree that ships is
recorded so that the outcome reads only what the base-form check left."""
from __future__ import annotations

import asyncio

import pytest

from tests.test_existing_behaviour_base_form import (  # noqa: F401
    LIB, World, _quiet)

# An existing case slower than the budget, pinning what the run changes.
SLOW = ("import time\nfrom lib import settle_rounds\n\n"
        "def test_slow_pins_rounds():\n    time.sleep(3)\n"
        "    assert settle_rounds() == 5\n")


def test_a_base_form_case_the_budget_cuts_is_never_done(leerie, tmp_path):
    w = World(leerie, tmp_path)
    # The base the run starts from has the slow existing case...
    w.commit({"tests/test_slow.py": SLOW}, msg="base: a slow existing case")
    w.st.repo_set("base_sha", asyncio.run(leerie._branch_head_sha(
        str(w.staging))))
    # ...and the run deletes it and changes what it pinned.
    w.commit({"lib.py": LIB.replace("return 5", "return 2", 1),
              "tests/test_slow.py": None})
    w.caps["confirm_budget_sec"] = 1.0
    asyncio.run(leerie._check_existing_behaviour(
        w.st.run_dir, w.st, w.caps, {}, {}))
    rec = w.st.data["existing_behaviour"]
    shipping = leerie._shipping_tree(w.st)
    assert rec["tree_sha"] == shipping
    assert rec["changed"] == [] and len(rec["unsettled"]) == 1
    (case,) = rec["unsettled"]
    assert "test_slow_pins_rounds" in case
    w.st.data["test_id_diff"] = {"tree_sha": shipping, "candidates": [],
                                 "new": [], "no_verdict": []}
    w.st.data["subtask_status"] = {}
    w.st.data["outcome_reasons"] = []
    out = leerie._decide_outcome(w.st, any_commits=True)
    line = ("1 case(s) of the existing tests the run changed were not "
            "settled against the base in their base form on the tree that "
            f"ships within the B* budget: {case} (1 cut short by the "
            "budget; B* budget 1s)")
    # The outcome first: on main it is `done` with no reason.
    assert out == "unconverged", w.st.data["outcome_reasons"]
    assert w.st.data["outcome_reasons"] == [line]
    assert rec["budget_sec"] == 1.0
    # Still listed for a person, as before.
    nhv = str(w.st.data["needs_human_verification"])
    assert "could not be confirmed within the budget" in nhv


# --- A case the task requires changing is the task's, settled or not -------
#
# A required item's probe contradicts the slow case (an `exclusive`
# contradiction verdict, `delivery_redrive.contradiction_verdicts`): the task
# asks to change what it pins. Settled `new` it is task-required; settled
# pre-existing it is nothing the run changed. Either way the run is `done`,
# so a budget that cuts it short must not make it `unconverged` (DESIGN §8
# *What an existing test pins on the base holds on the tree that ships*;
# #532's judge: 300 s gave `done`, 1 s gave `unconverged`).

# The id the base-form check records for the slow case (a JUnit report).
SLOW_ID = "tests.test_slow :: tests.test_slow.test_slow_pins_rounds"
QUOTE = "assert settle_rounds() == 2"


def _task_requires_the_slow_case(w) -> None:
    w.st.data["delivery_redrive"] = {"contradiction_verdicts": [{
        "status": "exclusive", "case": SLOW_ID, "file": "tests/test_slow.py",
        "item_index": 0, "probe_test_file": "tests/test_rounds_probe.py",
        "quotes": {"independent": QUOTE}}]}


def _slow_world(leerie, tmp_path, budget: float):
    w = World(leerie, tmp_path)
    w.commit({"tests/test_slow.py": SLOW}, msg="base: a slow existing case")
    w.st.repo_set("base_sha", asyncio.run(leerie._branch_head_sha(
        str(w.staging))))
    w.commit({"lib.py": LIB.replace("return 5", "return 2", 1),
              "tests/test_slow.py": None})
    w.caps["confirm_budget_sec"] = budget
    return w


def _outcome(leerie, w) -> str:
    shipping = leerie._shipping_tree(w.st)
    w.st.data["test_id_diff"] = {"tree_sha": shipping, "candidates": [],
                                 "new": [], "no_verdict": []}
    w.st.data["subtask_status"] = {}
    w.st.data["outcome_reasons"] = []
    return leerie._decide_outcome(w.st, any_commits=True)


def _base_form_gaps(w) -> list:
    return [g for g in w.st.data.get("needs_human_verification") or []
            if isinstance(g, dict) and g.get("source") == "base_form"]


@pytest.mark.parametrize("budget,settled_by", [
    (1.0, "budget_short_unsettled"),   # cut by the budget: the edge
    (120.0, "new"),                    # control: the budget fits
])
def test_a_case_the_task_requires_changing_is_done_cut_or_not(
        leerie, tmp_path, budget, settled_by):
    w = _slow_world(leerie, tmp_path, budget)
    _task_requires_the_slow_case(w)
    asyncio.run(leerie._check_existing_behaviour(
        w.st.run_dir, w.st, w.caps, {}, {}))
    rec = w.st.data["existing_behaviour"]
    # Which way B* went is the parameter's, measured, not assumed.
    assert rec["verdict"][settled_by] == [SLOW_ID]
    # Either way the case is the task's change, in one record.
    assert rec["changed"] == [] and rec["unsettled"] == []
    (row,) = rec["task_required"]
    assert (row["id"], row["file"], row["item_index"], row["quote"]) == (
        SLOW_ID, "tests/test_slow.py", 0, QUOTE)
    assert row["probe_test_file"] == "tests/test_rounds_probe.py"
    # The outcome: on ea5539b7 the cut case stays in `unsettled` (the
    # assertion above fails first) and the run is `unconverged` with the
    # base-form unsettled reason; the control is `done` there too.
    out = _outcome(leerie, w)
    assert (out, w.st.data["outcome_reasons"]) == ("done", [])
    # Nor is it listed as "Not verified".
    assert _base_form_gaps(w) == []


def test_a_reused_record_moves_a_cut_case_the_task_now_requires(
        leerie, tmp_path, monkeypatch):
    w = _slow_world(leerie, tmp_path, 1.0)
    asyncio.run(leerie._check_existing_behaviour(
        w.st.run_dir, w.st, w.caps, {}, {}))
    rec = w.st.data["existing_behaviour"]
    assert rec["unsettled"] == [SLOW_ID] and not rec.get("task_required")
    assert len(_base_form_gaps(w)) == 1
    assert _outcome(leerie, w) == "unconverged"
    # The contradiction verdict comes after (a later re-drive round), and
    # the next check of the same tree reuses the record, not re-measures.
    _task_requires_the_slow_case(w)

    async def _no_remeasure(*a, **k):
        raise AssertionError("the record of this tree is reused")
    monkeypatch.setattr(leerie, "_base_form_regressions", _no_remeasure)
    asyncio.run(leerie._check_existing_behaviour(
        w.st.run_dir, w.st, w.caps, {}, {}))
    again = w.st.data["existing_behaviour"]
    assert not again.get("error")
    assert again["unsettled"] == []
    assert [r["id"] for r in again["task_required"]] == [SLOW_ID]
    assert _base_form_gaps(w) == []
    assert (_outcome(leerie, w), w.st.data["outcome_reasons"]) == (
        "done", [])
