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
from collections.abc import Iterator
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


# The delivery verdict's unmet lists, and what follows one of them as a value.
_UNMET_KEYS = frozenset({"unmet_final", "unmet_after", "unmet_before"})
# A read of a value that is not a count of it: a copy is still the list.
_COPIES = frozenset({"list", "tuple"})
# What iterates or counts a value.
_COUNTS = frozenset({"len", "sorted", "any", "all", "sum", "set", "max",
                     "min", "enumerate", "zip", "filter", "map"})


def _all_functions(tree: ast.AST) -> dict[str, list[ast.AST]]:
    out: dict[str, list[ast.AST]] = {}
    for n in ast.walk(tree):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out.setdefault(n.name, []).append(n)
    return out


def _own_nodes(fn: ast.AST) -> Iterator[ast.AST]:
    """`fn`'s nodes, not those of a function nested in it (its own)."""
    todo = list(ast.iter_child_nodes(fn))
    while todo:
        n = todo.pop()
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef,
                          ast.Lambda)):
            continue
        yield n
        todo.extend(ast.iter_child_nodes(n))


def _unmet_list_readers(source: str) -> list[tuple[str, int]]:
    """Every (function, line) that iterates or counts a delivery verdict's
    unmet list outside `_unmet_item_ledger` and the functions that store
    one (DESIGN §8 *Delivery re-drive* rule 8; #1582). The list is followed
    as a value from every read of `unmet_final` / `unmet_after` /
    `unmet_before` — by a constant key, or a loop name bound from a literal
    of those keys — through assignment and unpacking, a copy, `or` and a
    conditional, the functions that return it and the parameters that
    receive it. Derived from the code, never a hand-kept list of readers."""
    tree = ast.parse(source)
    funcs = _all_functions(tree)
    key_names = set()
    for n in ast.walk(tree):
        if (isinstance(n, (ast.For, ast.comprehension))
                and isinstance(n.iter, (ast.Tuple, ast.List))
                and any(isinstance(c, ast.Constant) and c.value in _UNMET_KEYS
                        for c in ast.walk(n.iter))):
            t = n.target.elts[0] if isinstance(n.target, ast.Tuple) \
                else n.target
            if isinstance(t, ast.Name):
                key_names.add(t.id)

    def is_key(k: ast.AST) -> bool:
        return ((isinstance(k, ast.Constant) and k.value in _UNMET_KEYS)
                or (isinstance(k, ast.Name) and k.id in key_names))

    returns: set[str] = set()
    params: dict[str, set[str]] = {}

    def listed(e: ast.AST, names: set[str]) -> bool:
        if (isinstance(e, ast.Call) and isinstance(e.func, ast.Attribute)
                and e.func.attr == "get" and e.args and is_key(e.args[0])):
            return True
        if isinstance(e, ast.Subscript) and isinstance(e.ctx, ast.Load):
            return is_key(e.slice)
        if isinstance(e, ast.Name):
            return e.id in names
        if isinstance(e, ast.BoolOp):
            return any(listed(v, names) for v in e.values)
        if isinstance(e, ast.IfExp):
            return listed(e.body, names) or listed(e.orelse, names)
        if isinstance(e, ast.Tuple):
            return any(listed(v, names) for v in e.elts)
        if isinstance(e, ast.Await):
            return listed(e.value, names)
        if isinstance(e, ast.Call) and e.args and (
                (isinstance(e.func, ast.Name) and e.func.id in _COPIES)
                or (isinstance(e.func, ast.Attribute)
                    and e.func.attr in ("copy", "deepcopy"))):
            return listed(e.args[0], names)
        if isinstance(e, ast.Call) and isinstance(e.func, ast.Name):
            return e.func.id in returns
        return False

    def names_of(fn: ast.AST) -> set[str]:
        names = set(params.get(fn.name, ()))
        grew = True
        while grew:
            grew = False
            for n in _own_nodes(fn):
                if not isinstance(n, (ast.Assign, ast.AnnAssign)) \
                        or n.value is None or not listed(n.value, names):
                    continue
                for t in (n.targets if isinstance(n, ast.Assign)
                          else [n.target]):
                    for x in ast.walk(t):
                        if isinstance(x, ast.Name) and x.id not in names:
                            names.add(x.id)
                            grew = True
        return names

    def stores(fn: ast.AST) -> bool:
        return any(
            (isinstance(n, ast.Subscript) and isinstance(n.ctx, ast.Store)
             and isinstance(n.slice, ast.Constant)
             and n.slice.value in _UNMET_KEYS)
            or (isinstance(n, ast.keyword) and n.arg in _UNMET_KEYS)
            or (isinstance(n, ast.Dict) and any(
                isinstance(k, ast.Constant) and k.value in _UNMET_KEYS
                for k in n.keys))
            for n in ast.walk(fn))

    for _ in range(8):
        before = (len(returns), sum(map(len, params.values())))
        for name, fns in funcs.items():
            for fn in fns:
                names = names_of(fn)
                for n in _own_nodes(fn):
                    if (isinstance(n, ast.Return) and n.value is not None
                            and name != "_unmet_item_ledger"
                            and listed(n.value, names)):
                        returns.add(name)
                    if (isinstance(n, ast.Call)
                            and isinstance(n.func, ast.Name)
                            and n.func.id in funcs):
                        callee = funcs[n.func.id][0]
                        ps = [a.arg for a in callee.args.posonlyargs
                              + callee.args.args]
                        got = params.setdefault(callee.name, set())
                        got |= {ps[k] for k, a in enumerate(n.args)
                                if k < len(ps) and listed(a, names)}
                        got |= {kw.arg for kw in n.keywords
                                if kw.arg and listed(kw.value, names)}
        if before == (len(returns), sum(map(len, params.values()))):
            break
    out = []
    for name, fns in funcs.items():
        for fn in fns:
            if name == "_unmet_item_ledger" or stores(fn):
                continue
            names = names_of(fn)
            for n in _own_nodes(fn):
                it = (n.iter if isinstance(n, (ast.For, ast.AsyncFor,
                                               ast.comprehension))
                      else n.args[0] if (isinstance(n, ast.Call)
                                         and isinstance(n.func, ast.Name)
                                         and n.func.id in _COUNTS
                                         and n.args)
                      else None)
                if it is not None and listed(it, names):
                    out.append((name, it.lineno))
    return sorted(set(out), key=lambda x: x[1])


