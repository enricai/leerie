"""A decision on a finding binds every later round that reads the same code
(DESIGN §9 *A decision on a finding binds every later round that reads the
same code*; #1164).

#1164: three first-review findings on a required item were set aside as
`incorrect` and settled `no` (three resolver draws: the code that ships does
not have the defect). Every shipping-tree re-decision after that was shown
them again; five rounds set them aside again and the settled verdict was
reused, but the sixth, on byte-identical code, left them out of `set_aside`,
and the silence rule (#968) made three open defects of code the run had
already decided was fine. The rule: a finding a settled decision answers
`no` on the code a round reads is not shown to that round at all; a change
to that code reopens it; a `yes` stays shown.

Real path: `_run_pr_review`, `_run_final_conformance`, the delivery
re-drive, `_redecide_final_defects` with `_set_aside_findings`,
`_adjudicate_set_asides`, `_settle_intent_question` and
`_unanswered_findings`. Real git, State and run repository; only `claude_p`
is stubbed (tests/test_defect_standing_from_shipped_tree.py's harness). The
first review's EMPTY finding is put on required item 0 where the review
records it (`item_id_norm`/`item_known`), since the harness's review reads
before the run's required items exist.
"""
from __future__ import annotations

from tests.test_defect_standing_from_shipped_tree import (
    EMPTY, _commit, _restamp)
from tests.test_run_final_conformance import _clean_result
from tests.test_standing_defect_incorrect_adjudicated import (
    BESIDE, _redecide, _resolver_calls, _world)


def _on_item(leerie, w) -> str:
    """The first review's EMPTY finding, on required item 0: its id."""
    rec = w.st.data["pr_review"]
    [k] = [k for k, f in enumerate(rec["findings"])
           if f["quote"] == EMPTY["quote"]]
    rec["findings"][k].update(item_id="0", item_id_norm="0",
                              item_known=True,
                              item_span_quote="an empty list")
    # No item verdict of the tree that ships, as in #1164: the first
    # review's findings are not item-scoped, and their item is not vetoed.
    for key in ("unmet_final", "unmet_after", "unmet_before"):
        w.st.data["delivery_gate"].pop(key, None)
    w.st.save()
    return f"pr-{k}"


def _aside(fid: str, reason: str = "incorrect"):
    def r(cwd, prompt):
        assert fid in prompt
        return _clean_result(set_aside=[
            {"finding_id": fid, "reason_kind": reason, "quote": BESIDE}])
    return r


def _then_silent(prompts: list[str]):
    def r(cwd, prompt):
        prompts.append(prompt)
        return _clean_result()
    return r


def _decided(leerie, w, wk, m, e, *, resolve: str, reason: str = "incorrect"
             ) -> tuple[str, dict]:
    """Re-decision 1 sets the first review's EMPTY finding aside, and the
    resolver decides it `resolve`."""
    fid = _on_item(leerie, w)
    wk.rejudge = _aside(fid, reason)
    wk.resolve = resolve
    return fid, _redecide(leerie, w, m, e)


def _kinds(rec: dict) -> list[str]:
    return sorted(r["kind"] for r in rec["residual_defects"])


def test_1164_a_settled_no_binds_a_silent_round_on_the_same_code(
        leerie, tmp_path, monkeypatch):
    """#1164 itself: a later commit leaves the finding's code as it was; the
    next re-decision's round says nothing about the finding. It is not shown
    to that round, nothing is asked again, and the residual defects are the
    standing ones — on main the silence made a `finding_unanswered` row."""
    w, wk, m, e, standing = _world(leerie, tmp_path, monkeypatch)
    fid, rec1 = _decided(leerie, w, wk, m, e, resolve="no")
    assert rec1["residual_defects"] == [
        leerie._residual_defect_row(standing)]
    asked = len(_resolver_calls(wk))
    assert asked == 3
    _commit(w, "src/c.ts", "export const c = 1;\n", "later: unrelated")
    _restamp(w)
    wk.reviews.append([])
    prompts: list[str] = []
    wk.rejudge = _then_silent(prompts)
    rec2 = _redecide(leerie, w, m, e)
    assert rec2["sha"] != rec1["sha"]
    [prompt] = prompts
    assert fid not in prompt
    assert len(_resolver_calls(wk)) == asked
    assert rec2["residual_defects"] == [
        leerie._residual_defect_row(standing)]
    assert leerie.FINDING_UNANSWERED_KIND not in _kinds(rec2)


