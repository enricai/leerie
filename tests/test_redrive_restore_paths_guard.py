"""No later step of a re-drive round undoes a restore without it counting
(DESIGN §8 *A restore is the group's whoever was handed the case*; #1547).

#1528's fix held only the same-round follow-up to what the group's commit
restored; the record it was held to was written afresh on every pass of the
verdict that had not followed, so a hand-back's commit replaced it and gave a
restored case back unchecked. The paths that change a group's tree after its
commit are found here by what they are in the code, never by a list: a step
of `_redrive_group_verdict` that moves the group's head (`_redrive_step(...,
moves_to=...)`) and a hand-back (`_redrive_hand_back`), which drives the
worker again and re-enters the verdict. A new such path is covered or this
fails:

- the record of what the round restored has one writer, the helper that
  holds a measurement to it, so no pass can replace it;
- every head-moving step comes before the decision-point re-check, which
  measures again the commit the round is decided on when a step moved it;
- a hand-back carries the verdict record (and so the restores) into the
  verdict it re-enters.

The behaviour each guards is tests/test_redrive_unhanded_base_form_restore.py.
"""
from __future__ import annotations

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "orchestrator" / "leerie.py"
RECORD = "base_form_restores"
HELPER = "_redrive_restores_kept"


def _tree() -> ast.Module:
    return ast.parse(SRC.read_text())


def _parents(tree: ast.AST) -> dict[ast.AST, ast.AST]:
    return {c: p for p in ast.walk(tree) for c in ast.iter_child_nodes(p)}


def _enclosing(node: ast.AST, parents: dict) -> str | None:
    """The outermost function `node` is in."""
    name = None
    while node in parents:
        node = parents[node]
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            name = node.name
    return name


def _verdict(tree: ast.Module) -> ast.AsyncFunctionDef:
    [fn] = [n for n in tree.body if isinstance(n, ast.AsyncFunctionDef)
            and n.name == "_redrive_group_verdict"]
    return fn


def _calls(fn: ast.AST, name: str) -> list[ast.Call]:
    return [n for n in ast.walk(fn) if isinstance(n, ast.Call)
            and isinstance(n.func, ast.Name) and n.func.id == name]


def test_the_round_s_restores_have_one_writer():
    """A store of the record anywhere but the helper — a subscript
    assignment, a dict key (`update`, a literal), `setdefault`, a `pop`
    — could replace what an earlier commit of the round restored."""
    tree = _tree()
    parents = _parents(tree)
    writers: list[tuple[int, str | None]] = []
    for n in ast.walk(tree):
        if not (isinstance(n, ast.Constant) and n.value == RECORD):
            continue
        p = parents.get(n)
        store = (
            (isinstance(p, ast.Subscript) and isinstance(p.ctx, ast.Store))
            or (isinstance(p, ast.Dict) and n in p.keys)
            or (isinstance(p, ast.Call) and isinstance(p.func, ast.Attribute)
                and p.func.attr in ("setdefault", "update", "__setitem__",
                                    "pop")))
        if store:
            writers.append((n.lineno, _enclosing(n, parents)))
    assert writers, f"no writer of {RECORD!r} found: the guard reads nothing"
    assert {w for _l, w in writers} == {HELPER}, writers


def test_every_head_moving_step_is_measured_before_the_round_is_decided():
    """The decision-point re-check (`base_form_held()` when the round
    restored a case and this pass last measured another commit than
    `post_sha`) comes after every `_redrive_step(..., moves_to=)`
    of the verdict and before `_redrive_round_kept`: whatever moved the head
    last, the commit the round is decided on is measured against the
    round's restores."""
    fn = _verdict(_tree())
    moving = [c for c in _calls(fn, "_redrive_step")
              if any(k.arg == "moves_to" for k in c.keywords)]
    assert len(moving) >= 2, "the follow-up and the comment restore move it"
    checks = [n for n in ast.walk(fn) if isinstance(n, ast.If)
              and "_redrive_restored_cases" in ast.unparse(n.test)
              and "post_sha" in ast.unparse(n.test)
              and _calls(n, "base_form_held")]
    assert len(checks) == 1, "one decision-point re-check"
    [check] = checks
    [decide] = _calls(fn, "_redrive_round_kept")
    for c in moving:
        assert c.lineno < check.lineno, (
            f"a step moving the group's head at line {c.lineno} comes after "
            f"the re-check at line {check.lineno}: its commit is never held "
            "to the round's restores")
    assert check.lineno < decide.lineno
    # Each measurement of the group's commit goes through the helper.
    [held] = [n for n in ast.walk(fn) if isinstance(n, ast.AsyncFunctionDef)
              and n.name == "base_form_held"]
    assert _calls(held, HELPER)
    measured = _calls(fn, "_redrive_base_form_fixed")
    assert measured and all(
        any(c is m for m in ast.walk(held)) for c in measured), (
        "a base-form measurement of the group's commit outside "
        "`base_form_held` is held to no restore")


def test_a_hand_back_carries_the_round_s_restores_into_its_verdict():
    """`_redrive_hand_back` re-enters the verdict with the drive built from
    the record it is given: each call passes the verdict record spread
    (`{**vrec, ...}`), so the restores ride along, and the drive it builds
    drops no key but the entry keys and the head."""
    tree = _tree()
    fn = _verdict(tree)
    calls = _calls(fn, "_redrive_hand_back")
    assert calls
    for c in calls:
        spread = [a for a in c.args if isinstance(a, ast.Dict)]
        assert spread and any(
            k is None and isinstance(v, ast.Name) and v.id == "vrec"
            for k, v in zip(spread[0].keys, spread[0].values)), (
            f"line {c.lineno}: the hand-back is not given the verdict record")
    [hb] = [n for n in tree.body if isinstance(n, ast.AsyncFunctionDef)
            and n.name == "_redrive_hand_back"]
    src = ast.unparse(hb)
    assert "if k not in ('entry_keys', 'head')" in src, (
        "the hand-back's drive drops keys of the verdict record")
