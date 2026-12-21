"""A claim that the code does not have a defect is of the code the finding
names, never of the file it lives in; it is decided by a strict majority of
resolver draws, never one; and a finding carried as a residual row keeps one
identity whichever path carries it (DESIGN §9; #1032).

#1032: a verified review finding was set aside as `incorrect` on three
shipping-tree re-decisions whose shipped commits held the function it is
about byte-identical. Its verdict was keyed to the SHA-256 of the whole
file, which re-drive rounds kept editing ~2,000 lines away, so each
re-decision asked one fresh resolver draw. The first said the code still has
the defect; the second, on the same code, that it does not, and a real
defect left the residual set (mode 1). The third re-decision's round left it
unanswered and it came back as `finding_unanswered`, a new re-drive key.

Real path: `_run_pr_review`, `_run_final_conformance`, the delivery re-drive,
`_redecide_final_defects` with `_adjudicate_set_asides`,
`_settle_intent_question` (real checkout and quote verification) and
`_settled_set_aside_question`. Real git, State and run repository; only
`claude_p` is stubbed (tests/test_defect_standing_from_shipped_tree.py's
harness).
"""
from __future__ import annotations

import types

import pytest

from tests.conftest import HAS_TREESITTER
from tests.test_defect_standing_from_shipped_tree import (
    _FIXER_CLAIM, _commit, _restamp, resolver_reply)
from tests.test_run_final_conformance import _clean_result
from tests.test_standing_defect_incorrect_adjudicated import (
    BESIDE, SHIPPED, _redecide, _world)

needs_parser = pytest.mark.skipif(
    not HAS_TREESITTER, reason="no working tree-sitter parser")

FAR = "\n".join(f"export const pad{i} = {i};" for i in range(40))


def _aside(cwd, prompt):
    """The re-decision's round sets the shipped review's finding (`prs-0`,
    on EMPTY's line) aside as `incorrect`."""
    return _clean_result(set_aside=[
        {"finding_id": "prs-0", "reason_kind": "incorrect",
         "quote": BESIDE}])


def _draws(leerie, monkeypatch, answers: list[str | None]) -> list[dict]:
    """The resolver answers `answers` in turn (None: a draw that settles
    nothing); every other worker is the harness's. Returns the resolver
    calls."""
    seen: list[dict] = []
    inner = leerie.claude_p

    async def fake(**kw):
        # The re-drive fixer's own claim about LATE (#1088) is the harness's
        # to answer; these draws are the set-aside's.
        if (kw.get("schema_key") != "intent_resolver"
                or _FIXER_CLAIM in kw["user_prompt"]):
            return await inner(**kw)
        seen.append({"sid": kw.get("sid")})
        task = kw["user_prompt"].split("THE TASK (verbatim):", 1)[1]
        return resolver_reply(answers.pop(0), task.strip())
    monkeypatch.setattr(leerie, "claude_p", fake)
    return seen


def _qid(seen: list[dict]) -> str:
    [qid] = {s["sid"].removeprefix("intent-resolver-").rsplit("-s", 1)[0]
             for s in seen}
    return qid


