"""Two new rows of one defect are one row (DESIGN §9 *Two new rows of one
defect are one row*; #886).

#886: the first whole-PR review and the review of the tree that ships
reported one defect, each in its own words. The shipping-tree re-decision's
round set both findings aside; the restatement judge was asked only whether
each was a *standing* defect (#789), never whether the two were one defect;
the resolver was asked twice and refused both, and two `set_aside_refused`
rows with two re-drive keys entered the set for one defect. The rule: the
same judge may name another candidate as the one a candidate is the same
defect as; each group of candidates is one defect — one row, one question,
one re-drive key — and its question's decision is every member's.

Real path: `_run_pr_review`, `_run_final_conformance`, `_run_delivery_redrive`,
`_redecide_final_defects`, `_restatement_links`, `_adjudicate_set_asides`,
`_apply_shipped_set_aside_answers` on real git, State and run repository;
only `claude_p` is stubbed (tests/test_defect_standing_from_shipped_tree.py's
harness).
"""
from __future__ import annotations

from tests.test_defect_standing_from_shipped_tree import (
    EMPTY, FIXED_BOTH, _run)
from tests.test_run_final_conformance import _clean_result
from tests.test_standing_defect_same_finding_settled import (
    ITEM, SHIPPED, _asked, _kinds, _redecide)

# The same defect as SHIPPED, at the same code, in other words: the second
# review's finding (`prs-1`).
AGAIN = dict(SHIPPED, explanation="the shipped review: b([]) throws, the "
                                  "empty input is not handled")
REFUSED = "set_aside_refused"


def _world(leerie, tmp_path, monkeypatch, *, standing: bool = True,
           reports: list[dict] | None = None):
    """Both findings on required item 0 at src/b.ts:2; the round sets both
    aside (and reports `reports`). With `standing`, the pass's EMPTY defect
    (`defect-1`, at src/b.ts:2) stands; without, nothing stands."""
    w, wk, m, e = _run(leerie, tmp_path, monkeypatch,
                       lines=[FIXED_BOTH[0], EMPTY["quote"]],
                       shipped_review=[dict(SHIPPED), dict(AGAIN)])
    w.st.data["required_items"] = [ITEM]
    if not standing:
        w.st.data["conformance"]["_final"]["residual_defects"] = []
    w.st.save()

    def rejudge(cwd, prompt: str) -> dict:
        assert "prs-0" in prompt and "prs-1" in prompt
        return _clean_result(
            solution_defects=list(reports or []),
            set_aside=[{"finding_id": f, "reason_kind": "larger_change",
                        "quote": "export const e = 0;"}
                       for f in ("prs-0", "prs-1")])
    wk.rejudge = rejudge
    return w, wk, m, e


def _refused(rows: list[dict]) -> list[str]:
    """The finding each refused row is named by (`[<finding_id>] …`)."""
    return [r["concrete_case"].split("]", 1)[0].lstrip("[")
            for r in rows if r["kind"] == REFUSED]


def _judged(wk) -> int:
    """The re-decision's restatement judge calls (sid `restatement_judge`);
    a pass round asks under its own sid (#1007)."""
    return sum(c["schema_key"] == "restatement_judge"
               and c["sid"] == "restatement_judge" for c in wk.calls)


def test_two_findings_of_one_defect_are_one_refused_row(
        leerie, tmp_path, monkeypatch):
    """#886 itself: the judge names `prs-1` the same defect as `prs-0`, and
    neither a standing defect. One question is asked, and its `yes` gives one
    refused row, of `prs-0`, beside the standing defect (on main: the
    judge's answer is rejected, and the re-decision has no verdict)."""
    w, wk, m, e = _world(leerie, tmp_path, monkeypatch)
    wk.same = {"prs-1": "prs-0"}
    wk.resolve = "yes"
    rec = _redecide(leerie, w, m, e)
    assert "error" not in rec
    assert _kinds(rec["residual_defects"]) == [
        ("bug", "src/b.ts:2"), (REFUSED, "src/b.ts:2-2")]
    assert _refused(rec["residual_defects"]) == ["prs-0"]
    assert _asked(wk) == 1
    assert rec["same_defects"] == {"prs-1": "prs-0"}
    assert rec["restatements"] == {}


