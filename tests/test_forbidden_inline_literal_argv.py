"""#536: a list of string literals in inline interpreter code is one argv
(DESIGN §9 *A list of string literals in inline code is one argv*).

A task forbidding the full suite yields `pytest tests/` (`whole_suite`). Its
own prescribed check ran the tests through `node -e` with `spawnSync` and a
list argv, and the matcher read each string literal alone: the element
`"pytest"` became a runner with no operands — a whole-suite run — and the
scoped check was denied every round. A bare runner launched from inline code
must stay denied.
"""
from __future__ import annotations

import json
import subprocess
import sys

import pytest

FORBID = [{"command": "pytest tests/", "scope": "whole_suite"}]

ISSUE_CMD = (
    "node -e 'const c=require(\"child_process\");const r=c.spawnSync("
    "\"python3\",[\"-m\",\"pytest\",\"-q\",\"tests/test_a.py\","
    "\"tests/test_b.py\"],{stdio:\"inherit\"});process.exit(r.status)'")

# B1: scoped runs passed as a list argv — denied on 624fca17.
SCOPED_LIST = [
    ISSUE_CMD,
    "python3 -c \"import subprocess; "
    "subprocess.run(['pytest','tests/test_a.py'])\"",
    "node -e 'require(\"child_process\").spawnSync(\"pytest\","
    "[\"tests/test_a.py\"])'",
    "python3 -c \"import subprocess,sys; subprocess.run("
    "[sys.executable,'-m','pytest','tests/test_a.py'])\"",
    # A list bracket makes the command an element: a call's whole argument,
    # or the list after the command (amendment 2, B9).
    "python3 -c \"import subprocess; subprocess.run(['pytest','x'])\"",
    "python3 -c \"import subprocess; "
    "subprocess.run(('pytest','tests/a.py'))\"",
    "python3 -c \"import subprocess; "
    "subprocess.run(['pytest','tests/a.py'], cwd='.')\"",
    "node -e 'require(\"child_process\").spawnSync(\"pytest\", "
    "[\"tests/a.py\"])'",
]

# Amendment 2, B8: whole-suite runs a call's bare arguments or a list of
# command names carry. Each was allowed on 6866e760, where any literal after
# the command joined it into one argv; main denies each.
COMMAND_NOT_ELEMENT = [
    # A command and a mode or an encoding, not an argv.
    "python3 -c \"import os; print(os.popen('pytest', 'r').read())\"",
    "ruby -e 'IO.popen(\"pytest\", \"r\") { |f| puts f.read }'",
    "node -e 'require(\"child_process\").execSync(\"pytest\", \"utf8\")'",
    # A list of command names, run one by one: not a call's whole argument.
    "python3 -c \"import os; [os.system(c) for c in ['pytest', 'ruff']]\"",
    "node -e '[\"pytest\", \"ruff\"].forEach("
    "c => require(\"child_process\").execSync(c))'",
    "python3 -c \"import os; [os.system(c) for c in ('pytest', 'ruff')]\"",
    "python3 -c \"import os; list(map(os.system, ['pytest','ruff']))\"",
    "node -e 'Promise.all([\"pytest\",\"ruff\"].map("
    "c=>require(\"child_process\").execSync(c)))'",
]

# B6: a whole-suite run with an options object of quoted keys. With `{` as
# list punctuation, `"stdio"` joined `"pytest"` into `pytest stdio`, a scoped
# run, and each was allowed.
OPTIONS_OBJECT = [
    "node -e 'require(\"child_process\").execSync(\"pytest\", "
    "{\"stdio\": \"inherit\"})'",
    "node -e 'require(\"child_process\").spawnSync(\"pytest\", "
    "{\"shell\": true, \"stdio\": \"inherit\"})'",
    "node -e \"require('child_process').execSync('pytest', "
    "{'stdio': 'inherit'})\"",
    "node -e 'require(\"child_process\").spawnSync(\"pytest\", "
    "{\"cwd\": \".\"})'",
]

