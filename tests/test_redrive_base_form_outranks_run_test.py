"""A base case the task keeps outranks a test the run wrote (DESIGN §8
*Delivery re-drive* rule 4, *A base case the task keeps outranks a test the
run wrote*; #750).

A target repository's run (leerie 0.113.115): the run added a derived key to
an object an existing test pins exactly, rewrote that test's case and added
one of its own asserting the key is stored. The task-contradiction judge
ruled both broken base cases `both_can_hold`. The opus base-form round found
the keep-both design and restored both cases; its only new failures were the
run's two cases, so it "restored 2 and broke 2, not strictly fewer", was
rolled back, and the run shipped `unconverged`. Nothing could ever be
strictly fewer: the run's own test vetoed every fix that keeps the base.

Now each such run-written case goes to the intent resolver with the base
cases restored and every required item; only when every one is `yes` does
the group's implementer change those cases in a same-round follow-up, whose
commit is measured from the start; a `no` hands the case back to keep
(#901). Anything else leaves the old rule.

The re-drive tests drive the real `_run_delivery_redrive` on the base-form
World (`tests/test_base_form_redrive.py`): real git, the real group loop,
licence, follow-up, clean-tree gate, closure and rollback. Stubbed: `claude_p`
(implementer, intent resolver), the base-form measurement (the World's), and
the ratchet's failing-test IDs (`_ratchet_exec` reports the run's case new
while it asserts the stored marker and `src/a.ts` lacks it). The closure
tests run the real `_base_form_closure_breach` over a real git repository.
"""
from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path

from tests.conftest import run_git_cwd_first_stdout as _git
from tests.test_base_form_redrive import CASE_A, PIN, _world

RUN_REL = "src/companion.test.ts"
RUN_CASE = f"{RUN_REL} :: stores the companion"
RUN_SRC = "// asserts STORED\n"
RUN_AGREES = "// derives the companion on read\n"


def _resolver(answer: str) -> dict:
    # Quotes the World's task ("fix it"), so leerie's evidence check holds.
    return {"task_asks": "none", "base_has_it": True,
            "decision": f"{answer}.", "answer": answer, "status": "settled",
            "evidence": [{"source": "task", "quote": "fix it",
                          "locator": "task.md"}]}


def _verdict(status: str = "both_can_hold", **kw) -> dict:
    """A `task_contradiction_verdicts` entry as `_task_contradiction_verdict`
    records it."""
    return {"case": CASE_A, "file": PIN, "status": status, "key": "k0",
            "line": 3, "line_text": "expect(a).toEqual(5)",
            "explanation": "derive the companion when the file is read back",
            "task_quote": "also export the companion",
            "failures": [], **kw}


def _keeping_world(leerie, tmp_path, monkeypatch, *, answer: str = "yes",
                   verdicts: list[dict] | None = None):
    """Base-form World (CASE_A fails in its base form until src/a.ts says
    PINNED) plus a test the run itself wrote, `src/companion.test.ts`, whose
    case fails once src/a.ts no longer says STORED — the #750 shape: the
    round that restores the base case breaks only the run's own case."""
    w = _world(leerie, tmp_path, monkeypatch)
    (w.staging / RUN_REL).write_text(RUN_SRC)
    _git(w.staging, "add", RUN_REL)
    _git(w.staging, "commit", "-qm", "the run's own test")
    w.st.data["existing_behaviour"]["tree_sha"] = asyncio.run(
        leerie._view_tree_sha(w.st, w.staging))
    w.st.data["task_contradiction_verdicts"] = (
        [_verdict()] if verdicts is None else verdicts)
    w.st.save()
    inner = leerie._ratchet_exec

    async def exec_(st, caps, staging, pre_sha, before, after, **kw):
        out = await inner(st, caps, staging, pre_sha, before, after, **kw)
        a = _git(staging, "show", "HEAD:src/a.ts")
        t = _git(staging, "show", f"HEAD:{RUN_REL}")
        if "STORED" in t and "STORED" not in a:
            out.update(new=[RUN_CASE], files={RUN_CASE: RUN_REL},
                       unmeasured=False)
        return out
    monkeypatch.setattr(leerie, "_ratchet_exec", exec_)
    w.resolved: list[dict] = []
    prev = leerie.claude_p

    async def cp(**kw):
        if kw["schema_key"] == "intent_resolver":
            w.resolved.append(kw)
            return _resolver(answer)
        return await prev(**kw)
    monkeypatch.setattr(leerie, "claude_p", cp)
    return w


def _restore(w) -> None:
    w.write("export const a = 1; // PINNED\n")


def _agree(w) -> None:
    (w.staging / RUN_REL).write_text(RUN_AGREES)
    _git(w.staging, "commit", "-qam", "the run's test agrees with the base")


