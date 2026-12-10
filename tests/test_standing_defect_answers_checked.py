"""Both answers to "does the code that ships still have this defect" are
checked, and every claim is decided once (DESIGN §9 *One claim, one
decision*, §8 *Delivery re-drive* rule 1 *A fixer answers every defect it is
handed, typed*; #979).

#979: on one unattended run a standing defect stayed through three
re-decisions on the round's `holds` answer alone. The last one quoted, as the
line that still has the defect, a line in other words than any in the shipped
file, and a kept re-drive round had already added the fix the defect asked
for; the round after it said so only in its prose summary. Meanwhile every
kept round handed a defect, whatever it did with it, was shown to the next
fixer as "an attempt that did not fix it".

The rules: a `holds` answer counts only when its quote is in the defect's
file on the tree that ships, else the defect is unanswered; a kept re-drive
group's typed `fixed` / `already_fixed` / `not_reproduced` answer with a
quote there is the claim "the code does not have it", decided by the same
adjudication as an `incorrect`, which a `holds` beside it does not veto; and
a group is an attempt at a defect only when it answered `fixed`.

Real path: `_run_pr_review`, `_run_final_conformance`, `_run_delivery_redrive`
(the real implementer result handling) and `_redecide_final_defects` on real
git, State and run repository; only `claude_p` is stubbed (the harnesses of
tests/test_defect_standing_from_shipped_tree.py and
tests/test_redecided_defects_are_redriven.py).
"""
from __future__ import annotations

from pathlib import Path

import pytest

import tests.test_defect_standing_from_shipped_tree as shipped
from tests.test_defect_standing_from_shipped_tree import (
    EMPTY, FIXED_BOTH, _finalize_tail, _reported, _run)
from tests.test_introduced_defect_carries_its_fix import _entry
from tests.test_redecided_defects_are_redriven import (
    FILLER, GOOD_B, GOOD_N, LATE, NEW, _commit, _pass_and_redrive, _world)
from tests.test_run_final_conformance import _clean_result

# EMPTY's line rewritten: the defect still holds, but its review quote is
# gone, so an unanswered defect leaves by the code exit.
REWRITTEN = "export const e = [][0].x; // reads the first of an empty list"
# A `holds` quote in other words than any line of the shipped file (#979's
# shape: the quoted line paraphrased).
PARAPHRASE = "export const e = list[0].x; // reads the first element"


def _answers(*entries: tuple[str, str, str]):
    def r(cwd: Path, prompt: str) -> dict:
        return _clean_result(set_aside=[
            {"finding_id": fid, "reason_kind": kind, "quote": quote}
            for fid, kind, quote in entries])
    return r


class _Answering(shipped.Workers):
    """The shipped-tree harness's workers, with the re-drive implementer
    answering EMPTY's key `ANSWER` (a typed answer, quote included), as the
    real worker returns it in `defect_answers`, beside the harness's own
    answers; that claim is this test's, so the harness does not decide it."""
    ANSWER: dict | None = None

    def __init__(self, leerie, monkeypatch):
        super().__init__(leerie, monkeypatch)
        inner = leerie.claude_p

        async def fake(**kw):
            out = await inner(**kw)
            if ((kw.get("sid") or "").startswith("delivery-redrive")
                    and self.ANSWER is not None):
                key = leerie._solution_defect_key(_reported(EMPTY))
                self.claimed.discard(EMPTY["explanation"])
                self.redrive_claims[key] = self.ANSWER["answer"]
                out = {**out, "defect_answers": [
                    a for a in out.get("defect_answers") or []
                    if a["defect_key"] != key]
                    + [{"defect_key": key, **self.ANSWER}]}
            return out
        monkeypatch.setattr(leerie, "claude_p", fake)


def _empty_key(leerie, w) -> str:
    [d] = [d for d in w.st.data["conformance"]["_final"]["residual_defects"]
           if d["line"] == 2]
    return leerie._solution_defect_key(d)


def test_a_holds_whose_quote_is_not_in_the_file_is_no_answer(
        leerie, tmp_path, monkeypatch):
    """#979's quote: `holds`, quoting a line the shipped file does not have.
    That is no evidence the code still has the defect: the defect is
    unanswered, and with its review quote gone from the file it leaves.
    The control is the same round quoting the line the file does have."""
    w, wk, m, e = _run(leerie, tmp_path, monkeypatch,
                       lines=[FIXED_BOTH[0], REWRITTEN], shipped_review=[])
    wk.rejudge = _answers(("defect-1", leerie.STANDING_DEFECT_HOLDS,
                           PARAPHRASE))
    out, reasons, _ = _finalize_tail(leerie, w, wk, m, e)
    assert w.st.data["conformance"]["_shipped"]["residual_defects"] == []
    assert out == "done" and reasons == []


