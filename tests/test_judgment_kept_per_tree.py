"""A finished judgment of a tree is kept with that tree (DESIGN §9; #856).

The review of the tree that ships (`pr_review_shipped`) and the final
conformance's re-decision (`conformance._shipped`) each held one slot,
replaced by the next tree's. A re-drive group kept on tree B and then rolled
back sent the run branch back to tree A, reviewed and re-decided that day:
both were made again (about 1h40m), and the second re-decision disagreed with
the first on that same tree. B's re-decision had crashed in between, so the
outcome read the pass's `_final` instead of A's finished re-decision.

Replay on real git and a real run repository: the real first review, the real
final conformance, then the real re-decisions on A, on B (crashed) and on A
again after a rollback. Stubbed: `claude_p` only.
"""
from __future__ import annotations

import asyncio
import json

from tests.conftest import run_git_cwd_first_stdout as _git
from tests.test_defect_standing_from_shipped_tree import restatement_reply
from tests.test_final_defects_of_the_shipping_tree import (
    DEFECT, _commit, _final_pass, _outcome, _redecide)
from tests.test_finalize_evidence import EFFORTS, MODELS, _review_env
from tests.test_run_final_conformance import _clean_result, env  # noqa: F401

# A second defect A's re-decision finds: A's verdict (2 defects) differs from
# the pass's `_final` (1), so the test can tell which record the outcome read.
SECOND = {"kind": "unhandled_case", "where": "other.py:1",
          "file": "other.py", "line": 1,
          "concrete_case": "x is read before it is set", "actionable": True,
          "why_ships_a_defect": "the import fails"}


def _stub(leerie, monkeypatch, conformer: list, reviews: list) -> dict:
    """Counts `pr_reviewer` and `conformer` calls; each takes its next reply
    (an exception is raised). The restatement judge links no row."""
    calls = {"pr_reviewer": 0, "conformer": 0}

    async def fake(**kw):
        k = kw["schema_key"]
        if k == "restatement_judge":
            return restatement_reply(kw["user_prompt"])
        calls[k] += 1
        reply = (conformer if k == "conformer" else reviews).pop(0)
        if isinstance(reply, BaseException):
            raise reply
        return {"findings": reply} if k == "pr_reviewer" else reply
    monkeypatch.setattr(leerie, "claude_p", fake)
    return calls


def _a_then_b_crashed(env, monkeypatch):  # noqa: F811
    """The first review and the final pass (1 defect); a re-drive commit makes
    tree A, decided again (2 defects); another makes tree B, whose review is
    made and whose re-decision crashes."""
    leerie, st = env["leerie"], env["st"]
    _review_env(env, required=False)
    _stub(leerie, monkeypatch, [], [[]])
    asyncio.run(leerie._run_pr_review(env["run_dir"], st, env["caps"],
                                      MODELS, EFFORTS))
    _final_pass(env, monkeypatch)
    assert len(st.data["conformance"]["_final"]["residual_defects"]) == 1
    _commit(env["staging"], "other.py", "x = 1\n", "re-drive: group A")
    a, tree_a = leerie._shipping_commit(st), leerie._shipping_tree(st)
    calls = _stub(leerie, monkeypatch,
                  [_clean_result(solution_defects=[DEFECT, SECOND])], [[]])
    rec_a = _redecide(env)
    assert calls == {"pr_reviewer": 1, "conformer": 1}
    assert rec_a["tree"] == tree_a
    assert [d["concrete_case"] for d in rec_a["residual_defects"]] == [
        DEFECT["concrete_case"], SECOND["concrete_case"]]
    review_a = st.data["pr_review_shipped"]
    assert review_a["head"] == a
    _commit(env["staging"], "other.py", "x = 2\n", "re-drive: group B")
    calls = _stub(leerie, monkeypatch, [leerie.WorkerError("boom")], [[]])
    rec_b = _redecide(env)
    assert calls == {"pr_reviewer": 1, "conformer": 1}
    assert "boom" in rec_b["error"]
    return a, tree_a, rec_a, review_a


def test_a_crash_never_displaces_a_finished_judgment(env, monkeypatch):  # noqa: F811
    leerie, st = env["leerie"], env["st"]
    _a_then_b_crashed(env, monkeypatch)
    a_rec = st.data["conformance"]["_shipped_earlier"]
    [tree_a] = list(a_rec)
    # B ships; its re-decision crashed. The latest finished judgment is A's
    # (2 defects), not the pass's `_final` (1).
    got, tree = leerie._final_defects_record(st)
    assert tree == tree_a != leerie._shipping_tree(st)
    assert got is a_rec[tree_a]
    assert len(got["residual_defects"]) == 2
    out, reasons = _outcome(env)
    assert out == "unconverged"
    [why] = [r for r in reasons if "solution defect" in r]
    assert why.startswith("2 solution defect(s)"), why
    assert f"on tree {tree_a[:12]}, not the tree that ships" in why


