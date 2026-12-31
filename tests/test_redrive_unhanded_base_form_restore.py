"""A restore is the group's whoever was handed the case (DESIGN §8 *A
restore is the group's whoever was handed the case*; #1528, the #750 class).

A target repository's run (leerie 0.113.461): four pinned cases had had
their two base-form attempts, so they rode along with every later group
instead of being driven. Two later groups, each handed only a solution
defect, committed a keep-both fix that made all four pass in their base
form. Only a group handed a `base_form_case` note was measured for restores
(`if bf_live:`), so neither got credit: the run-case licence asked "against
0 existing case(s) the task keeps", near tests alone decided the group, and
the same-round follow-up ran `git revert` on its group's own commit to keep
the run's own test passing. The given-back tree was the one kept, and it
shipped.

These drive the real `_run_delivery_redrive` on the base-form World
(`tests/test_base_form_redrive.py`) with a test the run wrote
(`tests/test_redrive_base_form_outranks_run_test.py`): real git, the real
group loop, licence, follow-up, base-form bookkeeping and rollback. Stubbed:
`claude_p` (implementer, intent resolver), the base-form measurement (the
World's: a case passes in its base form while `src/a.ts` says PINNED) and the
ratchet's failing-test IDs (the run's case is new while `src/a.ts` lacks
STORED).
"""
from __future__ import annotations

from tests.conftest import run_git_cwd_first_stdout as _git
from tests.test_base_form_redrive import CASE_A, PIN, _spent
from tests.test_redrive_base_form_outranks_run_test import (
    RUN_AGREES, RUN_CASE, RUN_REL, _agree, _keeping_world, _restore)

KEY = f"base-form:{PIN}"


def _riding_world(leerie, tmp_path, monkeypatch, answer: str = "yes"):
    """CASE_A past its two base-form attempts (it rides along, never driven)
    and a residual solution defect open: the round's one group is handed the
    defect only. A test the run wrote fails once src/a.ts no longer says
    STORED, so a commit that restores CASE_A breaks only the run's case."""
    w = _keeping_world(leerie, tmp_path, monkeypatch, answer=answer)
    _spent(leerie, w)
    # Its fixer attempts the defect it is handed (#1088).
    w.defect_answer = "fixed"
    w.near_calls = []
    inner = leerie._near_before_gate

    async def near(*a, **k):
        w.near_calls.append(k.get("label"))
        return await inner(*a, **k)
    monkeypatch.setattr(leerie, "_near_before_gate", near)
    return w


def _give_back(w) -> None:
    # The follow-up reverts its group's own commit, as the live one did.
    _git(w.staging, "revert", "--no-edit", "HEAD")


def _group(w, i: int = 0) -> dict:
    return w.st.data["delivery_redrive"]["rounds"][i]["groups"][0]


def _driven(w) -> dict:
    return w.st.data["delivery_redrive"]["base_form_driven"][KEY]


def test_a_group_not_handed_the_case_is_credited_for_restoring_it(
        leerie, tmp_path, monkeypatch):
    """The defect group's commit restores the riding case: measured, it is
    the group's restore — a side of the run-case licence, named in the
    follow-up's note, recorded fixed without spending the case's attempt
    budget — and the round that keeps both is kept with the base restored.
    On main the group had no base-form measurement at all: the licence
    asked against 0 existing cases and nothing recorded the restore."""
    w = _riding_world(leerie, tmp_path, monkeypatch)
    w.edits = [_restore, _agree]
    w.run()
    g = _group(w)
    assert g["notes"] == ["solution_defect"]
    assert g["base_form_fixed"] == [CASE_A]
    assert not g.get("rolled_back"), g.get("rollback_reason")
    ch = g["run_test_change"]
    assert ch["base_cases"] == [CASE_A] and "void" not in ch
    # The licence question names the restored case beside the defect.
    [r] = w.resolved
    assert RUN_CASE in r["user_prompt"] and CASE_A in r["user_prompt"]
    # The follow-up is told the case it restored, to keep it.
    note = w.calls[1]["prompt"]
    assert "SAME-ROUND FOLLOW-UP" in note and CASE_A in note
    # What ships: the base restored, the run's test agreeing with it.
    assert "PINNED" in w.a_text("HEAD")
    assert _git(w.staging, "show", f"HEAD:{RUN_REL}") == RUN_AGREES.rstrip()
    # Recorded as the group's restore: fixed, never handed again, and the
    # two attempts it had are still the only ones that carried it.
    d = _driven(w)
    assert d["fixed"] == [CASE_A]
    credit = d["attempts"][-1]
    assert (credit["round"], credit["group"], credit["handed"],
            credit["cases"], credit["outcome"], credit["fixed"]) == (
        1, 0, False, [], "kept", [CASE_A])
    assert leerie._redrive_base_form_tries(
        w.st.data["delivery_redrive"], KEY, CASE_A) == 2
    assert leerie._redrive_base_form_riding(
        w.st, w.st.data["delivery_redrive"]) == []
    # Its near tests never decided it before its restores were measured.
    assert w.near_calls == []


