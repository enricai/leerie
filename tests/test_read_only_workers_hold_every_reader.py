"""A read-only worker has every reader (DESIGN §8), and holds it in every
compound form the shell composes (#1488).

The read-only lists were kept by hand and drifted apart: the base-tree list
had `sed -n`, `awk`, `sort` and `cut` but no `tail`, the inspect list `tail`
but none of the others. A verb missing from one list was refused at the
CLI's permission prompt in any compound the CLI cannot read statically,
while the worker beside it ran the same command. And a base-tree reader's
`git show <its base>:<path>` was denied nothing by the rule that holds its
git to the commits it is given, yet allowed nothing, its allow rule naming
only `HEAD:`.

Driven as the CLI runs it: the settings `_worker_guard` builds for each
read-only worker's real tool list, the real hook script those settings
name, a real PreToolUse event on its stdin, in a real git checkout. The
commands are built from each list's own rules, not a hand-kept list of
forms."""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from tests.conftest import run_git_out
from tests.test_tree_reader_tools import _hook_commands

ALLOW = {"hookEventName": "PreToolUse", "permissionDecision": "allow",
         "permissionDecisionReason": (
             "every command this runs is one your granted tools name, or "
             "shell structure that runs no program")}
GIT_CFG = ("user.email=t@t", "user.name=t")


@pytest.fixture()
def tree(tmp_path, monkeypatch):
    """A checkout of three commits: the first is a reader's given base, the
    second one it is not given."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
    t = tmp_path / "tree"
    (t / "sub").mkdir(parents=True)
    run_git_out(t, "init", "-q", "-b", "main")
    for body in ("one\n}\n", "two\n}\n", "three\n}\n"):
        (t / "a.txt").write_text(body)
        (t / "sub" / "b.txt").write_text(body)
        run_git_out(t, "add", "-A")
        run_git_out(t, "commit", "-qm", body.split()[0], config=GIT_CFG)
    return t


def _read_only_lists(leerie, tree: Path) -> dict[str, str]:
    """Every read-only worker's tool list: each module `*_TOOLS` list whose
    shell grant is Bash rules (no bare `Bash`), and the PR reviewer's,
    widened by the repository's verbs (`_pr_review_tools`)."""
    lists = {name: value for name, value in vars(leerie).items()
             if name.endswith("_TOOLS") and isinstance(value, str)
             and "Bash(" in value
             and "Bash" not in [t.strip() for t in value.split(",")]}
    lists["pr_reviewer"] = leerie._pr_review_tools(tree, tree)[0]
    return lists


def _hook(leerie, tree: Path, tools: str,
          revisions: list[str] | None = None) -> str:
    settings = json.loads(leerie._worker_guard(
        tools, tree, {}, worker="delivery_judge",
        read_revisions=revisions)["settings"])
    (command,) = [c for c in _hook_commands(settings)
                  if str(leerie.FORBIDDEN_COMMAND_HOOK) in c]
    return command


def _decide(hook: str, tree: Path, command: str) -> dict | None:
    env = {**os.environ, "CLAUDE_PROJECT_DIR": str(tree)}
    p = subprocess.run(
        hook.split(), cwd=tree, env=env, capture_output=True, text=True,
        input=json.dumps({"tool_name": "Bash", "cwd": str(tree),
                          "tool_input": {"command": command}}),
        timeout=120)
    assert p.returncode == 0, p.stderr
    return json.loads(p.stdout)["hookSpecificOutput"] if p.stdout else None


def _reader_call(verb: str) -> str:
    """A call of reader `verb` on the checkout's file."""
    return {"sed -n": "sed -n '/^t/,/^}/p' a.txt",
            "awk": "awk 'NR<3 {print $1}' a.txt",
            "sort": "sort -u a.txt", "cut": "cut -c1-3 a.txt",
            "tail": "tail -n 1 a.txt", "head": "head -n 1 a.txt",
            "echo": "echo a.txt"}.get(verb, f"{verb} a.txt")


