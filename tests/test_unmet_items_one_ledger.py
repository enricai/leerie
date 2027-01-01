"""One account of the run's unmet items, read by every reader of them
(DESIGN §8 *Delivery re-drive* rule 8; #1553).

An item a conflict froze — wholly, or the part an own-defect conflict stopped
(#1551) — is unmet whatever notes a re-drive group holds. Counted from each
reader's own inputs, a group skipped for budget
logged "it leaves 0 unmet item(s)" while two conflict-frozen items ended the
run unmet and the outcome listed both. Every reader — the skip line, the line
a pass starts with, the outcome (and so the PR), the still-unmet evidence
record — now reads `_unmet_item_ledger`.

Real path: the budget skip of `tests/test_redrive_defect_kill_refund.py`'s
world (real git, State, run repository and `_run_delivery_redrive`; only
`claude_p` stubbed), with one item unmet on a falsifier probe an own-defect
conflict froze.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

from tests.test_redrive_defect_kill_refund import (
    _first, _groups, _resume, _spent_world)

LEERIE_PY = Path(__file__).resolve().parents[1] / "orchestrator" / "leerie.py"

CONTEST = {"item_index": 0, "kind": "own_defect",
           "probe_test_file": "src/probe-x/x.test.ts",
           "defects": [{"kind": "finding_unanswered", "where": "src/b.ts:7"}],
           "round": 1, "group": 0}


def _freeze_item(w) -> None:
    """Item 0 unmet on a falsifier probe only, its probe frozen by an
    own-defect conflict: no group is ever handed it."""
    gate = w.st.data.setdefault("delivery_gate", {})
    gate["unmet_final"] = [{"item_index": 0, "item": "the required item",
                            "by": ["falsifier"]}]
    w.st.data["delivery_redrive"].setdefault(
        "contested_probes", []).append(dict(CONTEST))
    w.st.save()


def test_a_budget_skip_counts_and_names_the_item_a_conflict_froze(
        leerie, tmp_path, monkeypatch, capsys):
    w, wk, m, e = _spent_world(leerie, tmp_path, monkeypatch,
                               kill_on={1, 2, 3})
    _first(leerie, w, m, e)
    _resume(leerie, w, m, e)
    _freeze_item(w)
    capsys.readouterr()
    _resume(leerie, w, m, e)
    out = capsys.readouterr()
    log = out.out + out.err
    rec = w.st.data["delivery_redrive"]
    last = _groups(rec)[-1]
    assert last["skipped"] == "budget"
    frozen = ("the run has 1 unmet item(s): item 0 frozen in part by a "
              "conflict — "
              + leerie._redrive_contest_text(CONTEST))
    skip = [ln for ln in log.splitlines()
            if f"g{last['group']}: skipped (budget)" in ln]
    assert len(skip) == 1
    # The group's own notes still read as they are; the run's unmet item
    # follows, counted and named with its conflict.
    assert ("it leaves 0 unmet item(s), 1 solution defect(s), 0 other "
            "note(s) open; " + frozen) in skip[0]
    # The line the pass started with reads the same account.
    (start,) = [ln for ln in log.splitlines()
                if "phase 5: delivery re-drive — " in ln]
    assert "0 unmet item(s) to drive" in start
    assert start.endswith(frozen)


def test_the_account_names_each_unmet_item_once_with_why_it_stays(leerie):
    """Each unmet item once, with every conflict that froze it: a whole-item
    conflict as frozen, an own-defect one — the first and each later one of
    the same item (#1551) — as frozen in part; the item with no recorded
    reason `open`; a reason of an item no longer unmet is no reason of the
    run's. (The outcome reads this same account: the guard below holds it to
    that.)"""
    unmet = [{"item_index": 3, "by": ["falsifier"]},
             {"item_index": 4, "by": ["falsifier"]},
             {"item_index": 5, "by": ["judge"]}]
    wide = {"item_index": 4, "probe_test_file": "src/probe-y/y.test.ts",
            "tests": [{"id": "pinned case", "form": "base"}],
            "round": 1, "group": 1}
    later = dict(CONTEST, item_index=3, round=2,
                 probe_test_file="src/probe-z/z.test.ts")
    rd = {"contested_probes": [dict(CONTEST, item_index=3), wide, later],
          # A contest of an item no longer unmet is no reason of the run's.
          "item_unclosable": {"9": {"reason": "x", "files": ["t.ts"]}}}
    ledger = leerie._unmet_item_ledger(unmet, [rd])
    assert [it["item_index"] for it in ledger["items"]] == [3, 4, 5]
    assert [(w["item_index"], w["kind"], w["record"]["probe_test_file"])
            for w in ledger["why"]] == [
        (3, "conflict", CONTEST["probe_test_file"]),
        (4, "conflict", "src/probe-y/y.test.ts"),
        (3, "conflict", "src/probe-z/z.test.ts")]
    text = leerie._redrive_contest_text
    assert leerie._unmet_items_said(unmet, [rd]) == (
        "; the run has 3 unmet item(s): item 3 frozen in part by a "
        "conflict — " + text(rd["contested_probes"][0])
        + "; frozen in part by a conflict — " + text(later)
        + "; item 4 frozen by a conflict — " + text(wide)
        + "; item 5 open")


def test_an_unmet_entry_with_no_index_is_still_counted(leerie):
    """A recheck's unmet list may carry an item by its words only: it is
    one unmet item in the account, as in the outcome's count."""
    unmet = [{"item": "the words"}, {"item_index": 2}, {"item_index": 2}]
    ledger = leerie._unmet_item_ledger(unmet, [{}])
    assert [it["item_index"] for it in ledger["items"]] == [None, 2]
    assert leerie._unmet_items_said(unmet, [{}]) == (
        '; the run has 2 unmet item(s): item "the words" open; item 2 open')


