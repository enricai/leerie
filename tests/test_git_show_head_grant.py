"""A reader's grant names the form its prompt prescribes, as the CLI reads it
(DESIGN §8).

The base-tree readers' prompts tell them to read a file as
`git show HEAD:<path>`. Their grant was `Bash(git show HEAD:*)`, which the CLI
reads as its legacy prefix rule: `git show HEAD` alone or followed by a space
(CLI 2.1.333: `n===e.prefix||n.startsWith(e.prefix+" ")`). So it never
matched the prescribed form, and leerie's hook, which decides by the same
grant the commands the CLI refuses for a variable, loop or substitution,
never allowed one: `for f in a b; do git show HEAD:$f; done` was refused
(measured live with the hook `_worker_guard` builds). It did match
`git show HEAD <other-ref>`, a form the base-tree discipline excludes.

Driven as the CLI runs it: the settings `_worker_guard` builds for the real
tool lists, the real hook script, a real PreToolUse event, the command built
from each prompt's own example."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from tests.conftest import run_git_out
from tests.test_reader_shell_grant import ALLOW, _decide, _guard_hook

_PROMPTS = Path(__file__).resolve().parent.parent / "prompts"
PRESCRIBED = "git show HEAD:<path>"


def _prescribing_prompts() -> list[str]:
    return sorted(p.stem for p in _PROMPTS.glob("*.md")
                  if f"`{PRESCRIBED}`" in p.read_text())


def test_the_base_tree_readers_prompts_prescribe_the_form():
    """Anti-vacuity: the form under test is the one the prompts name."""
    assert set(_prescribing_prompts()) >= {
        "delivery_enumerator", "delivery_judge", "no_work_judge",
        "satisfied_probe"}


@pytest.fixture()
def tree(tmp_path, monkeypatch):
    """A checkout at its second commit, with a branch `other` holding a
    commit HEAD does not."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
    t = tmp_path / "tree"
    (t / "sub").mkdir(parents=True)
    (t / "a.txt").write_text("one\n")
    (t / "sub" / "b.txt").write_text("two\n")
    ident = ("user.email=t@t", "user.name=t")
    run_git_out(t, "init", "-q", "-b", "main")
    run_git_out(t, "add", "-A")
    run_git_out(t, "commit", "-qm", "one", config=ident)
    run_git_out(t, "branch", "other")
    run_git_out(t, "commit", "-q", "--allow-empty", "-m", "two",
                config=ident)
    return t


def _shapes(form: str) -> list[str]:
    """The prompt's form in the shapes the CLI refuses and the hook
    decides: a variable, a loop, a substitution."""
    return [
        "for f in a.txt sub/b.txt; do " + form.replace("<path>", "$f")
        + "; done",
        "f=sub/b.txt; " + form.replace("<path>", "$f") + " | head -1",
        "echo \"$(" + form.replace("<path>", "a.txt") + ")\" | wc -l",
    ]


@pytest.mark.parametrize("prompt", _prescribing_prompts())
@pytest.mark.parametrize("tools", ["SATISFIED_PROBE_TOOLS",
                                   "TREE_READER_TOOLS"])
def test_the_prescribed_form_is_granted(leerie, tree, prompt, tools):
    text = (_PROMPTS / f"{prompt}.md").read_text()
    (form,) = {m for m in re.findall(r"`([^`\n]+)`", text) if m == PRESCRIBED}
    hook = _guard_hook(leerie, tree, getattr(leerie, tools))
    for command in _shapes(form):
        assert _decide(hook, tree, command) == ALLOW, (prompt, command)


@pytest.mark.parametrize("tools", ["SATISFIED_PROBE_TOOLS",
                                   "TREE_READER_TOOLS"])
def test_another_ref_is_denied(leerie, tree, tools):
    """The grant reads HEAD's tree only: another commit, the space form the
    prefix rule let through, and the second argument the wildcard matches
    are denied (DESIGN §8 *A base-tree reader's git names only the commits
    it is given*), not left to the CLI, which approves read-only git."""
    hook = _guard_hook(leerie, tree, getattr(leerie, tools))
    for command in ("r=other; git show $r:a.txt",
                    "for r in HEAD~1 other; do git show $r:a.txt; done",
                    "r=other; git show HEAD $r",
                    "f=a.txt; git show other:$f",
                    "git show HEAD:a.txt other:a.txt"):
        assert _decide(hook, tree, command)["permissionDecision"] == (
            "deny"), command


def test_the_grant_is_the_clis_wildcard_rule(leerie):
    """The rule as the hook carries it: `git show HEAD:` then anything, not
    the prefix-then-space reading of a `:*` body."""
    allow = leerie._reader_hook_payload(leerie.SATISFIED_PROBE_TOOLS)["allow"]
    shows = [p for p in allow if p.startswith("git show")]
    assert shows == ["git show HEAD:**"]
    assert leerie._rule_matches("git show HEAD:sub/b.txt", shows[0])
    assert not leerie._rule_matches("git show HEAD main", shows[0])
    # The legacy reading, as the hook rewrites a `:*` body: never the form.
    assert not leerie._rule_matches("git show HEAD:sub/b.txt",
                                    "git show HEAD *")
