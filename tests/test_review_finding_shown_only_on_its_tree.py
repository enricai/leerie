"""A review finding is evidence about the tree it quotes (DESIGN §9 *A review
finding is evidence about the tree it quotes*; #1064).

On a tree after the one the first whole-PR review read, a finding is shown,
can be set aside, and can make or keep a defect only while its quote is still
in that tree's file — the same check by which a standing defect leaves when
every review quote it was found on is gone. Before this, the shipping-tree
re-decision showed every first-review finding on an item still unmet: one a
kept step had removed the code of was set aside by the fixer, the settled
"the task requires it" refused the set-aside at no cost, and the refusal came
back as a residual defect of the tree that ships (run d464e0d1, 4 → 0 → 2
with no code change). The pass's later rounds were shown the same stale
findings, computed once before its first round.

Real path: `_run_pr_review`, `_run_final_conformance`, `_run_delivery_redrive`,
`_redecide_final_defects` with its real adjudication, on the real `World`
(real git, State, run repository); only `claude_p` is stubbed.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

import tests.test_defect_standing_from_shipped_tree as H
from tests.test_delivery_redrive import World, _git
from tests.test_run_final_conformance import _clean_result

ITEMS = ["b handles late results", "b handles an empty list"]
# On item 0, which stays unmet on the tree that ships.
LATE_0 = {**H.LATE, "item_id": "0"}
LATE_FIXED = "export const b = 2; // keeps late results"


def _world(leerie, tmp_path, monkeypatch):
    w = World(leerie, tmp_path, n_sets=0, items=ITEMS)
    w.st.data["task"] = "make b handle late and empty results"
    w.st.data["answers"] = {"source_of_truth": "codebase"}
    w.st.save()
    w.install(monkeypatch)
    m = {t: "sonnet" for t in leerie.WORKER_TYPES}
    e = {t: None for t in leerie.WORKER_TYPES}
    return w, m, e


def _review_buggy_tree(leerie, w, wk, m, e) -> None:
    """The first review reads the tree with both bugs: LATE (item 0) and
    EMPTY (no item), both quotes verified there."""
    H._commit(w, "src/b.ts", H.LATE["quote"] + "\n" + H.EMPTY["quote"] + "\n",
              "s2: b")
    wk.reviews.append([dict(LATE_0), dict(H.EMPTY)])
    rec = asyncio.run(leerie._run_pr_review(w.dir, w.st, w.caps, m, e))
    assert [f["verified"] for f in rec["findings"]] == [True, True]


def _advisory(prompt: str) -> list[tuple[str, str]]:
    return [(f["finding_id"], f["quote"])
            for f in H._section(prompt, "ADVISORY WHOLE-PR REVIEW")]


def _set_aside_every_finding(cwd: Path, prompt: str) -> dict:
    """The re-decision's fixer sets aside every review finding it is shown as
    out of scope, as run d464e0d1's did ("did not read the code")."""
    return _clean_result(set_aside=[
        {"finding_id": fid, "reason_kind": "larger_change",
         "quote": "out of scope"} for fid, _ in _advisory(prompt)])


def test_a_finding_whose_code_a_kept_step_removed_is_not_refused_into_a_row(
        leerie, tmp_path, monkeypatch):
    w, m, e = _world(leerie, tmp_path, monkeypatch)
    wk = H.Workers(leerie, monkeypatch)
    _review_buggy_tree(leerie, w, wk, m, e)
    asyncio.run(leerie._run_final_conformance(w.dir, w.st, w.caps, m, e,
                                              unmet_required_items=[]))
    H._redrive_judged_after(leerie, monkeypatch, w, m, e)
    # A later step that commits removes LATE's code; EMPTY's stays. Final
    # detection still calls item 0 unmet on the tree that ships (as in
    # d464e0d1, whose item was budget-skipped).
    H._commit(w, "src/b.ts", LATE_FIXED + "\n" + H.EMPTY["quote"] + "\n",
              "later step")
    H._restamp(w)
    w.st.data["delivery_gate"]["unmet_final"] = [
        {"item_index": 0, "evidence": "still unmet"}]
    w.st.save()
    wk.reviews.append([dict(H.EMPTY)])     # the review of the tree that ships
    wk.rejudge = _set_aside_every_finding
    wk.resolve = "yes"                     # the task requires item 0
    _out, _reasons, new = H._finalize_tail(leerie, w, wk, m, e)

    [call] = [c for c in new if c["sid"] == "final-conformer-shipped"]
    # Only the finding whose quote is in the shipped file is shown.
    assert _advisory(call["prompt"]) == [("pr-1", H.EMPTY["quote"])]
    rows = w.st.data["conformance"]["_shipped"]["residual_defects"]
    assert not [r for r in rows
                if H.LATE["explanation"] in str(r.get("concrete_case"))
                or r.get("line") == 1], rows
    # Nobody was asked about LATE: nothing set it aside.
    asked = [q["context"]["finding"]["quote"]
             for q in (w.st.data.get("intent_questions") or {}).values()
             if q.get("source") == "set_aside"]
    assert H.LATE["quote"] not in asked, asked


def test_a_pass_round_is_not_shown_a_finding_an_earlier_round_removed(
        leerie, tmp_path, monkeypatch):
    w, m, e = _world(leerie, tmp_path, monkeypatch)
    wk = H.Workers(leerie, monkeypatch)
    _review_buggy_tree(leerie, w, wk, m, e)
    prompts: list[str] = []
    real = leerie.claude_p

    async def pass_rounds(**kw):
        if kw.get("schema_key") != "conformer" or not str(
                kw.get("sid") or "").startswith("final-conformer-r"):
            return await real(**kw)
        prompts.append(kw["user_prompt"])
        if len(prompts) == 1:
            # Round 0 fixes LATE (its code is gone) and leaves EMPTY.
            cwd = Path(kw["cwd"])
            (cwd / "src/b.ts").write_text(
                LATE_FIXED + "\n" + H.EMPTY["quote"] + "\n")
            _git(cwd, "add", "-A")
            _git(cwd, "-c", "user.email=t@t", "-c", "user.name=t", "commit",
                 "-qm", "conformer: keep late results")
            return _clean_result(solution_defects=[H._reported(H.EMPTY)])
        return _clean_result()
    monkeypatch.setattr(leerie, "claude_p", pass_rounds)
    w.caps["conformance_rounds"] = 2
    asyncio.run(leerie._run_final_conformance(w.dir, w.st, w.caps, m, e,
                                              unmet_required_items=[]))
    assert len(prompts) == 2, len(prompts)
    assert _advisory(prompts[0]) == [("pr-0", H.LATE["quote"]),
                                     ("pr-1", H.EMPTY["quote"])]
    assert _advisory(prompts[1]) == [("pr-1", H.EMPTY["quote"])]