def test_with_nothing_standing_the_two_are_still_asked_of_each_other(
        leerie, tmp_path, monkeypatch):
    """No standing defect: the judge is asked anyway, since there are two
    candidates, and the two are one row (on main: no judge, two refused rows
    and two resolver calls)."""
    w, wk, m, e = _world(leerie, tmp_path, monkeypatch, standing=False)
    wk.same = {"prs-1": "prs-0"}
    wk.resolve = "yes"
    rec = _redecide(leerie, w, m, e)
    assert _judged(wk) == 1
    assert _refused(rec["residual_defects"]) == ["prs-0"]
    assert len(rec["residual_defects"]) == 1
    assert _asked(wk) == 1


def test_the_judge_finding_them_different_keeps_two_rows(
        leerie, tmp_path, monkeypatch):
    """The control: the same two findings, the judge links neither — two
    defects, two rows. Their words and lines are never compared in code."""
    w, wk, m, e = _world(leerie, tmp_path, monkeypatch, standing=False)
    wk.resolve = "yes"
    rec = _redecide(leerie, w, m, e)
    assert _judged(wk) == 1
    assert sorted(_refused(rec["residual_defects"])) == ["prs-0", "prs-1"]
    assert _asked(wk) == 2
    assert rec["same_defects"] == {}


def test_open_one_entry_and_the_operators_yes_adds_one_row(
        leerie, tmp_path, monkeypatch):
    """The resolver leaves the group's question open: one open entry (the
    owner's) and one unsettled row; the operator's later `yes` leaves
    one refused row — never one per finding."""
    w, wk, m, e = _world(leerie, tmp_path, monkeypatch, standing=False)
    wk.same = {"prs-0": "prs-1"}
    wk.resolve = None
    rec = _redecide(leerie, w, m, e)
    [o] = rec["open_set_asides"]
    assert o["finding"]["finding_id"] == "prs-0"
    assert [r["kind"] for r in rec["residual_defects"]] == [
        leerie.SET_ASIDE_UNSETTLED_KIND]
    assert _asked(wk) == 1
    w.st.data.setdefault("answers", {})[o["qid"]] = "yes"
    w.st.save()
    leerie._apply_shipped_set_aside_answers(w.st)
    rec = w.st.data["conformance"]["_shipped"]
    assert _refused(rec["residual_defects"]) == ["prs-0"]
    assert len(rec["residual_defects"]) == 1


def test_a_reported_row_and_a_set_aside_of_one_defect_are_one_row(
        leerie, tmp_path, monkeypatch):
    """A reported row and the two set-asides, one defect: the reported row
    is the group's one row, and the set-asides' `yes` adds none beside it."""
    row = {"kind": "bug", "where": "src/b.ts:2", "file": "src/b.ts",
           "line": 2, "concrete_case": "an empty input still throws in b",
           "actionable": True, "fixed": False,
           "why_ships_a_defect": "empty inputs reach b"}
    w, wk, m, e = _world(leerie, tmp_path, monkeypatch, standing=False,
                         reports=[row])
    wk.same = {"prs-0": "reported-0", "prs-1": "prs-0"}
    wk.resolve = "yes"
    rec = _redecide(leerie, w, m, e)
    # The group's one row keeps the set-asides' item (#1007) and both
    # findings' words (#1376).
    # It carries the code at its line on the commit it judged (#1483).
    assert rec["residual_defects"] == [
        dict(leerie._residual_defect_row(row), item=0,
             member_claims=[SHIPPED["explanation"], AGAIN["explanation"]],
             quote=EMPTY["quote"], lines_of=rec["sha"])]
    assert rec["same_defects"] == {"prs-0": "reported-0",
                                   "prs-1": "reported-0"}
    assert _asked(wk) == 1


