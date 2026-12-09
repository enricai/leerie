"""A solution defect a kept re-drive group was handed, and the next judgment
reports again under the same key, is handed on with that attempt (DESIGN §8
*Delivery re-drive* rule 1; #763).

Before this rule a kept group was kept whatever its commit did to the
defect, and the judgment that reported the defect again only reopened its
key: nothing recorded that the kept attempt had not fixed it, and the next
note was the same text as the last. In two unattended runs (leerie
0.113.119 and 0.113.121) the same keys were driven, kept and re-found round
after round until the budget ended, the open count growing.

The rule: the judgment is the verdict on the kept groups handed its defects
since the judgment before (`defects_refound`, each group judged once), and
the defect's next note carries every earlier attempt it still stands after
(`previous_attempts`, the commit range to read), unless that group was
rolled back since.

Real path, in `_run_phases` order: `_run_pr_review`, `_run_final_
conformance`, `_run_delivery_redrive` with the real re-decision inside it.
Real git, State and run repository; only `claude_p` is stubbed (the harness
of `tests/test_redecided_defects_are_redriven.py`).
"""
from __future__ import annotations

import json

from tests.test_defect_standing_from_shipped_tree import _reported
from tests.test_redecided_defects_are_redriven import (
    FILLER, GOOD_B, GOOD_N, LATE, NEW, _commit, _pass_and_redrive, _world)


def test_a_kept_attempt_the_judgment_refound_is_handed_on_with_the_defect(
        leerie, tmp_path, monkeypatch):
    """#763's shape: round 1's kept commit leaves LATE standing (and makes
    NEW, so the re-drive goes round again). Round 2 is handed LATE again —
    now with round 1's kept commit range and the PREVIOUS ATTEMPTS
    paragraph — and round 1's group records that its commit did not fix
    it."""
    w, wk, m, e = _world(leerie, tmp_path, monkeypatch,
                         [LATE["quote"], FILLER, GOOD_N],
                         first_review=[dict(LATE)])
    tries = {"late": 0}

    def late_fix() -> None:
        tries["late"] += 1
        if tries["late"] == 1:      # kept, leaves LATE, adds NEW
            _commit(w, "src/b.ts", "\n".join(
                [LATE["quote"], FILLER, NEW["quote"]]) + "\n", "s2: try")
            return
        lines = (w.staging / "src/b.ts").read_text().splitlines()
        lines[0] = GOOD_B
        _commit(w, "src/b.ts", "\n".join(lines) + "\n", "s2: late")

    def new_fix() -> None:
        lines = (w.staging / "src/b.ts").read_text().splitlines()
        lines[2] = GOOD_N
        _commit(w, "src/b.ts", "\n".join(lines) + "\n", "s2: n")
    wk.fixes[LATE["explanation"]] = late_fix
    wk.fixes[NEW["explanation"]] = new_fix
    wk.reviews += [[dict(NEW)], [], [], []]
    _pass_and_redrive(leerie, w, m, e)

    rec = w.st.data["delivery_redrive"]
    late_key = leerie._solution_defect_key(_reported(LATE))
    new_key = leerie._solution_defect_key(_reported(NEW))
    [r1] = rec["rounds"][0]["groups"]
    [r2] = rec["rounds"][1]["groups"]
    assert not r1.get("rolled_back") and r1["post_sha"] != r1["pre_sha"]
    # Round 1's verdict: the judgment after it reported LATE again.
    assert r1["defects_driven"] == [late_key]
    assert r1["defects_refound"] == [late_key]
    assert r1["defects_judged"] is True

    first, second = wk.redrives()
    assert LATE["explanation"] in first and "PREVIOUS ATTEMPTS" not in first
    assert LATE["explanation"] in second and NEW["explanation"] in second
    # Round 2 reads what round 1 did, by its real commit range.
    assert f'"read_it": "git diff {r1["pre_sha"]} {r1["post_sha"]}"' in second
    assert "PREVIOUS ATTEMPTS: a solution_defect" in second
    # NEW was never tried: it carries no attempt. Round 1's kept commit
    # wrote its line, so it carries that commit as its author instead, with
    # no case to keep fixed: LATE was not cleared (rule 1 *A defect a kept
    # fix wrote is handed with that fix*; #980).
    assert second.count('"read_it"') == 2
    rest = second[second.index("\n[") + 1:]
    arr, _ = json.JSONDecoder().raw_decode(rest)
    [new_entry] = [x for x in arr
                   if x.get("concrete_case") == NEW["explanation"]]
    assert "previous_attempts" not in new_entry
    assert new_entry["introduced_by"] == [{
        "round": 1, "group": 0,
        "read_it": f"git diff {r1['pre_sha']} {r1['post_sha']}",
        "keep_fixed": []}]
    # Round 2 fixed both; the judgment after it re-found neither.
    assert sorted(r2["defects_driven"]) == sorted([late_key, new_key])
    assert "defects_refound" not in r2 and r2["defects_judged"] is True
    assert (w.staging / "src/b.ts").read_text() == "\n".join(
        [GOOD_B, FILLER, GOOD_N]) + "\n"


