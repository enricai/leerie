"""The re-decision on the tree that ships shows the unmet required items as
the latest delivery verdict reads them, with the tree it read named, and
never makes a row of one (DESIGN §9 *A finding is evidence about the tree
it was measured on, whatever check produced it*; #1143).

#1143: on a broad deletion run the re-decision built its `unmet-<i>`
findings from `delivery_gate.unmet_before` — the pre-pass verdict, read on
the run's base before any subtask changed it ("the git diff against the run
base is empty") — and used the latest verdict only to filter them, and only
when that verdict was of the tree that ships. After a kept re-drive round it
never is, so every pre-pass item was shown with base-tree evidence, under a
header claiming "this integrated tree", and each one the fixer's draw left
unanswered counted as an unfixed defect of the tree that ships. The two
items only the latest read found unmet were never shown.

Real path: the final conformance pass (`_run_final_conformance`, handed the
pre-pass's unmet item; it reports one code defect, the standing defect that
makes the re-decision run), final detection's verdict, a later commit,
`_redecide_final_defects`. Real git, State and run repository; only
`claude_p` is stubbed.
"""
from __future__ import annotations

import asyncio
import re

import pytest

from tests.test_defect_standing_from_shipped_tree import _commit, _restamp
from tests.test_delivery_redrive import World, _git
from tests.test_run_final_conformance import _clean_result

ITEMS = ["remove every unused export", "remove every unused dependency"]
PRE_PASS = "git diff against the run base is empty; the run deleted nothing"
LATEST = ["exports with no production importer remain in src/b.ts",
          "a direct dependency the code never imports is still declared"]


DEFECT = {"kind": "bug", "where": "src/b.ts:1", "file": "src/b.ts",
          "line": 1, "concrete_case": "lead is exported but never imported",
          "actionable": True, "fixed": False,
          "why_ships_a_defect": "reported"}


class _Workers:
    """The pass reports one code defect (the standing defect that makes the
    re-decision run) and answers nothing of the unmet item it is shown; the
    re-decision's round answers nothing; the restatement judge names no
    standing defect for any candidate row."""

    def __init__(self, leerie, monkeypatch):
        self.calls: list[dict] = []

        async def fake(**kw):
            sk, sid = kw.get("schema_key"), kw.get("sid") or ""
            self.calls.append({"schema_key": sk, "sid": sid,
                               "prompt": kw.get("user_prompt", "")})
            if sk == "pr_reviewer":
                return {"findings": []}
            if sk == "conformer" and sid == "final-conformer-shipped":
                return _clean_result()
            if sk == "conformer":
                return _clean_result(solution_defects=[dict(DEFECT)])
            if sk == "restatement_judge":
                ids = re.findall(r'"id": "([^"]+)"', kw["user_prompt"])
                return {"answers": [{"id": c, "same_as": ""} for c in ids]}
            raise AssertionError(f"unexpected worker {sk} {sid}")
        monkeypatch.setattr(leerie, "claude_p", fake)


def _run(leerie, tmp_path, monkeypatch, *, stale: bool,
         whole_change: bool = False):
    """The pre-pass found item 0 unmet on the base; the pass is handed it;
    final detection reads items 0 and 1 unmet, with its own evidence — on
    the tree that ships, or (`stale`) on the tree before a later commit.
    `whole_change`: final detection's stamp is the whole change's
    `{alias: tree}`, as at several repositories, and so is the tree that
    ships (`_shipping_trees`)."""
    w = World(leerie, tmp_path, n_sets=0, items=ITEMS)
    w.st.data["task"] = "remove the unused code and dependencies"
    w.st.data["answers"] = {"source_of_truth": "codebase"}
    w.st.save()
    w.install(monkeypatch)
    wk = _Workers(leerie, monkeypatch)
    models = {t: "sonnet" for t in leerie.WORKER_TYPES}
    efforts = {t: None for t in leerie.WORKER_TYPES}
    pre_pass = [{"item_index": 0, "item": ITEMS[0], "evidence": PRE_PASS}]
    gate = w.st.data.setdefault("delivery_gate", {})
    gate.update(unmet_before=pre_pass, judged_before={
        "sha": w.base,
        "tree": _git(w.staging, "rev-parse", f"{w.base}^{{tree}}"),
        "unmet": pre_pass, "details": []})
    w.st.save()
    _commit(w, "src/b.ts", "export const lead = 1;\n", "s2: deletions")
    assert asyncio.run(leerie._run_pr_review(
        w.dir, w.st, w.caps, models, efforts))["n_verified"] == 0
    _restamp(w)
    asyncio.run(leerie._run_final_conformance(
        w.dir, w.st, w.caps, models, efforts,
        unmet_required_items=pre_pass))
    if stale:
        _restamp(w)
    _commit(w, "src/c.ts", "export const c = 1;\n", "re-drive r1 g0")
    if not stale:
        _restamp(w)
    gate = w.st.data["delivery_gate"]
    gate["unmet_final"] = [
        {"item_index": i, "item": ITEMS[i], "evidence": LATEST[i],
         "by": ["judge"]} for i in (0, 1)]
    gate["items"] = [{"item_index": i, "item": ITEMS[i], "verdict": "unmet",
                      "by": ["judge"]} for i in (0, 1)]
    if whole_change:
        alias = leerie._repo_aliases()[0]
        gate["final_tree"] = {alias: gate["final_tree"]}
        monkeypatch.setattr(leerie, "_shipping_trees", lambda st: {
            alias: leerie._shipping_tree(st)})
    w.st.save()
    asyncio.run(leerie._redecide_final_defects(w.dir, w.st, w.caps, models,
                                               efforts))
    [call] = [c for c in wk.calls if c["sid"] == "final-conformer-shipped"]
    return w, call["prompt"], w.st.data["conformance"]["_shipped"]


