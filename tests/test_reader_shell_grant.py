"""A reader's grant holds in every shape the shell composes it (DESIGN §8).

The CLI matches a worker's `Bash(<verb>:*)` grant only where it can read a
command statically: a variable, a loop or a substitution makes it refuse the
whole command ("A variable in this command can't be checked before it runs")
though every command in it is granted, and a `-p` worker has no one to
approve it. For a worker whose shell grant is a list of Bash rules, leerie's
PreToolUse hook decides those by the same grant and answers `allow`.

Driven as the CLI runs it: the settings `_worker_guard` builds for the
worker's real tool list, the real hook script those settings name, a real
PreToolUse event on its stdin, in a real directory."""
from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.conftest import run_git_out
from tests.test_tree_reader_tools import _hook_commands, _spawn

ALLOW = {"hookEventName": "PreToolUse", "permissionDecision": "allow",
         "permissionDecisionReason": (
             "every command this runs is one your granted tools name, or "
             "shell structure that runs no program")}


@pytest.fixture()
def tree(tmp_path, monkeypatch):
    """A checkout, as every reader's working directory is: a base-tree
    reader's git is checked against its HEAD."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
    t = tmp_path / "tree"
    (t / "sub").mkdir(parents=True)
    (t / "a.txt").write_text("one\ntwo\n")
    (t / "sub" / "b.txt").write_text("three\n")
    run_git_out(t, "init", "-q", "-b", "main")
    run_git_out(t, "add", "-A")
    run_git_out(t, "commit", "-qm", "one",
                config=("user.email=t@t", "user.name=t"))
    return t


def _guard_hook(leerie, tree: Path, allowed_tools: str,
                data: dict | None = None) -> str:
    """The forbidden-command hook command `_worker_guard` gives a worker
    with `allowed_tools`."""
    settings = json.loads(leerie._worker_guard(
        allowed_tools, tree, data or {}, worker="delivery_judge")["settings"])
    (command,) = [c for c in _hook_commands(settings)
                  if str(leerie.FORBIDDEN_COMMAND_HOOK) in c]
    return command


def _decide(hook: str, tree: Path, command: str, **env_extra) -> dict | None:
    env = {**os.environ, "CLAUDE_PROJECT_DIR": str(tree), **env_extra}
    p = subprocess.run(
        hook.split(), cwd=tree, env=env, capture_output=True, text=True,
        input=json.dumps({"tool_name": "Bash", "cwd": str(tree),
                          "tool_input": {"command": command}}),
        timeout=120)
    assert p.returncode == 0, p.stderr
    return json.loads(p.stdout)["hookSpecificOutput"] if p.stdout else None


# The shapes a delivery judge was refused in, made of verbs its tree-reader
# grant holds (`sed -n`, `grep`, `head`, `awk`, `cat`, `echo`, `git ls-files`,
# `git diff`).
GRANTED_SHAPES = [
    'f=a.txt; sed -n 1,2p $f; grep -n one "$f" | head -3',
    'for f in a.txt sub/b.txt; do echo "== $f"; sed -n 1p $f; done',
    'cd sub && for f in *.txt; do grep -c t $f; done',
    'set -- a.txt 1; awk -v n=$2 \'NR==n\' $1',
    'git diff --stat HEAD -- $(git ls-files | head -1)',
    'echo "$(cat a.txt)" | head -1',
    'while read l; do echo "$l"; done < a.txt',
    'while read -r line; do printf "%s\\n" "$line"; done < a.txt',
    'echo "${f:-a.txt}"',
    'if grep -q one a.txt; then cat a.txt; else echo none; fi',
]


@pytest.mark.parametrize("command", GRANTED_SHAPES)
def test_a_tree_reader_is_allowed_its_verbs_in_any_shape(leerie, tree,
                                                         command):
    hook = _guard_hook(leerie, tree, leerie.TREE_READER_TOOLS)
    assert _decide(hook, tree, command) == ALLOW


@pytest.mark.parametrize("command", [
    # A command that is itself a variable, or run by a shell or eval.
    "cmd=cat; $cmd a.txt",
    "eval cat a.txt",
    "sh -c 'cat a.txt'",
    # A prefix assignment reaches the program's environment.
    "x=1 cat a.txt",
    # Bash's own and the environment's names change what later commands do.
    "PATH=/elsewhere; cat a.txt",
    "set -a; f=1; cat a.txt",
    # Builtins that assign are held to the reader's own names too.
    "read PATH <<< /elsewhere; cat a.txt",
    "read -d x PATH; cat a.txt",
    "printf -v PATH /elsewhere; cat a.txt",
    ": ${PATH:=/elsewhere}; cat a.txt",
    'echo "${cdpath:=/}"',
    "[[ 1 -eq PATH=5 ]] && cat a.txt",
    # A cd out of the worker's directory.
    "cd .. && ls",
    "cd /etc && cat hostname",
    # Shapes the scan cannot read as commands: case patterns, a function.
    "case a in a) cat a.txt;; esac",
    "f() { cat a.txt; }; f",
])
def test_anything_else_is_left_to_the_cli(leerie, tree, command):
    hook = _guard_hook(leerie, tree, leerie.TREE_READER_TOOLS)
    assert _decide(hook, tree, command) is None


@pytest.mark.parametrize("command", [
    # Verbs the tree-reader grant does not name, alone or among granted ones.
    "git log --oneline -3",
    'f=a.txt; sed -n 1p $f; git log --oneline -3',
    "cat <(git log --all)",
    'echo "$(git log -1)"',
    # A revision read from a variable the command does not state.
    "r=$(cat ref.txt); git grep one $r",
    # A substitution where a revision can stand: a path after `--` is the
    # granted form (`GRANTED_SHAPES`).
    'git diff --stat $(git ls-files | head -1) HEAD',
])
def test_a_tree_readers_other_git_is_denied(leerie, tree, command):
    """Not left to the CLI, which approves read-only git with no grant: a
    base-tree reader's git is held to HEAD in code (DESIGN §8 *A base-tree
    reader's git names only the commits it is given*)."""
    hook = _guard_hook(leerie, tree, leerie.TREE_READER_TOOLS)
    assert _decide(hook, tree, command)["permissionDecision"] == "deny"