def test_a_change_to_the_code_it_is_about_reopens_it(
        leerie, tmp_path, monkeypatch):
    """The control: the next commit changes the finding's own line, its quote
    still there. The decision was about the old code, so the finding is
    shown again, the round's silence is asked again of the new code (#1381),
    and the code still having it makes it a row (#968 holds for it)."""
    w, wk, m, e, standing = _world(leerie, tmp_path, monkeypatch)
    fid, _ = _decided(leerie, w, wk, m, e, resolve="no")
    asked = len(_resolver_calls(wk))
    text = (w.staging / "src/b.ts").read_text()
    _commit(w, "src/b.ts",
            text.replace(EMPTY["quote"], EMPTY["quote"] + " // touched"),
            "later: EMPTY's line edited")
    _restamp(w)
    wk.reviews.append([])
    prompts: list[str] = []
    wk.rejudge = _then_silent(prompts)
    wk.resolve = "yes"
    rec2 = _redecide(leerie, w, m, e)
    [prompt] = prompts
    assert fid in prompt
    assert len(_resolver_calls(wk)) == asked + 3
    assert leerie.FINDING_UNANSWERED_KIND in _kinds(rec2)


def test_1381_a_silence_decided_no_binds_the_next_silent_round(
        leerie, tmp_path, monkeypatch):
    """#1381: the round never answers the finding; its silence is asked of
    the code that ships and decided `no`, so no row. A later commit leaves
    that code as it was and the next round is silent again: the decision on
    the silence binds it as any decision does (#1164) — the finding is not
    shown, nothing is asked again, and no row comes back (on main each
    silent round made a `finding_unanswered` row, re-decision after
    re-decision)."""
    w, wk, m, e, standing = _world(leerie, tmp_path, monkeypatch)
    fid = _on_item(leerie, w)
    first: list[str] = []
    wk.rejudge = _then_silent(first)
    wk.resolve = "no"
    rec1 = _redecide(leerie, w, m, e)
    assert fid in first[0]
    assert rec1["residual_defects"] == [
        leerie._residual_defect_row(standing)]
    asked = len(_resolver_calls(wk))
    assert asked == 3
    _commit(w, "src/c.ts", "export const c = 1;\n", "later: unrelated")
    _restamp(w)
    wk.reviews.append([])
    prompts: list[str] = []
    wk.rejudge = _then_silent(prompts)
    wk.resolve = "yes"
    rec2 = _redecide(leerie, w, m, e)
    assert rec2["sha"] != rec1["sha"]
    [prompt] = prompts
    assert fid not in prompt
    assert len(_resolver_calls(wk)) == asked
    assert rec2["residual_defects"] == [
        leerie._residual_defect_row(standing)]


def test_a_settled_yes_is_still_shown(leerie, tmp_path, monkeypatch):
    """A `yes` (the code still has it) is no decision to hide: the finding is
    shown again on the same code, and a silent round leaves it a row."""
    w, wk, m, e, _ = _world(leerie, tmp_path, monkeypatch)
    fid, rec1 = _decided(leerie, w, wk, m, e, resolve="yes")
    assert "set_aside_refused" in _kinds(rec1)
    _commit(w, "src/c.ts", "export const c = 1;\n", "later: unrelated")
    _restamp(w)
    wk.reviews.append([])
    prompts: list[str] = []
    wk.rejudge = _then_silent(prompts)
    rec2 = _redecide(leerie, w, m, e)
    [prompt] = prompts
    assert fid in prompt
    assert leerie.FINDING_UNANSWERED_KIND in _kinds(rec2)


