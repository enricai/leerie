"""Handing a round a target is not attempting it, and only an attempt spends
the target's turn (DESIGN §8 *Delivery re-drive* rule 1; #1088).

Before this rule a re-drive group whose worker answered every handed
solution defect `not_attempted` (or not at all) and never ran its handed
probes went straight to the whole verdict, and once kept counted every
handed defect driven — closing it for every later group of the round,
which logged "driven by an earlier kept group — not handed on" — kept every
key's charge, and kept every member's round draw. Measured (#1088): one
group handed 9 defects and 6 probes fixed one probe in 76 s, was measured
for ~69 min, and spent every member's round on targets it never touched.

Now its own session is asked once to attempt what it left untried before
anything is measured; what is still untried is handed back — the round's
later groups get it — and a group that attempted nothing hands its round
back, each once per draw.

Drives the real `_run_delivery_redrive` on the World of
tests/test_solution_defect_driven_once.py (real git, the real group loop,
routing, the clean-tree gate). Only workers are stubbed: the implementer
and its re-ask (told apart by `resume_session`). Synthetic placeholders
only."""
from __future__ import annotations

import pytest

from tests.test_solution_defect_driven_once import (
    CASE, DEFECT_NOTE, _key, _world)


def _fixer(leerie, monkeypatch, w, answers: list[str | None]) -> list[dict]:
    """Every implementer call, recorded; the i-th answers the defect
    `answers[i]` (None: no answer at all). Commits come from `w.edits`."""
    seen: list[dict] = []
    inner = leerie.claude_p
    monkeypatch.setattr(leerie, "_log_session_id", lambda _p: "sess-1")

    async def cp(**kw):
        res = await inner(**kw)
        if kw.get("schema_key") not in (None, "implementer"):
            return res
        seen.append({"sid": kw["sid"], "resume": kw.get("resume_session"),
                     "prompt": kw["user_prompt"]})
        a = answers[len(seen) - 1] if len(seen) <= len(answers) else None
        res = {k: v for k, v in res.items() if k != "defect_answers"}
        if a is not None:
            res["defect_answers"] = [
                {"defect_key": _key(leerie, w.st), "answer": a}]
        return res
    monkeypatch.setattr(leerie, "claude_p", cp)
    return seen


def _two_groups(leerie, tmp_path, monkeypatch):
    # `where` names no subtask's file, so rule 2 routes the defect to both
    # groups (s1, s2), one round each.
    return _world(leerie, tmp_path, monkeypatch, where="src/elsewhere.ts:3",
                  file="src/elsewhere.ts")


@pytest.mark.covers("cap:untried_target_reasks")
def test_an_untried_defect_is_reasked_then_handed_to_the_next_group(
        leerie, tmp_path, monkeypatch):
    """The issue's shape: group 0 commits something and answers the defect
    `not_attempted`, and again when re-asked. It is not driven: group 1 is
    handed it and fixes it. On main group 1 was skipped `nothing_left`."""
    w = _two_groups(leerie, tmp_path, monkeypatch)
    key = _key(leerie, w.st)
    seen = _fixer(leerie, monkeypatch, w,
                  ["not_attempted", "not_attempted", "fixed"])
    w.edits = [lambda w: w.write("export const a = 1; // other\n", "other"),
               None,
               lambda w: w.write("export const a = 1; // guard\n", "guard")]
    w.run()
    rec = w.st.data["delivery_redrive"]
    g0, g1 = rec["rounds"][0]["groups"]
    assert (g0["members"], g1["members"]) == (["s1"], ["s2"])
    # Group 0's own session, re-asked once before its commit was measured.
    assert [(c["sid"], c["resume"]) for c in seen] == [
        ("delivery-redrive-r1-g0", None),
        ("delivery-redrive-r1-g0-untried1", "sess-1"),
        ("delivery-redrive-r1-g1", None)]
    assert seen[1]["prompt"].startswith(
        "Before anything you committed is measured")
    assert f"`{key}`" in seen[1]["prompt"]
    [asked] = g0["untried_reasks"]
    assert (asked["defects"], asked["probes"]) == ([key], [])
    assert asked["answers"] == {key: {"answer": "not_attempted"}}
    assert g0["untried"] == {"defects": [key], "probes": [], "items": []}
    # Kept, but the defect was not driven by it, and its key went back.
    assert not g0.get("rolled_back")
    assert "defects_driven" not in g0
    assert g0["untried_handed_back"] == [key]
    assert g0["attempted_nothing"] is True
    # Group 1 was handed it, fixed it, and drove it.
    assert "defects_closed" not in g1 and "skipped" not in g1
    assert DEFECT_NOTE in seen[2]["prompt"] and CASE in seen[2]["prompt"]
    assert g1["defects_driven"] == [key]
    assert "untried_reasks" not in g1
    assert rec["defects_driven"] == [key]
    assert rec["defects_handed"] == [key]
    assert rec["handed_refunds"] == [f"{key}@1"]
    # Group 0 attempted nothing: its member's round went back, once.
    assert w.st.data["redrive_rounds"] == {"s1": 0, "s2": 1}


