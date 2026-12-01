"""`_staging_path` is the one spelling of the staging worktree path."""
from __future__ import annotations

import ast
from pathlib import Path

LEERIE_PY = Path(__file__).resolve().parent.parent / "orchestrator" / "leerie.py"


def test_helper_returns_run_worktrees_alias_staging(leerie, tmp_path):
    assert leerie._staging_path(tmp_path, "abc") == tmp_path / "worktrees.abc" / "staging"


def test_helper_accepts_str_run_dir(leerie, tmp_path):
    assert leerie._staging_path(str(tmp_path), "x") == tmp_path / "worktrees.x" / "staging"


def test_no_hand_built_staging_literal():
    tree = ast.parse(LEERIE_PY.read_text())
    helper = next(n for n in ast.walk(tree)
                  if isinstance(n, ast.FunctionDef) and n.name == "_staging_path")
    inside = {id(n) for n in ast.walk(helper)}
    bad = []
    for n in ast.walk(tree):
        if id(n) in inside:
            continue
        if (isinstance(n, ast.BinOp) and isinstance(n.op, ast.Div)
                and isinstance(n.right, ast.Constant) and n.right.value == "staging"):
            bad.append(n.lineno)
        elif (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
              and n.func.attr == "joinpath"
              and any(isinstance(a, ast.Constant) and a.value == "staging" for a in n.args)):
            bad.append(n.lineno)
        elif isinstance(n, ast.JoinedStr):
            vals = [v.value for v in n.values if isinstance(v, ast.Constant)]
            if any(isinstance(v, str) and v.endswith("/staging") for v in vals):
                bad.append(n.lineno)
    assert not bad, f"hand-built staging path at lines {bad}"