@pytest.mark.parametrize("stale", [True, False])
def test_the_items_shown_are_the_latest_verdicts_with_its_tree(
        leerie, tmp_path, monkeypatch, stale):
    """Both items, each with the latest read's evidence, under that read's
    tree — never the pre-pass's base-tree evidence, and item 1, which only
    the latest read found unmet, is shown too."""
    w, prompt, _ = _run(leerie, tmp_path, monkeypatch, stale=stale)
    final_tree = w.st.data["delivery_gate"]["final_tree"]
    assert PRE_PASS not in prompt
    section = prompt.split("UNMET REQUIRED ITEMS (delivery gate):", 1)[1]
    assert f"  - [0] {ITEMS[0]}\n    evidence: {LATEST[0]}" in section
    assert f"  - [1] {ITEMS[1]}\n    evidence: {LATEST[1]}" in section
    where = ("an earlier tree than the one you are reading" if stale
             else "the tree you are reading")
    assert (f"judge checked the task's explicit required items on tree "
            f"{final_tree[:12]}, {where}, and found the following NOT met "
            "there") in section
    # Not a finding to set aside: no id, no set-aside instruction for it.
    assert "(finding_id unmet-" not in prompt
    assert "this integrated tree" not in section.split("\n\n", 1)[0]


@pytest.mark.parametrize("stale", [True, False])
def test_an_unmet_item_left_unanswered_is_no_row(leerie, tmp_path,
                                                monkeypatch, stale):
    """The round answers nothing: the standing defect the pass left stays,
    and no item's verdict becomes a row of the tree that ships — the outcome
    reads that verdict itself, on the tree it was read on."""
    _, _, shipped = _run(leerie, tmp_path, monkeypatch, stale=stale)
    rows = shipped["residual_defects"]
    assert [(d["kind"], d["concrete_case"]) for d in rows] == [
        ("bug", DEFECT["concrete_case"])], rows
    assert not any(d["kind"] == leerie.FINDING_UNANSWERED_KIND
                   for d in rows)
    assert not any(PRE_PASS in (d.get("concrete_case") or "") for d in rows)


def test_the_tree_phrase(leerie):
    """`_unmet_read_on`: the verdict's tree, said to be the one read or an
    earlier one."""
    assert (leerie._unmet_read_on("a" * 40, "a" * 40)
            == f"tree {'a' * 12}, the tree you are reading")
    assert (leerie._unmet_read_on("a" * 40, "b" * 40)
            == f"tree {'a' * 12}, an earlier tree than the one you are "
               "reading")
    assert (leerie._unmet_read_on("", "b" * 40)
            == "an unrecorded tree, an earlier tree than the one you are "
               "reading")


def test_the_pass_section_is_unchanged(leerie):
    """Without `read_on` (the pass's rounds), each item keeps its id and the
    set-aside instruction, under the integrated tree it was read on."""
    text = leerie._format_unmet_required_items_section(
        [{"item_index": 0, "item": ITEMS[0], "evidence": LATEST[0]}])
    assert "judge verified this integrated tree" in text
    assert f"  - [0] (finding_id unmet-0) {ITEMS[0]}" in text
    assert "One you do not remedy goes in `set_aside`" in text


def test_a_whole_change_stamp_is_compared_with_every_tree_that_ships(
        leerie, tmp_path, monkeypatch):
    """An item verdict is of the whole change: its `{alias: tree}` stamp is
    compared with `_shipping_trees`, as the outcome compares it, never with
    the bound repository's tree alone, which it can never equal."""
    _, prompt, shipped = _run(leerie, tmp_path, monkeypatch, stale=False,
                              whole_change=True)
    section = prompt.split("UNMET REQUIRED ITEMS (delivery gate):", 1)[1]
    assert ", the tree you are reading, and found the following NOT met" \
        in section
    assert [(d["kind"], d["concrete_case"])
            for d in shipped["residual_defects"]] == [
        ("bug", DEFECT["concrete_case"])]
