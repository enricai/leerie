"""Every worker handed the orchestrator's measurement is bounded by breadth,
not only the conformer (DESIGN §9 *A conformer cannot re-run a whole axis,
and code enforces it*, #1080).

Measured: a delivery re-drive implementer ran its test runner over a glob of
373 test files five times in one round. The whole-axis bound (#1069) was
keyed on the worker's name, and the re-drive implementer shares the subtask
implementer's name, so it fell outside — though its note carries the
ratchet's, merge checks' and CI's results and leerie measures staging again
after the round.

Pinned on the real path: the REAL `_redrive_drive` and the REAL
`_clean_tree_reasker` (with the session's `_redrive_session` keywords) over
the REAL `claude_p` with only `_invoke` stubbed, and the REAL hook process run
from the spawn's `--settings`, deciding each command.
"""
from __future__ import annotations

import ast
import asyncio
import subprocess
import types
from pathlib import Path

from tests.conftest import LEERIE_PY, fake_run_dir, fake_state_root
from tests.test_conformer_whole_axis_deny import (
    JS, _deny_rules, _hook_decision, _notices, _repo, _spawn)

GLOB_RUN = "vitest run 'src/**/*.test.ts' > out.txt 2>&1"
SCOPED_RUN = "vitest run src/a1.test.ts src/a2.test.ts"


def _measured_repo(tmp_path) -> Path:
    """A JS repo whose test script is `vitest run`, with more test files
    than `WHOLE_AXIS_SELECTION_MAX`."""
    root = _repo(tmp_path, JS)
    (root / "package.json").write_text(
        '{"scripts": {"test": "vitest run", "lint": "biome check",'
        ' "build": "tsc"}}')
    (root / "src").mkdir()
    for i in range(30):
        (root / "src" / f"a{i}.test.ts").write_text("x")
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "add", "-A"], check=True)
    return root


def _stub(leerie, monkeypatch, root) -> tuple[dict, types.SimpleNamespace]:
    captured: dict = {}

    async def fake_invoke(cmd, cwd, timeout, sid, leerie_dir, verbosity,
                          stdin_data=None, **_kw):
        captured["cmd"] = list(cmd)
        captured["stdin"] = stdin_data or ""
        return {"type": "result", "subtype": "success", "is_error": False,
                "result": "{}",
                "structured_output": {"status": "complete", "summary": "s"}}

    st = types.SimpleNamespace(
        path=fake_run_dir() / "state.json", state_root=fake_state_root(),
        run_dir=fake_run_dir(), repo_root=root,
        data={"verbosity": "quiet"}, run_id="r1",
        bump_workers=lambda *a, **k: None,
        add_telemetry=lambda *a, **k: None)
    monkeypatch.setattr(leerie, "_invoke", fake_invoke)
    monkeypatch.setattr(leerie, "_capture_call", lambda *a, **k: None)
    monkeypatch.setattr(
        leerie, "_append_system_prompt_file_supported", lambda: False)
    monkeypatch.setattr(leerie, "_implementer_base_prompt",
                        lambda *a, **k: ["Execute subtask `s1`."])
    return captured, st


def _assert_bounded(leerie, captured: dict, root: Path) -> None:
    argv, prompt = captured["cmd"], captured["stdin"]
    whole = _hook_decision(argv, GLOB_RUN, root)
    assert whole is not None and whole.startswith(
        "whole test run of `pnpm test` — "), whole
    assert f"at most {leerie.WHOLE_AXIS_SELECTION_MAX}" in whole
    assert _hook_decision(argv, "pnpm test", root) is not None
    assert _hook_decision(argv, "pnpm run lint", root) is not None
    # A targeted run still goes through: the bound is breadth, not a ban.
    assert _hook_decision(argv, SCOPED_RUN, root) is None
    assert "Bash(pnpm run lint)" in _deny_rules(argv)
    assert ("NOTE FROM ORCHESTRATOR: " + leerie.WHOLE_AXIS_NOTICE.format(
        cmds="`pnpm run build`, `pnpm run lint`, `pnpm test`",
        max=leerie.WHOLE_AXIS_SELECTION_MAX)) in prompt.splitlines()


def test_the_redrive_implementer_is_bounded(leerie, monkeypatch, tmp_path):
    """The incident's shape — the test runner over a glob of every test
    file, redirected to a scratch file — is denied to the re-drive
    implementer, as to the conformer."""
    root = _measured_repo(tmp_path)
    captured, st = _stub(leerie, monkeypatch, root)
    out = asyncio.run(leerie._redrive_drive(
        Path("/leerie-state/runs/r1"), st, dict(leerie.DEFAULT_CAPS), {},
        Path("/leerie-state/runs/r1/worktrees/staging"), ["s1"],
        "DELIVERY RE-DRIVE (round 1).", ge={}, effort="low",
        label="r1g0"))
    assert out == {"status": "complete", "summary": "s"}
    _assert_bounded(leerie, captured, root)


