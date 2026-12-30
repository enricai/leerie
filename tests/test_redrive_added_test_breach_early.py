"""A breach the group's own commit made is decided, and given back, at once
(DESIGN §8 *A breach the group's own commit made is decided, and given back,
at once*; issue #861).

A re-drive group whose commit edited a case of a test file the run added was
measured whole — its held-out sets, its test runs, B* — and only then rolled
back by the run-added-test rule, though nothing after its commit could change
that verdict: no note licensed the file, and the follow-up's licence never
covers a file the group's own commit changed. Its worker never saw why. Here
the real re-drive runs over real git with a real merge check; only
`claude_p` (the workers, each leaving a resumable transcript), the held-out
evaluator, the broker cgroup and the host-pressure gate are stubbed.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from tests.conftest import HAS_TREESITTER
from tests.conftest import run_git_cwd_first_stdout as _git
from tests.test_redrive_added_test_rule import (ADDED, TEST_TEXT, WORDS,
                                                _commit, _g, _groups, _world)
from tests.test_round_worker_fixes_its_merge_checks import _resumable

# A case of the run's own test changed: not comments, no note licenses it.
EDITED = TEST_TEXT.replace("toBe(1)", "toBe(2)")
NEW_TEST = "src/a.more.test.ts"
FIXED_CODE = "export const a = 1; // FIXED\n"


def _fix_and_edit(w) -> None:
    (w.staging / "src" / "a.ts").write_text(FIXED_CODE)
    (w.staging / ADDED).write_text(EDITED)
    _git(w.staging, "commit", "-qam", "fix a, edit the run's test")


def _put_back(w) -> None:
    # What the re-ask asks for: the run's test as the round found it, the new
    # case in a new file, the production change kept.
    (w.staging / ADDED).write_text(TEST_TEXT)
    (w.staging / NEW_TEST).write_text(
        "import { a } from './a';\nit('a is two', () => {});\n")
    _git(w.staging, "add", NEW_TEST)
    _git(w.staging, "commit", "-qam", "put the run's test back")


def _spy_measurements(leerie, monkeypatch) -> list[tuple[str, str]]:
    """Every held-out set and merge-check measurement: its label and the
    commit it measured."""
    labels: list[tuple[str, str]] = []
    sets = leerie._evaluate_acceptance_sets
    checks = leerie._ci_round_regressions

    async def spy_sets(st, caps, tree, sets_, label, **kw):
        labels.append((f"sets:{label}", _git(
            tree, "rev-parse", str(kw.get("rev") or "HEAD"))))
        return await sets(st, caps, tree, sets_, label, **kw)

    async def spy_checks(st, caps, staging, pre, post, *, label):
        labels.append((f"checks:{label}", post))
        return await checks(st, caps, staging, pre, post, label=label)
    monkeypatch.setattr(leerie, "_evaluate_acceptance_sets", spy_sets)
    monkeypatch.setattr(leerie, "_ci_round_regressions", spy_checks)
    return labels


def test_the_worker_is_re_asked_in_the_round_and_the_round_is_kept(
        leerie, tmp_path, monkeypatch):
    w = _world(leerie, tmp_path, monkeypatch, n_sets=1)
    w.edits = [_fix_and_edit, _put_back]
    seen = _resumable(leerie, monkeypatch, w.st.run_dir)
    labels = _spy_measurements(leerie, monkeypatch)
    w.run()
    groups = _groups(w)
    g = groups[0]
    # The same worker, its session resumed, told which file and what to do.
    # Then the check that failed at the round's start without naming a file
    # passes on its commit, so whether the round narrowed it is asked
    # (DESIGN §8 *A kept repair never narrows*); the answer names nothing.
    assert [c["sid"] for c in seen] == ["delivery-redrive-r1-g0",
                                        "delivery-redrive-r1-g0-breach1",
                                        "check-narrowing-redrive-r1g0-pins"]
    assert seen[1]["resume"] == "S-delivery-redrive-r1-g0"
    note = seen[1]["prompt"]
    assert f"  - `{ADDED}`" in note
    assert f"git checkout {w.start[:12]} -- <file>" in note
    assert "Keep your production change" in note
    (asked,) = g["commit_breach_reasks"]
    assert asked["breaches"] == {"added_test_breach": [WORDS]}
    # Kept in its own round: no round lost to the breach.
    assert len(groups) == 1
    assert not g.get("rolled_back"), g.get("rollback_reason")
    assert g["added_test_breach"] == []
    assert g["fixed"] == ["1:src/a.test.ts"]
    head = _git(w.staging, "rev-parse", "HEAD")
    assert _git(w.staging, "show", f"HEAD:{ADDED}") == TEST_TEXT.rstrip("\n")
    assert _git(w.staging, "show", "HEAD:src/a.ts") == FIXED_CODE.rstrip("\n")
    assert head == g["post_sha"] != w.start
    # The breaching commit was never measured; the round's sets were, on
    # the commit that put the test back.
    assert asked["post_sha"] != head
    assert ("sets:redrive-r1g0", head) in labels
    assert [lbl for lbl, sha in labels if sha == asked["post_sha"]] == []
    assert w.L._decide_outcome(w.st, any_commits=True) == "done"


def test_a_worker_that_keeps_the_breach_is_rolled_back_unmeasured(
        leerie, tmp_path, monkeypatch):
    w = _world(leerie, tmp_path, monkeypatch, n_sets=1)
    w.edits = [_fix_and_edit]          # the re-ask changes nothing
    seen = _resumable(leerie, monkeypatch, w.st.run_dir)
    labels = _spy_measurements(leerie, monkeypatch)
    w.run()
    g = _groups(w)[0]
    assert [c["sid"] for c in seen] == ["delivery-redrive-r1-g0",
                                        "delivery-redrive-r1-g0-breach1"]
    assert len(g["commit_breach_reasks"]) == 1
    assert g.get("rolled_back") is True
    assert g["added_test_breach"] == [WORDS]
    assert g["rollback_reason"] == (
        "it changed or deleted a test this run added, which no "
        f"re-drive round may: {WORDS}")
    (rb,) = w.st.data["round_rollbacks"]
    assert rb["causes"] == ["broke_existing_test"]
    # Nothing of its commit was measured: no set, no merge check of the
    # round (only the re-drive's own start measurement before it).
    assert [lbl for lbl, _sha in labels if "r1g0" in lbl] == []
    assert _git(w.staging, "rev-parse", "HEAD") == w.start


# --- the decided part of the rule, on real git -------------------------------

CASE = ("import { a } from './a';\n"
        "it('a', () => { expect(a).toBe(1); });\n")


def _repo_with_run_tests(tmp_path: Path, names: list[str]
                         ) -> tuple[Path, str, str]:
    """A repo whose base has `src/old.test.ts` and whose next commit (the
    round's start) adds `src/<name>.test.ts` per name: the run's tests."""
    repo = tmp_path / "r"
    repo.mkdir()
    _g(repo, "init", "-q", "-b", "main")
    _g(repo, "config", "user.email", "t@t")
    _g(repo, "config", "user.name", "t")
    base = _commit(repo, {"src/a.ts": "export const a = 1;\n",
                          "src/old.test.ts": CASE})
    pre = _commit(repo, {f"src/{n}.test.ts": CASE for n in names})
    return repo, base, pre


def test_the_decided_breach_leaves_out_only_what_a_later_stage_decides(
        leerie, tmp_path):
    repo, base, pre = _repo_with_run_tests(
        tmp_path, ["edited", "deleted", "located", "untouched"])
    post = _commit(repo, {
        "src/edited.test.ts": CASE.replace("toBe(1)", "toBe(2)"),
        "src/deleted.test.ts": None,
        "src/located.test.ts": CASE.replace("toBe(1)", "toBe(3)"),
        "src/old.test.ts": CASE.replace("toBe(1)", "toBe(4)"),
        "src/a.ts": "export const a = 2;\n"})
    notes = [{"kind": "unmet_item", "process": True,
              "locations": [{"path": "src/located.test.ts",
                             "start_line": 2, "end_line": 2}]}]
    # The run's tests the commit edited or deleted, by no licence a later
    # stage can give; never the base's test, the code, an untouched file or
    # the lines a located note cites.
    assert leerie._redrive_added_test_breach_decided(
        repo, base, pre, post, notes) == [
        "src/deleted.test.ts (a test this run added)",
        "src/edited.test.ts (a test this run added)"]
    # The full rule, unlicensed, names the located file too: that is what
    # the decided read leaves to a later stage.
    assert leerie._redrive_added_test_breach(repo, base, pre, post) == [
        f"src/{n}.test.ts (a test this run added)"
        for n in ("deleted", "edited", "located")]
    # A commit that left the run's tests alone has nothing decided.
    assert leerie._redrive_added_test_breach_decided(
        repo, base, pre, pre, notes) == []


@pytest.mark.skipif(not HAS_TREESITTER,
                    reason="no working tree-sitter parser on this host")
def test_a_comment_only_change_is_left_to_its_runner(leerie, tmp_path):
    repo, base, pre = _repo_with_run_tests(tmp_path, ["commented", "edited"])
    post = _commit(repo, {
        "src/commented.test.ts": CASE + "// why it holds\n",
        "src/edited.test.ts": CASE.replace("toBe(1)", "toBe(2)")})
    assert leerie._comment_only_files(repo, pre, post) == [
        "src/commented.test.ts"]
    assert leerie._redrive_added_test_breach_decided(
        repo, base, pre, post, []) == [
        "src/edited.test.ts (a test this run added)"]
    assert leerie._redrive_added_test_breach(repo, base, pre, post) == [
        "src/commented.test.ts (a test this run added)",
        "src/edited.test.ts (a test this run added)"]
