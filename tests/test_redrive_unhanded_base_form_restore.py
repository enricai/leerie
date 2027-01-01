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
from tests.test_base_form_redrive import CASE_A, CASE_B, PIN, RESIDUAL, _spent
from tests.test_redrive_base_form_outranks_run_test import (
    RUN_AGREES, RUN_CASE, RUN_REL, _agree, _keeping_world, _restore)

KEY = f"base-form:{PIN}"


def _riding_world(leerie, tmp_path, monkeypatch, answer: str = "yes",
                  cases: tuple = (CASE_A,)):
    """CASE_A past its two base-form attempts (it rides along, never driven)
    and a residual solution defect open: the round's one group is handed the
    defect only. A test the run wrote fails once src/a.ts no longer says
    STORED, so a commit that restores CASE_A breaks only the run's case.
    `cases`: the riding cases (each restored by its marker, or PINNED)."""
    w = _keeping_world(leerie, tmp_path, monkeypatch, answer=answer,
                       cases=cases)
    _spent(leerie, w, cases=cases)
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
    assert "gave back existing test case(s)" in g["rollback_reason"]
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
    assert g["base_form_restore_unmeasured"] == [CASE_A]
    assert "base_form_given_back" not in g
    assert "could not be measured" in g["rollback_reason"]
    assert _git(w.staging, "rev-parse", "HEAD") == start


# --- No later step of the round undoes a restore without it counting --------
# (DESIGN §8 *A restore is the group's whoever was handed the case*; #1547.)
# Each later commit below keeps the run's own case passing (src/a.ts still
# says STORED), so nothing but the base-form measurement of that commit can
# tell the restore was given back.

KEPT_BOTH = "export const a = 1; // PINNED STORED\n"
GIVEN_BACK = "export const a = 1; // STORED\n"


def _head(w) -> str:
    return _git(w.staging, "rev-parse", "HEAD")


def test_a_follow_up_that_keeps_the_run_s_test_and_gives_the_restore_back(
        leerie, tmp_path, monkeypatch):
    """The live shape of #1528, which `_give_back` above does not reach (its
    revert leaves the run's case failing, so the round rolls back on that
    alone): the group's commit restores the riding case and breaks only the
    run's case; its licensed follow-up keeps the run's case passing by
    giving the restore back. Nothing else breaks, the group was handed a
    defect, so only the restore measurement rolls the round back — before
    #1544 the given-back tree was the one kept."""
    w = _riding_world(leerie, tmp_path, monkeypatch)
    start = _head(w)
    w.edits = [_restore, lambda w: w.write(GIVEN_BACK, "keep the run's test")]
    w.run()
    g = _group(w)
    assert w.calls[1]["sid"] == "delivery-redrive-r1-g0-run-test"
    assert g.get("rolled_back") is True, (
        "the follow-up's given-back tree was kept: "
        + w.a_text("HEAD").strip())
    assert _head(w) == start
    assert g["base_form_given_back"] == [CASE_A]
    assert "gave back existing test case(s)" in g["rollback_reason"]
    assert _driven(w)["fixed"] == []


def _own_defect_once(leerie, monkeypatch, w) -> list[str]:
    """The judgment of the group's kept commit finds one defect in lines it
    wrote, once: the round's own-defect hand-back (#1121) re-asks its worker,
    whose session `_resumable` records. Every later judgment finds none."""
    from tests.test_round_worker_fixes_its_merge_checks import _resumable
    row = {**RESIDUAL, "where": "src/a.ts:1", "file": "src/a.ts", "line": 1,
           "concrete_case": "the companion is stored twice"}
    judged: list[str] = []

    async def judge(leerie_dir, st, caps, models, efforts, staging, rec,
                    vrec, head):
        judged.append(head)
        if len(judged) == 1:
            return {"own": [dict(row)],
                    "reported": [leerie._solution_defect_key(row)], "at": {}}
        return {"own": [], "reported": [], "at": {}}
    monkeypatch.setattr(leerie, "_own_defect_judge", judge)
    _resumable(leerie, monkeypatch, w.st.run_dir)
    return judged


