"""A base-tree reader's git names only the commits it is given (DESIGN §8,
issue #656).

The base-tree readers read HEAD's tree only (discipline (1)), and that was
held by their grant alone. A grant only pre-approves: the CLI approves
read-only git with no grant (`git log -1`, `git show HEAD~1:<path>` ran on a
`Read`-only grant, CLI 2.1.333), and `git show HEAD:**`'s wildcard matches
`git show HEAD:<path> <ref>:<path>`, which leerie's own reader hook then
allowed in a loop or variable form. So another ref was held off only by the
prompt.

Driven as the CLI runs it: the settings `_worker_guard` builds for the real
tool lists, the real hook script those settings name, a real PreToolUse
event, in a real repository whose other branch holds what HEAD does not.
The call sites are driven for real too (`_delivery_judge_unmet`,
`_ratchet_judge`, only `claude_p` stubbed): the guard each reader gets is
built from the arguments that call site passes."""
from __future__ import annotations

import asyncio
import functools
import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(__file__))
from stub_helpers import _delivery_tree, _judge_verdict  # noqa: E402
from tests.conftest import run_git_out  # noqa: E402
from tests.test_reader_shell_grant import ALLOW, _decide  # noqa: E402
from tests.test_tree_reader_tools import _hook_commands  # noqa: E402

_git = functools.partial(run_git_out, config=("user.email=t@t", "user.name=t"))

LISTS = ["SATISFIED_PROBE_TOOLS", "TREE_READER_TOOLS"]


