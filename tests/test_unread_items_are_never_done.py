"""A required item final delivery detection left unread on the tree that
ships is a measurement that did not run, so the run is never `done` on it
(DESIGN §6 *`done` rests on measurements that ran*, #632).

Before, `_decide_outcome` read only the items shown unmet: a final judge that
crashed on every attempt left its items `unknown` and the unmet list empty,
and with every subtask complete nothing else read whether the items were
read, so the run ended `done`.

The first test drives the real `_run_delivery_detection` (only the judge,
which raises, and `claude_p` are stubbed) and then the real decider. The
others pin which `unknown` rows are not this: a judge that read the item but
could not settle it, and the failing-test-ID diff's own rows, stay reported.
"""
from __future__ import annotations

import asyncio

import pytest

from tests.conftest import run_git_cwd_first_stdout as _git
from tests.test_delivery_detection import EFFORTS, MODELS, _detection_env
from tests.test_round14_delivery_verdicts import _ship, _tree


def test_a_crashed_final_judge_is_never_done(leerie, tmp_path, monkeypatch):
    repo, head, st, caps = _detection_env(leerie, tmp_path, monkeypatch,
                                          judged=False, k=1)

    async def broken_judge(*a, **k):
        raise RuntimeError("the judge worker timed out")
    monkeypatch.setattr(leerie, "_delivery_judge_unmet", broken_judge)

    async def fake_claude_p(**kw):
        if kw.get("schema_key") == "observability_judge":
            return {"items": []}
        return {"status": "no_probe"}
    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    asyncio.run(leerie._run_delivery_detection(st.run_dir, st, caps, MODELS,
                                               EFFORTS))
    staging = leerie._staging_path(st.run_dir)
    tree = _git(staging, "rev-parse", "HEAD^{tree}")
    gate = st.data["delivery_gate"]
    assert gate["final_tree"] == tree and gate["unmet_final"] == []
    assert gate["final_judge"]["error"]
    verdicts = {r["item_index"]: r["verdict"] for r in gate["items"]}
    assert verdicts == {0: "unknown", 1: "external", 2: "met", 3: "unknown"}
    # Everything else the decider reads holds on the tree that ships: the
    # staging tree is the run branch's, the held-out set passes, the test
    # diff is of that tree with nothing new, and every subtask completed.
    monkeypatch.setattr(leerie, "_shipping_tree", lambda st_: tree)
    st.data["acceptance"]["gate"]["final"][0]["passed"] = True
    st.data["test_id_diff"] = {"tree_sha": tree, "new": []}
    st.data["subtask_status"] = {"feat-001": "complete"}
    assert leerie._decide_outcome(st, any_commits=True) == "unconverged"
    assert st.data["outcome_reasons"] == [
        "2 required item(s) were not read on the tree that ships: the final "
        "delivery judge read nothing for them (item 0, item 3)"]


MET = {"item_index": 0, "verdict": "met", "by": [], "judge": {}}


def _decide(leerie, tmp_path, row: dict) -> tuple[str, list[str]]:
    st, staging = _ship(leerie, tmp_path)
    st.data["delivery_gate"] = {"unmet_final": [], "final_tree":
                                _tree(staging), "items": [MET, row]}
    outcome = leerie._decide_outcome(st, any_commits=True)
    return outcome, st.data["outcome_reasons"]


def test_the_crashed_row_alone_is_unread(leerie, tmp_path):
    """The row a crashed judge writes, alone on an otherwise read gate."""
    assert _decide(leerie, tmp_path, {
        "item_index": 1, "verdict": "unknown", "by": [],
        "reason": "the delivery judge crashed on every attempt (X)"}) == (
        "unconverged",
        ["1 required item(s) were not read on the tree that ships: the "
         "final delivery judge read nothing for them (item 1)"])


@pytest.mark.parametrize("row", [
    # A met resting only on a worker's run: the judge read it.
    {"item_index": 1, "verdict": "unknown", "by": [],
     "judge": {"item_index": 1, "worker_only": True}},
    # A clause the tree cannot show: the judge read it.
    {"item_index": 1, "verdict": "unknown", "by": [],
     "judge": {"item_index": 1, "not_inspected": True}},
    # A part the run cannot observe.
    {"item_index": 1, "verdict": "unknown", "by": [],
     "unobservable": [{"part_index": 0, "needs": "physical_device"}]},
    # A crashed row a later read re-read on the tree that ships.
    {"item_index": 1, "verdict": "unknown", "by": [],
     "redrive_recheck": {"sha": "f" * 40, "not_inspected": False}},
    # The failing-test-ID diff's own row.
    {"item_index": 1, "verdict": "unknown", "by": ["test_id_diff"]},
], ids=["worker_only", "not_inspected", "unobservable", "re_read",
        "test_id_diff"])
def test_an_unknown_something_read_is_reported_not_a_veto(leerie, tmp_path,
                                                           row):
    assert _decide(leerie, tmp_path, row) == ("done", [])


def test_a_row_the_ratchet_lists_unverified_is_said_once(leerie, tmp_path):
    """A met row with no judge detail (settled by the untouched-paths diff
    after a crash) that the ratchet then lists unverified: its own reason
    says it was not re-verified, never a second, false one."""
    st, staging = _ship(leerie, tmp_path)
    st.data["delivery_gate"] = {
        "unmet_final": [], "final_tree": _tree(staging), "items": [
            MET, {"item_index": 1, "verdict": "unknown", "by": [],
                  "reason": "not re-verified on abc after a repair"}]}
    st.data["delivery_ratchet"] = {"unverified": {
        "1": {"sha": "a" * 40, "label": "a repair"}}}
    assert leerie._decide_outcome(st, any_commits=True) == "unconverged"
    assert st.data["outcome_reasons"] == [
        "1 required item(s) not re-verified on the tree that ships"]