def test_a_hand_back_without_a_follow_up_that_gives_the_restore_back(
        leerie, tmp_path, monkeypatch):
    """#1547's uncovered path: the group's commit restores the riding case
    and keeps the run's case, so no follow-up runs; the judgment of that
    commit hands its own defect back, and the repair gives the restore back.
    The hand-back's verdict once recorded the restores afresh from its own
    commit, so nothing was lost and the repaired tree was kept. Held to the
    round's restores, it rolls back."""
    w = _riding_world(leerie, tmp_path, monkeypatch)
    judged = _own_defect_once(leerie, monkeypatch, w)
    start = _head(w)
    w.edits = [lambda w: w.write(KEPT_BOTH),
               lambda w: w.write(GIVEN_BACK, "repair its own defect")]
    w.run()
    g = _group(w)
    # The second session is the hand-back's, in round 1 (a later round
    # drives again after the rollback).
    assert w.calls[1]["sid"].startswith("delivery-redrive-r1-g0")
    assert "-run-test" not in w.calls[1]["sid"]
    assert "run_test_change" not in g
    assert [len(a["defects"]) for a in g["own_defect_reasks"]] == [1]
    assert g.get("rolled_back") is True, (
        "the hand-back's given-back tree was kept: "
        + w.a_text("HEAD").strip())
    # Rolled back, its repair is never judged.
    assert len(judged) == 1
    assert _head(w) == start
    assert g["base_form_given_back"] == [CASE_A]
    assert CASE_A in g["rollback_reason"]
    assert _driven(w)["fixed"] == []


def test_a_hand_back_that_keeps_the_restore_is_kept(
        leerie, tmp_path, monkeypatch):
    """The rule's other side, so it narrows nothing: a repair that keeps the
    restored case is kept on its commit, the case recorded fixed."""
    w = _riding_world(leerie, tmp_path, monkeypatch)
    judged = _own_defect_once(leerie, monkeypatch, w)
    w.edits = [lambda w: w.write(KEPT_BOTH),
               lambda w: w.write("export const a = 1; // PINNED STORED ok\n",
                                 "repair its own defect")]
    w.run()
    g = _group(w)
    assert len(judged) == 2
    assert w.calls[1]["sid"].startswith("delivery-redrive-r1-g0")
    assert not g.get("rolled_back"), g.get("rollback_reason")
    assert w.a_text("HEAD") == "export const a = 1; // PINNED STORED ok"
    assert g["base_form_fixed"] == [CASE_A]
    assert "base_form_given_back" not in g
    assert _driven(w)["fixed"] == [CASE_A]


def test_a_step_that_moves_the_head_after_the_measurement_is_measured(
        leerie, tmp_path, monkeypatch):
    """Whatever step moves the group's head after its base-form measurement
    (here the comment restore, the one such step after it today), the commit
    the round is decided on is measured again against the round's restores:
    one that no longer has the restored case rolls the round back. Before,
    the moved commit was never measured, and kept."""
    w = _riding_world(leerie, tmp_path, monkeypatch)
    start = _head(w)
    moved: list[str] = []

    async def comment_restore(st, caps, staging, pre_sha, post_sha,
                              verdicts, **kw):
        (staging / "src" / "a.ts").write_text(GIVEN_BACK)
        _git(staging, "commit", "-qam", "a step after the measurement")
        moved.append(_git(staging, "rev-parse", "HEAD"))
        return moved[-1], verdicts, {}
    monkeypatch.setattr(leerie, "_comment_only_restore", comment_restore)
    w.edits = [lambda w: w.write(KEPT_BOTH)]
    w.run()
    g = _group(w)
    assert len(moved) == 1
    assert g.get("rolled_back") is True, (
        "the moved commit was kept: " + w.a_text("HEAD").strip())
    assert _head(w) == start
    assert g["base_form_given_back"] == [CASE_A]
    assert "gave back existing test case(s)" in g["rollback_reason"]


def test_a_case_a_hand_back_restored_is_the_round_s_too(
        leerie, tmp_path, monkeypatch):
    """Restores add up over the round's commits: the group's commit restores
    CASE_A; the hand-back's repair restores CASE_B as well, breaking the
    run's case; its licensed follow-up keeps the run's case and CASE_A but
    gives CASE_B back. Held to what the round restored — both — it rolls
    back; held only to the group's first commit's restores, it was kept."""
    w = _riding_world(leerie, tmp_path, monkeypatch, cases=(CASE_A, CASE_B))
    _own_defect_once(leerie, monkeypatch, w)
    start = _head(w)
    w.edits = [lambda w: w.write("export const a = 1; // PIN_A STORED\n"),
               lambda w: w.write("export const a = 1; // PIN_A PIN_B\n",
                                 "repair its own defect"),
               lambda w: w.write("export const a = 1; // PIN_A STORED x\n",
                                 "keep the run's test")]
    w.run()
    g = _group(w)
    assert w.calls[2]["sid"] == "delivery-redrive-r1-g0-run-test", (
        [c["sid"] for c in w.calls])
    assert g.get("rolled_back") is True, (
        "the follow-up's given-back tree was kept: "
        + w.a_text("HEAD").strip())
    assert _head(w) == start
    assert g["base_form_given_back"] == [CASE_B]


def _bf(fixed, failing=(), files=(PIN,)):
    return {"fixed": list(fixed),
            "now": {"files": list(files), "failing": list(failing),
                    "unknown": []}}


NOTES = [{"kind": "base_form_case", "key": KEY, "file": PIN,
          "cases": [CASE_A, CASE_B]}]


