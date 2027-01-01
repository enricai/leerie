"""A relocation field reaches no prompt (DESIGN §9 *A relocation field reaches
no prompt*; #1481, #1483).

A solution defect row keeps `quote` (the code at its lines) and `lines_of`
(the tree they are of) so every mechanism can place it on another tree.
Neither is evidence a judge, conformer or fixer decides on: a defect row
reaches a prompt only as `_defect_prompt_row(d)`, on every side — the
standing rows a round is shown, the rows it is asked about and the candidate
rows they are compared with.

The reviews of #1498 and #1507 found the leak this guards, each time wider:
`_finding_location` gave refused set-aside rows their finding's `quote`, and
`_apply_set_aside_answers` passed them as CANDIDATE rows to the
`restatement_judge`, whose prompt dumps candidate rows whole; standing rows
carried `quote`/`lines_of` into its STANDING DEFECTS block and into the
conformer's note.

Three parts. (1) The prompt builders fed defect rows are enumerated from the
source: every caller of `_restatement_links` (the worker whose prompt dumps
rows whole on both sides), every caller of `_defect_prompt_row`, and every
caller of `_residual_defect_row` — each set must equal the one covered here,
so a new builder fails until it is. (2) No `json.dumps(...)` in leerie.py has
a `_residual_defect_row(...)` call in its arguments. (3) Each builder, fed
rows carrying sentinel relocation fields, shows neither — the after-pass
answers on the real path (`_stop_for_intent_questions`,
`_apply_set_aside_answers`, real git and State; only `claude_p` stubbed).
"""
from __future__ import annotations

import ast
from pathlib import Path

from tests.test_final_pass_rows_asked_first import (
    REPORTED,
    _answered_after_the_pass,
    _of,
)
from tests.test_run_final_conformance import env  # noqa: F401

SRC = Path(__file__).resolve().parent.parent / "orchestrator" / "leerie.py"
QUOTE = "SENTINEL_QUOTE_OF_1483"
TREE = "SENTINEL_TREE_OF_1483"

# Every top-level function that calls `_restatement_links`, each covered:
# the after-pass answers (real path), a pass round's rows and a
# re-decision's (both through `_restatement_candidates` and
# `_restatement_prompt`).
RESTATEMENT_CALLERS = {"_apply_set_aside_answers",
                       "_pass_round_restatements", "_redecision_of"}
# Every top-level function that builds a prompt row.
PROMPT_ROW_BUILDERS = {"_apply_set_aside_answers", "_restatement_candidates",
                       "_restatement_prompt", "_format_final_defects_note",
                       "_format_standing_defects_note", "_redrive_note",
                       "_standing_defect_finding"}
# Every top-level function that builds a record row: each writes it to a
# record (never a prompt), or is `_defect_prompt_row` itself.
RECORD_ROW_BUILDERS = {"_apply_set_aside_answers",
                       "_apply_shipped_set_aside_answers_to",
                       "_defect_prompt_row", "_group_members",
                       "_own_defect_hand_back", "_own_defect_settle",
                       "_redecision_of", "_redrive_own_defect_contests",
                       "_run_final_conformance"}


def _callers(tree: ast.Module, name: str) -> set[str]:
    return {fn.name for fn in tree.body
            if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))
            and any(isinstance(c, ast.Call) and isinstance(c.func, ast.Name)
                    and c.func.id == name for c in ast.walk(fn))}


def test_every_builder_fed_defect_rows_is_covered():
    tree = ast.parse(SRC.read_text())
    assert _callers(tree, "_restatement_links") == RESTATEMENT_CALLERS
    assert _callers(tree, "_defect_prompt_row") == PROMPT_ROW_BUILDERS
    assert _callers(tree, "_residual_defect_row") == RECORD_ROW_BUILDERS


def test_no_record_row_is_dumped_into_text():
    tree = ast.parse(SRC.read_text())
    bad = [n.lineno for n in ast.walk(tree)
           if isinstance(n, ast.Call)
           and isinstance(n.func, ast.Attribute) and n.func.attr == "dumps"
           and any(isinstance(c, ast.Call) and isinstance(c.func, ast.Name)
                   and c.func.id == "_residual_defect_row"
                   for a in [*n.args, *(k.value for k in n.keywords)]
                   for c in ast.walk(a))]
    assert bad == []


