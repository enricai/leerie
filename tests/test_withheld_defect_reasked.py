"""A re-drive fixer that withholds its fix for a handed solution defect is
re-asked to commit it (DESIGN §8 *Delivery re-drive* rule 4, *A fixer that
withholds its change is asked again*; #1067).

A fixer handed a solution defect made the fix, saw its self-check fail a
held-out control case and the test the run wrote pinning the same thing,
reverted, and answered `not_attempted` — the one answer it had. The group
recorded `no_change`: the intent resolver, which reads a run-written case
only when a commit broke it, was never asked, the defect's one swing was
spent, and the run ended `unconverged` on the fixer's word. #930's re-ask
covered only probes.

Now the fixer says it in a typed answer, `withheld`, and its own session is
re-asked in the same round to commit the change; the commit is measured like
any group's, so its break reaches its adjudication.

Drives the real `_run_delivery_redrive` on the #753 World of
tests/test_redrive_solution_defect_outranks_run_test.py (real git, the real
group loop, break classification, the run-written case's intent resolver,
the same-round follow-up, the clean-tree gate). Only workers are stubbed:
the implementer and its re-ask (told apart by `resume_session`) and the
intent resolver. Synthetic placeholders only."""
from __future__ import annotations

import asyncio

import pytest

from tests.conftest import run_git_cwd_first_stdout as _git
from tests.test_base_form_redrive import _world
from tests.test_delivery_redrive import CONTROL
from tests.test_redrive_solution_defect_outranks_run_test import (
    DEFECT, RUN_CASE, RUN_NEW, RUN_REL, _agree, _defect_world, _fix, _group)


def _fixer(leerie, monkeypatch, w, *, first: str, reask: str = "fixed"
           ) -> list[dict]:
    """Every implementer call, recorded. Of the first two, the first
    answers the defect `first` and a re-ask (a resumed session) `reask`;
    every later one `fixed`. Commits come from `w.edits`, one per call."""
    seen: list[dict] = []
    inner = leerie.claude_p
    monkeypatch.setattr(leerie, "_log_session_id", lambda _p: "sess-1")

    async def cp(**kw):
        if kw["schema_key"] != "implementer":
            return await inner(**kw)
        seen.append({"sid": kw["sid"], "resume": kw.get("resume_session"),
                     "prompt": kw["user_prompt"]})
        res = await inner(**kw)
        answer = reask if kw.get("resume_session") else first
        # A later call attempts the defect it is handed: none of these
        # tests is about a target left untried (#1088).
        res = {**res, "defect_answers": [
            {"defect_key": w.key,
             "answer": answer if len(seen) <= 2 else "fixed",
             "ran": "ran the self-check"}]}
        return res
    monkeypatch.setattr(leerie, "claude_p", cp)
    return seen


def test_a_withheld_defect_fix_is_reasked_and_its_break_adjudicated(
        leerie, tmp_path, monkeypatch):
    """The issue's shape: the defect's fix breaks a case of a test the run
    wrote, so the fixer reverts and answers `withheld`. Its session is
    re-asked in round 1, commits the fix, and the broken run-written case
    goes to the intent resolver with the defect; its `yes` lets the same
    round change the run's case, and the fix is kept. On main the group
    ended `no_change`, no resolver asked, the defect spent."""
    w = _defect_world(leerie, tmp_path, monkeypatch)
    pre = _git(w.staging, "rev-parse", "HEAD")
    seen = _fixer(leerie, monkeypatch, w, first="withheld")
    w.edits = [None, _fix, _agree]
    w.run()
    # The same session, re-asked once in round 1.
    assert [(c["sid"], c["resume"]) for c in seen[:2]] == [
        ("delivery-redrive-r1-g0", None),
        ("delivery-redrive-r1-g0-defect1", "sess-1")]
    assert seen[1]["prompt"].startswith(
        f"You committed nothing: HEAD is still {pre[:12]}.")
    assert f"`{w.key}` `withheld`" in seen[1]["prompt"]
    g = _group(w)
    [asked] = g["withheld_probe_reasks"]
    assert (asked["probes"], asked["defects"]) == ([], [w.key])
    assert asked["post_sha"] not in ("", pre)
    # The re-ask's own answer replaced the withheld one.
    assert asked["answers"] == {w.key: {"answer": "fixed",
                                        "ran": "ran the self-check"}}
    assert g["defect_answers"][w.key]["answer"] == "fixed"
    # The committed attempt was measured and its break adjudicated.
    [r] = w.resolved
    q = r["user_prompt"]
    assert RUN_CASE in q and DEFECT["concrete_case"] in q
    assert not g.get("rolled_back"), g.get("rollback_reason")
    assert "no_change" not in g
    ch = g["run_test_change"]
    assert (ch["cases"], ch["defects"]) == ([RUN_CASE], [w.key])
    assert "FIXED" in w.a_text("HEAD")
    assert _git(w.staging, "show", f"HEAD:{RUN_REL}") == RUN_NEW.rstrip()
    rec = w.st.data["delivery_redrive"]
    assert rec["defects_driven"] == [w.key]
    # One round's charge, the re-ask drawn in it.
    assert len(rec["rounds"]) == 1


