"""A review made again on a later tree judges only code that changed (DESIGN
§9; #1148, mode 2).

Each review of a new tree used to count as new every verified finding the
first review had not made with the very same words and line bounds. A review
is a sample, so a re-read of unchanged lines in other words, or a finding an
intermediate review had raised and the run had decided, came back as a new
open defect of the tree that ships, and the open-defect set never converged.
Measured on one run: the last of six reviews raised 7 findings, every one on
lines an earlier review had read unchanged, and all 7 became open defects.

Real path: `_run_pr_review` and `_run_shipping_pr_review` over a real run
repository and real commits, then `_shipped_review_new_findings`, the one
reader that decides which of the shipped review's findings the re-decision
judges as new. Stubbed: `claude_p` only (the reviewer's replies). The
several-repository case calls `_shipped_review_new_findings` directly on a
stand-in run state over real run repositories, one per alias.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from tests.conftest import run_git_cwd_first_stdout as _git
from tests.test_pr_review_of_the_shipping_tree import (
    _commit, _review, _review_shipping, _setup, _stub)
from tests.test_run_final_conformance import env  # noqa: F401

G = {"item_id": None, "kind": "bug", "path": "api.py",
     "line_start": 1, "line_end": 2, "quote": "def g():\n    return 2",
     "item_span_quote": None, "explanation": "g ignores its input"}
# The same lines, read again in other words and other bounds.
G_AGAIN = {**G, "line_end": 1, "quote": "def g():",
           "explanation": "g never reads its argument, so every call returns 2"}


def _new(env) -> list[tuple[str, str, str]]:  # noqa: F811
    return [(fid, f["path"], f["quote"]) for fid, f in
            env["leerie"]._shipped_review_new_findings(env["st"])]


def test_a_reread_of_unchanged_lines_in_other_words_is_not_new(
        env, monkeypatch):  # noqa: F811
    """The first review flags g; an unrelated commit moves the tree; the
    review of the tree that ships flags g's unchanged lines again in other
    words, and flags the line the commit changed. Only the changed line's
    finding is new: g was judged by the first review, whose finding (pr-0)
    still stands."""
    leerie = env["leerie"]
    _setup(env)
    f_new = {**G, "path": "src.py", "line_end": 1, "quote": "    return 1",
             "explanation": "f returns a constant"}
    _stub(leerie, monkeypatch, [[G], [G_AGAIN, f_new]])
    _review(env)
    _commit(env["staging"], "src.py", "def f():\n    return 1\n", "change f")
    rec = _review_shipping(env)
    assert [f["verified"] for f in rec["findings"]] == [True, True]
    assert _new(env) == [("prs-1", "src.py", "    return 1")]


def test_lines_moved_by_an_edit_above_them_are_still_unchanged(
        env, monkeypatch):  # noqa: F811
    """Lines added above g shift its line numbers, not its code: the
    shipped review's finding on g, at the new numbers, is the first
    review's reading of the same lines, so not new."""
    leerie = env["leerie"]
    _setup(env)
    moved = {**G_AGAIN, "line_start": 3, "line_end": 3}
    _stub(leerie, monkeypatch, [[G], [moved]])
    _review(env)
    _commit(env["staging"], "api.py",
            "import os\n\ndef g():\n    return 2\n", "import above g")
    _review_shipping(env)
    assert _new(env) == []


def test_lines_a_commit_changed_are_read_afresh(env, monkeypatch):  # noqa: F811
    """The first review flags g; a commit rewrites g; the shipped review
    flags the rewritten lines. They changed since every earlier review read
    them, so the finding is new, whatever the first review said there."""
    leerie = env["leerie"]
    _setup(env)
    rewritten = {**G, "quote": "def g():\n    return 3",
                 "explanation": "g still ignores its input"}
    _stub(leerie, monkeypatch, [[G], [rewritten]])
    _review(env)
    _commit(env["staging"], "api.py", "def g():\n    return 3\n", "rewrite g")
    _review_shipping(env)
    assert _new(env) == [("prs-0", "api.py", "def g():\n    return 3")]