def test_an_edit_elsewhere_in_the_file_never_reasks_a_settled_claim(
        leerie, tmp_path, monkeypatch):
    """#1032 itself: a re-decision settles the `incorrect` claim (the code
    still has the defect: `yes`); a later commit edits the same file far
    from the finding's line. The next re-decision reads the same `about`,
    reuses the settled decision without asking, and the refused set-aside
    stays a residual defect under the same key. On main the file's blob
    changed, the resolver was asked again, and its `no` dropped it."""
    w, wk, m, e, _ = _world(leerie, tmp_path, monkeypatch,
                            shipped_review=[dict(SHIPPED)])
    wk.rejudge = _aside
    seen = _draws(leerie, monkeypatch, ["yes", "yes", "yes"])
    rec1 = _redecide(leerie, w, m, e)
    qid = _qid(seen)
    assert len(seen) == leerie.INTENT_CODE_CLAIM_SAMPLES == 3
    assert leerie._intent_decision(w.st, qid) == "yes"
    about1 = w.st.data["intent_questions"][qid]["context"]["about"]
    assert about1.startswith("code:")
    [row1] = [r for r in rec1["residual_defects"]
              if r["kind"] == "set_aside_refused"]

    text = (w.staging / "src/b.ts").read_text()
    _commit(w, "src/b.ts", text + FAR + "\n", "redrive: an unrelated guard")
    _restamp(w)
    ship2 = leerie._shipping_commit(w.st)
    finding = w.st.data["intent_questions"][qid]["context"]["finding"]
    entry = {"reason_kind": "incorrect"}
    assert leerie._set_aside_about(w.st, finding, entry, ship2) == about1
    wk.reviews.append([dict(SHIPPED)])
    # A draw would now answer `no`: none may be taken.
    seen.clear()
    seen_no = _draws(leerie, monkeypatch, ["no", "no", "no"])
    rec2 = _redecide(leerie, w, m, e)
    assert seen_no == []
    [row2] = [r for r in rec2["residual_defects"]
              if r["kind"] == "set_aside_refused"]
    assert (leerie._solution_defect_key(row2)
            == leerie._solution_defect_key(row1))


def test_a_change_to_the_findings_own_code_asks_again(
        leerie, tmp_path, monkeypatch):
    """The converse: a commit that changes the line the finding names
    changes `about`, so the claim is asked again of the new code."""
    w, wk, m, e, _ = _world(leerie, tmp_path, monkeypatch,
                            shipped_review=[dict(SHIPPED)])
    wk.rejudge = _aside
    seen = _draws(leerie, monkeypatch, ["yes", "yes", "yes"])
    _redecide(leerie, w, m, e)
    qid = _qid(seen)
    ctx = w.st.data["intent_questions"][qid]["context"]
    text = (w.staging / "src/b.ts").read_text()
    _commit(w, "src/b.ts", text.replace(SHIPPED["quote"],
                                        SHIPPED["quote"] + " // guarded"),
            "redrive: the finding's line")
    _restamp(w)
    about2 = leerie._set_aside_about(w.st, ctx["finding"],
                                     {"reason_kind": "incorrect"},
                                     leerie._shipping_commit(w.st))
    assert about2.startswith("code:") and about2 != ctx["about"]
    assert leerie._settled_set_aside_question(
        w.st, ctx["finding"], {"reason_kind": "incorrect"}, about2) is None


def test_one_draw_cannot_drop_a_verified_finding(
        leerie, tmp_path, monkeypatch):
    """The resolver is drawn three times; one `no` against two `yes` leaves
    the finding a residual defect. On main the single first draw, `no`,
    decided it and the finding left."""
    w, wk, m, e, _ = _world(leerie, tmp_path, monkeypatch,
                            shipped_review=[dict(SHIPPED)])
    wk.rejudge = _aside
    seen = _draws(leerie, monkeypatch, ["no", "yes", "yes"])
    rec = _redecide(leerie, w, m, e)
    qid = _qid(seen)
    assert sorted(s["sid"] for s in seen) == [
        f"intent-resolver-{qid}-s{n}" for n in range(3)]
    v = w.st.data["intent_questions"][qid]["verdict"]
    assert sorted(d["answer"] for d in v["draws"]) == ["no", "yes", "yes"]
    assert leerie._intent_decision(w.st, qid) == "yes"
    assert [r["kind"] for r in rec["residual_defects"]
            if r["kind"].startswith("set_aside")] == ["set_aside_refused"]


def test_no_majority_leaves_the_claim_open(leerie, tmp_path, monkeypatch):
    """`no`, `yes` and a draw that settles nothing: no answer has a strict
    majority, so the question stays open and the finding stays an unsettled
    residual defect, never dropped."""
    w, wk, m, e, _ = _world(leerie, tmp_path, monkeypatch,
                            shipped_review=[dict(SHIPPED)])
    wk.rejudge = _aside
    seen = _draws(leerie, monkeypatch, ["no", "yes", None])
    rec = _redecide(leerie, w, m, e)
    qid = _qid(seen)
    assert w.st.data["intent_questions"][qid]["verdict"]["status"] == \
        "no_majority"
    assert leerie._intent_decision(w.st, qid) is None
    assert [r["kind"] for r in rec["residual_defects"]
            if r["kind"].startswith("set_aside")] == ["set_aside_unsettled"]


