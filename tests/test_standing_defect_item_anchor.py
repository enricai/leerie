"""A standing defect anchored to a required item, not to code, is decided by
that item's own verdict on the tree that ships (DESIGN §9 *A defect's
location is typed, never read out of its words*, *The final conformance's
verdict is of the tree that ships*; #776).

#776: the pass's conformer set aside an unmet required item's finding, the
task refused the set-aside, and the run carried a `set_aside_refused` defect
whose location is "required item N" — no file. `_standing_defect_cleared`
read only code evidence and returned at `if not path`, so the defect stood on
every later tree, whatever that item's verdict there, and the re-drive drove
it every round without end.

Real path, in `_run_phases` order: `_run_pr_review` (no findings), the final
conformance pass (`_run_final_conformance`: its round sets aside `unmet-0`,
the intent resolver answers that the task requires it), a later commit,
final detection's verdict on that commit, `_redecide_final_defects` on the
tree that ships. Real git, State and run repository; only `claude_p` is
stubbed.
"""
from __future__ import annotations

import asyncio

import pytest

from tests.test_defect_standing_from_shipped_tree import (
    _commit,
    _restamp,
    _section,
    resolver_reply,
)
from tests.test_delivery_redrive import World
from tests.test_run_final_conformance import _clean_result

ITEM = "leadOf handles an empty step"
EVIDENCE = "leadOf('') reads past the end of the step"


class _Workers:
    """The pass's rounds set aside the unmet item's finding as
    `larger_change`; the resolver answers that the task requires it; the
    re-decision on the tree that ships is silent."""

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
                return _clean_result(set_aside=[{
                    "finding_id": "unmet-0", "reason_kind": "larger_change",
                    "reason": "a larger change than this run", "quote": ""}])
            if sk == "intent_resolver":
                task = kw["user_prompt"].split("THE TASK (verbatim):", 1)[1]
                return resolver_reply("yes", task.strip())
            raise AssertionError(f"unexpected worker {sk} {sid}")
        monkeypatch.setattr(leerie, "claude_p", fake)


def _run(leerie, tmp_path, monkeypatch, verdict: str | None,
         stale: bool = False):
    """The pass leaves the refused set-aside of item 0; a later step commits;
    final detection records item 0 as `verdict` (None: no row) on the tree
    that ships — or, `stale`, on the tree before that step; the re-decision
    runs."""
    w = World(leerie, tmp_path, n_sets=0, items=[ITEM])
    w.st.data["task"] = "make leadOf handle an empty step"
    w.st.data["answers"] = {"source_of_truth": "codebase"}
    w.st.save()
    w.install(monkeypatch)
    wk = _Workers(leerie, monkeypatch)
    models = {t: "sonnet" for t in leerie.WORKER_TYPES}
    efforts = {t: None for t in leerie.WORKER_TYPES}
    _commit(w, "src/b.ts", "export const lead = 1;\n", "s2: leadOf")
    assert asyncio.run(leerie._run_pr_review(
        w.dir, w.st, w.caps, models, efforts))["n_verified"] == 0
    _restamp(w)
    asyncio.run(leerie._run_final_conformance(
        w.dir, w.st, w.caps, models, efforts,
        unmet_required_items=[{"item_index": 0, "item": ITEM,
                               "evidence": EVIDENCE}]))
    fin = w.st.data["conformance"]["_final"]
    if stale:
        _restamp(w)
    _commit(w, "src/c.ts", "export const c = 1;\n", "later step")
    if not stale:
        _restamp(w)
    gate = w.st.data["delivery_gate"]
    gate["unmet_final"] = ([{"item_index": 0, "item": ITEM,
                             "evidence": EVIDENCE, "by": ["judge"]}]
                           if verdict == "unmet" else [])
    gate["items"] = ([] if verdict is None else
                     [{"item_index": 0, "item": ITEM, "verdict": verdict,
                       "by": ["judge"] if verdict == "unmet" else []}])
    w.st.save()
    asyncio.run(leerie._redecide_final_defects(w.dir, w.st, w.caps, models,
                                               efforts))
    return wk, fin, w.st.data["conformance"]["_shipped"]


def test_776_the_refused_set_aside_carries_its_item(leerie, tmp_path,
                                                    monkeypatch):
    """The pass's defect is anchored to item 0: no `file`, `item` 0."""
    _, fin, _ = _run(leerie, tmp_path, monkeypatch, "unmet")
    assert [(d["kind"], d["where"], d["file"], d.get("item"))
            for d in fin["residual_defects"]] \
        == [("set_aside_refused", "required item 0", "", 0)]


