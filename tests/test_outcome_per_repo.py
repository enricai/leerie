"""The outcome of a run of several repositories (IMPLEMENTATION *Stage 3*,
**The outcome at N>1**): `_decide_outcome` reads every repository's record,
each keyed to that repository's own tree that ships, and names the
repository a reason is of. Two real repositories, each with its own run
repository and staging (`tests/test_post_wave_per_repo.py`'s fixture)."""
from __future__ import annotations

from tests.test_post_wave_per_repo import (  # noqa: F401  (fixture)
    ALIASES, _record, ws)


def _diff(tree: str, new: list[str]) -> dict:
    return {"tree_sha": tree, "new": new, "base_ids_unknown": False}


def test_each_repositorys_failures_are_its_own_reasons(leerie, ws):
    trees = {}
    for a in ALIASES:
        with leerie._bound_repo(a):
            trees[a] = leerie._shipping_tree(ws)
    assert all(trees.values()) and trees["alpha"] != ""
    _record(ws, "alpha")["test_id_diff"] = _diff(trees["alpha"], ["t::a"])
    _record(ws, "beta")["test_id_diff"] = _diff(trees["beta"],
                                                ["t::b", "t::c"])
    _record(ws, "beta")["ci_parity"] = {"final": {"unmet": [{"id": "lint"}]}}

    outcome = leerie._decide_outcome(ws, any_commits=True)

    reasons = ws.data["outcome_reasons"]
    assert outcome == "unconverged"
    assert reasons[0] == leerie.MULTI_REPO_UNDELIVERED_REASON
    assert ("alpha: 1 test(s) newly failing on the final tree, confirmed "
            "against the base") in reasons
    assert ("beta: 2 test(s) newly failing on the final tree, confirmed "
            "against the base") in reasons
    # Beta's merge check, keyed to beta's tree; alpha has none.
    assert [r for r in reasons if "merge check" in r] == [
        "beta: 1 of the repository's own merge check(s) red on the final "
        "tree: lint"]


def test_a_failure_of_another_tree_is_said_of_that_tree(leerie, ws):
    stale = "0" * 40
    _record(ws, "beta")["test_id_diff"] = _diff(stale, ["t::b"])

    leerie._decide_outcome(ws, any_commits=True)

    stated = [r for r in ws.data["outcome_reasons"]
              if "newly failing" in r]
    assert len(stated) == 1
    assert stated[0].startswith("beta: 1 test(s) newly failing")
    assert f"on tree {stale[:12]}, not the tree that ships" in stated[0]


def test_a_settled_red_check_is_said_only_of_the_repository_that_settled_it(
        leerie, ws):
    """A red merge check the re-drive settled because it is red only in
    test files the run added (#958) is said of the repository whose re-drive
    settled it, read from that repository's own re-drive record: both
    repositories have `lint` red on the same key, only beta's re-drive
    settled it."""
    key = "tests/new.test.ts\tL3\tno-unused-vars"
    for a in ALIASES:
        _record(ws, a)["ci_parity"] = {"final": {"sha": "", "unmet": [
            {"id": "lint", "diagnostics": [key]}]}}
    _record(ws, "beta")["delivery_redrive"] = {"ci_unclosable": {"lint": {
        "reason": "only_run_added_tests", "diagnostics": [key],
        "files": ["tests/new.test.ts"], "round": 1, "group": 0, "sha": ""}}}

    leerie._decide_outcome(ws, any_commits=True)

    assert [r for r in ws.data["outcome_reasons"]
            if "is red only in test file(s)" in r] == [
        "beta: merge check lint is red only in test file(s) this run added "
        "(tests/new.test.ts), which no change a re-drive round may keep can "
        "close: it was handed to a re-drive worker once, then settled "
        "(only_run_added_tests)"]


def test_an_item_measured_met_on_the_whole_change_is_met_on_what_ships(
        leerie, ws):
    """Final detection stamps its verdict with the whole change's trees
    (`{alias: tree}`): read back, that stamp is the trees that ship, so the
    item it measured met is met there — a standing defect anchored to the
    item leaves before the re-decision, in either repository's pass, and
    the outcome never says the items were not read on the tree that ships.
    The reader once returned the stamp's string, which equals no
    `{alias: tree}`."""
    trees = leerie._shipping_trees(ws)
    assert set(trees) == set(ALIASES) and all(trees.values())
    ws.data["delivery_gate"] = {"unmet_final": [], "final_tree": trees,
                                "items": [{"item_index": 0,
                                           "verdict": "met"}]}

    assert leerie._delivery_latest_verdict(ws.data["delivery_gate"]) == (
        [], trees, "final detection")
    assert leerie._item_met_on_shipping_tree(ws, 0, trees) is True
    for a in ALIASES:
        with leerie._bound_repo(a):
            assert leerie._standing_defect_overturned(
                ws, {"item": 0, "kind": "missing", "where": "item 0"},
                leerie._shipping_tree(ws)) == (
                "required item 0 is measured met on the tree that ships")
    leerie._decide_outcome(ws, any_commits=True)
    assert [r for r in ws.data["outcome_reasons"]
            if "not read on the tree that ships" in r] == []
