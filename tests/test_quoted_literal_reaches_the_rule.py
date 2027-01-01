"""A quoted or escaped character is literal to every shell rule (#1512;
DESIGN §8 *A reader's grant holds in every shape the shell composes it*).

The command scan (`_shell_subcommands`) removes quotes, and the rules that
refuse an expansion or a glob read its words: the reader's `cd` target, a
`${name=…}` expansion, a falsifier's probe-run word. With only whitespace's
quoting kept, a quoted `[` could not be told from a glob's, so a read-only
worker's `cd "src/app/[locale]/(app)"; grep …` got no decision and the CLI
refused the whole compound (about 25 of 378 refused read-only calls in nine
measurement runs). The scan now keeps every character the quoting makes
literal marked, so those rules refuse only what the shell would expand —
and a deny reads the same unmarked text it always read.

The reader cases are driven as the CLI runs them: the settings
`_worker_guard` builds for each read-only worker's real tool list, the real
hook script, a real PreToolUse event in a real git checkout."""
from __future__ import annotations

from pathlib import Path

import pytest

from tests.conftest import run_git_out
from tests.test_read_only_workers_hold_every_reader import (
    ALLOW, GIT_CFG, _decide, _hook, _read_only_lists)

LISTS = ["INSPECT_TOOLS", "TREE_READER_TOOLS", "INTENT_RESOLVER_TOOLS",
         "pr_reviewer"]
# A directory whose name holds a glob's brackets and a subshell's
# parentheses, and `l`, which the unquoted `[locale]` glob matches.
APP = "src/app/[locale]/(app)"


@pytest.fixture()
def tree(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
    t = tmp_path / "tree"
    (t / APP).mkdir(parents=True)
    (t / "src/app/l").mkdir()
    (t / APP / "page.tsx").write_text("x\n")
    (t / "src/app/l/page.tsx").write_text("x\n")
    (t / "a.txt").write_text("${a=b}\n")
    run_git_out(t, "init", "-q", "-b", "main")
    run_git_out(t, "add", "-A")
    run_git_out(t, "commit", "-qm", "one", config=GIT_CFG)
    return t


@pytest.mark.parametrize("name", LISTS)
def test_a_cd_into_a_quoted_glob_path_is_granted(leerie, tree, name):
    """The issue's shape, however the path is quoted, is allowed to every
    read-only list."""
    hook = _hook(leerie, tree, _read_only_lists(leerie, tree)[name])
    refused = [c for c in (
        f'cd "{APP}"; grep -n x page.tsx',
        f"cd '{APP}' && grep -n x page.tsx | head -3",
        r"cd src/app/\[locale\]/\(app\); grep -n x page.tsx",
        f'cd "{tree / APP}"; cd ..; grep -rn x .',
        "grep -n '${a=b}' a.txt")
        if _decide(hook, tree, c) != ALLOW]
    assert refused == []


@pytest.mark.parametrize("name", LISTS)
def test_what_the_shell_would_expand_is_still_not_granted(leerie, tree,
                                                          name):
    """An unquoted glob that matches another directory, a quoted path
    outside the tree, a variable, and an assigning expansion in double
    quotes (where `$` still expands) get no allow."""
    hook = _hook(leerie, tree, _read_only_lists(leerie, tree)[name])
    allowed = [c for c in (
        "cd src/app/[locale]; grep -n x page.tsx",
        "cd src/app/*; grep -n x page.tsx",
        f'cd "{tree.parent}"; grep -rn x .',
        f'cd "{APP}/../../../../.."; grep -rn x .',
        'cd "$HOME"; grep -rn x .',
        'grep -n "${a=b}" a.txt')
        if _decide(hook, tree, c) == ALLOW]
    assert allowed == []


def test_the_scan_marks_only_what_quoting_makes_literal(leerie):
    """The marks: single quotes and a backslash make every expanding
    character literal; double quotes all but `$`; read back, the words are
    the dequoted text the matchers always read."""
    q = leerie._QUOTED_STAND_IN
    (seg,) = leerie._shell_subcommands(
        """cd '[a]*' "[b]$X" \\[c\\] [d]""")
    assert seg.split() == ["cd", q["["] + "a]" + q["*"], q["["] + "b]$X",
                           q["["] + "c]", "[d]"]
    assert leerie._unquoted(seg) == "cd [a]* [b]$X [c] [d]"


def test_a_deny_reads_the_text_it_always_read(leerie):
    """No weakening: the forbidden-command matcher and the whole-suite deny
    see the dequoted words, so a quoted glob in a forbidden or whole-suite
    command is matched as before."""
    assert leerie._forbidden_argvs("pytest 'tests/[a]*.py' -k \"x y\"") == [
        ["pytest", "tests/[a]*.py", "-k", "x y"]]
    spec = [{"command": "rm -rf", "scope": "any"}]
    assert leerie._forbidden_command_hit("rm -rf 'build/*'", spec)
    pats = leerie._suite_rule_bodies(["pytest"], ["tests"])
    assert leerie._denied_by_full_suite_rules("pytest 'tests/' -q", pats)
    assert leerie._denied_by_full_suite_rules(
        "timeout 9 pytest 'tests'", pats, anchored=True)


def test_a_falsifier_runs_its_probe_named_with_a_quoted_bracket(
        leerie, tmp_path, monkeypatch):
    """The falsifier's probe-run rule refuses only an unread word the shell
    would expand: its probe at `tests/test_[x].py`, quoted, is a granted
    run; the same name unquoted (a glob) is not."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
    lane = tmp_path / "lane"
    (lane / "tests").mkdir(parents=True)
    (lane / "a.txt").write_text("x\n")
    run_git_out(lane, "init", "-q", "-b", "main")
    run_git_out(lane, "add", "-A")
    run_git_out(lane, "commit", "-qm", "one", config=GIT_CFG)
    (lane / "tests" / "test_[x].py").write_text("def test_x():\n    pass\n")
    shell = {"allow": ["cat *"], "globs": ["tests/test_*.py"],
             "runs": [{"template": "pytest {test_files}", "env": []}]}
    root = str(lane)

    def granted(command: str) -> bool:
        return leerie._reader_command_granted(
            command, {"allow": shell["allow"]}, root=root, cwd=root, env={},
            runs=lambda words, at: leerie._probe_run_granted(
                words, shell, root=root, cwd=at))

    assert granted('cat a.txt; pytest "tests/test_[x].py" -q') is True
    assert granted("pytest 'tests/test_[x].py'") is True
    assert granted("pytest tests/test_[x].py") is False
    assert granted('pytest "$F"') is False
