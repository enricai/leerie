"""One finding, one row: a set-aside the shipping-tree re-decision links to a
standing defect is decided on that defect and adds no row of its own (DESIGN
§9 *One finding, one decision*; #789).

#789: the round sets aside a finding of the review of the tree that ships
(`prs-<k>`) that restates a standing solution defect. Its question decided
`yes` (the task requires it) appended a `set_aside_refused` row in the
finding's own words — a new re-drive key — beside the standing defect, which
stayed too; an open question appended a `set_aside_unsettled` row beside it;
the operator's later `yes` appended a refused row beside it. One unattended
run's standing set went 8 -> 10 on one re-decision that way. A finding
restated at shifted lines churned instead: the standing defect left by the
code exit (its review quote gone from the old lines) and the refused row, in
new words, took its place under a new key. The rule: the round's typed link
(`set_aside` `defect-<j>`, `reason_kind` `restated`, `quote` the finding's
id; #785) makes the standing defect that finding's one row, whatever its
question's state short of `no`.

Real path: `_run_pr_review`, `_run_final_conformance`, `_run_delivery_redrive`,
`_redecide_final_defects`, `_adjudicate_set_asides`,
`_apply_shipped_set_aside_answers` on real git, State and run repository;
only `claude_p` is stubbed (tests/test_defect_standing_from_shipped_tree.py's
harness, via tests/test_standing_defect_same_finding_settled.py).
"""
from __future__ import annotations

import tests.test_defect_standing_from_shipped_tree as H
from tests.test_defect_standing_from_shipped_tree import (
    FIXED_BOTH, _run)
from tests.test_standing_defect_same_finding_settled import (
    ITEM, SHIPPED, _kinds, _redecide, _round, _world)


def _linked(leerie, j: int):
    return _round((f"defect-{j}", leerie.STANDING_DEFECT_RESTATED, "prs-0"))


def _row(leerie, d: dict) -> dict:
    return leerie._residual_defect_row(d)


def test_a_resolvers_yes_adds_no_second_row(leerie, tmp_path, monkeypatch):
    """#789 itself: linked, the resolver decides yes — the standing defect is
    the one row, its key unchanged; the question is still recorded driven."""
    w, wk, m, e, standing = _world(leerie, tmp_path, monkeypatch)
    wk.rejudge = _linked(leerie, 1)
    wk.resolve = "yes"
    rec = _redecide(leerie, w, m, e)
    assert rec["residual_defects"] == [_row(leerie, standing)]
    assert ([leerie._solution_defect_key(r) for r in rec["residual_defects"]]
            == [leerie._solution_defect_key(standing)])
    # Not the re-drive fixer's own claim about LATE (#1088): the linked one.
    [qid] = [q for q, v in w.st.data["intent_questions"].items()
             if (v.get("context") or {}).get("shipping_tree")
             and H._FIXER_CLAIM not in v["question"]]
    assert w.st.data["intent_questions"][qid].get("driven") is True
    assert rec["open_set_asides"] == []


def test_a_finding_restated_at_shifted_lines_keeps_the_standing_row(
        leerie, tmp_path, monkeypatch):
    """The churn: the shipped review reports the finding at other lines, and
    the standing defect's own review quote is gone from its lines. Linked and
    decided yes, the standing defect stays — never swapped for a refused row
    in new words, and never lost."""
    moved = "export const e = 0; // reworded, still crashes"
    w, wk, m, e = _run(
        leerie, tmp_path, monkeypatch,
        lines=[FIXED_BOTH[0], "// a", "// b", "// c", moved],
        shipped_review=[dict(SHIPPED, quote=moved, line_start=5,
                             line_end=5)])
    w.st.data["required_items"] = [ITEM]
    w.st.save()
    fin = w.st.data["conformance"]["_final"]["residual_defects"]
    [j] = [i for i, d in enumerate(fin) if d.get("line") == 2]
    wk.rejudge = _linked(leerie, j)
    wk.resolve = "yes"
    rec = _redecide(leerie, w, m, e)
    assert rec["residual_defects"] == [_row(leerie, fin[j])]