def _row(**extra) -> dict:
    return {**REPORTED, "line": 1, "quote": QUOTE, "lines_of": TREE,
            **extra}


def _clean(text: str) -> None:
    assert QUOTE not in text and TREE not in text
    assert '"quote' not in text and '"lines_of' not in text


def test_the_after_pass_judge_sees_no_relocation_field_on_either_side(
        env, monkeypatch):  # noqa: F811
    """The real path of #1498's break: the refused set-asides — rows that
    keep their finding's quote, anchored on the pass's tree — are asked of
    the pass's recorded row (which keeps its own); the judge's prompt shows
    neither side's relocation fields, while the stored rows keep them."""
    leerie = env["leerie"]
    st, fin, calls = _answered_after_the_pass(
        leerie, env, monkeypatch,
        {"intent-finding-pr-1": "intent-finding-pr-0"})
    [judge] = _of(calls, "restatement_judge")
    assert judge["sid"] == "restatement_judge-answers"
    standing, candidates = judge["user_prompt"].split("CANDIDATE ROWS:", 1)
    assert '"defect_id": "defect-0"' in standing
    assert '"id": "intent-finding-pr-0"' in candidates
    assert '"quote' not in judge["user_prompt"]
    assert fin["tree_sha"] not in judge["user_prompt"]
    # The rows recorded keep the code at their lines and its tree.
    rows = fin["residual_defects"]
    assert [r["kind"] for r in rows] == ["unhandled_path",
                                         "set_aside_refused"]
    assert all(r.get("quote") and r.get("lines_of") == fin["tree_sha"]
               for r in rows)


def test_a_rounds_restatement_prompt_shows_no_relocation_field(leerie):
    """A pass round's and a re-decision's candidates
    (`_restatement_candidates`) and the standing rows they are asked of
    (`_restatement_prompt`): a reported row is shown as its prompt row; a
    shown finding's own quote, part of the finding as every round shows it,
    is not a relocation field."""
    res = {"solution_defects": [_row(where="src.py:9 g()")]}
    for of_pass in (True, False):
        cands = leerie._restatement_candidates(res, [], {}, of_pass=of_pass)
        assert list(cands) == ["reported-0"]
        _clean(leerie._restatement_prompt([_row()], cands))


def test_every_note_of_defect_rows_shows_no_relocation_field(leerie):
    rows = [_row()]
    _clean(leerie._format_final_defects_note(rows))
    _clean(leerie._format_standing_defects_note(rows))
    _clean(leerie._own_defect_reask_note(rows, rows, [], "a" * 40))
    finding = leerie._standing_defect_finding(0, _row())
    assert finding["quote"] == ""
    assert QUOTE not in str(finding) and TREE not in str(finding)
    bare = {k: v for k, v in _row().items() if k not in ("quote",
                                                          "lines_of")}
    assert leerie._defect_prompt_row(_row()) == leerie._residual_defect_row(
        bare)


def test_a_conflicted_defect_in_a_rounds_note_shows_no_relocation_field(
        leerie):
    """An unmet_item handed with an own-defect conflict's defects
    (`conflicted`; DESIGN §8 *A conflict stops exactly what it is between*,
    #1551): the round's note shows each as its prompt row, lines and all,
    never its `quote` or `lines_of`."""
    note = {"kind": "unmet_item", "key": "item-3", "item_index": 3,
            "item": "x", "evidence": "e", "claimed_by": [],
            "by": ["falsifier"], "evidence_keys": ["falsifier:abc"],
            "probe": {"file": "p.test.ts", "dir": "d"},
            "conflicted": [_row(file="src.py", line_end=2)]}
    text = leerie._redrive_note([note], rnd=1, merged=[], held_names=[],
                                defect_shape="", selfcheck=None)
    _clean(text)
    assert "IN CONFLICT:" in text
    assert ('"file": "src.py"' in text and '"line": 1' in text
            and '"line_end": 2' in text)
