"""A whole-suite forbid denies a flags-only bare runner (issue #582; DESIGN
§9 *A command the task forbids*, *Scope*: "the bare runner, a flags-only
runner, or a runner aimed at a test root").

A flags-only run (`pytest -x`, `pytest -q -n 4`) collects the whole suite
but matches none of the CLI deny globs: a `<runner> -*` glob would also deny
`pytest -q tests/test_x.py` (`tests/test_full_suite_ownership.py` pins that
no such rule exists). The layer that carries this spelling is the matcher
`_forbidden_command_hit`, read by the PreToolUse hook a worker's Bash call
passes through and by `_blt_shell_argv`, the gate on every repository
command leerie itself runs. Both are driven here on their real paths: the
hook as the exact process `_forbidden_command_hook_settings` installs, fed a
PreToolUse event on stdin.
"""
from __future__ import annotations

import json
import shlex
import subprocess

import pytest

FORBID = [{"command": "pytest", "scope": "whole_suite",
           "test_roots": ["tests"]}]

# Flags only, including value-taking flags whose value is no operand
# (`-n 4`, `-p no:cacheprovider`), the module spelling and a wrapped,
# piped run. Each collects the whole suite.
WHOLE = [
    "pytest -x",
    "pytest -q -n 4",
    "pytest -p no:cacheprovider -x",
    "python3 -m pytest -x",
    "timeout 590 pytest -x -q 2>&1 | tail -15",
]
# The converse: a run naming test files is still allowed.
SCOPED = [
    "pytest tests/test_a.py -x",
    "pytest -q -n 4 tests/test_a.py",
    "python3 -m pytest -x tests/test_a.py tests/test_b.py",
]


def _hook(leerie, command: str) -> str:
    settings = json.loads(leerie._forbidden_command_hook_settings(FORBID))
    argv = shlex.split(settings["hooks"]["PreToolUse"][0]["hooks"][0]
                       ["command"])
    event = {"hook_event_name": "PreToolUse", "tool_name": "Bash",
             "tool_input": {"command": command}}
    r = subprocess.run(argv, input=json.dumps(event), capture_output=True,
                       text=True, timeout=120)
    assert r.returncode == 0, r.stderr
    return r.stdout


@pytest.mark.parametrize("command", WHOLE)
def test_hook_denies_a_flags_only_runner(leerie, command):
    out = json.loads(_hook(leerie, command))["hookSpecificOutput"]
    assert out["permissionDecision"] == "deny"
    assert out["permissionDecisionReason"] == (
        "forbidden command: pytest — the task forbids it")


@pytest.mark.parametrize("command", SCOPED)
def test_hook_allows_a_file_scoped_run(leerie, command):
    assert _hook(leerie, command) == ""


@pytest.mark.parametrize("command", WHOLE)
def test_leerie_gate_refuses_a_flags_only_runner(leerie, command):
    with pytest.raises(leerie.ForbiddenByTask) as e:
        leerie._blt_shell_argv(command, FORBID)
    assert e.value.hit == "pytest"


@pytest.mark.parametrize("command", SCOPED)
def test_leerie_gate_runs_a_file_scoped_run(leerie, command):
    assert leerie._blt_shell_argv(command, FORBID) == ["bash", "-c", command]