def test_nothing_but_the_account_reads_the_verdict_s_unmet_entries():
    """Structural over every reader (#1582): the delivery verdict's unmet
    list is iterated or counted only by `_unmet_item_ledger` (and by the
    steps that write the list) — every other reader takes the account's
    items, so no second count, drive decision or parse of an entry's
    sources can appear beside it (#1553, #1576)."""
    assert _unmet_list_readers(LEERIE_PY.read_text()) == []


def test_the_guard_finds_an_independent_count_however_the_list_reaches_it():
    """The guard is live: a count of the list read directly, through a
    helper that returns it, through a parameter, or beside a call of the
    account, is each found; reading through the account is not."""
    planted = '''
def _unmet_item_ledger(unmet, rds):
    return {"items": [u for u in unmet]}

def _latest(gate):
    for key, _w in (("unmet_final", 1), ("unmet_after", 2)):
        if key in gate:
            return list(gate.get(key) or []), "t"

def direct(st):
    return len(st.data["delivery_gate"].get("unmet_final") or [])

def via_return(gate):
    unmet, _tree = _latest(gate)
    return sorted(u["item_index"] for u in unmet)

def via_param(unmet):
    return [u for u in unmet if u.get("by")]

def caller(gate):
    return via_param(gate["unmet_after"])

def beside_the_account(gate):
    _unmet_item_ledger(gate["unmet_final"], ())
    return sum(1 for u in gate["unmet_final"])

def through_the_account(gate):
    return len(_unmet_item_ledger(gate["unmet_final"], ())["items"])

def writer(gate, v):
    gate["unmet_final"] = [u for u in gate["unmet_final"] if u != v]
'''
    assert [n for n, _l in _unmet_list_readers(planted)] == [
        "direct", "via_return", "via_param", "beside_the_account"]
