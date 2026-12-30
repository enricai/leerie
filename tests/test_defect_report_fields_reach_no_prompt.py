"""A field only a report reads never reaches a worker's prompt (DESIGN §9 *A
carried defect is reported where its code is on the tree the report is of*;
#1481).

A solution defect keeps `quote` (the code it was found at) and `quote_rev`
(the tree it read it on) so a report can say where that code is on the tree
it reports. Neither is evidence a judge or worker decides on: a defect row
reaches a prompt only as `_defect_prompt_row(d)`, on every side — the rows a
worker is asked about and the rows they are compared with.

The review of #1498 found the break this guards: `_refused_set_aside_defect`
gained `quote`, and `_apply_set_aside_answers` passed its stored row as a
CANDIDATE row to the `restatement_judge`, whose prompt dumps candidate rows
whole — so the judge deciding whether a refused set-aside is its own re-drive
row now saw code it had never been shown. Only the standing side had been
switched to the prompt row.

Three parts. (1) The prompt builders fed defect rows are enumerated from the
source: every caller of `_restatement_links` (the one worker whose prompt
dumps rows whole on both sides) and every function that builds a prompt row;
the sets must equal the ones covered here, so a new one fails until it is.
(2) No `json.dumps(...)` in leerie.py has a `_residual_defect_row(...)` call
in its arguments: a row dumped into text is the prompt row. (3) Each covered
builder, fed rows carrying sentinel report fields, shows neither — the
after-pass answers on the real path (`_stop_for_intent_questions`,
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
QUOTE = "SENTINEL_QUOTE_OF_1481"
REV = "SENTINEL_REV_OF_1481"

# Every top-level function that calls `_restatement_links`, each covered by
# a test below: the after-pass answers (real path), a pass round's rows and a
# re-decision's (both through `_restatement_candidates` and
# `_restatement_prompt`).
RESTATEMENT_CALLERS = {"_apply_set_aside_answers",
                       "_pass_round_restatements", "_redecision_of"}
# Every top-level function that builds a prompt row (`_defect_prompt_row`).
PROMPT_ROW_BUILDERS = {"_apply_set_aside_answers", "_restatement_candidates",
                       "_restatement_prompt", "_format_final_defects_note",
                       "_format_standing_defects_note"}


def _callers(tree: ast.Module, name: str) -> set[str]:
    return {fn.name for fn in tree.body
            if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))
            and any(isinstance(c, ast.Call) and isinstance(c.func, ast.Name)
                    and c.func.id == name for c in ast.walk(fn))}


def test_every_prompt_builder_fed_defect_rows_is_covered():
    tree = ast.parse(SRC.read_text())
    assert _callers(tree, "_restatement_links") == RESTATEMENT_CALLERS
    assert _callers(tree, "_defect_prompt_row") == PROMPT_ROW_BUILDERS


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
    return {**REPORTED, "quote": QUOTE, "quote_rev": REV, **extra}


def _clean(text: str) -> None:
    assert QUOTE not in text and REV not in text
    assert '"quote' not in text


def test_the_after_pass_judge_sees_no_report_field_on_either_side(
        env, monkeypatch):  # noqa: F811
    """The real path of #1498's break: the refused set-asides, rows that
    keep their finding's quote and the pass's tree, are asked of the pass's
    recorded row (which keeps its own); the judge's prompt shows neither
    side's report fields, while the stored rows keep them."""
    leerie = env["leerie"]
    st, fin, calls = _answered_after_the_pass(
        leerie, env, monkeypatch,
        {"intent-finding-pr-1": "intent-finding-pr-0"})
    [judge] = _of(calls, "restatement_judge")
    assert judge["sid"] == "restatement_judge-answers"
    standing, candidates = judge["user_prompt"].split("CANDIDATE ROWS:", 1)
    assert '"defect_id": "defect-0"' in standing
    assert '"id": "intent-finding-pr-0"' in candidates
    _clean(judge["user_prompt"])
    # The rows recorded keep the code they were found at and its tree.
    rows = fin["residual_defects"]
    assert [r["kind"] for r in rows] == ["unhandled_path",
                                         "set_aside_refused"]
    assert all(r.get("quote") and r.get("quote_rev") == fin["tree_sha"]
               for r in rows)


def test_a_rounds_restatement_prompt_shows_no_report_field(leerie):
    """A pass round's and a re-decision's candidates
    (`_restatement_candidates`) and the standing rows they are asked of
    (`_restatement_prompt`): a reported row is shown as its prompt row; a
    shown finding's own quote, part of the finding as every round shows it,
    is not a report field."""
    res = {"solution_defects": [_row(where="src.py:9 g()")]}
    for of_pass in (True, False):
        cands = leerie._restatement_candidates(res, [], {}, of_pass=of_pass)
        assert list(cands) == ["reported-0"]
        _clean(leerie._restatement_prompt([_row()], cands))


def test_every_note_of_defect_rows_shows_no_report_field(leerie):
    rows = [_row()]
    _clean(leerie._format_final_defects_note(rows))
    _clean(leerie._format_standing_defects_note(rows))
    _clean(leerie._own_defect_reask_note(rows, rows, [], "a" * 40))
    finding = leerie._standing_defect_finding(0, _row())
    assert finding["quote"] == ""
    assert QUOTE not in str(finding) and REV not in str(finding)
    assert leerie._defect_prompt_row(_row()) == leerie._residual_defect_row(
        REPORTED)
