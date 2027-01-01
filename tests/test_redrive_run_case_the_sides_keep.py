"""A run-written case the sides keep is handed back, not a veto (DESIGN §8
*Delivery re-drive* rule 4, *A run-written case the sides keep is handed
back, not a veto*; #901).

A target repository's run (leerie 0.113.168): a group handed a solution
defect fixed it at its root by passing one more prop to a shared component.
A case the run itself wrote asserted, by an exact match on the mocked
component's whole props object, that the right form renders with its
placement; it failed on the fix. The intent resolver answered `no` — the
case asserts what the task requires and the fix keeps it; "at most, an
exact-props match in the test would need the new flag added". leerie read
only `yes`: the round was rolled back with its worker never told, every
later round met the same case, and the defect shipped unfixed.

Now a `no` licenses the same-round follow-up too, of the other kind: the
group's implementer keeps what the case asserts, changing the code or the
case's form only, and each kept case must be reported passed on the
commit the group ends on, asserting what it did (`_redrive_kept_case_read`,
`tests/test_redrive_kept_case_asserts.py`), or the group is rolled back.

The re-drive tests drive the real `_run_delivery_redrive` on the #753 and
#750 Worlds (`tests/test_redrive_solution_defect_outranks_run_test.py`,
`tests/test_redrive_base_form_outranks_run_test.py`): real git, the real
group loop, licence, follow-up, clean-tree gate, added-test rule and
rollback. Stubbed: `claude_p` (implementer, intent resolver), the ratchet's
failing-test IDs, and — in those TypeScript Worlds, which have no runner —
the kept-case read, whose real form is driven on a real confined pytest run
in `tests/test_redrive_kept_case_asserts.py`.
"""
from __future__ import annotations

import asyncio

from tests.conftest import run_git_cwd_first_stdout as _git
from tests import test_redrive_base_form_outranks_run_test as bf
from tests import test_redrive_solution_defect_outranks_run_test as sd

# The run's case in the form the fix keeps: the same case, still asserting
# the behaviour, its exact-argument form accepting the fix's new argument.
FORM_KEPT = "// asserts the same behaviour, accepting the new prop\n"
# A follow-up that "passes" by dropping the case.
DROPPED = "// (case removed)\n"


def _kept_cases_stub(leerie, monkeypatch, rel: str) -> list[dict]:
    """The kept-case read on the World's TypeScript tree: a case is reported
    passed, asserting what it did, unless the follow-up dropped it."""
    seen: list[dict] = []

    async def kept(st, caps, staging, pre_sha, head, cases, **kw):
        seen.append(dict(cases))
        t = _git(staging, "show", f"{head}:{rel}")
        lost = sorted(cases) if "removed" in t else []
        return {"void": bool(lost), "changed": [], "lost": lost}
    monkeypatch.setattr(leerie, "_redrive_kept_case_read", kept)
    return seen


def _rewrite(rel: str, text: str):
    def edit(w) -> None:
        (w.staging / rel).write_text(text)
        _git(w.staging, "commit", "-qam", "the run's case, its form")
    return edit


# --- a solution defect's fix (#753's side) -----------------------------------

def test_a_no_hands_the_case_back_and_the_defect_fix_is_kept(
        leerie, tmp_path, monkeypatch):
    """#901's shape: the defect's fix breaks the run's case, the resolver
    says `no` (the case asserts what the task requires and the fix keeps
    it). The same worker is handed the case to keep, changes its form, and
    the round is kept with the fix. On main the round was rolled back "1
    test(s) newly fail" and the worker never saw the case."""
    w = sd._defect_world(leerie, tmp_path, monkeypatch, answer="no")
    seen = _kept_cases_stub(leerie, monkeypatch, sd.RUN_REL)
    w.edits = [sd._fix, _rewrite(sd.RUN_REL, FORM_KEPT)]
    w.run()
    g = sd._group(w)
    assert not g.get("rolled_back"), g.get("rollback_reason")
    assert g["new_failures"] == []
    ch = g["run_test_change"]
    assert ch["cases"] == [sd.RUN_CASE] and ch["files"] == [sd.RUN_REL]
    assert ch["kept_cases"] == {sd.RUN_CASE: sd.RUN_REL}
    assert ch["defects"] == [w.key]
    assert "void" not in ch and ch["post_sha"] == g["post_sha"]
    assert "kept_case_breach" not in g
    # The kept case was read on the commit the group ends on, by its file,
    # to be reported passed.
    assert seen == [{sd.RUN_CASE: (sd.RUN_REL, True)}]
    # The follow-up went to the same group's implementer, told to keep
    # what the case asserts, never to change it to agree with the fix.
    assert len(w.resolved) == 1 and len(w.calls) == 2
    note = w.calls[1]["prompt"]
    assert "SAME-ROUND FOLLOW-UP" in note
    assert sd.RUN_CASE in note and sd.DEFECT["concrete_case"] in note
    assert "assert what the task requires" in note
    assert "with the behaviour it asserts unchanged" in note
    assert "never delete, skip or loosen it" in note
    assert "so these of the run's cases are what must change" not in note
    assert "Change each of them to assert what the defects' fix" not in note
    # What ships: the defect's fix and the run's case in its kept form.
    assert "FIXED" in w.a_text("HEAD")
    assert _git(w.staging, "show",
                f"HEAD:{sd.RUN_REL}") == FORM_KEPT.rstrip()
    assert w.st.data["delivery_redrive"]["defects_driven"] == [w.key]


