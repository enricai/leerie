"""The sites #1237 found past a repo-wide guard, brought back under its rule,
each pinned by what it now does — not only by the guard's static scan.

- A base-tree reader's revisions are resolved in the repository its own git
  reads (`_worker_git_args`: the addressing leerie gave the worker's CLI,
  `LEERIE_CLI_GIT`, which for a reader names its reader repository), never
  in one git discovers from the hook's working directory (DESIGN §6
  *Leerie's git never takes a tree's repository from the tree*, §8 *A
  base-tree reader's git names only the commits it is given*).
- A directory of path links another grant published first is kept, and this
  call's own copy removed through the owner-aware removal (`_publish_dir`).
- A re-drive implementer's typed defect answer names its repository in a run
  of several (`REPO_SCOPED_FIELDS`), and one naming another repository is
  rejected, as a set-case objection is.

Driven on the real path: the real hook process and real git; the real
`_system_path_links`; the real `_workspace_schema` and
`_ingest_subtask_result`.
"""
from __future__ import annotations

import functools
import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(__file__))
from tests.conftest import run_git_out  # noqa: E402
from tests.test_base_tree_git_refs import _denied, _hook  # noqa: E402
from tests.test_reader_shell_grant import _decide  # noqa: E402

_git = functools.partial(run_git_out, config=("user.email=t@t", "user.name=t"))


@pytest.fixture()
def trees(tmp_path, monkeypatch):
    """A tree whose own repository's HEAD is `tree_head`, and a reader
    repository (another repository, as `_make_reader_repo` makes one) whose
    HEAD is `reader_head`, a commit the tree's repository does not hold."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
    tree = tmp_path / "tree"
    tree.mkdir()
    _git(tree, "init", "-q", "-b", "main")
    (tree / "f.txt").write_text("tree's\n")
    _git(tree, "add", "-A")
    _git(tree, "commit", "-qm", "tree")
    reader = tmp_path / "reader"
    reader.mkdir()
    _git(reader, "init", "-q", "-b", "main")
    (reader / "f.txt").write_text("reader's\n")
    _git(reader, "add", "-A")
    _git(reader, "commit", "-qm", "reader")
    return (tree, reader, _git(tree, "rev-parse", "HEAD").strip(),
            _git(reader, "rev-parse", "HEAD").strip())


def _cli_git(leerie, tree: Path, git_dir: Path) -> dict[str, str]:
    """The environment `claude_p` gives a base-tree reader's CLI (and so its
    hook): `_cli_git_env` with the grant's reader repository."""
    env = leerie._cli_git_env(tree, os.environ.get("PATH", ""),
                              str(git_dir))
    return {leerie.CLI_GIT_ENV: env[leerie.CLI_GIT_ENV]}


def test_a_readers_revisions_resolve_in_its_reader_repository(leerie, trees):
    """HEAD is the reader repository's HEAD: its commit is readable, and the
    tree's own HEAD — a commit only discovery from the working directory
    would find — names nothing the reader reads, so it is denied."""
    tree, reader, tree_head, reader_head = trees
    hook = _hook(leerie, tree, leerie.TREE_READER_TOOLS)
    env = _cli_git(leerie, tree, reader / ".git")
    assert not _denied(_decide(hook, tree, f"git show {reader_head}:f.txt",
                               **env))
    assert _denied(_decide(hook, tree, f"git show {tree_head}:f.txt",
                           **env))


def test_with_no_cli_addressing_the_trees_own_repository_answers(leerie,
                                                                 trees):
    """A tree outside every run, its CLI given no addressing: leerie's own
    for the tree (`_tree_git_args`), its own repository."""
    tree, _reader, tree_head, reader_head = trees
    hook = _hook(leerie, tree, leerie.TREE_READER_TOOLS)
    assert not _denied(_decide(hook, tree, f"git show {tree_head}:f.txt"))
    assert _denied(_decide(hook, tree, f"git show {reader_head}:f.txt"))


def test_an_unreadable_addressing_resolves_nothing(leerie, trees):
    """Addressing that cannot be read names no repository: git fails, and a
    revision it cannot resolve is denied — HEAD's included."""
    tree, _reader, tree_head, _reader_head = trees
    assert leerie._git_object_ids(
        leerie._worker_git_args({leerie.CLI_GIT_ENV: "{not json"}, str(tree)),
        ["HEAD"]) is None
    assert leerie._git_object_ids(
        leerie._worker_git_args({}, str(tree)), ["HEAD"]) == {tree_head}


def test_path_links_another_grant_published_first_are_kept(leerie, tmp_path,
                                                            monkeypatch):
    """Two grants build the same links at once: the first to publish wins;
    the second keeps it, and its own copy is gone."""
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "tool").write_text("#!/bin/sh\n")
    root = tmp_path / "root"
    root.mkdir()
    real_symlink = os.symlink
    published = []

    def symlink_racing(src, dst, *a, **k):
        # Another grant publishes the same directory while this one fills
        # its scratch copy (`<top>/.<final name>.<random>`).
        scratch = Path(dst).parent
        if not published:
            theirs = scratch.parent / scratch.name.split(".")[1]
            theirs.mkdir()
            (theirs / "theirs").write_text("")
            published.append(theirs)
        return real_symlink(src, dst, *a, **k)

    monkeypatch.setattr(os, "symlink", symlink_racing)
    got = leerie._system_path_links(run_dir, [str(bin_dir)], [], root)
    assert published and got == str(published[0])
    top = run_dir / leerie.PATH_LINKS_NAME
    # Theirs, untouched; no scratch copy left beside it.
    assert sorted(p.name for p in Path(got).iterdir()) == ["theirs"]
    assert [p.name for p in top.iterdir()] == [published[0].name]


def test_a_defect_answer_names_its_repository(leerie, monkeypatch):
    """In a run of several repositories the implementer's `defect_answers`
    entries carry `repo` (an enum of the run's aliases, required), and one
    naming another repository than the subtask's is rejected."""
    schema = leerie._workspace_schema("implementer", ["svc-a", "svc-b"])
    item = schema["properties"]["defect_answers"]["items"]
    assert "repo" in item["required"]
    repo = item["properties"]["repo"]
    if "$ref" in repo:
        repo = schema["$defs"][repo["$ref"].rsplit("/", 1)[1]]
    assert repo["enum"] == ["svc-a", "svc-b"]
    monkeypatch.setattr(leerie, "_multi_repo", lambda: True)
    out = leerie._ingest_subtask_result("implementer", {
        "status": "complete", "summary": "s",
        "defect_answers": [
            {"repo": "svc-b", "defect_key": "k1", "answer": "fixed"},
            {"repo": "svc-a", "defect_key": "k2", "answer": "fixed"}]},
        "svc-a")
    assert [a["defect_key"] for a in out["defect_answers"]] == ["k2"]
    assert any("defect_answers[0]" in m and "svc-b" in m
               for m in out["repo_mismatches"]), out