def _group(w, i: int = 0) -> dict:
    return w.st.data["delivery_redrive"]["rounds"][i]["groups"][0]


def test_the_run_test_changes_and_the_round_that_keeps_the_base_is_kept(
        leerie, tmp_path, monkeypatch):
    """#750's shape: the round restores the base case and breaks only the
    run's own case. The resolver is asked (with the base case and the
    judge's joint implementation), says yes, the implementer changes the
    run's case in the same round, and that commit is measured: kept, the
    base case fixed, the run's test changed. On main the round was rolled
    back "restored 1 … broke 1, not strictly fewer"."""
    w = _keeping_world(leerie, tmp_path, monkeypatch)
    w.edits = [_restore, _agree]
    w.run()
    g = _group(w)
    assert g["base_form_fixed"] == [CASE_A]
    assert not g.get("rolled_back"), g.get("rollback_reason")
    assert g["new_failures"] == []
    ch = g["run_test_change"]
    assert (ch["cases"], ch["files"], ch["base_cases"]) == (
        [RUN_CASE], [RUN_REL], [CASE_A])
    assert "void" not in ch and ch["post_sha"] == g["post_sha"]
    # The resolver was asked the base-form question about the run's case.
    [r] = w.resolved
    q = r["user_prompt"]
    assert RUN_CASE in q and CASE_A in q
    assert "derive the companion when the file is read back" in q
    assert "also export the companion" in q
    assert "this run itself wrote earlier" in q
    # The follow-up: the same group's implementer, on its own model, told
    # which case to change and which existing case outranks it.
    assert len(w.calls) == 2 and w.models == ["sonnet", "sonnet"]
    note = w.calls[1]["prompt"]
    assert "SAME-ROUND FOLLOW-UP" in note
    assert RUN_CASE in note and CASE_A in note
    # What ships: the base restored and the run's test changed; the
    # base-form note is fixed, never escalated to opus.
    assert "PINNED" in w.a_text("HEAD")
    assert _git(w.staging, "show", f"HEAD:{RUN_REL}") == RUN_AGREES.rstrip()
    d = w.st.data["delivery_redrive"]["base_form_driven"][f"base-form:{PIN}"]
    assert d["fixed"] == [CASE_A]
    assert [a["outcome"] for a in d["attempts"]] == ["kept"]


def test_a_resolver_no_hands_the_case_back(leerie, tmp_path, monkeypatch):
    """The run's case asserts what the task requires: the licence is to keep
    it (DESIGN §8 *A run-written case the sides keep is handed back, not a
    veto*, #901), so the same worker is handed it in the round. Its
    follow-up changes nothing here: the round is rolled back on the counts
    as before."""
    w = _keeping_world(leerie, tmp_path, monkeypatch, answer="no")
    start = _git(w.staging, "rev-parse", "HEAD")
    w.edits = [_restore, None]
    w.run()
    g = _group(w)
    assert len(w.resolved) == 1
    assert g["rolled_back"]
    assert g["run_test_change"]["kept_cases"] == [RUN_CASE]
    assert g["run_test_change"].get("no_change")
    assert "restored 1 regression(s) of existing tests and broke 1 " \
        "case(s), not strictly fewer" in g["rollback_reason"]
    assert "SAME-ROUND FOLLOW-UP" in w.calls[1]["prompt"]
    assert _git(w.staging, "rev-parse", "HEAD") == start


def test_an_unsettled_task_verdict_asks_nothing(leerie, tmp_path,
                                                monkeypatch):
    """No verified answer that the base case and the task both hold: the
    base case's rank over the run's test is not established, nothing is
    asked, and the old rule stands."""
    w = _keeping_world(leerie, tmp_path, monkeypatch,
                       verdicts=[_verdict("unsettled")])
    w.edits = [_restore, _restore]
    w.run()
    g = _group(w)
    assert w.resolved == []
    assert g["rolled_back"] and "run_test_change" not in g


def test_the_latest_answered_task_verdict_decides(leerie):
    """A failed call is no verdict; a later answer stands for the case."""
    st = type("S", (), {})()
    st.data = {"task_contradiction_verdicts": [
        _verdict("unsettled"), _verdict(error="timeout"), _verdict()]}
    breaks = [{"id": RUN_CASE, "file": RUN_REL, "rev": "r", "form": "run"}]
    newv = {"new": [RUN_CASE]}
    cases, kept, defects = leerie._redrive_judged_run_cases(
        st, newv, [CASE_A], breaks, [])
    assert [c["id"] for c in cases] == [RUN_CASE]
    assert [v["status"] for v in kept] == ["both_can_hold"]
    assert defects == []
    st.data["task_contradiction_verdicts"].append(_verdict("exclusive"))
    assert leerie._redrive_judged_run_cases(
        st, newv, [CASE_A], breaks, []) == ([], [], [])