def test_a_follow_up_that_drops_the_kept_case_is_void(
        leerie, tmp_path, monkeypatch):
    """The ratchet sees no failure once the case is gone; the kept-case
    read does, and the round is rolled back on it."""
    w = sd._defect_world(leerie, tmp_path, monkeypatch, answer="no")
    _kept_cases_stub(leerie, monkeypatch, sd.RUN_REL)
    start = _git(w.staging, "rev-parse", "HEAD")
    w.edits = [sd._fix, _rewrite(sd.RUN_REL, DROPPED)]
    w.run()
    g = sd._group(w)
    assert g["rolled_back"]
    assert g["kept_case_breach"] == {"void": True, "changed": [],
                                     "lost": [sd.RUN_CASE]}
    assert (f"{sd.RUN_CASE} (not reported as kept on its commit)"
            in g["rollback_reason"])
    assert _git(w.staging, "rev-parse", "HEAD") == start
    assert "FIXED" not in w.a_text("HEAD")
    assert _git(w.staging, "show", f"HEAD:{sd.RUN_REL}") == \
        sd.RUN_OLD.rstrip()


def test_a_follow_up_that_leaves_the_kept_case_red_rolls_back(
        leerie, tmp_path, monkeypatch):
    """The follow-up changes nothing: still a new failure, rolled back, and
    the next attempt is told to keep what the run's case asserts while the
    defect's fix holds — never to rewrite it toward the fix."""
    w = sd._defect_world(leerie, tmp_path, monkeypatch, answer="no")
    _kept_cases_stub(leerie, monkeypatch, sd.RUN_REL)
    w.edits = [sd._fix, None]
    w.run()
    g = sd._group(w)
    assert g["rolled_back"] and g["run_test_change"].get("no_change")
    assert g["rollback_reason"] == f"1 test(s) newly fail: {sd.RUN_CASE}"
    [n] = [n for n in w.st.data["delivery_redrive"]["pending_controls"]
           if n["key"] == sd.RUN_CASE]
    d = n["detail"]
    assert "this run itself wrote earlier" in d
    assert "it asserts what the task requires" in d
    assert w.key in d and ": no)" in d
    assert "Keep the behaviour it asserts" in d
    assert "do not restore the defective behaviour" in d
    assert "Change this test case to agree with" not in d
    assert "Keep it passing" not in d


# --- a restored base case (#750's side) --------------------------------------

def test_a_no_against_a_restored_base_case_is_handed_back_too(
        leerie, tmp_path, monkeypatch):
    """The round restores the base case and breaks only the run's case; the
    resolver's `no` keeps both. The follow-up keeps the run's case in a new
    form and the round is kept with the base restored. On main it was
    rolled back "restored 1 … broke 1, not strictly fewer"."""
    w = bf._keeping_world(leerie, tmp_path, monkeypatch, answer="no")
    seen = _kept_cases_stub(leerie, monkeypatch, bf.RUN_REL)
    w.edits = [bf._restore, _rewrite(bf.RUN_REL, FORM_KEPT)]
    w.run()
    g = bf._group(w)
    assert not g.get("rolled_back"), g.get("rollback_reason")
    assert g["base_form_fixed"] == [bf.CASE_A]
    ch = g["run_test_change"]
    assert (ch["cases"], ch["base_cases"], ch["kept_cases"]) == (
        [bf.RUN_CASE], [bf.CASE_A], {bf.RUN_CASE: bf.RUN_REL})
    assert seen == [{bf.RUN_CASE: (bf.RUN_REL, True)}]
    note = w.calls[1]["prompt"]
    assert bf.CASE_A in note and bf.RUN_CASE in note
    assert "with the behaviour it asserts unchanged" in note
    assert "PINNED" in w.a_text("HEAD")