# B2: whole-suite runs launched from inline code.
BARE = [
    "node -e 'require(\"child_process\").spawnSync(\"pytest\")'",
    "node -e 'require(\"child_process\").spawnSync(\"pytest\",[],"
    "{stdio:\"inherit\"})'",
    "node -e 'require(\"child_process\").spawnSync(\"pytest\","
    "[\"-q\",\"-x\"])'",
    "python3 -c \"import subprocess; subprocess.run(['pytest','tests/'])\"",
    "python3 -c \"import subprocess,sys; "
    "subprocess.run([sys.executable,'-m','pytest'])\"",
    "python3 -c \"import subprocess; "
    "subprocess.run(['python3','-m','pytest','-q'])\"",
    "node -e 'require(\"child_process\").spawnSync(\"sh\",[\"-c\","
    "\"pytest\"])'",
    "python3 -c \"import os; "
    "[os.system(c) for c in ['pytest tests/', 'ruff .']]\"",
    "perl -e 'system qw(pytest)'",
    "node -e 'require(\"child_process\").execSync(\"pytest\")'",
    # An options object is not a list: its quoted key never joins the
    # command before it (amendment 1, B6).
    *OPTIONS_OBJECT,
    *COMMAND_NOT_ELEMENT,
    # A call's bare arguments: nothing in their shape tells this argv from
    # `popen`'s command and mode, so the command is read alone, as on main
    # (amendment 2, named residue 2).
    "perl -e 'system(\"pytest\", \"tests/test_a.py\")'",
    # A list of one literal is still that literal read as a command.
    "python3 -c \"import subprocess; subprocess.run(['pytest'])\"",
]

# B5: the issue's table rows that were already right.
ALREADY_ALLOWED = [
    "pytest tests/test_a.py",
    "python3 -m pytest -q -n 2 tests/test_a.py tests/test_b.py",
    "node -e 'require(\"child_process\").execSync(\"pytest tests/test_a.py\")'",
    "node -e 'require(\"child_process\").spawnSync(\"ls\")'",
]


@pytest.mark.parametrize("cmd", SCOPED_LIST)
def test_a_scoped_list_argv_is_not_a_whole_suite_run(leerie, cmd):
    assert leerie._forbidden_command_hit(cmd, FORBID) is None


@pytest.mark.parametrize("cmd", BARE)
def test_a_whole_suite_run_from_inline_code_is_still_denied(leerie, cmd):
    assert leerie._forbidden_command_hit(cmd, FORBID) == "pytest tests/"


@pytest.mark.parametrize("cmd", ALREADY_ALLOWED)
def test_the_issue_table_rows_that_were_right_stay_right(leerie, cmd):
    assert leerie._forbidden_command_hit(cmd, FORBID) is None


def test_literal_runs_group_a_list_and_split_at_anything_else(leerie):
    runs = leerie._forbidden_literal_runs(
        'c.spawnSync("python3",["-m","pytest","tests/a.py"],'
        '{stdio:"inherit"}); c.execSync("ls -l")')
    assert runs == [(["python3", "-m", "pytest", "tests/a.py"], True),
                    (["inherit"], False), (["ls -l"], False)]


def test_an_options_object_ends_the_run(leerie):
    # An object's key or value is not a list element: `{` ends the run, so
    # the command literal stays a run of its own. Literals inside the braces
    # still group among themselves, which only adds readings.
    runs = leerie._forbidden_literal_runs(
        'c.execSync("pytest", {"stdio": "inherit", "cwd": "."})')
    assert runs == [(["pytest"], False), (["stdio"], False),
                    (["inherit", "cwd"], False), (["."], False)]
    runs = leerie._forbidden_literal_runs(
        'c.spawnSync("pytest", ["tests/a.py"], {"stdio": "inherit"})')
    assert runs[0] == (["pytest", "tests/a.py"], True)