def test_a_follow_up_that_gives_the_restore_back_is_void(
        leerie, tmp_path, monkeypatch):
    """The live shape: the follow-up reverts its group's own commit to keep
    the run's test. Measured from the start, the case is no longer restored
    there: the follow-up is void and the round rolls back — the given-back
    tree is never the one kept. On main it was kept and shipped."""
    w = _riding_world(leerie, tmp_path, monkeypatch)
    start = _git(w.staging, "rev-parse", "HEAD")
    w.edits = [_restore, _give_back]
    w.run()
    g = _group(w)
    assert g.get("rolled_back") is True, "the given-back tree was kept"
    assert g["base_form_given_back"] == [CASE_A]
    assert "gave back existing test case(s)" in g["run_test_change"]["void"]
    assert CASE_A in g["rollback_reason"]
    assert _git(w.staging, "rev-parse", "HEAD") == start
    # Nothing was kept, so nothing is fixed; the case is still work.
    assert _driven(w)["fixed"] == []


def test_a_case_not_measured_passing_is_not_restored(
        leerie, tmp_path, monkeypatch):
    """Mode 1 is not narrowed: a commit that leaves the case failing in its
    base form restores nothing — no credit, no licence side, no record."""
    w = _riding_world(leerie, tmp_path, monkeypatch)
    w.edits = [lambda w: w.write("export const a = 1; // other\n")]
    w.run()
    g = _group(w)
    assert g["base_form_fixed"] == []
    assert w.resolved == [] or all(
        CASE_A not in r["user_prompt"] for r in w.resolved)
    assert [a["round"] for a in _driven(w)["attempts"]] == [1, 2]
    assert _driven(w)["fixed"] == []


def test_the_measured_notes_are_every_open_case_handed_or_not(leerie,
                                                              tmp_path,
                                                              monkeypatch):
    """What a group's commit is measured against: the handed notes, the
    cases still driven and the cases riding along, one note per key — less a
    fixed case and the run's task-required set."""
    w = _riding_world(leerie, tmp_path, monkeypatch)
    rec = w.st.data["delivery_redrive"]
    (m,) = leerie._redrive_base_form_measured_notes(w.st, rec, [])
    assert (m["key"], m["file"], m["cases"]) == (KEY, PIN, [CASE_A])
    rec["base_form_driven"][KEY]["fixed"] = [CASE_A]
    assert leerie._redrive_base_form_measured_notes(w.st, rec, []) == []


def test_a_case_already_passing_on_the_group_s_start_is_not_its_restore(
        leerie, tmp_path, monkeypatch):
    """Restored means failing on the group's start and passing on its
    commit, both measured: the start of a group not handed the case is
    measured over its file too, so a case some earlier change already made
    pass is never credited to this group."""
    w = _riding_world(leerie, tmp_path, monkeypatch)
    w.write("export const a = 1; // PINNED\n", "an earlier change")
    w.edits = [lambda w: w.write("export const a = 1; // PINNED again\n")]
    w.run()
    g = _group(w)
    assert g["base_form_fixed"] == []
    assert [a["round"] for a in _driven(w)["attempts"]] == [1, 2]


def test_a_follow_up_unmeasured_on_the_restored_case_is_void_not_failed(
        leerie, tmp_path, monkeypatch):
    """The follow-up's commit keeps the base and changes the run's test, but
    its base-form check gives no verdict there: unproven, so the follow-up is
    void and the round rolls back — recorded as unmeasured, never as a case
    given back (DESIGN §9 *A timeout is no verdict*)."""
    w = _riding_world(leerie, tmp_path, monkeypatch)
    start = _git(w.staging, "rev-parse", "HEAD")
    inner = leerie._base_form_regressions

    async def base_form(st, caps, staging, before, **kw):
        if (not kw.get("reach_of") and _git(
                staging, "show", f"HEAD:{RUN_REL}") == RUN_AGREES.rstrip()):
            return {"files": [], "unmeasured": [PIN], "unsettled": [],
                    "passed": [], "changed": [],
                    "unmeasured_reason": "timed_out"}
        return await inner(st, caps, staging, before, **kw)
    monkeypatch.setattr(leerie, "_base_form_regressions", base_form)
    w.edits = [_restore, _agree]
    w.run()
    g = _group(w)
    assert g.get("rolled_back") is True
    assert g["base_form_unmeasured_on_follow_up"] == [CASE_A]
    assert "base_form_given_back" not in g
    assert "could not be measured" in g["run_test_change"]["void"]
    assert _git(w.staging, "rev-parse", "HEAD") == start