def test_open_then_the_operators_yes_adds_no_row(
        leerie, tmp_path, monkeypatch):
    """Open: the standing defect holds the outcome alone (no unsettled row);
    the operator's yes at the stop adds nothing beside it."""
    w, wk, m, e, standing = _world(leerie, tmp_path, monkeypatch)
    wk.rejudge = _linked(leerie, 1)
    wk.resolve = None
    rec = _redecide(leerie, w, m, e)
    [o] = rec["open_set_asides"]
    assert o["row"] is None
    assert o["restated"] == [leerie._solution_defect_key(standing)]
    assert rec["residual_defects"] == [_row(leerie, standing)]
    w.st.data.setdefault("answers", {})[o["qid"]] = "yes"
    w.st.save()
    leerie._apply_shipped_set_aside_answers(w.st)
    rec = w.st.data["conformance"]["_shipped"]
    assert rec["residual_defects"] == [_row(leerie, standing)]
    assert rec["open_set_asides"] == []
    assert w.st.data["intent_questions"][o["qid"]].get("driven") is True
    out = leerie._decide_outcome(w.st, any_commits=True)
    assert out != "done"


def test_restated_again_on_a_later_tree_the_set_does_not_grow(
        leerie, tmp_path, monkeypatch):
    """Convergence: two re-decisions, each restating the same standing defect
    and decided yes — the standing set stays one row, the same key."""
    w, wk, m, e, standing = _world(leerie, tmp_path, monkeypatch)
    wk.rejudge = _linked(leerie, 1)
    wk.resolve = "yes"
    first = _redecide(leerie, w, m, e)["residual_defects"]
    # The line is rewritten, its defect kept, so the next review's finding
    # on it is read afresh, not the earlier review's re-read (#1148).
    H._rewrite_empty_line(w)
    wk.reviews.append([dict(SHIPPED)])
    # The standing set is now the last record's: `defect-0`.
    wk.rejudge = _linked(leerie, 0)
    second = _redecide(leerie, w, m, e)["residual_defects"]
    assert first == second == [_row(leerie, standing)]


def test_unlinked_the_refused_set_aside_is_still_its_own_row(
        leerie, tmp_path, monkeypatch):
    """The control: the same finding and the same yes, but neither the round
    nor the restatement judge links it to the standing defect — the refused
    set-aside is a row of its own: a row nothing names a standing defect for
    is a defect of its own, never matched by words."""
    w, wk, m, e, standing = _world(leerie, tmp_path, monkeypatch)
    wk.rejudge = _round()
    wk.resolve = "yes"
    rec = _redecide(leerie, w, m, e)
    assert _kinds(rec["residual_defects"]) == [
        ("bug", "src/b.ts:2"), ("set_aside_refused", "src/b.ts:2-2")]
    assert _row(leerie, standing) in rec["residual_defects"]


# --- Every row a re-decision adds is asked first (DESIGN §9; #789, its
# second report): the round's own link is asked for by a note, which is
# advisory, so a row it does not link is asked of the restatement judge.

def _reworded(where: str = "src/b.ts:2") -> dict:
    """The round reports the standing EMPTY defect again, in other words, at
    the same site — and does not answer `defect-1` by its id."""
    return {"kind": "bug", "where": where, "file": "src/b.ts", "line": 2,
            "concrete_case": "b([]) still throws on the empty list",
            "actionable": True, "fixed": False,
            "why_ships_a_defect": "callers pass empty lists"}


def _reports(*rows: dict):
    def r(cwd, prompt: str) -> dict:
        return H._clean_result(solution_defects=list(rows))
    return r


def _judged(wk) -> list[str]:
    """The re-decision's restatement judge prompts (sid `restatement_judge`);
    a pass round asks under its own sid (#1007)."""
    return [c["prompt"] for c in wk.calls
            if c["schema_key"] == "restatement_judge"
            and c["sid"] == "restatement_judge"]