@pytest.fixture()
def repo(tmp_path, monkeypatch):
    """HEAD (main) and its parent, and a branch `other` off the parent that
    carries what HEAD does not: the deliverable a base-tree reader must not
    find."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
    r = tmp_path / "repo"
    (r / "sub").mkdir(parents=True)
    _git(r, "init", "-q", "-b", "main")
    (r / "f.txt").write_text("foo one\n")
    (r / "sub" / "g.txt").write_text("sub\n")
    _git(r, "add", "-A")
    _git(r, "commit", "-qm", "one")
    _git(r, "branch", "other")
    (r / "f.txt").write_text("foo two\n")
    _git(r, "commit", "-qam", "two")
    _git(r, "checkout", "-q", "other")
    (r / "f.txt").write_text("foo DELIVERED\n")
    _git(r, "commit", "-qam", "deliverable on another branch")
    _git(r, "checkout", "-q", "main")
    return r


def _hook(leerie, root: Path, allowed_tools: str,
          revisions: list[str] | None = None) -> str:
    settings = json.loads(leerie._worker_guard(
        allowed_tools, root, {}, worker="satisfied_probe",
        read_revisions=revisions)["settings"])
    (command,) = [c for c in _hook_commands(settings)
                  if str(leerie.FORBIDDEN_COMMAND_HOOK) in c]
    return command


def _denied(out: dict | None) -> bool:
    return bool(out) and out["permissionDecision"] == "deny"


# Every git a base-tree reader runs that reads another commit, a ref's
# history or another repository, in the shapes the CLI or leerie's own hook
# let through before.
OTHER_REF = [
    # The issue's measured forms: approved by the CLI with no grant.
    "git log -1",
    "git show HEAD~1:f.txt",
    # The wildcard of `git show HEAD:**` matches a second argument.
    "git show HEAD:f.txt other:f.txt",
    # ... and the reader hook allowed it in a loop or variable form.
    "for r in HEAD other; do git show $r:f.txt; done",
    "r=other; git show HEAD:f.txt $r:f.txt",
    "while read r; do git show $r:f.txt; done < refs.txt",
    "git diff other",
    "git diff HEAD~1 -- f.txt",
    "git diff HEAD^!",
    "git show --all",
    "git show :/deliverable",
    "git --no-pager show HEAD..other",
    # Every spelling the forbidden-command matcher reads.
    "sh -c 'git log --all'",
    'echo "$(git log --oneline -3)"',
    "echo other | xargs git show",
    "GIT_DIR=/elsewhere/.git git show HEAD:f.txt",
    "git -C .. show HEAD:f.txt",
]


@pytest.mark.parametrize("tools", LISTS)
@pytest.mark.parametrize("command", OTHER_REF)
def test_another_commit_is_denied(leerie, repo, tools, command):
    out = _decide(_hook(leerie, repo, getattr(leerie, tools)), repo, command)
    assert _denied(out), (tools, command, out)


@pytest.mark.parametrize("command", [
    "git grep foo other",
    "git grep -n foo HEAD~1 -- f.txt",
    "git grep -e foo other:f.txt",
    "cd {r} && git grep -c foo main~1",
    "r=other; git grep foo $r",
    "git ls-files --with-tree=other",
])
def test_a_tree_readers_grep_and_ls_files_of_another_commit_are_denied(
        leerie, repo, command):
    out = _decide(_hook(leerie, repo, leerie.TREE_READER_TOOLS), repo,
                  command.format(r=repo))
    assert _denied(out), (command, out)


# What discipline (1) leaves a base-tree reader: HEAD, the index and the
# working tree, in the shapes its prompts prescribe.
HEAD_ONLY = [
    "git show HEAD:f.txt",
    "git show HEAD:sub/g.txt | head -1",
    "git show :f.txt",
    "git --no-pager show HEAD:f.txt",
    "git diff",
    "git diff --stat HEAD -- f.txt",
    "git status --porcelain",
    "for f in f.txt sub/g.txt; do git show HEAD:$f; done",
    "f=sub/g.txt; git show HEAD:$f | head -1",
]


@pytest.mark.parametrize("tools", LISTS)
@pytest.mark.parametrize("command", HEAD_ONLY)
def test_head_the_index_and_the_tree_stay_readable(leerie, repo, tools,
                                                  command):
    out = _decide(_hook(leerie, repo, getattr(leerie, tools)), repo, command)
    assert out in (None, ALLOW), (tools, command, out)


@pytest.mark.parametrize("command", [
    "git grep foo", "git grep -n foo HEAD -- f.txt", "git grep foo HEAD:sub",
    "git grep --cached foo", "git grep foo -- other", "git grep -n other",
    "git ls-files | head -3",
])
def test_a_tree_readers_grep_of_the_tree_or_head_stays_readable(
        leerie, repo, command):
    out = _decide(_hook(leerie, repo, leerie.TREE_READER_TOOLS), repo,
                  command)
    assert out in (None, ALLOW), (command, out)


def test_the_reason_names_the_command_and_the_rule(leerie, repo):
    hook = _hook(leerie, repo, leerie.SATISFIED_PROBE_TOOLS)
    assert _decide(hook, repo, "git log -1")["permissionDecisionReason"] == (
        "`git log -1`: this session's git is git diff, git show, git status "
        "on HEAD's tree only")
    assert _decide(hook, repo, "git diff other")[
        "permissionDecisionReason"] == (
        "`git diff other`: this session reads HEAD's tree only; this names "
        "another commit or tree")


def test_a_commit_the_reader_is_given_is_readable_and_no_other(leerie, repo):
    """The run base a delivery judge is told to diff against: readable only
    when the call names it, and naming it opens no other commit."""
    base = _git(repo, "rev-parse", "HEAD~1")
    command = f"git diff --stat {base}"
    given = _hook(leerie, repo, leerie.TREE_READER_TOOLS, [base])
    assert _decide(given, repo, command) in (None, ALLOW)
    assert _decide(given, repo, f"git diff {base} -- f.txt") in (None, ALLOW)
    assert _denied(_decide(given, repo, "git diff other"))
    assert _denied(_decide(
        _hook(leerie, repo, leerie.TREE_READER_TOOLS), repo, command))


def test_the_payload_carries_the_commits_for_a_base_tree_list_only(leerie,
                                                                   repo):
    assert leerie._reader_hook_payload(
        leerie.SATISFIED_PROBE_TOOLS)["revisions"] == []
    assert leerie._reader_hook_payload(
        leerie.TREE_READER_TOOLS, ["abc"])["revisions"] == ["abc"]
    # A list not held to one tree carries none, and its git is the CLI's.
    assert leerie._reader_hook_payload(
        leerie.INSPECT_TOOLS, ["abc"])["revisions"] is None
    inspect = _hook(leerie, repo, leerie.INSPECT_TOOLS)
    assert _decide(inspect, repo, "git log -1 other") == ALLOW


# --- the call sites: the guard each reader gets from the call that runs it --


def _guard_decides(leerie, kw: dict, command: str) -> dict | None:
    """`command` decided by the guard `claude_p` builds from this call's own
    arguments, in the reader's own working directory."""
    hook = _hook_from_call(leerie, kw)
    return _decide(hook, Path(kw["cwd"]), command)