def test_only_a_break_wholly_of_the_run_s_cases_is_licensed(leerie):
    st = type("S", (), {})()
    st.data = {"task_contradiction_verdicts": [_verdict()]}
    run = {"id": RUN_CASE, "file": RUN_REL, "rev": "r", "form": "run"}
    other = "src/b.test.ts :: an existing test"
    base_break = {"id": other, "file": "src/b.test.ts"}
    f = leerie._redrive_judged_run_cases
    # Another existing test newly failing: not the run's test, no licence.
    assert f(st, {"new": [RUN_CASE, other]}, [CASE_A],
             [run, base_break], []) == ([], [], [])
    # A base-form change left, held-out material committed, nothing
    # restored, or no new failure at all: no licence.
    assert f(st, {"new": [RUN_CASE], "base_form_changed": [other]},
             [CASE_A], [run], []) == ([], [], [])
    assert f(st, {"new": [RUN_CASE]}, [CASE_A], [run],
             ["src/held.test.ts"]) == ([], [], [])
    assert f(st, {"new": [RUN_CASE]}, [], [run], []) == ([], [], [])
    assert f(st, {"new": []}, [CASE_A], [run], []) == ([], [], [])
    # A restored case with no verdict at all: no licence.
    assert f(st, {"new": [RUN_CASE]}, [CASE_A, "src/a.test.ts :: other"],
             [run], []) == ([], [], [])
    # Past the judge's bound: no licence.
    many = [{"id": f"{RUN_REL} :: c{i}", "file": RUN_REL, "rev": "r",
             "form": "run"} for i in range(leerie._REDRIVE_CONTEST_TESTS_MAX
                                             + 1)]
    assert f(st, {"new": [c["id"] for c in many]}, [CASE_A], many,
             []) == ([], [], [])


def test_a_follow_up_that_leaves_the_run_case_red_rolls_back(
        leerie, tmp_path, monkeypatch):
    """Licensed, but the follow-up changes nothing: still a new failure, the
    round rolls back as before, and the next attempt is told the run's case
    contradicts the existing case and must change — never to keep it."""
    w = _keeping_world(leerie, tmp_path, monkeypatch)
    w.edits = [_restore, None, _restore, _agree]
    w.run()
    g = _group(w)
    assert g["rolled_back"] and g["run_test_change"].get("no_change")
    assert "not strictly fewer" in g["rollback_reason"]
    [n] = [n for n in w.st.data["delivery_redrive"]["pending_controls"]
           if n["key"] == RUN_CASE]
    assert "contradicts these existing test cases" in n["detail"]
    assert CASE_A in n["detail"]
    assert "Keep it passing" not in n["detail"]
    # The opus base-form attempt is handed that note, breaks the run's case
    # again, changes it in its own follow-up (the licence reused, not asked
    # again), and is kept.
    assert w.models == ["sonnet", "sonnet", "opus", "opus"]
    assert "contradicts these existing test cases" in w.calls[2]["prompt"]
    g2 = _group(w, 1)
    assert not g2.get("rolled_back"), g2.get("rollback_reason")
    assert g2["run_test_change"]["base_cases"] == [CASE_A]
    assert len(w.resolved) == 1
    assert _git(w.staging, "show", f"HEAD:{RUN_REL}") == RUN_AGREES.rstrip()


def test_a_follow_up_touching_another_test_file_is_void(
        leerie, tmp_path, monkeypatch):
    w = _keeping_world(leerie, tmp_path, monkeypatch)

    def stray(w):
        (w.staging / "src" / "other.test.ts").write_text("// stray\n")
        _git(w.staging, "add", "src/other.test.ts")
        _git(w.staging, "commit", "-qm", "stray")
    w.edits = [_restore, stray]
    w.run()
    g = _group(w)
    assert "src/other.test.ts" in g["run_test_change"]["void"]
    assert g["rolled_back"]


# --- the follow-up's licence holds against the base-form closure rule ------

BASE_TEST = ("import { a, b } from './a';\n"
             "it('pins a', () => { expect(a).toEqual(5); });\n")
RUN_FORM = ("import {\n  a,\n  b,\n  c,\n} from './a';\n"
            "it('pins a', () => { expect(a).toEqual(5); });\n"
            "it('stores c', () => { expect(c).toBe(STORED); });\n"
            "it('derives c', () => { expect(c).toBe(1); });\n")