@pytest.mark.covers("cap:withheld_probe_reasks")
def test_a_reask_that_still_withholds_ends_on_the_bound(
        leerie, tmp_path, monkeypatch):
    """Bounded: a re-ask that commits nothing again is not asked again."""
    w = _defect_world(leerie, tmp_path, monkeypatch)
    seen = _fixer(leerie, monkeypatch, w, first="withheld",
                  reask="withheld")
    w.edits = [None, None]
    w.run()
    assert [c["resume"] for c in seen] == [None, "sess-1"]
    g = _group(w)
    [asked] = g["withheld_probe_reasks"]
    assert asked["defects"] == [w.key]
    assert asked["post_sha"] == g["pre_sha"]
    assert g["no_change"] is True
    assert w.resolved == []


def test_not_attempted_with_no_commit_is_not_reasked_to_commit(
        leerie, tmp_path, monkeypatch):
    """A fixer that never worked on the defect withheld nothing: it is not
    re-asked to commit a change it never made. It is asked once to attempt
    the defect instead (DESIGN §8 rule 1 *Handing a round a target is not
    attempting it*; #1088)."""
    w = _defect_world(leerie, tmp_path, monkeypatch)
    seen = _fixer(leerie, monkeypatch, w, first="not_attempted",
                  reask="not_attempted")
    w.edits = [None, None]
    w.run()
    assert [(c["sid"], c["resume"]) for c in seen[:2]] == [
        ("delivery-redrive-r1-g0", None),
        ("delivery-redrive-r1-g0-untried1", "sess-1")]
    g = _group(w)
    assert "withheld_probe_reasks" not in g
    assert [a["defects"] for a in g["untried_reasks"]] == [[w.key]]
    assert g["no_change"] is True
    assert g["defect_answers"][w.key]["answer"] == "not_attempted"


def test_a_committed_group_answering_withheld_is_not_reasked(
        leerie, tmp_path, monkeypatch):
    """HEAD moved: what it committed is measured as it is."""
    w = _defect_world(leerie, tmp_path, monkeypatch)
    seen = _fixer(leerie, monkeypatch, w, first="withheld")
    w.edits = [_fix, _agree]
    w.run()
    assert all(c["resume"] is None for c in seen)
    g = _group(w)
    assert "withheld_probe_reasks" not in g
    [r] = w.resolved
    assert RUN_CASE in r["user_prompt"]
    assert _git(w.staging, "show", f"HEAD:{RUN_REL}") == RUN_NEW.rstrip()


def _heldout_world(leerie, tmp_path, monkeypatch):
    """The base-form World with its one held-out set back in, `src/a.ts`
    already passing the set's defect file (FIXED), and one residual
    solution defect in `src/a.ts` whose only fix also makes the set's
    control file fail (BROKE)."""
    w = _world(leerie, tmp_path, monkeypatch, cases=())
    w.write("export const a = 1; // FIXED\n", "the set's case passes")
    w.st.data["acceptance"] = {"validity_base": w.base, "sets": w.sets,
                               "gate": {}}
    w.st.data["conformance"] = {"_final": {
        "result": None, "warnings": [], "blocked": False,
        "residual_defects": [dict(DEFECT)]}}
    w.st.data["existing_behaviour"]["tree_sha"] = asyncio.run(
        leerie._view_tree_sha(w.st, w.staging))
    w.st.save()
    w.key = leerie._solution_defect_key(DEFECT)
    return w


def _break_control(w) -> None:
    w.write("export const a = 1; // FIXED BROKE\n", "fix the defect")


def test_a_withheld_fix_that_breaks_a_held_out_case_ends_on_a_conflict(
        leerie, tmp_path, monkeypatch):
    """The issue's held-out shape, end to end. The defect's only fix
    breaks the held-out control case. The fixer withholds; re-asked, it
    commits; the commit is measured and rolled back for the break, its
    pair recorded as a trade and the defect reprieved once (rule 8). The
    next attempt commits the same fix and breaks the same case: the pair
    met twice is a declared conflict naming both sides, and the defect is
    not driven again. On main the first group ended `no_change` and no
    pair or conflict was ever recorded."""
    w = _heldout_world(leerie, tmp_path, monkeypatch)
    seen = _fixer(leerie, monkeypatch, w, first="withheld")
    w.edits = [None, _break_control, _break_control, _break_control]
    w.run()
    assert [(c["sid"], c["resume"]) for c in seen[:2]] == [
        ("delivery-redrive-r1-g0", None),
        ("delivery-redrive-r1-g0-defect1", "sess-1")]
    rec = w.st.data["delivery_redrive"]
    gs = [g for r in rec["rounds"] for g in r.get("groups") or []
          if not g.get("skipped")]
    pair = [w.key, f"1:{CONTROL}"]
    assert [g.get("rolled_back") for g in gs] == [True, True]
    assert [g.get("defect_vs_heldout") for g in gs] == [[pair], [pair]]
    assert gs[0]["defect_rollback"] == [w.key]
    assert "defect_rollback" not in gs[1]
    assert pair in rec["trade_pairs"]
    [c] = [c for c in leerie._redrive_conflicts(rec)
           if pair in c["pairs"]]
    assert c["reason"] == (
        "the delivery re-drive declared a conflict: fixing solution defect "
        f"{w.key} broke held-out set 1's {CONTROL} again after the earlier "
        "attempt that broke it was rolled back — both cannot hold with the "
        "approaches tried; a person decides, and the defect is not driven "
        "again")
    assert w.key in leerie._redrive_conflicted(rec)
    # Exactly two measured attempts: nothing after the conflict.
    assert len(seen) == 3
    assert "BROKE" not in w.a_text("HEAD")


