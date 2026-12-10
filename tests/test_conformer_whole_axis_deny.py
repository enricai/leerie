"""A conformer cannot re-run a whole axis, and code enforces it (DESIGN §9,
#1051).

The orchestrator measures build and lint in the conformer's tree and hands it
the result in `BLT_RESULTS:`; the conformer's prompt says not to run a whole
axis. That rule used to be held by the prompt alone for build and lint, and
code saw a violation only afterwards, in the transcript. Measured on one
repository: every flagged run was the repo's own lint command with flags or
a pipe after it — the first two incident shapes below are verbatim.

Pinned by executing the real path: the REAL `claude_p` with only `_invoke`
stubbed (its `--disallowedTools`, its prompt and its `--settings`), and the
REAL hook process run from that `--settings`, deciding each command.
"""
from __future__ import annotations

import asyncio
import json
import shlex
import subprocess
import types

import pytest

from tests.conftest import fake_run_dir, fake_state_root

# Verbatim from the conformer transcripts that motivated the fix.
INCIDENT_SHAPES = [
    "pnpm run lint --max-diagnostics=500 2>&1 | grep -E \"^\\S+:[0-9]+:[0-9]+ \""
    " | grep -v noNonNull | head",
    "git log -1 --stat; pnpm run lint 2>&1 | grep -B3 -A15 -i \"error\" "
    "| head -40",
]


def _repo(tmp_path, cfg: dict[str, str]):
    root = tmp_path / "repo"
    (root / ".leerie").mkdir(parents=True)
    (root / ".leerie" / "config.toml").write_text(
        "".join(f'{k} = "{v}"\n' for k, v in cfg.items()))
    return root


def _spawn(leerie, monkeypatch, repo_root, *, schema_key, data=None):
    """`(argv, user prompt)` from the REAL `claude_p`, only `_invoke`
    stubbed."""
    captured: dict = {}

    async def fake_invoke(cmd, cwd, timeout, sid, leerie_dir, verbosity,
                          stdin_data=None, **_kw):
        captured["cmd"] = list(cmd)
        captured["stdin"] = stdin_data
        return {"type": "result", "subtype": "success", "is_error": False,
                "result": "{}", "structured_output": {"categories": []}}

    st = types.SimpleNamespace(
        path=fake_run_dir() / "state.json", state_root=fake_state_root(),
        run_dir=fake_run_dir(), repo_root=repo_root,
        data={"verbosity": "quiet", **(data or {})}, run_id="r1",
        bump_workers=lambda *a, **k: None,
        add_telemetry=lambda *a, **k: None)
    monkeypatch.setattr(leerie, "_invoke", fake_invoke)
    monkeypatch.setattr(leerie, "_capture_call", lambda *a, **k: None)
    monkeypatch.setattr(
        leerie, "_append_system_prompt_file_supported", lambda: False)
    asyncio.run(leerie.claude_p(
        "u", "s", schema_key=schema_key,
        cwd="/leerie-state/runs/r1/worktrees/w",
        allowed_tools=leerie.ACT_TOOLS, max_turns=40, autonomous=True,
        caps=dict(leerie.DEFAULT_CAPS), st=st, model="sonnet", sid="t"))
    return captured["cmd"], captured["stdin"] or ""


def _deny_rules(argv) -> list[str]:
    return argv[argv.index("--disallowedTools") + 1].split(",")


def _hook_decision(argv, command: str, cwd) -> str | None:
    """The deny reason the REAL forbidden-command hook process gives
    `command`, or None when it lets the call through."""
    settings = json.loads(argv[argv.index("--settings") + 1])
    hooks = [h["command"] for entry in settings["hooks"]["PreToolUse"]
             for h in entry["hooks"]
             if "forbidden-command-hook.py" in h["command"]]
    assert len(hooks) == 1, settings
    r = subprocess.run(
        shlex.split(hooks[0]), text=True, capture_output=True, timeout=120,
        input=json.dumps({"tool_name": "Bash", "cwd": str(cwd),
                          "tool_input": {"command": command}}))
    assert r.returncode == 0, r.stderr
    if not r.stdout.strip():
        return None
    out = json.loads(r.stdout)["hookSpecificOutput"]
    return (out["permissionDecisionReason"]
            if out["permissionDecision"] == "deny" else None)