def test_a_reworded_report_of_a_standing_defect_adds_no_row(
        leerie, tmp_path, monkeypatch):
    """The report path: the round restates standing defect `defect-1` in
    `solution_defects`, in other words, without answering it by its id. The
    judge names it `defect-1`: the standing defect is the one row, its words
    and key unchanged (on the code before this rule: two rows)."""
    w, wk, m, e, standing = _world(leerie, tmp_path, monkeypatch)
    wk.rejudge = _reports(_reworded())
    # The round leaves `prs-0` (EMPTY again, at the standing defect's
    # site) unanswered: the judge names it the standing defect, so it
    # adds no row of its own (DESIGN §9 silence never decides a
    # finding; #968).
    wk.same = {"reported-0": "defect-1", "prs-0": "defect-1"}
    rec = _redecide(leerie, w, m, e)
    assert rec["residual_defects"] == [_row(leerie, standing)]
    assert ([leerie._solution_defect_key(r) for r in rec["residual_defects"]]
            == [leerie._solution_defect_key(standing)])
    assert rec["restatements"] == {"reported-0": "defect-1",
                                   "prs-0": "defect-1"}
    [prompt] = _judged(wk)
    assert "b([]) still throws on the empty list" in prompt
    assert '"defect_id": "defect-1"' in prompt


def test_a_report_the_judge_finds_new_is_its_own_row(
        leerie, tmp_path, monkeypatch):
    """The report path's control: the judge names no standing defect for
    the reported row, so it is a defect of its own beside the standing one."""
    w, wk, m, e, standing = _world(leerie, tmp_path, monkeypatch)
    wk.rejudge = _reports(_reworded())
    # The round leaves `prs-0` (EMPTY again, at the standing defect's
    # site) unanswered: the judge names it the standing defect, so it
    # adds no row of its own (DESIGN §9 silence never decides a
    # finding; #968).
    wk.same = {"prs-0": "defect-1"}
    rec = _redecide(leerie, w, m, e)
    # The reported row keeps the code at its line on the commit judged, and
    # that commit as the tree it read it on (#1481); the standing one keeps
    # its own.
    assert rec["residual_defects"] == [
        dict(_row(leerie, _reworded()), quote=H.EMPTY["quote"],
             quote_rev=rec["sha"]),
        _row(leerie, standing)]
    assert rec["restatements"] == {"prs-0": "defect-1"}


def test_a_set_aside_the_round_did_not_link_is_decided_on_the_defect(
        leerie, tmp_path, monkeypatch):
    """The set-aside path, refused: the round sets `prs-0` aside without the
    typed link; the judge names it `defect-1`. Decided yes, it adds no
    refused row (on the code before this rule: a second row)."""
    w, wk, m, e, standing = _world(leerie, tmp_path, monkeypatch)
    wk.rejudge = _round()
    wk.same = {"prs-0": "defect-1"}
    wk.resolve = "yes"
    rec = _redecide(leerie, w, m, e)
    assert rec["residual_defects"] == [_row(leerie, standing)]
    assert rec["restatements"] == {"prs-0": "defect-1"}


def test_open_and_judged_the_operators_answer_is_on_the_defect(
        leerie, tmp_path, monkeypatch):
    """The set-aside path, open: no unsettled row beside the standing
    defect; the operator's `yes` adds no refused row; a `no` (the link at
    the defect's typed file) takes the standing defect out with it."""
    for answer, left in (("yes", 1), ("no", 0)):
        (tmp_path / answer).mkdir()
        w, wk, m, e, standing = _world(leerie, tmp_path / answer,
                                       monkeypatch)
        wk.rejudge = _round()
        wk.same = {"prs-0": "defect-1"}
        wk.resolve = None
        rec = _redecide(leerie, w, m, e)
        [o] = rec["open_set_asides"]
        key = leerie._solution_defect_key(standing)
        assert (o["row"], o["restated"], o["same_as"]) == (None, [key],
                                                           [key])
        assert rec["residual_defects"] == [_row(leerie, standing)]
        w.st.data.setdefault("answers", {})[o["qid"]] = answer
        w.st.save()
        leerie._apply_shipped_set_aside_answers(w.st)
        rows = w.st.data["conformance"]["_shipped"]["residual_defects"]
        assert rows == [_row(leerie, standing)] * left, answer