def test_776_replay_it_leaves_once_its_item_is_met_on_the_shipping_tree(
        leerie, tmp_path, monkeypatch, capsys):
    """The issue's shape: the re-decision does not report the item-anchored
    defect again and final detection measured its item met on the tree that
    ships — it leaves, on that verdict."""
    wk, fin, shipped = _run(leerie, tmp_path, monkeypatch, "met")
    assert len(fin["residual_defects"]) == 1
    assert shipped["residual_defects"] == []
    assert ("defect-0 [set_aside_refused] required item 0 left — not "
            "reported again, and required item 0 is measured met on the "
            "tree that ships") in capsys.readouterr().out
    # The round was shown it, with its item, and told how it leaves.
    [call] = [c for c in wk.calls if c["sid"] == "final-conformer-shipped"]
    rows = _section(call["prompt"], "UNFIXED SOLUTION DEFECTS")
    assert [(r["defect_id"], r["file"], r["item"]) for r in rows] \
        == [("defect-0", "", 0)]
    assert ("it leaves once that item is measured met on this tree"
            in call["prompt"])


@pytest.mark.parametrize("verdict", ["unmet", "unknown", "external", None])
def test_it_stays_while_its_item_is_not_measured_met(
        leerie, tmp_path, monkeypatch, verdict, capsys):
    """Silence alone never removes it: an item not measured met on the tree
    that ships keeps the defect, with its item."""
    _, _, shipped = _run(leerie, tmp_path, monkeypatch, verdict)
    assert [(d["kind"], d["file"], d["item"])
            for d in shipped["residual_defects"]] \
        == [("set_aside_refused", "", 0)]
    assert ("defect-0 [set_aside_refused] required item 0 stays"
            in capsys.readouterr().out)


def test_a_met_of_an_earlier_tree_keeps_it(leerie, tmp_path, monkeypatch):
    """Final detection's met was measured before the later step moved the
    run branch: it is not a verdict of the tree that ships."""
    _, _, shipped = _run(leerie, tmp_path, monkeypatch, "met", stale=True)
    assert [(d["kind"], d["item"]) for d in shipped["residual_defects"]] \
        == [("set_aside_refused", 0)]


def test_item_met_on_shipping_tree_reads_only_a_full_met(leerie, tmp_path):
    """The verdict read: of the tree given, final detection's, its judge not
    crashed, not ratchet-unverified, and the row's own `met` — a met of the
    other parts only is not a met."""
    st = leerie.State(tmp_path / "state", "run-r", repo_root=tmp_path)
    met = {"item_index": 0, "verdict": "met", "by": []}
    st.data["delivery_gate"] = {"unmet_final": [], "final_sha": "c",
                                "final_tree": "T", "items": [met]}
    assert leerie._item_met_on_shipping_tree(st, 0, "T") is True
    assert leerie._item_met_on_shipping_tree(st, 0, "U") is False
    assert leerie._item_met_on_shipping_tree(st, 1, "T") is False
    st.data["delivery_gate"]["items"] = [
        {"item_index": 0, "verdict": "unknown", "other_parts": "met"}]
    assert leerie._item_met_on_shipping_tree(st, 0, "T") is False
    st.data["delivery_gate"]["items"] = [met]
    st.data["delivery_ratchet"] = {"unverified": {"0": {"sha": "c"}}}
    assert leerie._item_met_on_shipping_tree(st, 0, "T") is False
    st.data["delivery_ratchet"] = {}
    st.data["delivery_gate"]["final_judge"] = {"error": "crashed"}
    assert leerie._item_met_on_shipping_tree(st, 0, "T") is False


def test_the_item_is_typed_a_non_bool_int(leerie):
    """A row keeps `item` beside its file and lines; a finding on the
    contract, or a non-int, carries no item."""
    row = leerie._residual_defect_row(
        {"kind": "set_aside_refused", "where": "src/b.ts:1", "file": "src/b.ts",
         "line": 1, "item": 0, "concrete_case": "c",
         "why_ships_a_defect": "w"})
    assert (row["file"], row["line"], row["item"]) == ("src/b.ts", 1, 0)
    assert leerie._finding_location(
        {"file": "", "item": "contract"}) == {"file": ""}
    assert leerie._finding_location(
        {"file": "", "item": True}) == {"file": ""}