def test_a_scope_set_aside_is_still_asked_once(
        leerie, tmp_path, monkeypatch):
    """Only a claim about the code is drawn three times: a set-aside about
    scope (`larger_change`) is one draw, as before."""
    w, wk, m, e, _ = _world(leerie, tmp_path, monkeypatch,
                            shipped_review=[dict(SHIPPED)])
    wk.rejudge = lambda cwd, prompt: _clean_result(set_aside=[
        {"finding_id": "prs-0", "reason_kind": "larger_change",
         "quote": BESIDE}])
    seen = _draws(leerie, monkeypatch, ["yes"])
    _redecide(leerie, w, m, e)
    [only] = seen
    assert not only["sid"].rsplit("-", 1)[1].startswith("s")


def test_one_finding_is_one_residual_key_whichever_path_carries_it(leerie):
    """The rows a shown finding is carried as — refused, unsettled,
    unanswered (#1381: a refused row of its silence) — and whatever id a
    review gave it, are one re-drive key; a different finding is
    another."""
    base = {"kind": "bug", "item": 0, "where": "src/b.ts:2-2",
            "file": "src/b.ts", "line": 2, "line_end": 2,
            "quote": "export const e = 0;", "text": "an empty list crashes"}
    a = {**base, "finding_id": "pr-0"}
    b = {**base, "finding_id": "prs-3"}
    entry = {"reason_kind": "incorrect"}
    st = types.SimpleNamespace(data={
        "intent_questions": {"q": {"context": {"reason_kind": "incorrect",
                                               "finding": a}}},
        "answers": {"q": "yes"}})
    unanswered = leerie._refused_set_aside_defect(st, "q", b,
                                                  unanswered=True)
    assert unanswered["kind"] == leerie.FINDING_UNANSWERED_KIND
    unsettled = leerie._unsettled_set_aside_defect(a, entry)
    keys = {leerie._solution_defect_key(leerie._residual_defect_row(r))
            for r in (unanswered, unsettled)}
    assert len(keys) == 1
    assert leerie._residual_defect_row(unanswered)["finding_key"] == \
        leerie._finding_identity(a)["finding_key"]
    other = leerie._unsettled_set_aside_defect(
        {**b, "text": "a different defect"}, entry)
    assert leerie._solution_defect_key(other) not in keys


SRC = ("def capture(method):\n"
       "    if method in ('PUT', 'PATCH', 'POST'):\n"
       "        return None\n"
       "    return method\n"
       "\n"
       "def other():\n"
       "    return 1\n")


@needs_parser
def test_the_code_is_widened_to_its_enclosing_definition(leerie):
    """With a parser, the code a finding names is the smallest definition
    enclosing its quote: a change elsewhere in that definition changes it,
    a change to another definition, or lines moved, never does."""
    f = {"quote": "if method in ('PUT', 'PATCH', 'POST'):", "line": 2,
         "line_end": 2}
    code = leerie._finding_code_text(f, "m.py", SRC)
    assert code == "\n".join(SRC.split("\n")[0:4])
    moved = "import os\n\n" + SRC.replace("return 1", "return 2")
    assert leerie._finding_code_text(f, "m.py", moved) == code
    inside = SRC.replace("    return method", "    return method.upper()")
    assert leerie._finding_code_text(f, "m.py", inside) != code


def test_without_a_located_quote_the_typed_lines_are_the_code(leerie):
    """No parser reads the file (an unknown kind) and the quote is not in
    it: the finding's typed lines are its code; lines outside the file
    locate nothing."""
    f = {"quote": "not in the file", "line": 2, "line_end": 3}
    assert leerie._finding_code_text(f, "m.unknownkind", SRC) == \
        "    if method in ('PUT', 'PATCH', 'POST'):\n        return None"
    assert leerie._finding_code_text({"line": 99}, "m.unknownkind",
                                     SRC) is None