def _compounds(first: str, second: str, tree: Path) -> list[str]:
    """`first` and `second` in every compound form a worker writes them in:
    a list, an and-list, a pipe, after a `cd` into its own tree, and over a
    variable of its own (which the CLI cannot read statically)."""
    return [f"{first}; {second}", f"{first} && {second}",
            f"{first} | {second}", f"cd {tree} && {first} | {second}",
            f"cd sub; cd ..; {first}; {second}",
            f"f=a.txt; {first} $f | {second}",
            f"for f in a.txt sub/b.txt; do {first} $f; done | {second}"]


def test_every_read_only_list_holds_every_reader(leerie, tree):
    """The derived rule: a reader verb is held by every read-only list, so no
    list is one reader short of the others."""
    lists = _read_only_lists(leerie, tree)
    assert {"INSPECT_TOOLS", "TREE_READER_TOOLS", "INTENT_RESOLVER_TOOLS",
            "pr_reviewer"} <= set(lists)
    for name, tools in lists.items():
        rules = [t.strip() for t in tools.split(",")]
        missing = [v for v in leerie.READER_VERBS
                   if f"Bash({v}:*)" not in rules]
        assert missing == [] and "Bash(pwd)" in rules, (name, missing)
    # The two drifts measured in #1488, one per list.
    assert "Bash(tail:*)" in leerie.TREE_READER_TOOLS.split(",")
    assert {"Bash(sed -n:*)", "Bash(awk:*)", "Bash(sort:*)",
            "Bash(cut:*)"} <= set(leerie.INSPECT_TOOLS.split(","))


@pytest.mark.parametrize("name", ["INSPECT_TOOLS", "TREE_READER_TOOLS",
                                  "INTENT_RESOLVER_TOOLS", "pr_reviewer"])
def test_each_reader_runs_in_every_compound_form(leerie, tree, name):
    """For each read-only worker, every reader its own grant names, paired
    with every other, in every compound form — the hook allows each. Built
    from the list's rules, so a reader added to a list is tested with it."""
    tools = _read_only_lists(leerie, tree)[name]
    hook = _hook(leerie, tree, tools)
    verbs = [t.strip()[len("Bash("):-len(":*)")] for t in tools.split(",")
             if t.strip().startswith("Bash(") and t.strip().endswith(":*)")
             and t.strip()[len("Bash("):-len(":*)")] in leerie.READER_VERBS]
    assert sorted(verbs) == sorted(leerie.READER_VERBS)
    refused = []
    for i, verb in enumerate(verbs):
        partner = verbs[(i + 1) % len(verbs)]
        for command in _compounds(_reader_call(verb), _reader_call(partner),
                                  tree) + [f"pwd; {_reader_call(verb)}"]:
            if _decide(hook, tree, command) != ALLOW:
                refused.append(command)
    assert refused == []


@pytest.mark.parametrize("name", ["INSPECT_TOOLS", "TREE_READER_TOOLS",
                                  "INTENT_RESOLVER_TOOLS", "pr_reviewer"])
def test_the_issues_shape_is_allowed_to_every_read_only_worker(leerie, tree,
                                                               name):
    """#1488's refused part — a `sed -n` address range closing on a brace,
    after a `cd`, chained and piped — is a reader every list now names."""
    hook = _hook(leerie, tree, _read_only_lists(leerie, tree)[name])
    command = (f"cd {tree}; sed -n '/^t/,/^}}/p' a.txt | tail -5; "
               "f=sub/b.txt; awk '/^t/,/^}/' $f | cut -c1-40 | sort")
    assert _decide(hook, tree, command) == ALLOW


@pytest.mark.parametrize("name", ["INSPECT_TOOLS", "INTENT_RESOLVER_TOOLS",
                                  "pr_reviewer"])