def _group(rnd: int, gi: int, driven: list[str], **kw) -> dict:
    """A kept group handed `driven`, answering each `fixed` — an attempt
    (DESIGN §8 rule 1 *A fixer answers every defect it is handed, typed*;
    #979)."""
    return {"round": rnd, "groups": [{
        "group": gi, "pre_sha": f"p{rnd}", "post_sha": f"q{rnd}",
        "defects_driven": driven,
        "defect_answers": {k: {"answer": "fixed"} for k in driven}, **kw}]}


def test_each_kept_group_is_judged_once(leerie):
    """A defect that comes back later is never charged to an attempt an
    earlier judgment already cleared."""
    rec = {"rounds": [_group(1, 0, ["k"])]}
    leerie._redrive_defects_refound(rec, set())          # fixed by r1
    g1 = rec["rounds"][0]["groups"][0]
    assert g1["defects_judged"] is True and "defects_refound" not in g1
    rec["rounds"].append(_group(2, 0, ["k"]))
    leerie._redrive_defects_refound(rec, {"k"})          # back, after r2
    assert "defects_refound" not in g1
    assert rec["rounds"][1]["groups"][0]["defects_refound"] == ["k"]
    assert leerie._redrive_defect_attempts(rec, "k") == [
        {"round": 2, "group": 0, "pre_sha": "p2", "post_sha": "q2"}]


def test_a_rolled_back_group_is_no_attempt(leerie):
    """A group rolled back is never judged, and one rolled back after it was
    judged (a flip) is no attempt to read: its change is gone."""
    rec = {"rounds": [_group(1, 0, ["k"], rolled_back=True),
                      _group(2, 0, ["k"])]}
    leerie._redrive_defects_refound(rec, {"k"})
    assert "defects_refound" not in rec["rounds"][0]["groups"][0]
    assert [a["round"] for a in leerie._redrive_defect_attempts(
        rec, "k")] == [2]
    rec["rounds"][1]["groups"][0]["rolled_back"] = True
    assert leerie._redrive_defect_attempts(rec, "k") == []


def test_the_note_names_a_commit_range_or_no_commit(leerie):
    """`_redrive_note` renders each attempt as the range to read, or as no
    commit when the kept group changed nothing."""
    note = {"kind": "solution_defect", "key": "k", "defect_kind": "bug",
            "where": "src/b.ts:1", "concrete_case": "late results",
            "why": "dropped", "exercised": [],
            "previous_attempts": [
                {"round": 1, "group": 0, "pre_sha": "a1", "post_sha": "b1"},
                {"round": 2, "group": 1, "pre_sha": "c2", "post_sha": "c2"}]}
    text = leerie._redrive_note([note], rnd=3, merged=[],
                                held_names=[], defect_shape="",
                                selfcheck=None)
    assert '"read_it": "git diff a1 b1"' in text
    assert '"made_no_commit": true' in text
    assert "PREVIOUS ATTEMPTS:" in text
    plain = leerie._redrive_note([{**note, "previous_attempts": []}], rnd=3,
                                 merged=[], held_names=[],
                                 defect_shape="", selfcheck=None)
    assert "PREVIOUS ATTEMPTS" not in plain and "read_it" not in plain