def test_a_redrive_reask_is_bounded_too(leerie, monkeypatch, tmp_path):
    """A re-ask is the same worker: it resumes with the session's keywords
    (`_redrive_session`), the bound among them."""
    root = _measured_repo(tmp_path)
    captured, st = _stub(leerie, monkeypatch, root)
    monkeypatch.setattr(leerie, "_log_session_id", lambda _p: "sess-1")
    reask = leerie._clean_tree_reasker(
        st, dict(leerie.DEFAULT_CAPS), log_sid="r1g0",
        cwd="/leerie-state/runs/r1/worktrees/staging",
        schema_key="implementer", system_prompt="s", model="sonnet",
        effort="low", max_turns=120,
        session_kw=leerie._redrive_session(["s1"], label="r1g0",
                                           bin_dir=None, db=False))
    asyncio.run(reask("commit or delete each line"))
    assert captured["cmd"][captured["cmd"].index("--resume") + 1] == "sess-1"
    _assert_bounded(leerie, captured, root)


def test_the_subtask_implementer_stays_unbounded(leerie, monkeypatch,
                                                 tmp_path):
    """Handed no axis result, the subtask implementer keeps its prompt's
    lint and only the whole-suite deny; the bound is the measurement's."""
    root = _measured_repo(tmp_path)
    argv, prompt = _spawn(leerie, monkeypatch, root,
                          schema_key="implementer")
    assert _hook_decision(argv, "pnpm run lint", root) is None
    assert _hook_decision(argv, GLOB_RUN, root) is None
    assert _notices(prompt) == []


# The subtask implementer's own calls: handed no axis result (its coverage
# and blocked re-drives come through `_settle_subtask` too, DESIGN §9).
_SUBTASK_IMPLEMENTER = {"_run_implementer", "_settle_subtask"}


def _implementer_calls() -> list[tuple[ast.AST, ast.Call]]:
    """Every `claude_p(...)` / `_clean_tree_reasker(...)` call with
    `schema_key="implementer"`, with its enclosing top-level function."""
    tree = ast.parse(Path(LEERIE_PY).read_text())
    out = []
    for fn in tree.body:
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for node in ast.walk(fn):
            if (isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name)
                    and node.func.id in ("claude_p", "_clean_tree_reasker")
                    and any(k.arg == "schema_key"
                            and isinstance(k.value, ast.Constant)
                            and k.value.value == "implementer"
                            for k in node.keywords)):
                out.append((fn, node))
    return out


def _is_redrive_session(v: ast.AST) -> bool:
    return (isinstance(v, ast.Call) and isinstance(v.func, ast.Name)
            and v.func.id == "_redrive_session")


def _takes_redrive_session(fn: ast.AST, call: ast.Call) -> bool:
    """The call is given the re-drive session: as `session_kw=` (a
    reasker), or field by field from a name `fn` binds to it only, its
    `measured=` that name's (`claude_p`, which takes no session)."""
    bound = {}
    for n in ast.walk(fn):
        if isinstance(n, ast.Assign):
            for t in n.targets:
                if isinstance(t, ast.Name):
                    bound.setdefault(t.id, []).append(n.value)
    for k in call.keywords:
        v = k.value
        if k.arg == "session_kw" and _is_redrive_session(v):
            return True
        if (k.arg == "measured" and isinstance(v, ast.Attribute)
                and v.attr == "measured" and isinstance(v.value, ast.Name)
                and bound.get(v.value.id)
                and all(_is_redrive_session(x)
                        for x in bound[v.value.id])):
            return True
    return False


def test_every_implementer_session_handed_a_measurement_is_bounded(leerie):
    """No implementer call can fall outside the rule: every one but the
    subtask implementer's own takes the re-drive session's keywords, and
    those carry the bound."""
    calls = _implementer_calls()
    assert {f.name for f, _c in calls} >= _SUBTASK_IMPLEMENTER | {
        "_redrive_drive"}, calls
    outside = [(f.name, c.lineno) for f, c in calls
               if f.name not in _SUBTASK_IMPLEMENTER
               and not _takes_redrive_session(f, c)]
    assert outside == []
    assert leerie._redrive_session(
        ["s1"], label="l", bin_dir=None, db=False).measured is True