def _closure_repo(tmp_path: Path) -> tuple[Path, str, str]:
    """A repository whose base has `src/a.test.ts`, and a run commit that
    reformatted its import (a base line gone) and added its own cases —
    the #750 file shape."""
    r = tmp_path / "repo"
    (r / "src").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(r)], check=True)
    for k, v in (("user.email", "t@t"), ("user.name", "t")):
        _git(r, "config", k, v)
    (r / PIN).write_text(BASE_TEST)
    (r / "src" / "a.ts").write_text("export const a = 5;\n")
    _git(r, "add", "-A")
    _git(r, "commit", "-qm", "base")
    base = _git(r, "rev-parse", "HEAD")
    (r / PIN).write_text(RUN_FORM)
    _git(r, "commit", "-qam", "the run")
    return r, base, _git(r, "rev-parse", "HEAD")


def _follow(r: Path, text: str) -> str:
    (r / PIN).write_text(text)
    _git(r, "commit", "-qam", "follow-up")
    return _git(r, "rev-parse", "HEAD")


def test_a_licensed_follow_up_keeps_the_base_lines_and_may_write_its_own(
        leerie, tmp_path):
    """The follow-up changes the run's own case: here it puts the base's
    import back and writes one line of its own for the run's still-passing
    case (`c`). Kept under the follow-up's licence; any other round may only
    put base lines back or remove the run's, so without it — or under
    another licence — the line of its own is a breach."""
    r, base, pre = _closure_repo(tmp_path)
    post = _follow(r, BASE_TEST.split("\n", 1)[0] + "\n"
                   "import { c } from './a';\n"
                   + BASE_TEST.split("\n", 1)[1]
                   + "it('derives c', () => { expect(c).toBe(1); });\n")
    f = leerie._base_form_closure_breach
    assert f(r, base, pre, post, [PIN], licensed=[PIN],
             followed=[PIN]) == []
    [why] = f(r, base, pre, post, [PIN])
    assert why.startswith(PIN) and "neither the base" in why
    # Another licence (a located note's lines, a layout change) is not the
    # follow-up's: the base-form case file keeps the full rule.
    [why] = f(r, base, pre, post, [PIN], licensed=[PIN])
    assert why.startswith(PIN) and "neither the base" in why


def test_a_licensed_follow_up_must_still_keep_the_base_lines_it_found(
        leerie, tmp_path):
    """The licence is to write the run's own lines, never to change the
    base's test: a base line the follow-up's start had must still be there,
    in the base's order. A base line already gone at its start (a case the
    task changes, #751) is not its to keep."""
    r, base, pre = _closure_repo(tmp_path)
    # The base case's assertion changed: the base's test is not whole.
    post = _follow(r, BASE_TEST.replace("toEqual(5)", "toEqual(6)"))
    [why] = leerie._base_form_closure_breach(r, base, pre, post, [PIN],
                                             licensed=[PIN], followed=[PIN])
    assert why.startswith(PIN)
    kept = leerie._base_form_case_file_kept
    # Lines of its own: allowed only with `own_lines`.
    assert kept(BASE_TEST, BASE_TEST, BASE_TEST + "x\n",
                own_lines=True) is True
    assert kept(BASE_TEST, BASE_TEST, BASE_TEST + "x\n") is False
    # A base line its start had, gone: never allowed.
    assert kept(BASE_TEST, BASE_TEST, RUN_FORM, own_lines=True) is False
    # A base line already gone at its start (the reformatted import) is
    # not required back.
    assert kept(BASE_TEST, RUN_FORM, RUN_FORM + "x\n",
                own_lines=True) is True
    assert kept(BASE_TEST, BASE_TEST, None, own_lines=True) is False


def test_the_run_s_rewrite_of_a_base_case_is_named_as_such(leerie):
    """#750's first run-written case had the base case's own id: the run's
    rewrite of it. The question and the note say so, and that the base's
    form goes back; a case of the run's own is not called a rewrite."""
    rewrite = {"id": CASE_A, "file": PIN, "rev": "r", "form": "run"}
    own = {"id": RUN_CASE, "file": RUN_REL, "rev": "r", "form": "run"}
    q = leerie._redrive_judged_run_question(rewrite, [_verdict()],
                                             items=["x"])
    assert "the run's own rewrite of the existing case of that name" in q
    assert "derive the companion when the file is read back" in q
    assert "also export the companion" in q
    assert "every required item" not in q
    assert '(0) "x"' in q
    assert "rewrite" not in leerie._redrive_judged_run_question(
        own, [_verdict()])
    lic = {"base_cases": [CASE_A], "file": PIN}
    note = leerie._redrive_judged_run_note(
        [(CASE_A, lic), (RUN_CASE, {**lic, "file": RUN_REL})],
        {CASE_A: PIN, RUN_CASE: RUN_REL})
    [rw] = [ln for ln in note.splitlines()
            if ln.startswith(f"  - `{CASE_A}` in")]
    assert "put the base's form back" in rw
    [ow] = [ln for ln in note.splitlines() if RUN_CASE in ln]
    assert "rewrite" not in ow