def _notices(prompt: str) -> list[str]:
    return [line for line in prompt.splitlines()
            if line.startswith("NOTE FROM ORCHESTRATOR:")
            and "BLT_RESULTS" in line]


JS = {"build": "pnpm run build", "lint": "pnpm run lint", "test": "pnpm test"}


def test_the_conformer_spawn_carries_rules_notice_and_hook(
        leerie, monkeypatch, tmp_path):
    root = _repo(tmp_path, JS)
    argv, prompt = _spawn(leerie, monkeypatch, root, schema_key="conformer")
    rules = _deny_rules(argv)
    for rule in ("Bash(pnpm run build)", "Bash(pnpm build)",
                 "Bash(pnpm run lint)", "Bash(pnpm lint)"):
        assert rule in rules, rules
    # One notice, naming every axis' command, paired with the deny (#292).
    assert _notices(prompt) == [
        "NOTE FROM ORCHESTRATOR: " + leerie.WHOLE_AXIS_NOTICE.format(
            cmds="`pnpm run build`, `pnpm run lint`, `pnpm test`",
            max=leerie.WHOLE_AXIS_SELECTION_MAX)]


@pytest.mark.parametrize("command", INCIDENT_SHAPES + [
    "pnpm lint",
    "yarn lint --fix",
    "timeout 300 pnpm run lint",
    "bash -c 'pnpm run lint'",
    "pnpm run lint -- --write",
    "pnpm run lint .",
])
def test_the_hook_denies_a_whole_lint_run(leerie, monkeypatch, tmp_path,
                                          command):
    root = _repo(tmp_path, JS)
    argv, _ = _spawn(leerie, monkeypatch, root, schema_key="conformer")
    reason = _hook_decision(argv, command, root)
    assert reason is not None, command
    assert reason.startswith("whole lint run of `pnpm run lint` — "), reason
    assert "BLT_RESULTS" in reason


@pytest.mark.parametrize("command", [
    "pnpm run lint src/a.ts",
    "pnpm run lint -- src/a.ts src/b.ts",
    "pnpm exec biome check src/a.ts",
    "pnpm lint:fix",
    "pnpm run typecheck",
    "git status",
])
def test_the_hook_lets_a_scoped_run_through(leerie, monkeypatch, tmp_path,
                                            command):
    root = _repo(tmp_path, JS)
    argv, _ = _spawn(leerie, monkeypatch, root, schema_key="conformer")
    assert _hook_decision(argv, command, root) is None, command


def test_the_build_axis_is_denied_with_its_own_reason(leerie, monkeypatch,
                                                      tmp_path):
    root = _repo(tmp_path, JS)
    argv, _ = _spawn(leerie, monkeypatch, root, schema_key="conformer")
    reason = _hook_decision(argv, "npm run build 2>&1 | tail -20", root)
    assert reason is not None
    assert reason.startswith("whole build run of `pnpm run build` — ")


@pytest.mark.parametrize("cfg,whole,scoped", [
    # Flags never decide it: the canonical command's own flags are not
    # required, and a worker's flags do not scope a run.
    ({"lint": "cargo clippy --all-targets -- -D warnings"},
     ["cargo clippy", "cargo clippy --all-targets -- -D warnings"],
     ["cargo clippy -p sub_crate"]),
    ({"lint": "ruff check ."},
     ["ruff check", "ruff check --fix ."], ["ruff check src/a.py"]),
    ({"build": "tsc --noEmit -p tsconfig.json"},
     ["tsc --noEmit"], ["tsc --noEmit src/a.ts"]),
    ({"lint": "bundle exec rubocop"},
     ["bundle exec rubocop -A"], ["bundle exec rubocop app/a.rb"]),
    ({"build": "./gradlew build"},
     ["./gradlew build --info"], ["./gradlew :app:build"]),
])
def test_one_rule_for_every_toolchain(leerie, monkeypatch, tmp_path, cfg,
                                      whole, scoped):
    root = _repo(tmp_path, cfg)
    argv, _ = _spawn(leerie, monkeypatch, root, schema_key="conformer")
    for c in whole:
        assert _hook_decision(argv, c, root) is not None, c
    for c in scoped:
        assert _hook_decision(argv, c, root) is None, c


