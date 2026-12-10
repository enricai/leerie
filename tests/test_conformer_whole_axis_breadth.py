"""A conformer's whole-axis run is judged by its breadth, not its spelling
(DESIGN §9 *A conformer cannot re-run a whole axis, and code enforces it*,
#1069).

#1051 denied a conformer's bare build or lint command; any operand at all
made a run "scoped". An acceptance-repair round then built a 388-file list
with a pattern search over the test directory and ran `<runner> run $files`:
a whole test axis the orchestrator measures itself, which the spelling rule
let through. A run is the axis's when its selection is empty, built by the
shell when it runs, or reaches more than `WHOLE_AXIS_SELECTION_MAX` files.

Pinned on the real path: the REAL `claude_p` with only `_invoke` stubbed,
and the REAL hook process from its `--settings` deciding each command in a
real git repository.
"""
from __future__ import annotations

import json
import subprocess

import pytest

from tests.test_conformer_whole_axis_deny import _hook_decision, _spawn

N_FILES = 25


def _git_repo(tmp_path, scripts: dict[str, str]):
    """A git work tree with `N_FILES` test files under `test/`, as many
    source files under `src/`, `package.json` scripts `scripts`, and its
    lint and test commands declared as those scripts' calls."""
    root = tmp_path / "repo"
    (root / "test").mkdir(parents=True)
    (root / "src").mkdir()
    (root / ".leerie").mkdir()
    (root / ".leerie" / "config.toml").write_text(
        'build = ""\nlint = "pnpm run lint"\ntest = "pnpm test"\n')
    for i in range(N_FILES):
        (root / "test" / f"a{i}.test.ts").write_text("x\n")
        (root / "src" / f"s{i}.ts").write_text("x\n")
    (root / "package.json").write_text(json.dumps({"scripts": scripts}))
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "add", "-A"], check=True)
    return root


SCRIPTS = {"test": "vitest run", "lint": "eslint ."}


def _tests(n: int) -> str:
    return " ".join(f"test/a{i}.test.ts" for i in range(n))


# The incident's shape: a pattern-search file list, the runner in the
# background writing to a scratch file.
INCIDENT = ("files=$(grep -rl describe test/); "
            "npx vitest run $files > run.log 2>&1 &")


@pytest.mark.parametrize("command,axis", [
    (INCIDENT, "test"),
    ("npx vitest run $(grep -rl describe test/)", "test"),
    ("npx vitest run `cat list.txt`", "test"),
    ("grep -rl describe test | xargs npx vitest run", "test"),
    ("grep -rl describe test | xargs -n50 pnpm vitest run --reporter dot",
     "test"),
    ("npx vitest run test/", "test"),
    ("npx vitest run 'test/**/*.test.ts'", "test"),
    (f"npx vitest run {_tests(21)}", "test"),
    (f"pnpm test -- {_tests(21)}", "test"),
    ("pnpm run lint src/", "lint"),
    ("pnpm exec eslint src", "lint"),
    ("npx eslint .", "lint"),
])
def test_a_run_reaching_the_axis_is_denied(leerie, monkeypatch, tmp_path,
                                           command, axis):
    root = _git_repo(tmp_path, SCRIPTS)
    argv, _ = _spawn(leerie, monkeypatch, root, schema_key="conformer")
    reason = _hook_decision(argv, command, root)
    assert reason is not None, command
    canon = {"test": "pnpm test", "lint": "pnpm run lint"}[axis]
    assert reason.startswith(f"whole {axis} run of `{canon}` — "), reason
    assert f"at most {leerie.WHOLE_AXIS_SELECTION_MAX}" in reason


@pytest.mark.parametrize("command", [
    "npx vitest run test/a1.test.ts",
    f"npx vitest run {_tests(20)}",
    "pnpm test -- test/a1.test.ts test/a2.test.ts",
    # A source directory holds no test file: it reaches no test.
    "npx vitest run src/",
    # A word naming no path narrows the run.
    'pnpm test -- -t "renders the header"',
    "pnpm run lint src/s1.ts",
    "npx eslint src/s1.ts src/s2.ts",
])
def test_a_targeted_run_goes_through(leerie, monkeypatch, tmp_path, command):
    root = _git_repo(tmp_path, SCRIPTS)
    argv, _ = _spawn(leerie, monkeypatch, root, schema_key="conformer")
    assert _hook_decision(argv, command, root) is None, command


def test_the_bound_is_the_count_of_files_reached(leerie, tmp_path):
    """The same selection words: one more test file under the directory
    tips it over the bound."""
    root = _git_repo(tmp_path, SCRIPTS)
    entries = leerie._whole_axis_entries(root, {})
    test = [e for e in entries if e["axis"] == "test"]
    assert test == [{"axis": "test", "command": "pnpm test",
                     "forms": ["pnpm test", "vitest run"], "globs": []}]
    sub = root / "test" / "unit"
    sub.mkdir()
    cap = leerie.WHOLE_AXIS_SELECTION_MAX
    for i in range(cap):
        (sub / f"u{i}.test.ts").write_text("x\n")
    assert leerie._whole_axis_hit("npx vitest run test/unit", test,
                                  cwd=str(root)) is None
    (sub / f"u{cap}.test.ts").write_text("x\n")
    assert leerie._whole_axis_hit("npx vitest run test/unit", test,
                                  cwd=str(root)) == test[0]


def test_the_conformer_is_told_the_bound_with_the_commands(
        leerie, monkeypatch, tmp_path):
    root = _git_repo(tmp_path, SCRIPTS)
    argv, prompt = _spawn(leerie, monkeypatch, root, schema_key="conformer")
    want = "NOTE FROM ORCHESTRATOR: " + leerie.WHOLE_AXIS_NOTICE.format(
        cmds="`pnpm run lint`, `pnpm test`",
        max=leerie.WHOLE_AXIS_SELECTION_MAX)
    assert want in prompt.splitlines()
    rules = argv[argv.index("--disallowedTools") + 1].split(",")
    # The script bodies' bare forms are rules too.
    assert "Bash(vitest run)" in rules and "Bash(eslint .)" in rules


def test_another_worker_keeps_only_the_suite_deny(leerie, monkeypatch,
                                                  tmp_path):
    """Only the conformer is handed `BLT_RESULTS:`; the implementer may run
    the incident's command, as before."""
    root = _git_repo(tmp_path, SCRIPTS)
    argv, _ = _spawn(leerie, monkeypatch, root, schema_key="implementer")
    assert _hook_decision(argv, INCIDENT, root) is None