def test_a_name_the_environment_holds_is_not_the_readers_own(leerie, tree):
    hook = _guard_hook(leerie, tree, leerie.TREE_READER_TOOLS)
    command = "myvar=a.txt; cat $myvar"
    assert _decide(hook, tree, command) == ALLOW
    assert _decide(hook, tree, command, myvar="set") is None


def test_the_readers_own_name_is_not_decided_by_case(leerie, tree):
    """#873: a name is the reader's own when neither the environment holds it
    nor bash gives it a meaning (`BASH_SHELL_VARIABLES`) — an upper-case
    name bash does not read is as much its own as a lower-case one, and a
    lower-case name bash reads is not."""
    hook = _guard_hook(leerie, tree, leerie.TREE_READER_TOOLS)
    assert _decide(hook, tree, "F=a.txt; cat $F") == ALLOW
    assert _decide(hook, tree, "for F in a.txt; do cat $F; done") == ALLOW
    for command in ("IFS=x; cat a.txt", "CDPATH=/; cd sub && ls",
                    "histchars=x; cat a.txt", "read HOME; cat a.txt"):
        assert _decide(hook, tree, command) is None, command


def test_the_grant_decides_so_another_list_allows_its_own_verbs(leerie,
                                                                tree):
    """`git log` is in the inspect list, not the tree reader's: the same
    command is allowed to one and denied to the other, whose git is held to
    HEAD's tree."""
    command = 'for f in a.txt; do git log --oneline -1 -- "$f"; done'
    assert _decide(_guard_hook(leerie, tree, leerie.INSPECT_TOOLS),
                   tree, command) == ALLOW
    assert _decide(_guard_hook(leerie, tree, leerie.TREE_READER_TOOLS),
                   tree, command)["permissionDecision"] == "deny"
    assert _decide(_guard_hook(leerie, tree, leerie.SATISFIED_PROBE_TOOLS),
                   tree, 'f=a.txt; wc -l $f') == ALLOW


def test_a_forbidden_command_is_denied_though_the_grant_names_it(leerie,
                                                                 tree):
    tools = leerie.INSPECT_TOOLS + ",Bash(pnpm:*)"
    hook = _guard_hook(leerie, tree, tools, {"process_constraints": {
        "forbidden_commands": ["pnpm test"], "evidence": "e"}})
    out = _decide(hook, tree, "d=sub; pnpm test $d")
    assert out["permissionDecision"] == "deny"
    assert out["permissionDecisionReason"].startswith(
        "forbidden command: pnpm test")
    assert _decide(hook, tree, "d=sub; pnpm lint $d") == ALLOW


def _payload(hook: str) -> dict:
    return json.loads(base64.b64decode(hook.split()[-1]))


def test_the_payload_states_the_workers_own_grant(leerie, tree):
    reader = _payload(_guard_hook(leerie, tree, leerie.TREE_READER_TOOLS))[
        "reader"]
    assert reader["revisions"] == []
    assert reader["allow"][:3] == ["ls *", "cat *", "head *"]
    assert "pwd" in reader["allow"] and "sed -n *" in reader["allow"]
    assert "git log *" not in reader["allow"]
    inspect = _payload(_guard_hook(leerie, tree, leerie.INSPECT_TOOLS))
    assert inspect == {"forbidden": [], "kills": False, "reader": {
        "allow": [t[len("Bash("):-len(":*)")] + " *" if t.endswith(":*)")
                  else t[len("Bash("):-1]
                  for t in leerie.INSPECT_TOOLS.split(",")
                  if t.startswith("Bash(")],
        "revisions": None}}


def test_an_acting_worker_gets_no_reader_grant(leerie, tree):
    """Bare `Bash` is not decided by rules: an acting worker's payload is
    the one it always had."""
    hook = _guard_hook(leerie, tree, leerie.ACT_TOOLS)
    assert _payload(hook) == {"forbidden": [], "kills": True}
    assert _decide(hook, tree, "f=a.txt; cat $f") is None


def test_the_delivery_judges_argv_carries_its_grant(leerie, monkeypatch,
                                                    tmp_path):
    allowed, settings = _spawn(leerie, monkeypatch, tmp_path,
                               allowed_tools=leerie.TREE_READER_TOOLS,
                               schema_key="delivery_judge")
    commands = _hook_commands(settings)
    (hook,) = [c for c in commands if str(leerie.FORBIDDEN_COMMAND_HOOK) in c]
    rules = [t for t in allowed if t.startswith("Bash(")]
    assert _payload(hook)["reader"]["allow"] == [
        r[len("Bash("):-len(":*)")] + " *" if r.endswith(":*)")
        else r[len("Bash("):-1] for r in rules]
    assert commands[-1] == f"{sys.executable} -I {leerie.TREE_READER_HOOK}"