def test_a_missing_answer_is_untried_like_not_attempted(
        leerie, tmp_path, monkeypatch):
    """No answer at all is no attempt either."""
    w = _two_groups(leerie, tmp_path, monkeypatch)
    key = _key(leerie, w.st)
    seen = _fixer(leerie, monkeypatch, w, [None, None, "fixed"])
    w.edits = [None, None,
               lambda w: w.write("export const a = 1; // guard\n", "guard")]
    w.run()
    g0, g1 = w.st.data["delivery_redrive"]["rounds"][0]["groups"]
    assert [c["resume"] for c in seen] == [None, "sess-1", None]
    assert g0["untried"] == {"defects": [key], "probes": [], "items": []}
    assert "defects_driven" not in g0
    assert g1["defects_driven"] == [key]


def test_a_reask_that_attempts_it_drives_it_in_the_same_group(
        leerie, tmp_path, monkeypatch):
    """The re-ask attempts the defect: one verdict covers that attempt, and
    the round's later group holding it is skipped as on main."""
    w = _two_groups(leerie, tmp_path, monkeypatch)
    key = _key(leerie, w.st)
    seen = _fixer(leerie, monkeypatch, w, ["not_attempted", "fixed"])
    w.edits = [None,
               lambda w: w.write("export const a = 1; // guard\n", "guard")]
    w.run()
    g0, g1 = w.st.data["delivery_redrive"]["rounds"][0]["groups"]
    assert [c["resume"] for c in seen] == [None, "sess-1"]
    [asked] = g0["untried_reasks"]
    assert asked["answers"] == {key: {"answer": "fixed"}}
    assert g0["defect_answers"][key]["answer"] == "fixed"
    assert "untried" not in g0 and "untried_handed_back" not in g0
    assert "attempted_nothing" not in g0
    assert g0["defects_driven"] == [key]
    assert g1["defects_closed"] == [key] and g1["skipped"] == "nothing_left"
    assert w.st.data["redrive_rounds"] == {"s1": 1}


def test_a_defect_answered_fixed_is_not_reasked(leerie, tmp_path,
                                                monkeypatch):
    """An attempt spends its turn exactly as before."""
    w = _two_groups(leerie, tmp_path, monkeypatch)
    key = _key(leerie, w.st)
    seen = _fixer(leerie, monkeypatch, w, ["fixed"])
    w.edits = [lambda w: w.write("export const a = 1; // guard\n", "guard")]
    w.run()
    g0, g1 = w.st.data["delivery_redrive"]["rounds"][0]["groups"]
    assert [c["resume"] for c in seen] == [None]
    assert "untried_reasks" not in g0 and "untried" not in g0
    assert g0["defects_driven"] == [key]
    assert g1["skipped"] == "nothing_left"
    assert w.st.data["redrive_rounds"] == {"s1": 1}
    assert "handed_refunds" not in w.st.data["delivery_redrive"]


# --- The typed reads, by value ---------------------------------------------

LIVE = [{"kind": "solution_defect", "key": "d1"},
        {"kind": "solution_defect", "key": "d2"},
        {"kind": "solution_defect", "key": "d3"},
        {"kind": "unmet_item", "item_index": 4,
         "evidence_keys": ["falsifier:abc", "judge:x"],
         "probe": {"dir": "/p4", "file": "tests/p4.test.ts"}},
        {"kind": "unmet_item", "item_index": 7,
         "evidence_keys": ["falsifier:def"],
         "probe": {"dir": "/p7", "file": "tests/p7.test.ts"}}]


def test_untried_reads_answers_and_the_selfcheck_log(leerie):
    sets = leerie._redrive_probe_sets(LIVE)
    answers = {"d1": {"answer": "fixed"}, "d2": {"answer": "not_attempted"},
               "x": {"answer": "not_attempted"}}
    # d2 not_attempted, d3 unanswered; p7 run by name, p4 never; item 4's
    # reading key `4:judge:x` unanswered (#1104).
    got = leerie._redrive_untried_targets(
        LIVE, sets, answers, [{"subset": ["tests/p7.test.ts"]}], {})
    assert got == {"defects": ["d2", "d3"],
                   "probes": [{"item_index": 4, "file": "tests/p4.test.ts"}],
                   "items": ["4:judge:x"]}
    # A call naming no file ran every one.
    assert leerie._redrive_untried_targets(
        LIVE, sets, answers, [{"subset": ["tests/p7.test.ts"]},
                              {"subset": []}], {})["probes"] == []
    # No self-check command: no probe can be read untried.
    assert leerie._redrive_untried_targets(
        LIVE, sets, answers, None, {})["probes"] == []
    # `withheld`, `already_fixed`, `not_reproduced` are attempts.
    for a in ("withheld", "already_fixed", "not_reproduced"):
        assert leerie._redrive_untried_targets(
            LIVE[:1], [], {"d1": {"answer": a}}, [], {})["defects"] == []
    # An item key is untried only while answered `not_attempted` or not at
    # all: `fixed` and `contested_reading` are attempts.
    for a, untried in (("not_attempted", ["4:judge:x"]), ("fixed", []),
                       ("contested_reading", [])):
        assert leerie._redrive_untried_targets(
            LIVE, sets, answers, None,
            {"4:judge:x": {"answer": a}})["items"] == untried