def test_defect_heldout_pairs_and_conflict_rule(leerie):
    live = [{"kind": "solution_defect", "key": "d1"},
            {"kind": "unmet_item", "key": "item:0", "item_index": 0}]
    v = {"broke": ["1:src/c.test.ts"], "held_broke": ["2:src/h.test.ts"]}
    pairs = leerie._redrive_defect_heldout_pairs(live, v)
    assert pairs == [("d1", "1:src/c.test.ts"), ("d1", "2:src/h.test.ts")]
    assert leerie._redrive_defect_heldout_pairs(
        live, {"broke": [], "held_broke": []}) == []
    assert leerie._redrive_defect_heldout_pairs(live[1:], v) == []
    rec: dict = {"conflicts": []}
    tp: set = set()
    assert leerie._redrive_defect_heldout_conflicts(
        rec, pairs[:1], tp, rnd=1) == set()
    assert rec["conflicts"] == [] and rec["trade_pairs"] == [
        ["d1", "1:src/c.test.ts"]]
    assert leerie._redrive_defect_heldout_conflicts(
        rec, pairs, tp, rnd=2) == {"d1"}
    [c] = rec["conflicts"]
    assert (c["pairs"], c["round"]) == ([["d1", "1:src/c.test.ts"]], 2)
    # Each pair is declared once: the second file's pair, first met in
    # round 2, recurs in round 3; nothing recurs after that.
    assert leerie._redrive_defect_heldout_conflicts(
        rec, pairs, tp, rnd=3) == {"d1"}
    assert [c["pairs"] for c in rec["conflicts"]] == [
        [["d1", "1:src/c.test.ts"]], [["d1", "2:src/h.test.ts"]]]
    assert leerie._redrive_defect_heldout_conflicts(
        rec, pairs, tp, rnd=4) == set()
    assert len(rec["conflicts"]) == 2


def test_withheld_defects_reads_only_the_typed_answer(leerie):
    answers = {"k1": {"answer": "withheld"},
               "k2": {"answer": "not_attempted"},
               "k3": {"answer": "fixed"},
               "k0": {"answer": "withheld", "ran": "x"}}
    assert leerie._redrive_withheld_defects(answers, moved=False) == [
        "k0", "k1"]
    assert leerie._redrive_withheld_defects(answers, moved=True) == []
    assert leerie._redrive_withheld_defects({}, moved=False) == []
    assert "withheld" in leerie.REDRIVE_DEFECT_ANSWERS
    assert "withheld" not in leerie.REDRIVE_DEFECT_CLAIMS


def test_the_reask_note_names_probes_and_defects(leerie):
    note = leerie._withheld_change_reask_note
    both = note(["p/test_a.py"], ["solution-defect-x"], "a" * 40)
    assert both.startswith("You committed nothing: HEAD is still "
                           + "a" * 12 + ".")
    assert "`p/test_a.py`" in both and "`solution-defect-x`" in both
    assert both.index("`p/test_a.py`") < both.index("`solution-defect-x`")
    only_d = note([], ["solution-defect-x"], "b" * 40)
    assert "falsifier probe" not in only_d
    assert "answer each of those defects again in `defect_answers`" in only_d
    only_p = note(["p/test_a.py"], [], "c" * 40)
    assert "solution defect" not in only_p


def test_the_note_says_a_defect_fix_that_breaks_a_case_is_committed(leerie):
    d = {"kind": "solution_defect", "key": "solution-defect-abc",
         "defect_kind": "bug", "where": "src/b.ts:1",
         "concrete_case": "late results", "why": "dropped", "exercised": [],
         "redecision_changes": [{"pre_sha": "a" * 40, "commit": "b" * 40,
                                "reported_fixed": True}]}
    text = leerie._redrive_note([d], rnd=1, merged=[], held_names=[],
                                defect_shape="", selfcheck=None)
    ans = text[text.index("DEFECT ANSWERS:"):]
    assert "`withheld` — you made a change that fixes it" in ans
    assert ("A change that fixes a defect is committed even when it breaks "
            "a held-out case, a case of a test this run wrote or a case an "
            "existing test pins") in ans
    assert "Do not revert to keep such a case passing" in ans
    rd = text[text.index("RE-DECISION CHANGE:"):]
    assert "take its production change only" in rd.split("\n")[0]