@pytest.mark.parametrize("code, expected", [
    # The list after the command: a `[` between the first two literals.
    ('spawnSync("pytest", ["tests/a.py"])', (["pytest", "tests/a.py"], True)),
    # A call's whole argument, a list or a tuple, with more arguments after.
    ("run(['pytest', 'x'])", (["pytest", "x"], True)),
    ("run(('pytest', 'x'))", (["pytest", "x"], True)),
    ("run(['pytest', 'x',], cwd=d)", (["pytest", "x"], True)),
    # A call's bare arguments: no bracket makes the command an element.
    ("os.popen('pytest', 'r')", (["pytest", "r"], False)),
    ('system("pytest", "a")', (["pytest", "a"], False)),
    # A list that is not a call's whole argument.
    ("for c in ['pytest', 'ruff']: x(c)", (["pytest", "ruff"], False)),
    ("map(f, ['pytest', 'ruff'])", (["pytest", "ruff"], False)),
    ("all(['pytest', 'ruff'].map(f))", (["pytest", "ruff"], False)),
    ('["pytest", "ruff"].forEach(f)', (["pytest", "ruff"], False)),
])
def test_only_a_list_bracket_makes_the_command_an_element(
        leerie, code, expected):
    assert leerie._forbidden_literal_runs(code)[0] == expected


def test_the_list_is_read_as_its_argv(leerie):
    argvs = leerie._forbidden_argvs(
        "python3 -c \"import subprocess; "
        "subprocess.run(['pytest','tests/test_a.py'])\"")
    assert ["pytest", "tests/test_a.py"] in argvs
    assert ["pytest"] not in argvs


def test_a_list_argv_matches_a_forbidden_command_of_several_words(leerie):
    # No element alone is `pnpm run test`: read element by element, this
    # ran past the forbid.
    cmd = ("node -e 'require(\"child_process\").spawnSync(\"pnpm\","
           "[\"run\",\"test\"])'")
    assert leerie._forbidden_command_hit(cmd, ["pnpm run test"]) \
        == "pnpm run test"
    assert leerie._forbidden_command_hit(cmd, ["pnpm run lint"]) is None


def test_a_list_argv_kill_is_still_a_kill(leerie):
    assert leerie._process_kill_hit(
        "node -e 'require(\"child_process\").spawnSync(\"pkill\","
        "[\"-f\",\"x\"])'") == "pkill"


def _hook(leerie, cmd: str) -> str:
    settings = json.loads(leerie._forbidden_command_hook_settings(FORBID))
    words = settings["hooks"]["PreToolUse"][0]["hooks"][0]["command"].split()
    p = subprocess.run(
        words, input=json.dumps({"tool_name": "Bash",
                                 "tool_input": {"command": cmd}}),
        capture_output=True, text=True, timeout=60)
    assert p.returncode == 0, p.stderr
    return p.stdout


def test_the_real_hook_allows_the_issue_command_and_denies_a_bare_one(
        leerie):
    assert _hook(leerie, ISSUE_CMD) == ""
    out = json.loads(_hook(leerie, BARE[0]))["hookSpecificOutput"]
    assert out["permissionDecision"] == "deny"
    assert "pytest tests/" in out["permissionDecisionReason"]


def test_the_real_hook_denies_a_bare_run_with_an_options_object(leerie):
    out = json.loads(_hook(leerie, OPTIONS_OBJECT[0]))["hookSpecificOutput"]
    assert out["permissionDecision"] == "deny"
    assert "pytest tests/" in out["permissionDecisionReason"]


def test_the_real_hook_denies_a_command_with_a_mode(leerie):
    # os.popen's second argument is a mode, not an operand of `pytest`.
    out = json.loads(_hook(leerie, COMMAND_NOT_ELEMENT[0]))[
        "hookSpecificOutput"]
    assert out["permissionDecision"] == "deny"
    assert "pytest tests/" in out["permissionDecisionReason"]