def test_no_unmet_item_leaves_the_skip_line_as_it_was(leerie, capsys):
    leerie._redrive_log_skip(2, 1, "budget",
                             [{"kind": "solution_defect"}], [], {})
    out = capsys.readouterr()
    assert (out.out + out.err).rstrip().endswith(
        "delivery re-drive r2g1: skipped (budget) — it leaves 0 unmet "
        "item(s), 1 solution defect(s), 0 other note(s) open")


def _top_level_functions(tree: ast.Module
                         ) -> list[ast.FunctionDef | ast.AsyncFunctionDef]:
    return [n for n in tree.body
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]


def _says_unmet_items(fn: ast.AST) -> bool:
    """Whether `fn`'s own words — any string but its docstring — count
    "unmet item(s)"."""
    doc = (fn.body[0].value if fn.body and isinstance(fn.body[0], ast.Expr)
           and isinstance(fn.body[0].value, ast.Constant) else None)
    return any(isinstance(c, ast.Constant) and isinstance(c.value, str)
               and c is not doc and re.search(r"unmet item\(s\)", c.value)
               for c in ast.walk(fn))


def _names_called(fn: ast.AST) -> set[str]:
    return {c.func.id for c in ast.walk(fn)
            if isinstance(c, ast.Call) and isinstance(c.func, ast.Name)}


def test_every_reader_of_the_run_s_unmet_items_reads_the_one_account():
    """Derived from the words, never a hand-kept list: every function of
    leerie.py whose words count "unmet item(s)" reaches `_unmet_item_ledger`
    — calls it, or calls a function of leerie.py that does."""
    tree = ast.parse(LEERIE_PY.read_text())
    fns = _top_level_functions(tree)
    calls = {fn.name: _names_called(fn) for fn in fns}
    reach = {"_unmet_item_ledger"}
    while True:
        more = {n for n, cs in calls.items() if cs & reach} - reach
        if not more:
            break
        reach |= more
    readers = [fn.name for fn in fns if _says_unmet_items(fn)]
    # The readers #1553 found: the guard reads them, whatever else joins.
    assert {"_decide_outcome", "_redrive_log_skip",
            "_run_delivery_redrive"} <= set(readers)
    assert [n for n in readers if n not in reach] == []
