"""A group's one row keeps every member's words (DESIGN §9 *Every row the
pass adds is asked too*; #1376).

#1376: a review finding claimed that one function passes a matcher wherever
it is called, so two call sites disagree on every flow with no fold
declared, and gave one flow as its reproduction. The restatement judge
grouped it with the round's reported row (#886), whose words were that one
flow; the group's row kept only those words (#1007 carried the members'
anchors, never their words). A later fix covered that flow alone, and the
`incorrect` question — `_standing_defect_finding`'s text, the row's words —
was answered `no` on the flow while the claim still held. The next review's
finding of the same lines and the same claim was then dropped as judged
before (#1148), though no decision had been asked of the claim.

The rule: the group's row carries the other members' words
(`member_claims`), and a question asked of that row shows them as that same
defect in other words. The row's re-drive key and its question's id stay of
its own words.

Real path: `_run_pr_review`, `_run_final_conformance`,
`_pass_round_restatements`, `_restatement_links`, `_fill_group_anchors`,
`_group_members`, `_residual_defect_row`, `_standing_defect_finding` and
`_set_aside_question` on a real git repository, State and run repository
(tests/test_final_pass_rows_asked_first.py's world); only `claude_p` is
stubbed.
"""
from __future__ import annotations

import asyncio
import json

from tests.test_defect_standing_from_shipped_tree import LATE
from tests.test_final_pass_rows_asked_first import (
    AGAIN, REPORTED, SET_ASIDE, _final, _workers)
from tests.test_intent_resolver import FINDING, _review, _setup
from tests.test_redecided_defects_are_redriven import (
    FILLER, GOOD_B, GOOD_N, _edit_line, _world)
from tests.test_run_final_conformance import _clean_result, env  # noqa: F401

INCORRECT = {"finding_id": "defect-0", "reason_kind": "incorrect",
             "quote": "if (guard) return;"}


def _grouped_row(env, monkeypatch) -> dict:  # noqa: F811
    """The pass's one row of a reported row and two review findings the
    judge names the same defect."""
    leerie = env["leerie"]
    _setup(env)
    _review(leerie, env, monkeypatch, [FINDING, AGAIN])
    _workers(leerie, monkeypatch, conformer=_clean_result(
        solution_defects=[dict(REPORTED)], set_aside=SET_ASIDE),
        same={"pr-0": "reported-0", "pr-1": "reported-0"})
    [row] = _final(leerie, env)["residual_defects"]
    return row


def test_the_groups_row_keeps_every_members_words(env, monkeypatch):  # noqa: F811
    """The reported row leads; both findings' words are kept on it, in
    member order, beside its own (on main: no `member_claims`, the findings'
    words gone with their rows)."""
    row = _grouped_row(env, monkeypatch)
    assert row["concrete_case"] == REPORTED["concrete_case"]
    assert row["member_claims"] == [FINDING["explanation"],
                                    AGAIN["explanation"]]


def test_a_question_of_the_row_asks_of_every_members_words(
        env, monkeypatch):  # noqa: F811
    """The `incorrect` question of that row, as standing defect 0, names the
    row's case and each finding's claim as the same defect (on main: only
    the row's case, so a fix of that case alone is answered `no`)."""
    leerie = env["leerie"]
    row = _grouped_row(env, monkeypatch)
    finding = leerie._standing_defect_finding(0, row)
    q = leerie._set_aside_question(finding, INCORRECT, env["st"])
    case_at = q.index(REPORTED["concrete_case"])
    tail = q[case_at:]
    assert (f'(1) "{FINDING["explanation"]}" '
            f'(2) "{AGAIN["explanation"]}"') in tail
    assert "Other checks reported this same defect in their own words" in tail
    assert q.endswith("Does the code there still have the defect this "
                      "finding reports?")


def test_the_words_change_no_key_and_no_question_id(env, monkeypatch):  # noqa: F811
    """`member_claims` travels with the row but is no part of its identity:
    its re-drive key and its `incorrect` question's id are those of the row
    without it, so no recorded decision or handed defect is orphaned."""
    leerie = env["leerie"]
    row = _grouped_row(env, monkeypatch)
    bare = {k: v for k, v in row.items() if k != "member_claims"}
    assert bare != row
    assert leerie._solution_defect_key(row) == leerie._solution_defect_key(
        bare)
    assert leerie._standing_defect_qid(row, "tree:t") == \
        leerie._standing_defect_qid(bare, "tree:t")


def test_a_row_with_no_members_asks_its_own_words(env):  # noqa: F811
    """The control: a row grouped with nothing keeps no `member_claims` and
    its question is its own words, as before."""
    leerie = env["leerie"]
    row = leerie._residual_defect_row(dict(REPORTED))
    assert "member_claims" not in leerie._fill_group_anchors(row, [])
    finding = leerie._standing_defect_finding(0, row)
    assert finding["text"] == (f"{REPORTED['concrete_case']} "
                               f"({REPORTED['why_ships_a_defect']})")


def test_the_redrive_fixer_is_handed_every_members_words(
        leerie, tmp_path, monkeypatch):
    """The delivery re-drive hands a standing row's `member_claims` on the
    defect's entry, so its fixer is shown the claim, not only the example
    the row's `concrete_case` gives (on main: the note is built field by
    field and drops them — the fixer fixes the example while the question
    of the row asks of the claim, and the defect is driven again).

    Real path: `_run_final_conformance` then `_run_delivery_redrive`
    (tests/test_redecided_defects_are_redriven.py's world); the pass's row
    is given the words a group would have left on it."""
    claim = "b() drops every late result, wherever it is called from"
    w, wk, m, e = _world(leerie, tmp_path, monkeypatch,
                         [LATE["quote"], FILLER, GOOD_N],
                         first_review=[dict(LATE)])
    wk.fixes[LATE["explanation"]] = _edit_line(w, 0, GOOD_B, "s2: late")
    wk.reviews += [[], [], []]
    asyncio.run(leerie._run_final_conformance(w.dir, w.st, w.caps, m, e,
                                              unmet_required_items=[]))
    [row] = w.st.data["conformance"]["_final"]["residual_defects"]
    row["member_claims"] = [claim]
    w.st.save()
    asyncio.run(leerie._run_delivery_redrive(w.dir, w.st, w.caps, m, e))
    first = wk.redrives()[0]
    arr, _ = json.JSONDecoder().raw_decode(first[first.index("\n[") + 1:])
    [entry] = [x for x in arr if x.get("kind") == "solution_defect"]
    assert entry["concrete_case"] == row["concrete_case"]
    assert entry["member_claims"] == [claim]


def test_the_redrive_note_shows_member_claims_only_when_there_are(leerie):
    """`_redrive_note` renders a note's `member_claims` on its entry, and
    nothing for a note with none."""
    note = {"kind": "solution_defect", "key": "k", "defect_kind": "bug",
            "where": "src/b.ts:1", "concrete_case": "late results",
            "why": "dropped", "exercised": []}
    claim = 'b() drops every "late" result'
    text = leerie._redrive_note([{**note, "member_claims": [claim]}], rnd=1,
                                merged=[], held_names=[], defect_shape="",
                                selfcheck=None)
    arr, _ = json.JSONDecoder().raw_decode(text[text.index("\n[") + 1:])
    assert [x.get("member_claims") for x in arr] == [[claim]]
    plain = leerie._redrive_note([note], rnd=1, merged=[], held_names=[],
                                 defect_shape="", selfcheck=None)
    assert "member_claims" not in plain
