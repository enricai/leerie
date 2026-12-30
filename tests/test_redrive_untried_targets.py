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
later groups get it — once per draw. The group's round is spent whatever it
left untried, and a group that left the tree as it was has answered the
defect: no other group is handed the same reading (rule 3 *A turn is
taken once*, #1285).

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
    assert "answered" not in g0
    # Group 1 was handed it, fixed it, and drove it.
    assert "closed" not in g1 and "skipped" not in g1
    assert DEFECT_NOTE in seen[2]["prompt"] and CASE in seen[2]["prompt"]
    assert g1["defects_driven"] == [key]
    assert "untried_reasks" not in g1
    assert rec["defects_driven"] == [key]
    assert rec["defects_handed"] == [key]
    assert rec["handed_refunds"] == [f"{key}@1"]
    # Each group ran its worker: each round stands.
    assert w.st.data["redrive_rounds"] == {"s1": 1, "s2": 1}


def test_a_missing_answer_is_untried_like_not_attempted(
        leerie, tmp_path, monkeypatch):
    """No answer at all is no attempt either."""
    w = _two_groups(leerie, tmp_path, monkeypatch)
    key = _key(leerie, w.st)
    seen = _fixer(leerie, monkeypatch, w, [None, None, "fixed"])
    w.edits = [lambda w: w.write("export const a = 1; // other\n", "other"),
               None,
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
    assert g0["defects_driven"] == [key]
    assert g1["closed"] == [key] and g1["skipped"] == "nothing_left"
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
    # reading key `4:judge:x` unanswered (#1104); both probe keys answered.
    probes_fixed = {"4:falsifier:abc": {"answer": "fixed"},
                    "7:falsifier:def": {"answer": "fixed"}}
    got = leerie._redrive_untried_targets(
        LIVE, sets, answers, [{"subset": ["tests/p7.test.ts"]}],
        probes_fixed)
    assert got == {"defects": ["d2", "d3"],
                   "probes": [{"item_index": 4, "file": "tests/p4.test.ts"}],
                   "items": ["4:judge:x"]}
    # A probe key left unanswered is untried too, whatever ran its probe
    # (#1486): p7 ran by name, and its key is still untried.
    assert leerie._redrive_untried_targets(
        LIVE, sets, answers, [{"subset": ["tests/p7.test.ts"]}],
        {})["items"] == ["4:falsifier:abc", "4:judge:x", "7:falsifier:def"]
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
                       ("cannot_fix", []), ("contested_reading", [])):
        assert leerie._redrive_untried_targets(
            LIVE, sets, answers, None,
            {**probes_fixed, "4:judge:x": {"answer": a}})["items"] == untried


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
    back = leerie._redrive_untried_hand_back(rec, ge, LIVE, charge)
    assert back == ["4:falsifier:abc", "d2", "d3"]
    assert rec["defects_handed"] == ["d1"]
    assert rec["evidence_handed"] == ["4:judge:x", "7:falsifier:def"]
    assert sorted(rec["handed_refunds"]) == [
        "4:falsifier:abc@1", "d2@1", "d3@1"]
    # Handed again, it draws the same count; untried again, it stays handed.
    charge2 = leerie._redrive_charge_handed(rec, LIVE)
    assert {c["key"]: c["n"] for c in charge2} == {
        "4:falsifier:abc": 1, "d2": 1, "d3": 1}
    back2 = leerie._redrive_untried_hand_back(rec, ge, LIVE, charge2)
    assert back2 == []
    assert rec["defects_handed"] == ["d1", "d2", "d3"]


def test_an_item_handed_on_a_reading_alone_is_handed_back(leerie):
    """Its untried reading key goes back; an answered one stays (#1104)."""
    reading = [{"kind": "unmet_item", "item_index": 9,
                "evidence_keys": ["judge"]}]
    rec = {"defects_handed": [], "evidence_handed": ["9:judge"]}
    charge = leerie._redrive_charge_handed(
        {"evidence_handed": [], "defects_handed": []}, reading)
    rec["handed_draws"] = {c["key"]: c["n"] for c in charge}
    assert leerie._redrive_untried_hand_back(
        rec, {"untried": {"items": ["9:judge"]}}, reading,
        charge) == ["9:judge"]
    assert rec["evidence_handed"] == []
    assert rec["handed_refunds"] == ["9:judge@1"]
    assert leerie._redrive_untried_hand_back(
        {"evidence_handed": ["9:judge"]}, {}, reading, []) == []
