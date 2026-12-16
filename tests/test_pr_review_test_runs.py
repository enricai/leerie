"""A judgment worker's test runner runs only the test files it names (issue
#1011; DESIGN §9 *An advisory whole-PR review feeds the final conformer*).

The pr_reviewer was granted the canonical runner with any arguments, and
"run it on specific test files, never on the whole suite" stood only in its
user message. On one run it ran the runner over a whole source directory and
over a filename prefix matching 474 files, ~118 of its 148 minutes, each
review holding the delivery re-drive's re-decision. Now the forbidden-command
hook refuses a runner run whose operands are not test files it names, and the
reviewer's user message carries what leerie already measured.

Driven as the CLI runs it: the real `_run_pr_review` on a real git repository
(only `claude_p` stubbed); inside the reviewer's own checkout, the settings
are built exactly as `claude_p` builds them (`_worker_guard` for the call's
own tools and worker) and the real hook script those settings name decides
real PreToolUse events. Synthetic names throughout."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from tests.conftest import run_git_out
from tests.test_finalize_evidence import EFFORTS, MODELS, _review_env
from tests.test_reader_shell_grant import _decide
from tests.test_run_final_conformance import env  # noqa: F401
from tests.test_tree_reader_tools import _hook_commands

DENIED = {
    "a directory": "python3 -m pytest tests/",
    "a prefix naming no file, behind timeout":
        "timeout 590 python3 -m pytest tests/test_",
    "a prefix as an option's value": "python3 -m pytest -x tests/test_",
    "a glob": "python3 -m pytest 'tests/test_*.py'",
    "a name filter alone": "python3 -m pytest -k login",
    "a nested directory": "pytest tests/unit",
    "a source directory through sh -c": "sh -c 'pytest src'",
    "a file then a directory": "pytest tests/test_a.py; pytest src",
    "a helper that is no test file": "pytest tests/helpers.py",
    "a glob as an option's value": "pytest tests/test_a.py -x tests/*.py",
}
GRANTED = {
    "two named files": "python3 -m pytest tests/test_a.py tests/test_b.py",
    "a case and a name filter": "pytest -q tests/test_a.py::test_x -k login",
    "a file from its directory": "cd tests && pytest test_a.py",
    "a parametrized case": "pytest 'tests/test_a.py::test_x[1]'",
    "a name filter glob beside a file": "pytest tests/test_a.py -k 'test_*'",
}


def _commit_tests(staging: Path) -> None:
    """The reviewed commit holds test files, a helper and a nested test
    directory, plus a source directory."""
    for rel, text in {"tests/test_a.py": "def test_x():\n    pass\n",
                      "tests/test_b.py": "def test_y():\n    pass\n",
                      "tests/helpers.py": "X = 1\n",
                      "tests/unit/test_c.py": "def test_z():\n    pass\n",
                      "src/mod.py": "Y = 2\n"}.items():
        (staging / rel).parent.mkdir(parents=True, exist_ok=True)
        (staging / rel).write_text(text)
    run_git_out(staging, "add", "-A")
    run_git_out(staging, "commit", "-qm", "tests",
                config=("user.email=t@t", "user.name=t"))


def _review(leerie, env, monkeypatch, commands: dict[str, str]):  # noqa: F811
    """The real `_run_pr_review`; the stubbed reviewer puts each of
    `commands` to the hook its settings carry, in its own checkout."""
    monkeypatch.setattr(leerie, "_blt_verbs", lambda _r: [])
    monkeypatch.setattr(leerie, "_canonical_test_command",
                        lambda _r, *a: "python3 -m pytest")
    _review_env(env)
    st = env["st"]
    staging = leerie._staging_path(env["run_dir"])
    _commit_tests(staging)
    tree = run_git_out(staging, "rev-parse", "HEAD^{tree}")
    # The ledger: two files measured on the reviewed tree (one failing), one
    # on another tree and listed without a result by a red run on the
    # reviewed one, and one that the reviewed commit does not hold.
    st.data["test_ledger"] = {
        "0" * 40: {"tests/unit/test_c.py": True, "tests/gone.py": False},
        tree: {"tests/test_a.py": True, "tests/test_b.py": False,
               "tests/unit/test_c.py": None},
    }
    st.save()
    seen: dict = {}

    async def fake(**kw):
        cwd = Path(kw["cwd"])
        guard = leerie._worker_guard(kw["allowed_tools"], st.repo_root,
                                     st.data, worker=kw["schema_key"])
        (hook,) = [c for c in _hook_commands(json.loads(guard["settings"]))
                   if str(leerie.FORBIDDEN_COMMAND_HOOK) in c]
        seen["decisions"] = {k: _decide(hook, cwd, c)
                             for k, c in commands.items()}
        seen["notices"] = guard["notices"]
        seen["kw"] = kw
        return {"findings": []}
    monkeypatch.setattr(leerie, "claude_p", fake)
    asyncio.run(leerie._run_pr_review(
        env["run_dir"], st, env["caps"], MODELS, EFFORTS))
    return seen


def test_the_reviewer_cannot_sweep_with_its_runner(env, monkeypatch):  # noqa: F811
    leerie = env["leerie"]
    seen = _review(leerie, env, monkeypatch, DENIED)
    assert seen["kw"]["schema_key"] == "pr_reviewer"
    reasons = {}
    for name, decision in seen["decisions"].items():
        assert decision is not None, f"{name}: let through"
        assert decision["permissionDecision"] == "deny", name
        reason = decision["permissionDecisionReason"]
        assert reason.endswith(leerie._test_run_notice()), name
        reasons[name] = reason.split(" — ", 1)[0]
    # The refusal names the word and why.
    assert reasons["a directory"] == "`tests/` is a directory"
    assert reasons["a prefix naming no file, behind timeout"] == \
        "`tests/test_` names no file"
    assert reasons["a prefix as an option's value"] == \
        "`tests/test_` is a filename prefix"
    assert reasons["a glob"] == "`tests/test_*.py` is a glob"
    assert reasons["a glob as an option's value"] == "`tests/*.py` is a glob"
    assert reasons["a name filter alone"] == "the run names no test file"
    assert reasons["a source directory through sh -c"] == "`src` is a directory"
    assert reasons["a helper that is no test file"] == \
        "`tests/helpers.py` is not a test file"
    # The notice goes with the grant (#292).
    assert leerie._test_run_notice() in seen["notices"]


def test_the_reviewer_runs_the_test_files_it_names(env, monkeypatch):  # noqa: F811
    leerie = env["leerie"]
    seen = _review(leerie, env, monkeypatch, GRANTED)
    for name, decision in seen["decisions"].items():
        assert decision is not None, name
        assert decision["permissionDecision"] == "allow", (name, decision)


def test_the_review_message_carries_leeries_own_results(
        env, monkeypatch):  # noqa: F811
    leerie = env["leerie"]
    seen = _review(leerie, env, monkeypatch, {})
    up = seen["kw"]["user_prompt"]
    block = up[up.index("LEERIE'S OWN TEST RESULTS"):up.index("Review this PR")]
    lines = [ln for ln in block.splitlines() if ln.startswith("- ")]
    # Failing first; each marked by the tree it was measured on; a file the
    # reviewed commit does not hold is not shown.
    assert lines == [
        "- `tests/test_b.py`: FAILED (on this commit)",
        "- `tests/test_a.py`: passed (on this commit)",
        "- `tests/unit/test_c.py`: passed (on another tree)",
    ]
    assert "runs only test files you name by path" in up


def test_only_a_worker_granted_the_runner_gets_the_check(leerie, tmp_path,
                                                         monkeypatch):
    """The converse: an acting worker (bare `Bash`) and a judgment worker
    with no runner grant carry no test-run check."""
    monkeypatch.setattr(leerie, "_blt_verbs", lambda _r: [])
    monkeypatch.setattr(leerie, "_canonical_test_command",
                        lambda _r, *a: "python3 -m pytest")
    tools, _, _ = leerie._pr_review_tools(tmp_path, tmp_path)
    assert leerie._test_runs_payload(tools, tmp_path) == {
        "runners": [["pytest"]], "globs": []}
    assert leerie._test_runs_payload(leerie.ACT_TOOLS, tmp_path) is None
    assert leerie._test_runs_payload(leerie.INSPECT_TOOLS, tmp_path) is None


@pytest.mark.parametrize("canonical,command,refused", [
    ("npx vitest run", "npx vitest run web/src/foo", True),
    ("npx vitest run", "npx vitest run --dir web/src", True),
    ("npx vitest run", "npx vitest run web/src/foo.test.ts -t adds", False),
])
def test_the_rule_reads_paths_not_a_runner(leerie, tmp_path, monkeypatch,
                                           canonical, command, refused):
    """Another language's runner: the same rule, keyed on paths."""
    for n in ("foo.test.ts", "foobar.test.ts"):
        (tmp_path / "web" / "src").mkdir(parents=True, exist_ok=True)
        (tmp_path / "web" / "src" / n).write_text("")
    monkeypatch.setattr(leerie, "_blt_verbs", lambda _r: [])
    monkeypatch.setattr(leerie, "_canonical_test_command",
                        lambda _r, *a: canonical)
    tools, _, _ = leerie._pr_review_tools(tmp_path, tmp_path)
    runs = leerie._test_runs_payload(tools, tmp_path)
    got = leerie._test_run_refusal(command, runs, root=str(tmp_path),
                                   cwd=str(tmp_path))
    assert (got is not None) is refused, got