def _hook_from_call(leerie, kw: dict) -> str:
    settings = json.loads(leerie._worker_guard(
        kw["allowed_tools"], kw["cwd"], {}, worker=kw["schema_key"],
        read_revisions=kw.get("read_revisions"))["settings"])
    (command,) = [c for c in _hook_commands(settings)
                  if str(leerie.FORBIDDEN_COMMAND_HOOK) in c]
    return command


def _staging_with_a_run(leerie, tmp_path):
    """A staging tree cut at `base`, the run's one commit on top, and a
    branch `elsewhere` holding a commit the run never had."""
    st = leerie.State(tmp_path / "state", "r")
    st.data = {"task": "t", "worker_count": 0}
    staging = _delivery_tree(leerie._staging_path(st.run_dir))
    base = _git(staging, "rev-parse", "HEAD")
    st.repo_set("base_sha", base)
    _git(staging, "branch", "elsewhere")
    (staging / "run.txt").write_text("the run's change\n")
    _git(staging, "add", "run.txt")
    _git(staging, "commit", "-qm", "run change")
    _git(staging, "checkout", "-q", "elsewhere")
    (staging / "other.txt").write_text("not the run's\n")
    _git(staging, "add", "other.txt")
    _git(staging, "commit", "-qm", "elsewhere")
    _git(staging, "checkout", "-q", "-")
    return st, staging, base


def test_the_delivery_readers_read_the_run_base_and_no_other_commit(
        leerie, tmp_path, monkeypatch):
    st, staging, base = _staging_with_a_run(leerie, tmp_path)
    seen: list[dict] = []

    async def reader(**kw):
        seen.append({
            "key": kw["schema_key"],
            "base": _guard_decides(leerie, kw, f"git diff --stat {base}"),
            "elsewhere": _guard_decides(leerie, kw,
                                        "git show elsewhere:other.txt"),
            "log": _guard_decides(leerie, kw, "git log -1 elsewhere")})
        if kw["schema_key"] == "delivery_enumerator":
            return {"sets": []}
        return {"verdicts": [_judge_verdict(0, True)]}

    monkeypatch.setattr(leerie, "claude_p", reader)
    asyncio.run(leerie._delivery_judge_unmet(
        "t", [{"item": "the feature exists"}], staging, st,
        {**leerie.DEFAULT_CAPS}, {}, {}, "final"))
    assert [s["key"] for s in seen] == ["delivery_enumerator",
                                        "delivery_judge"]
    for s in seen:
        assert s["base"] in (None, ALLOW), s
        assert _denied(s["elsewhere"]), s
        assert _denied(s["log"]), s


def test_the_ratchet_reads_the_commit_it_is_told_the_change_since(
        leerie, tmp_path, monkeypatch):
    st, staging, pre = _staging_with_a_run(leerie, tmp_path)
    post = _git(staging, "rev-parse", "HEAD")
    st.data["required_items"] = [{"item": "the feature exists"}]
    seen: list[dict] = []

    async def judge(**kw):
        seen.append({
            "pre": _guard_decides(leerie, kw, f"git diff {pre} HEAD"),
            "elsewhere": _guard_decides(leerie, kw, "git diff elsewhere")})
        return {"verdicts": [{"item_index": 0, "met": True,
                              "evidence": "e", "evidence_files": []}]}

    monkeypatch.setattr(leerie, "claude_p", judge)
    asyncio.run(leerie._ratchet_judge(
        st, {**leerie.DEFAULT_CAPS}, {}, {}, staging, pre, post,
        {0: "prior"}, [0], typed_evidence=[], label="t"))
    assert seen
    for s in seen:
        assert s["pre"] in (None, ALLOW), s
        assert _denied(s["elsewhere"]), s