def test_a_holds_quoting_the_shipped_code_keeps_it(leerie, tmp_path,
                                                   monkeypatch):
    w, wk, m, e = _run(leerie, tmp_path, monkeypatch,
                       lines=[FIXED_BOTH[0], REWRITTEN], shipped_review=[])
    wk.rejudge = _answers(("defect-1", leerie.STANDING_DEFECT_HOLDS,
                           "  export const e = [][0].x;"))
    out, reasons, _ = _finalize_tail(leerie, w, wk, m, e)
    [row] = w.st.data["conformance"]["_shipped"]["residual_defects"]
    assert row["concrete_case"] == EMPTY["explanation"]
    assert out == "unconverged"
    [why] = reasons
    assert "an empty list crashes" in why


@pytest.mark.parametrize("resolve,stays", [("no", False), ("yes", True)])
def test_a_redrive_already_fixed_answer_is_adjudicated_over_holds(
        leerie, tmp_path, monkeypatch, resolve, stays):
    """#979's defect: a kept re-drive group answered `already_fixed`, quoting
    the fixed line that is in the shipped file, while the re-decision round
    answers `holds` quoting that same line. The two disagree; the
    independent adjudication, reading the tree that ships, decides: `no`
    takes it out, `yes` keeps it. On main the `holds` alone kept it, and the
    group's answer was never read."""
    monkeypatch.setattr(shipped, "Workers", _Answering)
    monkeypatch.setattr(_Answering, "ANSWER", {
        "answer": "already_fixed", "quote": FIXED_BOTH[1]})
    w, wk, m, e = _run(leerie, tmp_path, monkeypatch, lines=FIXED_BOTH,
                       shipped_review=[])
    key = _empty_key(leerie, w)
    # The producer: the group's typed answer, recorded by its key.
    [ge] = [ge for rd in w.st.data["delivery_redrive"]["rounds"]
            for ge in rd["groups"]]
    assert ge["defect_answers"][key] == {"answer": "already_fixed",
                                         "quote": FIXED_BOTH[1]}
    wk.rejudge = _answers(("defect-1", leerie.STANDING_DEFECT_HOLDS,
                           FIXED_BOTH[1]))
    wk.resolve = resolve
    out, reasons, new = _finalize_tail(leerie, w, wk, m, e)
    asks = [c for c in new if c["schema_key"] == "intent_resolver"]
    # Three draws of one claim about the code (#1032).
    assert len(asks) == 3
    assert len({a["prompt"] for a in asks}) == 1
    assert "answered it `already_fixed`" in asks[0]["prompt"]
    assert FIXED_BOTH[1] in asks[0]["prompt"]
    rows = w.st.data["conformance"]["_shipped"]["residual_defects"]
    assert ([leerie._solution_defect_key(r) for r in rows]
            == ([key] if stays else []))


def test_a_not_attempted_answer_is_no_claim(leerie, tmp_path, monkeypatch):
    """`not_attempted` claims nothing about the code: no question is asked,
    and the round's verified `holds` keeps the defect."""
    monkeypatch.setattr(shipped, "Workers", _Answering)
    monkeypatch.setattr(_Answering, "ANSWER", {"answer": "not_attempted"})
    w, wk, m, e = _run(leerie, tmp_path, monkeypatch, lines=FIXED_BOTH,
                       shipped_review=[])
    wk.rejudge = _answers(("defect-1", leerie.STANDING_DEFECT_HOLDS,
                           FIXED_BOTH[1]))
    out, _, new = _finalize_tail(leerie, w, wk, m, e)
    assert [c for c in new if c["schema_key"] == "intent_resolver"] == []
    assert len(w.st.data["conformance"]["_shipped"]["residual_defects"]) == 1
    assert out == "unconverged"



