"""A standing defect answered `incorrect` is adjudicated whatever its quote,
about the tree that ships, so a defect fixed in another file than the one it
was found in can leave (DESIGN §9 *One claim, one decision*; #972).

#972: two standing defects were fixed on the tree that ships — a regression
of existing tests, fixed in the tests' fixtures with the defect's own file
deliberately unchanged, and a guard the fixer cited by its commit's subject.
Each was answered `incorrect` with a quote outside the defect's own file,
and `_standing_defect_incorrect_claim` kept only a quote found in that file:
neither was asked of the resolver, the code exits read only that unchanged
file, and both stayed in the residual through three re-decisions, handed to
every later re-drive round.

Real path: `_run_pr_review`, `_run_final_conformance`, `_run_delivery_redrive`
(held off its own judgment), `_redecide_final_defects`, `_decide_outcome`.
Real git, State and run repository; only `claude_p` is stubbed
(tests/test_defect_standing_from_shipped_tree.py's harness).
"""
from __future__ import annotations

from tests.test_defect_standing_from_shipped_tree import _commit, _restamp
from tests.test_standing_defect_incorrect_adjudicated import (
    _incorrect, _outcome, _redecide, _resolver_calls, _world)

FIXTURE = "export const input = [1]; // a well-formed input for the tests"


def _fixed_elsewhere(leerie, tmp_path, monkeypatch):
    """The EMPTY defect stands at src/b.ts:2; the tree that ships then gains
    a fix in another file, src/b.ts byte-identical."""
    w, wk, m, e, standing = _world(leerie, tmp_path, monkeypatch)
    before = (w.staging / "src/b.ts").read_text()
    _commit(w, "test/fixture.ts", FIXTURE + "\n", "Give the fixtures input")
    _restamp(w)
    wk.reviews.append([])
    assert (w.staging / "src/b.ts").read_text() == before
    return w, wk, m, e, standing


def test_972_a_fix_in_another_file_quoted_from_it_is_asked_and_leaves(
        leerie, tmp_path, monkeypatch, capsys):
    """The test-regression row: the fixer quotes the fixture it changed, a
    file other than the defect's `file`. The resolver is asked, reading the
    tree that ships, decides the code no longer has it, and the defect
    leaves — the run can end `done`. On main it was never asked, and stayed
    logged "its quote is not in src/b.ts on this tree"."""
    w, wk, m, e, standing = _fixed_elsewhere(leerie, tmp_path, monkeypatch)
    wk.rejudge = _incorrect(FIXTURE)
    wk.resolve = "no"
    rec = _redecide(leerie, w, m, e)
    asks = _resolver_calls(wk)
    # Three draws of one claim about the code (#1032).
    assert len(asks) == 3
    ask = asks[0]
    assert FIXTURE in ask["prompt"]
    assert standing["concrete_case"] in ask["prompt"]
    qid = leerie._standing_defect_qid(
        standing, f"tree:{leerie._shipping_tree(w.st)}")
    assert sorted(a["sid"] for a in asks) == [
        f"intent-resolver-{qid}-s{n}" for n in range(3)]
    assert rec["residual_defects"] == []
    out = capsys.readouterr()
    log = out.out + out.err
    assert (f"defect-1 [bug] src/b.ts:2 left — set aside as `incorrect`, and "
            f"the code that ships no longer has it ({qid})") in log
    outcome, reasons = _outcome(leerie, w)
    assert reasons == [] and outcome == "done", w.st.data["outcome_reasons"]


def test_972_a_fix_cited_by_its_commit_subject_is_asked(
        leerie, tmp_path, monkeypatch):
    """The guard row: the fixer quotes the fixing commit's subject, which is
    in no file of the tree. It is still the claim "the code does not have
    this defect", asked of the resolver; its `yes` keeps the defect as its
    own row, and the run is not `done`."""
    w, wk, m, e, standing = _fixed_elsewhere(leerie, tmp_path, monkeypatch)
    wk.rejudge = _incorrect("Give the fixtures input")
    wk.resolve = "yes"
    rec = _redecide(leerie, w, m, e)
    # Three draws of one claim about the code (#1032).
    assert len(_resolver_calls(wk)) == 3
    assert rec["residual_defects"] == [leerie._residual_defect_row(standing)]
    outcome, reasons = _outcome(leerie, w)
    assert outcome != "done" and len(reasons) == 1


def test_972_the_claim_is_about_the_tree_that_ships(
        leerie, tmp_path, monkeypatch):
    """The code the claim is about is the tree that ships, never the blob of
    the defect's own file: two trees differing only in another file are
    two questions, so a decision of the one never answers the other."""
    w, wk, m, e, standing = _world(leerie, tmp_path, monkeypatch)
    res = {"set_aside": [{"finding_id": "defect-1",
                          "reason_kind": "incorrect", "quote": FIXTURE}]}
    c0 = leerie._shipping_commit(w.st)
    _commit(w, "test/fixture.ts", FIXTURE + "\n", "Give the fixtures input")
    _restamp(w)
    c1 = leerie._shipping_commit(w.st)
    a0 = leerie._standing_defect_incorrect_claim(
        w.st, 1, standing, res, {}, c0)
    a1 = leerie._standing_defect_incorrect_claim(
        w.st, 1, standing, res, {}, c1)
    [entry] = res["set_aside"]
    assert a0 == (entry, f"tree:{leerie._commit_tree(w.st, c0)}")
    assert a1 == (entry, f"tree:{leerie._commit_tree(w.st, c1)}")
    assert (leerie._standing_defect_qid(standing, a0[1])
            != leerie._standing_defect_qid(standing, a1[1]))