def test_a_finding_an_intermediate_review_raised_is_not_new_again(
        env, monkeypatch):  # noqa: F811
    """The first review flags nothing. A commit rewrites g, and the review
    of that tree raises the rewritten lines: new there, so its re-decision
    judges it. The tree moves again without touching g, and the next review
    raises g's lines once more in other words: the intermediate review
    already judged them, so the run's decision on that finding stands and no
    new row is counted."""
    leerie = env["leerie"]
    _setup(env)
    g3 = {**G, "quote": "def g():\n    return 3"}
    g3_again = {**g3, "line_end": 1, "quote": "def g():",
                "explanation": "g never reads its argument"}
    _stub(leerie, monkeypatch, [[], [g3], [g3_again]])
    _review(env)
    _commit(env["staging"], "api.py", "def g():\n    return 3\n", "rewrite g")
    _review_shipping(env)
    assert _new(env) == [("prs-0", "api.py", "def g():\n    return 3")]
    _commit(env["staging"], "src.py", "def f():\n    return 5\n", "change f")
    _review_shipping(env)
    assert len(env["st"].data["pr_review_shipped_earlier"]) == 1
    assert _new(env) == []


def test_a_finding_on_lines_no_earlier_review_saw_is_new(env, monkeypatch):  # noqa: F811
    """A file added after every earlier review has no earlier reading at
    all: the shipped review's finding on it is new."""
    leerie = env["leerie"]
    _setup(env)
    h = {**G, "path": "new.py", "quote": "def h():\n    return 4",
         "explanation": "h ignores its input"}
    _stub(leerie, monkeypatch, [[G], [h]])
    _review(env)
    _commit(env["staging"], "new.py", "def h():\n    return 4\n", "add h")
    _review_shipping(env)
    assert _new(env) == [("prs-0", "new.py", "def h():\n    return 4")]


@pytest.mark.parametrize("changed", [False, True])
def test_at_several_repositories_each_finding_is_checked_in_its_own(
        leerie, tmp_path, monkeypatch, changed):
    """At several repositories a review's head is an epoch: each finding is
    checked in the repository it names (`repo`), between that repository's
    commits in the two epochs, under its binding. A finding on `a`'s lines
    a later commit of `a` left alone is not new; the same lines changed are
    read afresh; a finding naming a repository neither epoch lists is new,
    since nothing shows its lines unchanged."""
    monkeypatch.setenv(leerie.REPO_ALIASES_ENV, "a,b")
    run = tmp_path / "run"
    run.mkdir()
    branch = f"refs/heads/{leerie._compute_run_branch('r1')}"
    heads: dict[str, list[str]] = {}
    for alias in ("a", "b"):
        work = tmp_path / f"work-{alias}"
        work.mkdir()
        _git(work, "init", "-q")
        _commit(work, "api.py", "def g():\n    return 2\n", "g")
        heads[alias] = [_git(work, "rev-parse", "HEAD")]
        bare = run / f"{leerie.RUN_REPO_NAME}.{alias}"
        _git(work, "init", "-q", "--bare", str(bare))
        _git(work, "push", "-q", str(bare), f"HEAD:{branch}")
    work = tmp_path / "work-a"
    if changed:
        _commit(work, "api.py", "def g():\n    return 3\n", "rewrite g")
    else:
        _commit(work, "other.py", "x = 1\n", "unrelated")
    heads["a"].append(_git(work, "rev-parse", "HEAD"))
    _git(work, "push", "-q", str(run / f"{leerie.RUN_REPO_NAME}.a"),
         f"HEAD:{branch}")
    quote = "def g():\n    return 3" if changed else G["quote"]
    st = SimpleNamespace(run_dir=str(run), run_id="r1", data={
        "pr_review": {"head": {"a": heads["a"][0], "b": heads["b"][0]},
                      "at": "2026-01-01T00:00:00+00:00", "findings": []},
        "pr_review_shipped": {
            "head": {"a": heads["a"][1], "b": heads["b"][0]},
            "at": "2026-01-02T00:00:00+00:00",
            "findings": [{**G_AGAIN, "quote": quote, "repo": "a",
                          "verified": True},
                         {**G, "repo": "c", "verified": True}]}})
    got = [fid for fid, _ in leerie._shipped_review_new_findings(st)]
    assert got == (["prs-0", "prs-1"] if changed else ["prs-1"])
