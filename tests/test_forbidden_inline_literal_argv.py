"""#536: every string literal in inline interpreter code is a command, unless
an argv list runs it with its operands (DESIGN §9 *Every string literal in
inline code is a command, unless an argv list runs it with its operands*).

A task forbidding the full suite yields `pytest tests/` (`whole_suite`). Its
own prescribed check ran the tests through `node -e` with `spawnSync` and a
list argv, and the matcher read each string literal alone: the element
`"pytest"` became a runner with no operands — a whole-suite run — and the
scoped check was denied every round. Every literal is still read alone, as
before; only a literal an argv list runs with its operands is not. Two
earlier rules grouped literals by the punctuation between them instead, and
each let whole-suite runs through (#552): those shapes are pinned here. A
list in code that asks for a shell exempts nothing, since a shell runs its
first element alone (amendment 4).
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
    # An argv list a call is given: its whole first argument, or a literal
    # command and a list after it (amendment 3).
    "python3 -c \"import subprocess; subprocess.run(['pytest','x'])\"",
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

# Amendment 3: lists of three command names run one by one, with the runner
# first, in the middle and last, in each form the third judge listed. On
# 10669b3e only a run's first literal was still read alone, so a middle or
# last `pytest` read as `pytest mypy` — pytest with an operand — and ran.
_NAME_LISTS = {
    "first": ("pytest", "ruff", "mypy"),
    "middle": ("ruff", "pytest", "mypy"),
    "last": ("ruff", "mypy", "pytest"),
}
_LIST_FORMS = {
    "list-comprehension":
        "python3 -c \"import os; [os.system(c) for c in ['{0}', '{1}', "
        "'{2}']]\"",
    "tuple":
        "python3 -c \"import os; [os.system(c) for c in ('{0}', '{1}', "
        "'{2}')]\"",
    "python-for":
        "python3 -c \"import os\nfor c in ['{0}', '{1}', '{2}']: "
        "os.system(c)\"",
    "forEach":
        "node -e '[\"{0}\", \"{1}\", \"{2}\"].forEach("
        "c => require(\"child_process\").execSync(c))'",
    "map":
        "python3 -c \"import os; list(map(os.system, ['{0}','{1}','{2}']))\"",
    "ruby-each":
        "ruby -e '[\"{0}\", \"{1}\", \"{2}\"].each {{ |c| system(c) }}'",
    "perl-for":
        "perl -e 'system($_) for (\"{0}\", \"{1}\", \"{2}\")'",
}
COMMAND_LISTS = [
    pytest.param(form.format(*names), id=f"{fname}-{pos}")
    for fname, form in _LIST_FORMS.items()
    for pos, names in _NAME_LISTS.items()
]

# Amendment 3: a parenthesised literal, tuple or list is not an argv list a
# call is given. Four were allowed on 10669b3e, where `(` counted as a list
# bracket: the two parenthesised modes, the tuple and the parenthesised list.
# Main denies all six.
PARENTHESISED = [
    "python3 -c \"import os; os.popen('pytest', ('r'))\"",
    "node -e 'require(\"child_process\").execSync(\"pytest\", (\"utf8\"))'",
    "node -e 'require(\"child_process\").execSync((\"pytest\"), \"utf8\")'",
    "python3 -c \"import os; os.popen(('pytest'), 'r')\"",
    "python3 -c \"import subprocess as s; s.run(('pytest', 'tests/a.py'))\"",
    "python3 -c \"import subprocess as s; "
    "s.run((['pytest', 'tests/a.py']), check=True)\"",
]

# The #536 list whose head is an expression the matcher cannot read: its
# options come first, and the argv runs `pytest tests/test_a.py`.
EXPRESSION_HEAD_SCOPED = (
    "python3 -c \"import subprocess,sys; subprocess.run("
    "[sys.executable,'-m','pytest','tests/test_a.py'])\"")

# Amendment 3: lists that do not run their `pytest` with operands.
NOT_RUN_WITH_OPERANDS = [
    # An expression head whose list is a whole-suite run, or runs `pytest`
    # as code: no interpreter or shell at that head may run it as code.
    "python3 -c \"import subprocess,sys; "
    "subprocess.run([sys.executable,'-m','pytest','-q'])\"",
    "python3 -c \"import subprocess,sys; "
    "subprocess.run([sys.executable,'-c','pytest','tests/a.py'])\"",
    "python3 -c \"import subprocess; subprocess.run([sh, '-c', 'pytest', "
    "'x'])\"",
    # An expression is not a call's command: `map`'s first argument is the
    # function, and its list is commands, run one by one.
    "python3 -c \"import os; list(map(os.system, ['pytest','tests/a.py']))\"",
    "node -e 'require(\"child_process\").spawnSync(process.execPath, "
    "[\"-m\", \"pytest\", \"tests/a.py\"])'",
    # The list runs its head, not this `pytest`: argv[0] is a name, the
    # middle of a list is an operand of the first.
    "python3 -c \"import os; os.execvp('pytest', ['pytest'])\"",
    "python3 -c \"import subprocess; subprocess.run(['ruff','pytest',"
    "'mypy'])\"",
    # A literal with shell syntax is a command string a shell may run.
    "node -e 'require(\"child_process\").spawnSync(\"pytest; ls\", [\"x\"], "
    "{shell: true})'",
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
    *PARENTHESISED,
    *NOT_RUN_WITH_OPERANDS,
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


@pytest.mark.parametrize("cmd", COMMAND_LISTS)
def test_a_list_of_commands_runs_each_one(leerie, cmd):
    assert leerie._forbidden_command_hit(cmd, FORBID) == "pytest tests/"


def test_a_list_with_an_expression_head_reads_from_its_command(leerie):
    assert leerie._forbidden_command_hit(
        EXPRESSION_HEAD_SCOPED, FORBID) is None
    argvs = leerie._forbidden_argvs(EXPRESSION_HEAD_SCOPED)
    assert ["pytest", "tests/test_a.py"] in argvs
    assert ["pytest"] not in argvs


@pytest.mark.parametrize("code, expected", [
    # A call's whole first argument, with more arguments after it.
    ("run(['pytest', 'x'], cwd=d)", [(["pytest", "x"], [5, 15], [])]),
    ("run(['pytest', 'x',])", [(["pytest", "x"], [5, 15], [])]),
    # A literal command, then its argument list.
    ('spawnSync("pytest", ["a.py"], {stdio: "inherit"})',
     [(["pytest", "a.py"], [10, 21], [])]),
    # An expression head: the argv starts after its options, and every
    # literal word is kept for the eval-flag check.
    ("run([sys.executable, '-m', 'pytest', 'a.py'])",
     [(["pytest", "a.py"], [27, 37], ["-m", "pytest", "a.py"])]),
    # Not a list a call is given.
    ("run(('pytest', 'x'))", []),
    ("run((['pytest', 'x']))", []),
    ("os.popen('pytest', ('r'))", []),
    ("os.popen('pytest', 'r')", []),
    ("map(os.system, ['pytest', 'x'])", []),
    ("for c in ['pytest', 'x']: f(c)", []),
    ('["pytest", "x"].forEach(f)', []),
    ("run(['pytest', 'x'][0])", []),
    ("run(['pytest'] + ['x'])", []),
    ("run(args=['pytest', 'x'])", []),
    ("run(['pytest', files])", []),
    ("run([a, b, 'pytest'])", []),
    ("run(['pytest', 'x'", []),
    # A call written inside a string literal is text, not a call.
    ('s = "run([\'pytest\', \'x\'])"', []),
    ("""x = "f(['"; run(['pytest', 'y'])""",
     [(["pytest", "y"], [17, 27], [])]),
])
def test_only_a_list_a_call_is_given_is_an_argv(leerie, code, expected):
    assert leerie._forbidden_literal_argv_lists(code) == expected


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


@pytest.mark.parametrize("cmd", [
    pytest.param(_LIST_FORMS["list-comprehension"].format(
        *_NAME_LISTS["middle"]), id="command-list"),
    pytest.param(PARENTHESISED[0], id="parenthesised-mode"),
    pytest.param(PARENTHESISED[4], id="tuple"),
    pytest.param(NOT_RUN_WITH_OPERANDS[2], id="eval-flag-head"),
    pytest.param(NOT_RUN_WITH_OPERANDS[3], id="expression-call-head"),
    pytest.param(NOT_RUN_WITH_OPERANDS[5], id="not-the-head"),
    pytest.param(NOT_RUN_WITH_OPERANDS[7], id="shell-syntax"),
])
def test_the_real_hook_denies_each_family(leerie, cmd):
    out = json.loads(_hook(leerie, cmd))["hookSpecificOutput"]
    assert out["permissionDecision"] == "deny"
    assert "pytest tests/" in out["permissionDecisionReason"]


def test_the_real_hook_allows_an_expression_head_scoped_list(leerie):
    assert _hook(leerie, EXPRESSION_HEAD_SCOPED) == ""


# Amendment 4: a list given with a shell is not exec'd as an argv. On POSIX
# `shell=True` runs `sh -c` on the list's first element alone, so these run the
# whole suite (judge552d/probe5.py, allowed on 5a898df4). The request may travel
# through a name or a dict, so the whole code is read.
SHELL_LISTS = [
    "python3 -c \"import subprocess; "
    "subprocess.run(['pytest','tests/test_a.py'], shell=True)\"",
    "python3 -c \"import subprocess; "
    "subprocess.Popen(['pytest', 'tests/test_a.py'], shell=True).wait()\"",
    "python3 -c \"import subprocess; "
    "subprocess.check_call(['pytest','-q','tests/test_a.py'], shell=True)\"",
    "python3 -c \"import subprocess; "
    "subprocess.run(['pytest','tests/a.py'],shell=1)\"",
    "python3 -c \"import subprocess; kw=dict(shell=True); "
    "subprocess.run(['pytest','tests/a.py'], **kw)\"",
    "python3 -c \"import subprocess; "
    "subprocess.run(['pytest','tests/a.py'], **{'shell': True})\"",
    "node -e 'require(\"child_process\").spawnSync(\"pytest\","
    "[\"tests/a.py\"],{shell:true})'",
]


@pytest.mark.parametrize("cmd", SHELL_LISTS)
def test_a_list_given_with_a_shell_runs_its_first_element_alone(leerie, cmd):
    assert leerie._forbidden_command_hit(cmd, FORBID) == "pytest tests/"


def test_a_list_given_with_a_shell_reads_its_runner_alone(leerie):
    argvs = leerie._forbidden_argvs(SHELL_LISTS[0])
    assert ["pytest"] in argvs
    assert ["pytest", "tests/test_a.py"] in argvs


@pytest.mark.parametrize("code, expected", [
    ("run(['pytest'], shell=True)", True),
    ("spawnSync('pytest', [], {shell: true})", True),
    ("spawnSync('pytest', [], {\"shell\": true})", True),
    ("run(['pytest', 'x'], **{'shell': 1})", True),
    ("run(['pytest', 'tests/shell/a.py'])", False),
    ("run(['shellcheck', 'x.sh'])", False),
    ("os.system('echo $SHELL')", False),
    ("my_shell = 1; run(['pytest', 'x'])", False),
    ("shellx = 1; run(['pytest', 'x'])", False),
    ("$shell = 1", False),
])
def test_code_names_a_shell_only_by_the_word_shell(leerie, code, expected):
    assert leerie._forbidden_code_names_shell(code) is expected


def test_the_scoped_lists_stay_allowed_beside_the_shell_rule(leerie):
    for cmd in SCOPED_LIST[:3]:
        assert leerie._forbidden_command_hit(cmd, FORBID) is None


def test_the_real_hook_denies_a_list_given_with_a_shell(leerie):
    out = json.loads(_hook(leerie, SHELL_LISTS[0]))["hookSpecificOutput"]
    assert out["permissionDecision"] == "deny"
    assert "pytest tests/" in out["permissionDecisionReason"]