def test_a_judged_link_at_another_file_keeps_but_never_clears(
        leerie, tmp_path, monkeypatch):
    """A judge's link that fails the typed location check (the standing
    defect's `file` is another file) still adds no row beside it — open,
    or answered `yes` by the operator — but a `no` on the finding does not
    take the standing defect out: ending a defect takes a link at its
    location."""
    for answer in ("yes", "no"):
        (tmp_path / answer).mkdir()
        w, wk, m, e, standing = _world(leerie, tmp_path / answer,
                                       monkeypatch)
        fin = w.st.data["conformance"]["_final"]["residual_defects"]
        [j] = [i for i, d in enumerate(fin) if d.get("line") == 2]
        fin[j]["file"] = "src/other.ts"
        w.st.save()
        elsewhere = dict(fin[j])
        wk.rejudge = _round()
        wk.same = {"prs-0": f"defect-{j}"}
        wk.resolve = None
        rec = _redecide(leerie, w, m, e)
        [o] = rec["open_set_asides"]
        key = leerie._solution_defect_key(elsewhere)
        assert (o["row"], o["restated"], o["same_as"]) == (None, [], [key])
        assert rec["residual_defects"] == [_row(leerie, elsewhere)]
        w.st.data.setdefault("answers", {})[o["qid"]] = answer
        w.st.save()
        leerie._apply_shipped_set_aside_answers(w.st)
        assert (w.st.data["conformance"]["_shipped"]["residual_defects"]
                == [_row(leerie, elsewhere)]), answer


def test_a_reworded_report_at_shifted_lines_keeps_the_standing_row(
        leerie, tmp_path, monkeypatch):
    """The report path at shifted lines: the standing defect's review quote
    is gone from its lines (a code exit would take it out), and the round
    reports it again in other words at the new line. The judge names it: the
    standing defect stays, the one row — never lost with its restatement
    dropped, never swapped for a row under a new key."""
    moved = "export const e = 0; // reworded, still crashes"
    w, wk, m, e = _run(
        leerie, tmp_path, monkeypatch,
        lines=[FIXED_BOTH[0], "// a", "// b", "// c", moved],
        shipped_review=[dict(SHIPPED, quote=moved, line_start=5,
                             line_end=5)])
    w.st.data["required_items"] = [ITEM]
    w.st.save()
    fin = w.st.data["conformance"]["_final"]["residual_defects"]
    [j] = [i for i, d in enumerate(fin) if d.get("line") == 2]
    wk.rejudge = _reports(dict(_reworded("src/b.ts:5"), line=5))
    wk.same = {"reported-0": f"defect-{j}", "prs-0": f"defect-{j}"}
    rec = _redecide(leerie, w, m, e)
    assert rec["residual_defects"] == [_row(leerie, fin[j])]


def test_no_complete_answer_is_no_verdict(leerie, tmp_path, monkeypatch):
    """A judge that never answers every candidate is sent back, and then is
    no answer: the re-decision records an error (the outcome
    reads the pass's own record), never a row it could not ask about."""
    w, wk, m, e, standing = _world(leerie, tmp_path, monkeypatch)
    monkeypatch.setattr(H, "restatement_reply",
                        lambda prompt, same=None: {"answers": []})
    wk.rejudge = _reports(_reworded())
    rec = _redecide(leerie, w, m, e)
    assert "restatement_judge" in rec["error"]
    assert "`reported-0` is not answered" in rec["error"]
    assert "residual_defects" not in rec
    # Sent back once with what was missing; the same answer again is no
    # new information, so the loop stops there (`_run_checked_loop`).
    first, again = _judged(wk)
    assert "`reported-0` is not answered" not in first
    assert "`reported-0` is not answered" in again


def test_an_answer_is_checked_for_completeness(leerie):
    """The code's check of an answer, on values."""
    cands = {"reported-0": {}, "prs-0": {}}
    issues = leerie._restatement_issues
    assert issues({"answers": [{"id": "reported-0", "same_as": "defect-1"},
                               {"id": "prs-0", "same_as": ""}]},
                  cands, 2) == []
    assert issues({"answers": [{"id": "reported-0", "same_as": "defect-2"},
                               {"id": "prs-0", "same_as": ""},
                               {"id": "prs-0", "same_as": ""},
                               {"id": "pr-9", "same_as": ""}]},
                  cands, 2) == [
        "`reported-0`: `same_as` `defect-2` is no standing defect's "
        "`defect_id` and no other candidate row's `id`",
        "`prs-0` is answered more than once",
        "`pr-9` is not a candidate row's id"]
    assert issues({"answers": []}, cands, 2) == [
        "`reported-0` is not answered", "`prs-0` is not answered"]