def test_a_return_to_a_decided_tree_makes_neither_judgment_again(
        env, monkeypatch):  # noqa: F811
    leerie, st = env["leerie"], env["st"]
    a, tree_a, rec_a, review_a = _a_then_b_crashed(env, monkeypatch)
    # The kept group B is rolled back: the run branch is on A again.
    _git(env["staging"], "reset", "-q", "--hard", a)
    assert leerie._shipping_tree(st) == tree_a
    calls = _stub(leerie, monkeypatch, [], [])
    rec = _redecide(env)
    assert calls == {"pr_reviewer": 0, "conformer": 0}
    # A's own judgments are back in place, the ones every reader reads.
    assert st.data["pr_review_shipped"]["head"] == a
    assert st.data["pr_review_shipped"]["at"] == review_a["at"]
    shipped = st.data["conformance"]["_shipped"]
    assert rec is shipped
    assert shipped["tree"] == tree_a and "error" not in shipped
    assert shipped["residual_defects"] == rec_a["residual_defects"]
    assert tree_a not in (st.data["conformance"].get("_shipped_earlier")
                          or {})
    got, tree = leerie._final_defects_record(st)
    assert got is shipped and tree == tree_a
    out, reasons = _outcome(env)
    [why] = [r for r in reasons if "solution defect" in r]
    assert why.startswith("2 solution defect(s) on the tree that ships, "
                          "found by the final conformance decided again"), why
    assert "not the tree that ships" not in why
    # As a resume loads it (state.json, a JSON round-trip): the same, and
    # still nothing made again.
    st.save()
    st.data = json.loads(st.path.read_text())
    calls = _stub(leerie, monkeypatch, [], [])
    again = _redecide(env)
    assert calls == {"pr_reviewer": 0, "conformer": 0}
    assert again["residual_defects"] == rec_a["residual_defects"]


def test_a_defect_handed_since_decides_the_tree_again(env, monkeypatch):  # noqa: F811
    """A kept judgment's inputs changed — a standing defect was handed to a
    kept group since it was made — so the tree is decided again; its review,
    whose inputs did not change, is not made again."""
    leerie, st = env["leerie"], env["st"]
    a, tree_a, _rec_a, _review_a = _a_then_b_crashed(env, monkeypatch)
    st.data["delivery_redrive"] = {
        "defects_driven": [leerie._solution_defect_key(DEFECT)]}
    _git(env["staging"], "reset", "-q", "--hard", a)
    calls = _stub(leerie, monkeypatch,
                  [_clean_result(solution_defects=[DEFECT])], [])
    rec = _redecide(env)
    assert calls == {"pr_reviewer": 0, "conformer": 1}
    assert rec["tree"] == tree_a and "error" not in rec
    assert st.data["conformance"]["_shipped"] is rec
    assert tree_a not in (st.data["conformance"].get("_shipped_earlier")
                          or {})


def test_a_crash_deciding_the_same_tree_again_keeps_its_finished_judgment(
        env, monkeypatch):  # noqa: F811
    """A defect handed since sends tree A to be decided again; that
    re-decision crashes. A's earlier finished judgment is still what the
    outcome reads — a crash never displaces a finished one, even of its own
    tree."""
    leerie, st = env["leerie"], env["st"]
    a, tree_a, rec_a, _review_a = _a_then_b_crashed(env, monkeypatch)
    _git(env["staging"], "reset", "-q", "--hard", a)
    st.data["delivery_redrive"] = {
        "defects_driven": [leerie._solution_defect_key(DEFECT)]}
    calls = _stub(leerie, monkeypatch, [leerie.WorkerError("again")], [])
    crashed = _redecide(env)
    assert calls == {"pr_reviewer": 0, "conformer": 1}
    assert "again" in crashed["error"] and crashed["tree"] == tree_a
    conf = st.data["conformance"]
    assert conf["_shipped"] is crashed
    assert conf["_shipped_earlier"][tree_a] is rec_a
    got, tree = leerie._final_defects_record(st)
    assert got is rec_a and tree == tree_a
    out, reasons = _outcome(env)
    [why] = [r for r in reasons if "solution defect" in r]
    assert why.startswith("2 solution defect(s) on the tree that ships"), why