def test_git_run_outside_the_readers_own_repository_is_denied(
        leerie, repo, tmp_path):
    """Its revisions are resolved in the worker's own repository, so git run
    after a `cd` out of it would read another's refs unchecked: a branch
    only the other repository holds resolves to nothing here."""
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    _git(elsewhere, "init", "-q", "-b", "main")
    (elsewhere / "x.txt").write_text("x\n")
    _git(elsewhere, "add", "-A")
    _git(elsewhere, "commit", "-qm", "x")
    _git(elsewhere, "branch", "only-there")
    for tools in LISTS:
        hook = _hook(leerie, repo, getattr(leerie, tools))
        for command in (f"cd {elsewhere} && git show only-there:x.txt",
                        f"pushd {elsewhere}; git show HEAD:x.txt",
                        "d=..; cd $d && git show HEAD:f.txt",
                        "cd - && git show HEAD:f.txt"):
            assert _denied(_decide(hook, repo, command)), (tools, command)
        # A cd inside its own tree is not another repository.
        assert _decide(hook, repo, "cd sub && git show HEAD:sub/g.txt") in (
            None, ALLOW), tools


# --- #873: a plain statement is a shell variable, not git's environment ----


def test_a_plain_statement_of_a_given_commit_is_allowed_by_its_value(
        leerie, repo):
    """A delivery judge's `B=<run base>; git diff --stat $B` was refused 52
    times in one run as "git with an environment assignment": the statement
    was read as git's environment and the upper-case name as one git reads.
    An unexported `B` never reaches git; its value is an expansion, checked
    as the revision it names. Granted by the hook, not left to the CLI,
    which refuses any variable."""
    base = _git(repo, "rev-parse", "HEAD~1")
    given = _hook(leerie, repo, leerie.TREE_READER_TOOLS, [base])
    for command in (f"B={base}; git diff --stat $B",
                    f"B={base}; git diff --stat $B; git diff $B -- f.txt",
                    f"BASE={base}; git diff $BASE -- f.txt",
                    f"b={base}; git diff --stat $b"):
        assert _decide(given, repo, command) == ALLOW, command
    # The value is what is checked: another commit stays denied.
    out = _decide(given, repo, "B=other; git diff --stat $B")
    assert out["permissionDecisionReason"] == (
        "`git diff --stat $B`: this session reads HEAD's tree only and "
        f"{base}'s; this names another commit or tree")


@pytest.mark.parametrize("command", [
    "export B={base}; git diff $B",
    "GIT_DIR=/elsewhere/.git git diff HEAD",
    "b=x git diff HEAD",
    "env -C .. git diff HEAD",
    "export GIT_DIR=/elsewhere/.git; git diff",
    "GIT_DIR=/elsewhere/.git; export GIT_DIR; git diff",
    "declare -x GIT_DIR=/elsewhere/.git; git diff",
    "set -a; GIT_DIR=/elsewhere/.git; git diff",
    "set -ea; GIT_DIR=/elsewhere/.git; git diff",
    "set -o allexport; GIT_DIR=/elsewhere/.git; git diff",
    "if true; then export GIT_DIR=/elsewhere/.git; fi; git diff",
    "f() {{ local -x GIT_DIR=/elsewhere/.git; git diff; }}; f",
    "source ./vars; git diff HEAD",
    # Bash's own variables change how it runs git, exported or not.
    "IFS=:; git diff HEAD",
    "CDPATH=..; cd sub && git diff HEAD",
])
def test_a_setting_that_reaches_git_or_the_shell_is_denied(leerie, repo,
                                                         command):
    base = _git(repo, "rev-parse", "HEAD~1")
    given = _hook(leerie, repo, leerie.TREE_READER_TOOLS, [base])
    out = _decide(given, repo, command.format(base=base))
    assert _denied(out), (command, out)
    assert "exported, prefixed or shell setting" in out[
        "permissionDecisionReason"], out


def test_a_name_the_environment_holds_reaches_git(leerie, repo):
    """An inherited name is exported: assigning it changes git's
    environment, whatever its case."""
    base = _git(repo, "rev-parse", "HEAD~1")
    given = _hook(leerie, repo, leerie.TREE_READER_TOOLS, [base])
    for command in (f"RB={base}; git diff --stat $RB",
                    f"rb={base}; git diff --stat $rb"):
        assert _decide(given, repo, command) == ALLOW, command
        name = command.split("=", 1)[0]
        assert _denied(_decide(given, repo, command, **{name: "set"})), \
            command