# --- the note for a licence of both kinds ------------------------------------

def test_the_note_splits_cases_to_change_from_cases_to_keep(leerie):
    defect = {**sd.DEFECT, "key": "k1"}
    lic = {"file": sd.RUN_REL, "defects": ["k1"], "base_cases": [],
           "intent_qid": "q"}
    change, keep = f"{sd.RUN_REL} :: c1", f"{sd.RUN_REL} :: c2"
    note = leerie._redrive_judged_run_note(
        [(change, {**lic, "intent_decision": "yes"}),
         (keep, {**lic, "intent_decision": "no"})],
        {change: sd.RUN_REL, keep: sd.RUN_REL}, [defect])
    rows = [ln for ln in note.splitlines() if ln.startswith("  - `")]
    assert rows == [f"  - `{change}` in `{sd.RUN_REL}`",
                    f"  - `{keep}` in `{sd.RUN_REL}` (to keep: intent "
                    "question q: no)"]
    must = note.split("so these of the run's cases are what must change: "
                      )[1].split(". ")[0]
    kept = note.split("so both must hold: ")[1].split(". ")[0]
    assert (must, kept) == (f"`{change}`", f"`{keep}`")
    assert "Change each of them to assert what the defects' fix" in note
    # A licence that is all `yes` keeps today's note: nothing to keep.
    only = leerie._redrive_judged_run_note(
        [(change, {**lic, "intent_decision": "yes"})], {change: sd.RUN_REL},
        [defect])
    assert "These test cases this run wrote assert" not in only
    assert "so the run's cases are what must change." in only


# --- a kept-case read with no verdict ---------------------------------------

def test_an_unmeasured_kept_case_records_why(leerie, tmp_path, monkeypatch):
    """A kept-case read with no verdict is no failure: the change is
    unproven and not kept, and its typed reason and budget are on record."""
    w = sd._defect_world(leerie, tmp_path, monkeypatch, answer="no")

    async def timed_out(st, caps, staging, pre_sha, head, cases, **kw):
        return {"void": True, "changed": [], "lost": [],
                "unmeasured": {"reason": "timed_out", "budget_sec": 900.0}}
    monkeypatch.setattr(leerie, "_redrive_kept_case_read", timed_out)
    w.edits = [sd._fix, _rewrite(sd.RUN_REL, FORM_KEPT)]
    w.run()
    g = sd._group(w)
    assert g["kept_case_breach"]["unmeasured"] == {"reason": "timed_out",
                                                   "budget_sec": 900.0}
    assert g["rolled_back"]
    assert ("the check that it kept what a test case this run wrote and the "
            "task keeps asserts gave no verdict (timed_out)"
            in g["rollback_reason"])


def test_an_open_answer_licenses_nothing(leerie, monkeypatch):
    """A question still open after asking (a terminal answer neither yes
    nor no) licenses neither kind: today's rule stands."""
    st = type("S", (), {})()
    st.data = {"required_items": []}

    async def unresolved(*a, **k):
        return None
    monkeypatch.setattr(leerie, "_run_repo", lambda st: "/r")
    monkeypatch.setattr(leerie, "_git_blob_text", lambda *a: "text")
    monkeypatch.setattr(leerie, "resolve_intent_conflict", unresolved)
    monkeypatch.setattr(leerie, "_stop_for_intent_questions", lambda st: None)
    monkeypatch.setattr(leerie, "_intent_decision", lambda st, qid: None)
    case = {"id": sd.RUN_CASE, "file": sd.RUN_REL, "rev": "r", "form": "run"}
    assert asyncio.run(leerie._redrive_judged_run_licence(
        st, {}, {}, {}, [case], [], [{**sd.DEFECT, "key": "k1"}])) == {}
    # Answered `no`, the same case is licensed — to keep.
    monkeypatch.setattr(leerie, "_intent_decision", lambda st, qid: "no")
    got = asyncio.run(leerie._redrive_judged_run_licence(
        st, {}, {}, {}, [case], [], [{**sd.DEFECT, "key": "k1"}]))
    assert got[sd.RUN_CASE]["intent_decision"] == "no"
    assert got[sd.RUN_CASE]["defects"] == ["k1"]