def test_an_inspect_worker_reads_history_in_every_compound_form(leerie, tree,
                                                                name):
    """The inspect list's git verbs read history, and each holds in a
    compound beside a reader (the intent resolver was refused `git
    cat-file` 24 times in one run)."""
    tools = _read_only_lists(leerie, tree)[name]
    hook = _hook(leerie, tree, tools)
    refused = []
    for verb in leerie.INSPECT_GIT_VERBS:
        assert f"Bash(git {verb}:*)" in tools.split(","), verb
        call = f"git {verb} HEAD~1"
        for command in (f"r=HEAD~1; git {verb} $r | tail -3",
                        f"{call} 2>&1 | head -5; git rev-parse HEAD",
                        f"cd {tree} && {call}; echo ---"):
            if _decide(hook, tree, command) != ALLOW:
                refused.append(command)
    assert refused == []


def test_a_base_tree_reader_reads_its_given_base_in_any_compound(leerie,
                                                                 tree):
    """Its git is granted at its verb: `git show <base>:<path>` and a diff
    against the base it is given run in every compound form, short id or
    full, as `git show HEAD:<path>` does."""
    base = run_git_out(tree, "rev-parse", "HEAD~2")
    hook = _hook(leerie, tree, leerie.TREE_READER_TOOLS, [base])
    for command in (
            f"git show {base}:a.txt | grep -c one; git diff --stat {base}",
            f"B={base}; git show $B:a.txt | tail -1; git diff $B | head",
            f"git show {base[:8]}:sub/b.txt | sed -n 1p",
            f"cd {tree}; git show {base}:a.txt && git show HEAD:a.txt",
            f"for f in a.txt sub/b.txt; do git show {base}:$f; done"):
        assert _decide(hook, tree, command) == ALLOW, command


def test_a_base_tree_readers_other_commits_stay_denied(leerie, tree):
    """Mode 1 guard: granting its git at the verb grants no commit. A commit
    it is not given, HEAD's parent, an expansion it does not state, a
    history verb only the inspect list holds — each denied, before any
    allow."""
    base = run_git_out(tree, "rev-parse", "HEAD~2")
    other = run_git_out(tree, "rev-parse", "HEAD~1")
    hook = _hook(leerie, tree, leerie.TREE_READER_TOOLS, [base])
    for command in (
            f"git show {other}:a.txt | head -1",
            f"git show {base}:a.txt; git show {other}:a.txt",
            "git show HEAD~1:a.txt | tail -1",
            f"git diff {other} --stat | tail -3",
            "r=$(cat ref.txt); git show $r:a.txt | head",
            f"git show {base}:a.txt {other}:a.txt",
            "git cat-file -p HEAD~1:a.txt | head",
            "git log --oneline -3 | tail -1"):
        assert _decide(hook, tree, command)["permissionDecision"] == (
            "deny"), command
    for verb in leerie.INSPECT_GIT_VERBS:
        if verb not in ("show", "diff", "status", "ls-files", "grep"):
            assert f"Bash(git {verb}:*)" not in (
                leerie.TREE_READER_TOOLS.split(",")), verb


def test_an_inspect_reader_given_no_revisions_is_not_widened(leerie, tree):
    """The verb-level git match is the base-tree reader's alone, whose
    commits the denial decides: a list whose payload carries no revisions
    matches its git rules as written."""
    reader = {"allow": ["git show HEAD:**", "tail *"], "revisions": None}
    kw = dict(root=str(tree), cwd=str(tree), env={})
    assert leerie._reader_command_granted(
        "git show HEAD~1 | tail -1", reader, **kw) is False
    assert leerie._reader_command_granted(
        "git show HEAD~1 | tail -1", {**reader, "revisions": []}, **kw)


@pytest.mark.parametrize("name", ["INSPECT_TOOLS", "TREE_READER_TOOLS"])
def test_a_program_that_is_no_reader_is_left_to_the_cli(leerie, tree, name):
    """Mode 3 guard on the other side: the shared readers allow no program
    a read-only worker was never granted, alone or beside a reader."""
    hook = _hook(leerie, tree, getattr(leerie, name))
    for command in ("timeout 5 cat a.txt", "python3 -c 1; cat a.txt",
                    "node -e 1 | tail -1", "sed -i s/one/two/ a.txt",
                    "sed s/one/two/ a.txt | head", "touch x; ls",
                    "cd /etc && cat hostname"):
        assert _decide(hook, tree, command) is None, command