def test_an_untried_round_is_not_handed_on_as_an_attempt(
        leerie, tmp_path, monkeypatch):
    """Round 1 is handed LATE, commits a fix for something else and answers
    LATE `not_attempted`; the judgment after it reports LATE again. Round 2
    is handed LATE with no PREVIOUS ATTEMPTS: nothing tried it. The same
    world with round 1 answering `fixed` hands it on as an attempt (the
    #763 rule, unchanged for a real attempt)."""
    def run(answer: str) -> tuple[list[str], dict]:
        sub = tmp_path / answer
        sub.mkdir()
        w, wk, m, e = _world(leerie, sub, monkeypatch,
                             [LATE["quote"], FILLER, GOOD_N],
                             first_review=[dict(LATE)])
        tries = {"late": 0}

        def late_fix() -> None:
            tries["late"] += 1
            if tries["late"] == 1:      # kept, leaves LATE, adds NEW
                _commit(w, "src/b.ts", "\n".join(
                    [LATE["quote"], FILLER, NEW["quote"]]) + "\n", "s2: try")
                return
            lines = (w.staging / "src/b.ts").read_text().splitlines()
            lines[0] = GOOD_B
            _commit(w, "src/b.ts", "\n".join(lines) + "\n", "s2: late")
            # This try is an attempt, answered as one (#1088).
            wk.answer.pop(LATE["explanation"], None)

        def new_fix() -> None:
            lines = (w.staging / "src/b.ts").read_text().splitlines()
            lines[2] = GOOD_N
            _commit(w, "src/b.ts", "\n".join(lines) + "\n", "s2: n")
        wk.fixes[LATE["explanation"]] = late_fix
        wk.fixes[NEW["explanation"]] = new_fix
        wk.answer[LATE["explanation"]] = answer
        wk.reviews += [[dict(NEW)], [], [], []]
        _pass_and_redrive(leerie, w, m, e)
        return wk.redrives(), w.st.data["delivery_redrive"]

    notes, rec = run("not_attempted")
    late_key = leerie._solution_defect_key(_reported(LATE))
    r1 = rec["rounds"][0]["groups"][0]
    assert r1["defect_answers"] == {late_key: {"answer": "not_attempted"}}
    # Untried, it is not driven: its key went back, and no judgment of
    # round 1 can refind it (DESIGN §8 rule 1; #1088).
    assert "defects_driven" not in r1 and "defects_refound" not in r1
    assert r1["untried_handed_back"] == [late_key]
    assert leerie._redrive_defect_attempts(rec, late_key) == []
    assert LATE["explanation"] in notes[1]
    assert "PREVIOUS ATTEMPTS" not in notes[1]
    assert "previous_attempts" not in _entry(notes[1],
                                                  LATE["explanation"])
    # Round 1 wrote NEW's lines, so NEW is handed with it (#980), but
    # LATE, which it answered `not_attempted`, is no case it fixed.
    new_note = next(n for n in notes if NEW["explanation"] in n)
    assert [(a["round"], a["group"], a["keep_fixed"]) for a in _entry(
        new_note, NEW["explanation"])["introduced_by"]] == [(1, 0, [])]

    notes, rec = run("fixed")
    r1 = rec["rounds"][0]["groups"][0]
    assert leerie._redrive_defect_attempts(rec, late_key) == [
        {"round": 1, "group": 0, "pre_sha": r1["pre_sha"],
         "post_sha": r1["post_sha"]}]
    assert "PREVIOUS ATTEMPTS: a solution_defect" in notes[1]


def test_the_note_names_each_defect_by_its_key_and_asks_for_answers(leerie):
    note = {"kind": "solution_defect", "key": "solution-defect-abc",
            "defect_kind": "bug", "where": "src/b.ts:1",
            "concrete_case": "late results", "why": "dropped",
            "exercised": []}
    text = leerie._redrive_note([note], rnd=1, merged=[],
                                held_names=[], defect_shape="",
                                selfcheck=None)
    assert '"defect_key": "solution-defect-abc"' in text
    assert "DEFECT ANSWERS:" in text
    for a in leerie.REDRIVE_DEFECT_ANSWERS:
        assert f"`{a}`" in text


def test_only_handed_keys_and_known_answers_are_kept(leerie):
    live = [{"kind": "solution_defect", "key": "k1"},
            {"kind": "solution_defect", "key": "k2"},
            {"kind": "unmet_item", "key": "item:0"}]
    raw = [{"defect_key": "k1", "answer": "already_fixed", "quote": "x = 1"},
           {"defect_key": "k1", "answer": "not_attempted"},   # second: drop
           {"defect_key": "k2", "answer": "fixed-ish"},        # no such
           {"defect_key": "item:0", "answer": "fixed"},        # not a defect
           {"defect_key": "k9", "answer": "fixed"},            # not handed
           {"defect_key": "k2", "answer": "not_reproduced", "ran": "npm t",
            "quote": ""}]
    assert leerie._redrive_defect_answers(raw, live) == {
        "k1": {"answer": "already_fixed", "quote": "x = 1"},
        "k2": {"answer": "not_reproduced", "ran": "npm t"}}


def test_the_question_names_a_fixers_typed_answer_and_what_it_ran(leerie):
    """A re-drive group's claim is asked as what it is — the fixer's typed
    answer, with what it ran — and still asks whether the code has the
    defect; the round's own `incorrect` keeps its wording."""
    finding = {"item": None, "where": "src/b.ts:2", "quote": "",
               "text": "an empty list crashes"}
    redrive = leerie._set_aside_question(finding, {
        "reason_kind": "incorrect", "quote": "if (!xs.length) return 0;",
        "redrive_answer": "not_reproduced", "ran": "npm test -- empty"},
        None)
    assert ("A fixer of the run answered it `not_reproduced`, a claim that "
            "the code does not have this defect, having run: \"npm test -- "
            "empty\", resting on: \"if (!xs.length) return 0;\".") in redrive
    assert redrive.endswith("Does the code there still have the defect this "
                            "finding reports?")
    assert "setting this finding aside" not in redrive
    plain = leerie._set_aside_question(finding, {
        "reason_kind": "incorrect", "quote": "if (!xs.length) return 0;"},
        None)
    assert ("The run's final fixer left the code as it is, setting this "
            "finding aside as `incorrect`, a claim that the code does not "
            "have this defect, resting on: \"if (!xs.length) return 0;\".") \
        in plain
    assert "A fixer of the run" not in plain