def test_a_resume_walking_the_round_again_decides_what_the_first_pass_did(
        leerie):
    """The round's restores are recorded per commit, in order: a resume
    walks the verdict's recorded steps from the group's own commit again,
    and that commit is held only to the commits before it — never to a
    case its later follow-up restored, which it never had."""
    vrec, ge = {}, {}
    kept = leerie._redrive_restores_kept
    assert kept(vrec, ge, _bf([CASE_A], [CASE_B]), NOTES, "own") is False
    assert kept(vrec, ge, _bf([CASE_A, CASE_B]), NOTES, "follow") is False
    assert vrec["base_form_restores"] == [
        {"sha": "own", "fixed": [CASE_A]},
        {"sha": "follow", "fixed": [CASE_A, CASE_B]}]
    # The replay: the same measurements in the same order.
    assert kept(vrec, ge, _bf([CASE_A], [CASE_B]), NOTES, "own") is False
    assert kept(vrec, ge, _bf([CASE_A, CASE_B]), NOTES, "follow") is False
    assert ge == {} and len(vrec["base_form_restores"]) == 2
    # A later commit giving one back: measured failing, given back; with
    # no verdict on its file, unmeasured.
    assert kept(vrec, ge, _bf([CASE_A], [CASE_B]), NOTES, "back") is True
    assert ge == {"base_form_given_back": [CASE_B]}
    ge2: dict = {}
    assert kept(vrec, ge2, _bf([], files=()), NOTES, "later") is True
    assert ge2 == {"base_form_restore_unmeasured": [CASE_A, CASE_B]}


def test_a_verdict_record_from_before_the_ordered_record_is_read(leerie):
    """A verdict record #1528's fix wrote (`base_form_restored_own`, what
    the commit before a hand-back restored) is still what a resumed
    hand-back's commit is held to."""
    vrec = {"base_form_restored_own": [CASE_A]}
    ge: dict = {}
    assert leerie._redrive_restores_kept(
        vrec, ge, _bf([], [CASE_A]), NOTES, "hand-back") is True
    assert ge == {"base_form_given_back": [CASE_A]}
    assert vrec["base_form_restores"] == [
        {"sha": None, "fixed": [CASE_A]}, {"sha": "hand-back", "fixed": []}]


def test_a_resume_finishes_a_moved_head_on_that_commit_s_measurement(
        leerie, tmp_path, monkeypatch):
    """A round whose head a later step moved (to a commit that restores a
    second case too) is killed — a real SIGKILL, in a forked child — at the
    judgment of its kept commit, after its re-check is on record; the resume
    finishes its verdict from the record (`_resolve_in_flight_redrive`).
    Its replay walks the group's own commit again, so the re-check is keyed
    on what this pass measured, never on the record's last commit: the moved
    commit's recorded measurement is read again and the round is decided on
    it — both cases fixed, never only the pre-move commit's one."""
    import asyncio
    from tests.test_round_charge_refund import _die, _disk, _forked, \
        _reload_world
    w = _riding_world(leerie, tmp_path, monkeypatch, cases=(CASE_A, CASE_B))
    armed = tmp_path / "armed"

    async def comment_restore(st, caps, staging, pre_sha, post_sha,
                              verdicts, **kw):
        (staging / "src" / "a.ts").write_text(
            "export const a = 1; // PIN_A PIN_B STORED\n")
        _git(staging, "commit", "-qam", "a step after the measurement")
        return _git(staging, "rev-parse", "HEAD"), verdicts, {}
    monkeypatch.setattr(leerie, "_comment_only_restore", comment_restore)

    async def judge(*a, **k):
        if armed.exists():
            _die()
        return None
    monkeypatch.setattr(leerie, "_own_defect_judge", judge)
    armed.write_text("1")
    w.edits = [lambda w: w.write("export const a = 1; // PIN_A STORED\n")]
    assert _forked(w.run) == "killed"
    armed.unlink()
    left = _disk(w.st)["delivery_redrive"]["in_flight"]["verdict"]
    moved_at = _head(w)
    # What the resume finds: the moved commit's entry already on record.
    assert left["base_form_restores"] == [
        {"sha": left["drive_sha"], "fixed": [CASE_A]},
        {"sha": moved_at, "fixed": [CASE_A, CASE_B]}]
    _reload_world(leerie, w, tmp_path)
    assert asyncio.run(leerie._resolve_in_flight_redrive(
        w.dir, w.st, w.caps, {"implementer": "sonnet"},
        {"implementer": "low"}, w.staging))
    g = _group(w)
    assert not g.get("rolled_back"), g.get("rollback_reason")
    assert _head(w) == moved_at
    assert g["base_form_fixed"] == [CASE_A, CASE_B], (
        "the round was decided on the pre-move commit's measurement")
    assert _driven(w)["fixed"] == [CASE_A, CASE_B]
    w.st.release_lock()