@pytest.mark.parametrize("worker", ["implementer", "falsifier"])
def test_no_other_worker_is_denied_the_axes(leerie, monkeypatch, tmp_path,
                                            worker):
    """The implementer's prompt has it lint before committing, and a call
    with no measurement handed is not bounded (a delivery re-drive's
    implementer session is: `tests/test_redrive_whole_axis_bound.py`)."""
    root = _repo(tmp_path, JS)
    argv, prompt = _spawn(leerie, monkeypatch, root, schema_key=worker)
    rules = _deny_rules(argv)
    assert [r for r in rules if "lint" in r or "build" in r] == []
    assert _notices(prompt) == []


def test_a_prescribed_whole_run_lifts_that_axis_only(leerie, monkeypatch,
                                                     tmp_path):
    root = _repo(tmp_path, JS)
    data = {"prescribed_procedure": {"is_prescribed": True,
                                     "commands": ["pnpm run lint"]}}
    assert leerie._prescribed_commands(data["prescribed_procedure"]) == {
        "pnpm run lint"}
    argv, prompt = _spawn(leerie, monkeypatch, root, schema_key="conformer",
                          data=data)
    rules = _deny_rules(argv)
    assert "Bash(pnpm run lint)" not in rules
    assert "Bash(pnpm run build)" in rules
    assert _hook_decision(argv, "pnpm run lint", root) is None
    assert _hook_decision(argv, "pnpm run build", root) is not None
    assert _notices(prompt) == [
        "NOTE FROM ORCHESTRATOR: " + leerie.WHOLE_AXIS_NOTICE.format(
            cmds="`pnpm run build`, `pnpm test`",
            max=leerie.WHOLE_AXIS_SELECTION_MAX)]


def test_a_task_forbidden_axis_keeps_the_tasks_own_deny(leerie, monkeypatch,
                                                        tmp_path):
    """The orchestrator does not measure a command the task forbids, so the
    conformer is not told it was measured; the task's deny still holds."""
    root = _repo(tmp_path, JS)
    data = {"process_constraints": {"entries": [
        {"command": "pnpm run lint", "scope": "any",
         "evidence_quote": "never run the linter"}]}}
    argv, prompt = _spawn(leerie, monkeypatch, root, schema_key="conformer",
                          data=data)
    assert _notices(prompt) == [
        "NOTE FROM ORCHESTRATOR: " + leerie.WHOLE_AXIS_NOTICE.format(
            cmds="`pnpm run build`, `pnpm test`",
            max=leerie.WHOLE_AXIS_SELECTION_MAX)]
    reason = _hook_decision(argv, "pnpm run lint", root)
    assert reason == "forbidden command: pnpm run lint — the task forbids it"


def test_a_compound_canonical_command_denies_none_of_its_parts(
        leerie, monkeypatch, tmp_path):
    """`<install> && <build>` has no single whole run; denying its parts
    would refuse a conformer's own install."""
    root = _repo(tmp_path, {"build": "pnpm install && pnpm run build",
                            "lint": "pnpm run lint"})
    assert leerie._whole_axis_entries(root, {}) == [
        {"axis": "lint", "command": "pnpm run lint",
         "forms": ["pnpm run lint"], "globs": []}]
    argv, _ = _spawn(leerie, monkeypatch, root, schema_key="conformer")
    assert _hook_decision(argv, "pnpm install", root) is None
    assert _hook_decision(argv, "pnpm run lint", root) is not None


def test_a_repo_with_no_build_or_lint_has_only_its_test_axis(
        leerie, monkeypatch, tmp_path):
    root = _repo(tmp_path, {"build": "", "lint": "", "test": "pytest"})
    argv, prompt = _spawn(leerie, monkeypatch, root, schema_key="conformer")
    assert _notices(prompt) == [
        "NOTE FROM ORCHESTRATOR: " + leerie.WHOLE_AXIS_NOTICE.format(
            cmds="`pytest`", max=leerie.WHOLE_AXIS_SELECTION_MAX)]
    assert leerie._whole_axis_entries(root, {}) == [
        {"axis": "test", "command": "pytest", "forms": ["pytest"],
         "globs": []}]


def test_a_repo_with_no_axis_command_has_no_axis_deny(leerie, monkeypatch,
                                                      tmp_path):
    root = _repo(tmp_path, {"build": "", "lint": "", "test": ""})
    argv, prompt = _spawn(leerie, monkeypatch, root, schema_key="conformer")
    assert _notices(prompt) == []
    assert leerie._whole_axis_entries(root, {}) == []