def test_hand_back_refunds_untried_keys_once_per_draw(leerie):
    """Untried defects and an untried probe's falsifier keys go back; a
    probe its commit made pass, and the item's other evidence, stay."""
    rec = {"defects_handed": ["d1", "d2", "d3"],
           "evidence_handed": ["4:falsifier:abc", "4:judge:x",
                               "7:falsifier:def"]}
    charge = leerie._redrive_charge_handed(
        {"evidence_handed": [], "defects_handed": []}, LIVE)
    rec["handed_draws"] = {c["key"]: c["n"] for c in charge}
    ge = {"untried": {"defects": ["d2", "d3"],
                      "probes": [{"item_index": 4, "file": "a"},
                                 {"item_index": 7, "file": "b"}]},
          "probes_after": {"7": "pass", "4": "fail"}}
    back, nothing = leerie._redrive_untried_hand_back(rec, ge, LIVE, charge)
    assert back == ["4:falsifier:abc", "d2", "d3"]
    assert nothing is False   # d1 was fixed, item 7's probe passes
    assert rec["defects_handed"] == ["d1"]
    assert rec["evidence_handed"] == ["4:judge:x", "7:falsifier:def"]
    assert sorted(rec["handed_refunds"]) == [
        "4:falsifier:abc@1", "d2@1", "d3@1"]
    # Handed again, it draws the same count; untried again, it stays handed.
    charge2 = leerie._redrive_charge_handed(rec, LIVE)
    assert {c["key"]: c["n"] for c in charge2} == {
        "4:falsifier:abc": 1, "d2": 1, "d3": 1}
    back2, _n = leerie._redrive_untried_hand_back(rec, ge, LIVE, charge2)
    assert back2 == []
    assert rec["defects_handed"] == ["d1", "d2", "d3"]


def test_nothing_attempted_only_when_every_target_is_untried(leerie):
    live = LIVE[1:3] + LIVE[3:4]
    ge = {"untried": {"defects": ["d2", "d3"],
                      "probes": [{"item_index": 4, "file": "a"}],
                      "items": ["4:judge:x"]}}
    rec = {"defects_handed": [], "evidence_handed": []}
    assert leerie._redrive_untried_hand_back(rec, ge, live, [])[1] is True
    # Item 4 carries a reading too (#1104): its reading key answered, it
    # attempted something even with its probe never run.
    ge_read = {"untried": {**ge["untried"], "items": []}}
    assert leerie._redrive_untried_hand_back(rec, ge_read, live, [])[1] \
        is False
    # An item handed on a reading alone, its key untried: nothing; answered,
    # something (#1104).
    reading = [{"kind": "unmet_item", "item_index": 9,
                "evidence_keys": ["judge"]}]
    rec9 = {"defects_handed": [], "evidence_handed": ["9:judge"]}
    charge9 = leerie._redrive_charge_handed(
        {"evidence_handed": [], "defects_handed": []}, reading)
    rec9["handed_draws"] = {c["key"]: c["n"] for c in charge9}
    assert leerie._redrive_untried_hand_back(
        rec9, {"untried": {"items": ["9:judge"]}}, reading, charge9) == (
        ["9:judge"], True)
    assert rec9["evidence_handed"] == []
    assert rec9["handed_refunds"] == ["9:judge@1"]
    assert leerie._redrive_untried_hand_back(
        {"evidence_handed": ["9:judge"]}, {}, reading, []) == ([], False)
    # The probe passes on its commit: it attempted something.
    ge_pass = {**ge, "probes_after": {"4": "pass"}}
    assert leerie._redrive_untried_hand_back(rec, ge_pass, live, [])[1] \
        is False
    # A held-out case has no typed record of an attempt: never "nothing".
    case = {"kind": "shown_fail", "key": "0:t.test.ts", "set_index": 0}
    assert leerie._redrive_untried_hand_back(
        rec, ge, [*live, case], [])[1] is False
    # Nothing handed, nothing to refund.
    assert leerie._redrive_untried_hand_back(rec, {}, [], [])[1] is False