def test_open_with_a_reported_row_the_operators_yes_adds_none(
        leerie, tmp_path, monkeypatch):
    """The reported row's group left open: its one open entry carries the
    reported row's key in `same_as`, so the operator's later `yes` adds no
    refused row beside it — the group stays one row."""
    row = {"kind": "bug", "where": "src/b.ts:2", "file": "src/b.ts",
           "line": 2, "concrete_case": "an empty input still throws in b",
           "actionable": True, "fixed": False,
           "why_ships_a_defect": "empty inputs reach b"}
    w, wk, m, e = _world(leerie, tmp_path, monkeypatch, standing=False,
                         reports=[row])
    wk.same = {"prs-0": "reported-0", "prs-1": "prs-0"}
    wk.resolve = None
    rec = _redecide(leerie, w, m, e)
    [o] = rec["open_set_asides"]
    assert o["row"] is None
    assert o["same_as"] == [leerie._solution_defect_key(row)]
    w.st.data.setdefault("answers", {})[o["qid"]] = "yes"
    w.st.save()
    leerie._apply_shipped_set_aside_answers(w.st)
    rec = w.st.data["conformance"]["_shipped"]
    # It carries the code at its line on the commit it judged (#1483).
    assert rec["residual_defects"] == [
        dict(leerie._residual_defect_row(row), item=0,
             member_claims=[SHIPPED["explanation"], AGAIN["explanation"]],
             quote=EMPTY["quote"], lines_of=rec["sha"])]
    assert rec["open_set_asides"] == []


def test_a_group_reaching_a_standing_defect_is_decided_once_on_it(
        leerie, tmp_path, monkeypatch):
    """`prs-1` is the standing defect and `prs-0` the same defect as
    `prs-1`: the link is the whole group's. One question (the owner
    `prs-0`'s); its `no` takes the standing defect out, and no row is added
    (on main: the answer is rejected, no verdict)."""
    w, wk, m, e = _world(leerie, tmp_path, monkeypatch)
    wk.same = {"prs-0": "prs-1", "prs-1": "defect-1"}
    wk.resolve = "no"
    rec = _redecide(leerie, w, m, e)
    assert rec["residual_defects"] == []
    assert rec["restatements"] == {"prs-0": "defect-1",
                                   "prs-1": "defect-1"}
    assert _asked(wk) == 1


def test_a_group_reaching_a_standing_defect_yes_keeps_only_that_row(
        leerie, tmp_path, monkeypatch):
    """The same group decided `yes`: the standing defect is its one row."""
    w, wk, m, e = _world(leerie, tmp_path, monkeypatch)
    standing = [d for d in
                w.st.data["conformance"]["_final"]["residual_defects"]
                if d["line"] == 2]
    wk.same = {"prs-0": "prs-1", "prs-1": "defect-1"}
    wk.resolve = "yes"
    rec = _redecide(leerie, w, m, e)
    assert rec["residual_defects"] == [
        leerie._residual_defect_row(d) for d in standing]
    assert _asked(wk) == 1


def test_groups_on_values(leerie):
    """`_restatement_groups` and `_restatement_issues` on values: a chain, a
    cycle, a self-link, a standing link through a chain."""
    cands = {c: {} for c in ("reported-0", "pr-1", "prs-0", "prs-1", "prs-2")}
    judged, groups = leerie._restatement_groups(
        [{"id": "prs-0", "same_as": "pr-1"},
         {"id": "pr-1", "same_as": "reported-0"},
         {"id": "reported-0", "same_as": "defect-2"},
         {"id": "prs-1", "same_as": "prs-2"},
         {"id": "prs-2", "same_as": "prs-1"}], cands)
    assert judged == {"reported-0": 2, "pr-1": 2, "prs-0": 2}
    assert groups == {"reported-0": ("reported-0", "pr-1", "prs-0"),
                      "pr-1": ("reported-0", "pr-1", "prs-0"),
                      "prs-0": ("reported-0", "pr-1", "prs-0"),
                      "prs-1": ("prs-1", "prs-2"),
                      "prs-2": ("prs-1", "prs-2")}
    assert leerie._restatement_owner("prs-0", groups,
                                     {"pr-1": {}, "prs-0": {}}) == "pr-1"
    assert leerie._restatement_owner("prs-9", groups, {}) == "prs-9"
    issues = leerie._restatement_issues
    two = {"prs-0": {}, "prs-1": {}}
    assert issues({"answers": [{"id": "prs-0", "same_as": "prs-1"},
                               {"id": "prs-1", "same_as": ""}]}, two, 0) == []
    assert issues({"answers": [{"id": "prs-0", "same_as": "prs-0"},
                               {"id": "prs-1", "same_as": "pr-7"}]}, two, 0) == [
        "`prs-0`: `same_as` names the row itself",
        "`prs-1`: `same_as` `pr-7` is no standing defect's `defect_id` and "
        "no other candidate row's `id`"]
