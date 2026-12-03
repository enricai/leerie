"""Every subtask worktree path comes from `_subtask_worktree_path`.

Since subtask worktrees became run-id-prefixed (`worktrees/<run-id[:12]>-
<sid>`, `_worktree_dirname`), a path joined by hand as `worktrees / <sid>`
names a directory no real run has. The coverage re-drive did exactly that:
it found "no worktree" for every subtask, settled each one `unmeasured`, and
so never re-drove anything on a real run, while its tests — whose fixture
was built at the same hand-joined path — stayed green.

The rule, checked on the AST: a join onto a run's worktrees directory —
`_run_worktrees(...) / X`, or a hand-spelled `... / "worktrees" / X` or
`... / f"worktrees.{alias}" / X` (the layout before and after the workspace's
alias suffix) — may name a string literal, an f-string, a
`_worktree_dirname(...)` call, or the parameter `name` of the helper-worktree
builders (`ci-base`, `acceptance-eval`, ... — literal-derived, never a
subtask id) or a literal-valued module constant (`STORES_HOME_NAME`,
`SELFCHECK_COPIES_NAME`), or a git repository's own administrative directory
beneath its common dir (`common / "worktrees" / <admin name>`,
`_admin_dir_of`: git's namespace, not leerie's). Anything else is a
hand-built subtask path and must go through the helper."""
from __future__ import annotations

import ast

from tests.conftest import LEERIE_PY

# The helper-worktree builders' parameter: always a literal-derived name.
_ALLOWED_NAMES = {"name", "STORES_HOME_NAME", "SELFCHECK_COPIES_NAME"}


def _is_worktrees_call(call: ast.Call) -> bool:
    f = call.func
    return (isinstance(f, ast.Attribute) and f.attr == "_run_worktrees") or \
        (isinstance(f, ast.Name) and f.id == "_run_worktrees")


def _names_worktrees(node: ast.expr) -> bool:
    """A literal `"worktrees"`, `"worktrees.<x>"` or an f-string opening
    with `worktrees.`: a run's worktrees directory spelled by hand."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value == "worktrees" or node.value.startswith("worktrees.")
    if isinstance(node, ast.JoinedStr) and node.values:
        first = node.values[0]
        return (isinstance(first, ast.Constant)
                and str(first.value).startswith("worktrees."))
    return False


def _offending_joins(source: str) -> list[tuple[int, str]]:
    out: list[tuple[int, str]] = []
    for node in ast.walk(ast.parse(source)):
        if not (isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div)):
            continue
        left = node.left
        hand = (isinstance(left, ast.BinOp) and isinstance(left.op, ast.Div)
                and _names_worktrees(left.right))
        if not (hand or (isinstance(left, ast.Call)
                         and _is_worktrees_call(left))):
            continue
        right = node.right
        if isinstance(right, (ast.Constant, ast.JoinedStr)):
            continue
        if (isinstance(right, ast.Call) and isinstance(right.func, ast.Name)
                and right.func.id == "_worktree_dirname"):
            continue
        if isinstance(right, ast.Name) and right.id in _ALLOWED_NAMES:
            continue
        if hand and isinstance(left.left, ast.Name) and left.left.id == "common":
            continue
        out.append((node.lineno, ast.unparse(node)))
    return out


def test_no_hand_built_subtask_worktree_path():
    bad = _offending_joins(LEERIE_PY.read_text())
    assert bad == [], (
        "join `worktrees / <sid>` by hand names the pre-prefix layout; use "
        f"_subtask_worktree_path(leerie_dir, sid): {bad}")


def test_the_rule_flags_the_shape_it_exists_for():
    # The coverage re-drive's original line, and the variable spellings a
    # subtask id goes by in this file.
    for line in ('t = Path(leerie_dir) / "worktrees" / sid',
                 't = leerie_dir / "worktrees" / s',
                 't = str(Path(d) / "worktrees" / subtask_id)',
                 't = run_dir / f"worktrees.{alias}" / sid',
                 't = Path(d) / "worktrees.app" / sid',
                 't = leerie._run_worktrees(Path(leerie_dir)) / sid',
                 't = leerie._run_worktrees(leerie_dir) / s',
                 't = str(leerie._run_worktrees(Path(d)) / subtask_id)'):
        assert _offending_joins(line), line
    for line in ('t = st.run_dir / "worktrees" / name',
                 't = d / "worktrees" / "staging"',
                 't = d / "worktrees" / f"integ-{sid}-{name}"',
                 't = d / "worktrees" / _worktree_dirname(d.name, sid)',
                 't = leerie._run_worktrees(st.run_dir) / name',
                 't = leerie._run_worktrees(d) / "staging"',
                 't = leerie._run_worktrees(d) / f"integ-{sid}-{name}"',
                 't = leerie._run_worktrees(d) / _worktree_dirname(d.name, sid)'):
        assert not _offending_joins(line), line


def test_helper_matches_the_script_layout(leerie, tmp_path):
    run_dir = tmp_path / "runs" / "20261028-abcdef-cov"
    got = leerie._subtask_worktree_path(run_dir, "feat-001")
    assert got == leerie._run_worktrees(run_dir) / "20261028-abc-feat-001"


def test_a_git_admin_directory_is_not_a_subtask_path():
    """`_admin_dir_of`'s join names git's own `worktrees/<admin>` beneath a
    repository's common dir, which leerie never names a subtask by."""
    assert _offending_joins('d = common / "worktrees" / n') == []
    assert _offending_joins('d = leerie_dir / "worktrees" / n')
    assert _offending_joins('d = leerie._run_worktrees(leerie_dir) / n')
