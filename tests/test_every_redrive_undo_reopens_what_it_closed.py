"""Every place leerie undoes a delivery re-drive group reopens what only
undone groups closed (DESIGN §8 *A conflict stands only while its round's
commit does*, rule 1; #1597).

A group is undone by four routes: its own verdict rolling it back, the early
decided-breach rollback, a later rollback of kept groups (`roll_back_kept_from`)
and the resume's undo of an interrupted group. Before #1597 only the third
ran `_redrive_defects_unkept`, so an own-defect conflict declared before the
others outlived its commit. The rule is read off the source: every function
(nested ones included) that marks a re-drive group entry — `ge` / `ge_`, the
name every re-drive function gives one — `rolled_back` or `interrupted` also
calls `_redrive_defects_unkept`. The substance is pinned in
`tests/test_redrive_conflict_of_rolled_back_round.py`."""
from __future__ import annotations

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "orchestrator" / "leerie.py"
GROUP_NAMES = {"ge", "ge_"}
UNDO_KEYS = {"rolled_back", "interrupted"}


def _marks_a_group_undone(node: ast.AST) -> bool:
    for t in getattr(node, "targets", ()):
        if (isinstance(t, ast.Subscript) and isinstance(t.value, ast.Name)
                and t.value.id in GROUP_NAMES
                and isinstance(t.slice, ast.Constant)
                and t.slice.value in UNDO_KEYS):
            return True
    return False


def _own_body(fn: ast.AST):
    """`fn`'s nodes, not descending into the functions it defines."""
    todo = list(ast.iter_child_nodes(fn))
    while todo:
        n = todo.pop()
        yield n
        if not isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            todo.extend(ast.iter_child_nodes(n))


def _undoers(src: Path = SRC) -> dict[str, bool]:
    tree = ast.parse(src.read_text())
    out: dict[str, bool] = {}
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        body = list(_own_body(fn))
        if any(_marks_a_group_undone(n) for n in body):
            out[f"{fn.name}:{fn.lineno}"] = any(
                isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
                and n.func.id == "_redrive_defects_unkept" for n in body)
    return out


def test_every_function_that_undoes_a_redrive_group_reopens():
    got = _undoers()
    # The four routes are found: the guard reads what it means to.
    names = {k.split(":")[0] for k in got}
    assert {"_redrive_group_verdict", "_redrive_after_drive",
            "roll_back_kept_from", "_resolve_in_flight_redrive"} <= names
    assert [k for k, ok in got.items() if not ok] == []


def test_the_guard_sees_a_missing_call(tmp_path):
    """Ablation: a function that marks a group rolled back without the
    call is reported."""
    bad = tmp_path / "leerie.py"
    bad.write_text("def f(ge):\n    ge['rolled_back'] = True\n\n"
                   "def g(ge_):\n    ge_['interrupted'] = {}\n"
                   "    _redrive_defects_unkept({})\n")
    assert _undoers(bad) == {"f:1": False, "g:4": True}