def test_a_settled_scope_no_binds_too(leerie, tmp_path, monkeypatch):
    """A set-aside about scope (`larger_change`) decided `no` — the task does
    not require it — is of the task, not of any code: the next round on a
    moved tree is not shown the finding and its silence makes no row."""
    w, wk, m, e, standing = _world(leerie, tmp_path, monkeypatch)
    fid, rec1 = _decided(leerie, w, wk, m, e, resolve="no",
                         reason="larger_change")
    assert rec1["residual_defects"] == [
        leerie._residual_defect_row(standing)]
    _commit(w, "src/c.ts", "export const c = 1;\n", "later: unrelated")
    _restamp(w)
    wk.reviews.append([])
    prompts: list[str] = []
    wk.rejudge = _then_silent(prompts)
    rec2 = _redecide(leerie, w, m, e)
    [prompt] = prompts
    assert fid not in prompt
    assert rec2["residual_defects"] == [
        leerie._residual_defect_row(standing)]


def test_finding_decided_reads_the_code_the_round_reads(leerie):
    """`_finding_decided` on state alone: the `no` binds the finding on the
    code its question was asked of, read through `content_of`; other code,
    another finding, a `yes`, or no file to read decide nothing."""
    f = {"finding_id": "pr-1", "kind": "bug", "item": 0,
         "where": "src/b.ts:2-2", "file": "src/b.ts", "line": 2,
         "line_end": 2, "quote": "export const e = 0;",
         "text": "an empty list crashes"}
    old = "export const b = 2;\nexport const e = 0;\n"
    about = leerie._code_about(f, "src/b.ts", old)
    assert about.startswith("code:")
    st = type("S", (), {})()
    st.data = {"intent_questions": {
        "q-no": {"source": "set_aside",
                 "context": {"finding": dict(f), "reason_kind": "incorrect",
                             "about": about},
                 "verdict": None}},
        "answers": {"q-no": "no"}}

    def reads(text):
        return lambda p: text if p == "src/b.ts" else None
    assert leerie._finding_decided(st, f, reads(old)) == "q-no"
    # An edit elsewhere in the file leaves the code it names as it was.
    assert leerie._finding_decided(
        st, f, reads("// header\n" + old)) == "q-no"
    assert leerie._finding_decided(
        st, f, reads(old.replace("= 0;", "= 0; "))) is None
    assert leerie._finding_decided(st, f, reads(None)) is None
    assert leerie._finding_decided(
        st, {**f, "text": "another finding"}, reads(old)) is None
    st.data["answers"]["q-no"] = "yes"
    assert leerie._finding_decided(st, f, reads(old)) is None


def test_a_decision_binds_only_the_repository_it_was_asked_in(
        leerie, monkeypatch):
    """At several repositories each pass asks its own question, recorded
    with its repository (`context.repo`): a `no` one repository's pass
    settled hides the finding there, never from another repository's pass
    shown a finding of the same content."""
    f = {"finding_id": "unmet-contract", "kind": "unmet_defect_contract",
         "item": "contract", "where": "the defect contract", "file": "",
         "quote": "", "text": "late results still drop"}
    st = type("S", (), {})()
    st.data = {"intent_questions": {
        "intent-finding-a-unmet-contract": {
            "source": "set_aside",
            "context": {"finding": dict(f), "reason_kind": "larger_change",
                        "repo": "a"},
            "verdict": None}},
        "answers": {"intent-finding-a-unmet-contract": "no"}}
    monkeypatch.setenv("LEERIE_REPO_ALIASES", "a,b")
    with leerie._bound_repo("a"):
        assert (leerie._finding_decided(st, f, lambda p: None)
                == "intent-finding-a-unmet-contract")
    with leerie._bound_repo("b"):
        assert leerie._finding_decided(st, f, lambda p: None) is None
