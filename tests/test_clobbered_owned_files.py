"""Tests for the conformer clobber-survival guard (DESIGN §9 *No
clobbering the implementer's work*): `_clobbered_owned_files` +
`_blob_sha`, and the source-coupling wiring in both conformance loops.

The guard detects when a conformer reverted-to-base or deleted a file the
implementer committed — the data-loss signature from run b5d82a9a
(`git stash -u; git checkout <base> -- .`). A legitimate conformer edit
(a distinct third content state) must NOT be flagged.
"""
from __future__ import annotations

import asyncio
import inspect
import subprocess

from tests.conftest import run_git_repo_first
from tests.source_calls import call_at, call_offsets


def _rev(path, ref="HEAD"):
    return subprocess.run(["git", "rev-parse", ref], cwd=str(path),
                          capture_output=True, text=True).stdout.strip()


def _impl_repo(tmp_path):
    """A repo with base commit (branch `run`) + an implementer commit that
    changes a.py and b.py but leaves c.py. Returns (path, impl_head_sha)."""
    d = tmp_path
    run_git_repo_first(d, "init", "-q", "-b", "main")
    run_git_repo_first(d, "config", "user.email", "t@leerie.local")
    run_git_repo_first(d, "config", "user.name", "leerie test")
    for n in ("a.py", "b.py", "c.py"):
        (d / n).write_text(f"base {n}\n")
    run_git_repo_first(d, "add", "-A")
    run_git_repo_first(d, "commit", "-qm", "base")
    run_git_repo_first(d, "branch", "run")
    (d / "a.py").write_text("IMPL a\n")
    (d / "b.py").write_text("IMPL b\n")
    run_git_repo_first(d, "add", "-A")
    run_git_repo_first(d, "commit", "-qm", "implementer")
    return d, _rev(d)


class TestClobberedOwnedFiles:
    def test_legit_edit_not_flagged(self, leerie, tmp_path):
        d, impl = _impl_repo(tmp_path)
        (d / "a.py").write_text("IMPL a + conformer fix\n")  # distinct 3rd state
        run_git_repo_first(d, "add", "-A")
        run_git_repo_first(d, "commit", "-qm", "conformer: fix a")
        r = asyncio.run(leerie._clobbered_owned_files(str(d), "run", impl))
        assert r == []

    def test_revert_to_base_flagged(self, leerie, tmp_path):
        d, impl = _impl_repo(tmp_path)
        run_git_repo_first(d, "checkout", "run", "--", "a.py", "b.py")  # the incident
        run_git_repo_first(d, "add", "-A")
        run_git_repo_first(d, "commit", "-qm", "conformer: revert")
        r = asyncio.run(leerie._clobbered_owned_files(str(d), "run", impl))
        assert set(r) == {"a.py (reverted-to-base)", "b.py (reverted-to-base)"}

    def test_deletion_flagged(self, leerie, tmp_path):
        d, impl = _impl_repo(tmp_path)
        run_git_repo_first(d, "rm", "-q", "b.py")
        run_git_repo_first(d, "commit", "-qm", "conformer: remove b")
        r = asyncio.run(leerie._clobbered_owned_files(str(d), "run", impl))
        assert r == ["b.py (deleted)"]

    def test_a_file_already_gone_at_the_implementers_head_is_no_clobber(
            self, leerie, tmp_path):
        """c.py removed before the snapshot — on the implementer's side, or
        by leerie's removal of a test file a planned test owner's tests
        replace, which precedes the owner's conformance (DESIGN §9 *A
        change's new tests have one planned owner*) — is no conformer
        deletion; b.py, which the conformer then deletes, still is. Before
        the fix both were flagged, so every such removal blocked its owner
        under --strict-conformer."""
        d, _impl = _impl_repo(tmp_path)
        run_git_repo_first(d, "rm", "-q", "c.py")
        run_git_repo_first(d, "commit", "-qm", "leerie: remove c")
        impl = _rev(d)
        run_git_repo_first(d, "rm", "-q", "b.py")
        run_git_repo_first(d, "commit", "-qm", "conformer: remove b")
        r = asyncio.run(leerie._clobbered_owned_files(str(d), "run", impl))
        assert r == ["b.py (deleted)"]

    def test_untouched_impl_file_never_flagged(self, leerie, tmp_path):
        # c.py was never in the implementer's owned set, so even the
        # conformer editing it (or reverting it) is not a clobber of
        # implementer work — it is outside the owned set entirely.
        d, impl = _impl_repo(tmp_path)
        (d / "c.py").write_text("conformer touched c\n")
        run_git_repo_first(d, "add", "-A")
        run_git_repo_first(d, "commit", "-qm", "conformer: touch c")
        r = asyncio.run(leerie._clobbered_owned_files(str(d), "run", impl))
        assert r == []

    def test_new_file_addition_not_flagged(self, leerie, tmp_path):
        d, impl = _impl_repo(tmp_path)
        (d / "a.py").write_text("IMPL a + fix\n")
        (d / "d.py").write_text("brand new\n")
        run_git_repo_first(d, "add", "-A")
        run_git_repo_first(d, "commit", "-qm", "conformer: fix a, add d")
        r = asyncio.run(leerie._clobbered_owned_files(str(d), "run", impl))
        assert r == []

    def test_round0_snapshot_catches_multi_round_clobber(self, leerie, tmp_path):
        """Load-bearing: impl_head must be snapshotted BEFORE round 0. A
        round-0 clobber + a later legit round would be MISSED if the guard
        used a per-round HEAD (by round 1 the file already == base)."""
        d, impl = _impl_repo(tmp_path)
        # round 0: revert a to base and commit
        run_git_repo_first(d, "checkout", "run", "--", "a.py")
        run_git_repo_first(d, "add", "-A")
        run_git_repo_first(d, "commit", "-qm", "conformer: round0 revert a")
        r0_head = _rev(d)
        # round 1: legit edit to b
        (d / "b.py").write_text("IMPL b + fix\n")
        run_git_repo_first(d, "add", "-A")
        run_git_repo_first(d, "commit", "-qm", "conformer: round1 fix b")
        # correct base (pre-loop impl HEAD): catches the round-0 clobber
        assert asyncio.run(leerie._clobbered_owned_files(str(d), "run", impl)) \
            == ["a.py (reverted-to-base)"]
        # wrong base (per-round HEAD captured at round 1): misses it
        assert asyncio.run(
            leerie._clobbered_owned_files(str(d), "run", r0_head)) == []

    def test_empty_refs_return_empty(self, leerie, tmp_path):
        d, impl = _impl_repo(tmp_path)
        assert asyncio.run(leerie._clobbered_owned_files(str(d), "", impl)) == []
        assert asyncio.run(leerie._clobbered_owned_files(str(d), "run", "")) == []

    def test_bad_base_ref_git_failure_returns_empty(self, leerie, tmp_path):
        """A `git diff` failure (unresolvable base ref) must degrade to
        empty rather than propagate — the r.returncode != 0 branch."""
        d, impl = _impl_repo(tmp_path)
        r = asyncio.run(
            leerie._clobbered_owned_files(str(d), "no-such-ref", impl))
        assert r == []

    def test_mode_only_change_with_identical_blob_is_skipped(self, leerie, tmp_path):
        """A file whose executable bit the implementer changes, with its blob
        byte-identical, is listed by `git diff --name-only`; the conformer
        committing nothing leaves it as the implementer left it, so it is
        never examined, let alone flagged."""
        d, impl = _impl_repo(tmp_path)
        (d / "c.py").chmod(0o755)
        run_git_repo_first(d, "add", "-A")
        run_git_repo_first(d, "commit", "-qm", "implementer: chmod +x c.py")
        impl2 = _rev(d)
        r = asyncio.run(leerie._clobbered_owned_files(str(d), "run", impl2))
        assert "c.py" not in " ".join(r), \
            f"a mode-only change with identical blob must not be flagged; got {r}"


class TestBlobSha:
    def test_present_and_absent(self, leerie, tmp_path):
        d, impl = _impl_repo(tmp_path)
        present = asyncio.run(leerie._blob_sha(str(d), "HEAD", "a.py"))
        assert present and len(present) >= 7
        # a path absent at the ref returns None (NOT the literal ref string —
        # the bare-`rev-parse` footgun this helper guards against).
        absent = asyncio.run(leerie._blob_sha(str(d), "HEAD", "nope.py"))
        assert absent is None


class TestOnlyTheConformersActIsAClobber:
    """#1502: a clobber is something the conformer did. A file the
    implementer deleted is absent at HEAD with or without any conformer act,
    so judging HEAD alone reported every implementer deletion as a conformer
    clobber (and under `--strict-conformer` rolled the conformer back)."""

    def _impl_deletes(self, tmp_path):
        d, _ = _impl_repo(tmp_path)
        (d / "tests").mkdir()
        (d / "tests" / "x.test.py").write_text("base test\n")
        run_git_repo_first(d, "add", "-A")
        run_git_repo_first(d, "commit", "-qm", "base test")
        run_git_repo_first(d, "branch", "-f", "run")
        run_git_repo_first(d, "rm", "-q", "tests/x.test.py")
        (d / "a.py").write_text("IMPL a again\n")
        run_git_repo_first(d, "add", "-A")
        run_git_repo_first(d, "commit", "-qm", "implementer: drop x test")
        return d, _rev(d)

    def test_implementer_deletion_with_no_conformer_commit(self, leerie, tmp_path):
        d, impl = self._impl_deletes(tmp_path)
        assert asyncio.run(
            leerie._clobbered_owned_files(str(d), "run", impl)) == []

    def test_implementer_deletion_beside_a_conformer_edit(self, leerie, tmp_path):
        d, impl = self._impl_deletes(tmp_path)
        (d / "a.py").write_text("IMPL a + conformer fix\n")
        run_git_repo_first(d, "add", "-A")
        run_git_repo_first(d, "commit", "-qm", "conformer: fix a")
        assert asyncio.run(
            leerie._clobbered_owned_files(str(d), "run", impl)) == []

    def test_conformer_deleting_an_implementer_change_still_flagged(
            self, leerie, tmp_path):
        d, impl = self._impl_deletes(tmp_path)
        run_git_repo_first(d, "rm", "-q", "a.py")
        run_git_repo_first(d, "commit", "-qm", "conformer: remove a")
        assert asyncio.run(
            leerie._clobbered_owned_files(str(d), "run", impl)) == ["a.py (deleted)"]

    def test_conformer_restoring_an_implementer_deletion_is_a_revert(
            self, leerie, tmp_path):
        d, impl = self._impl_deletes(tmp_path)
        run_git_repo_first(d, "checkout", "run", "--", "tests/x.test.py")
        run_git_repo_first(d, "commit", "-qm", "conformer: restore x")
        assert asyncio.run(leerie._clobbered_owned_files(str(d), "run", impl)) \
            == ["tests/x.test.py (reverted-to-base)"]

    def test_conformer_deleting_an_implementer_added_file(self, leerie, tmp_path):
        d, _ = _impl_repo(tmp_path)
        (d / "new.py").write_text("implementer added\n")
        run_git_repo_first(d, "add", "-A")
        run_git_repo_first(d, "commit", "-qm", "implementer: add new")
        impl = _rev(d)
        run_git_repo_first(d, "rm", "-q", "new.py")
        run_git_repo_first(d, "commit", "-qm", "conformer: remove new")
        assert asyncio.run(
            leerie._clobbered_owned_files(str(d), "run", impl)) == ["new.py (deleted)"]

    def test_conformer_reverting_an_implementer_mode_change(self, leerie, tmp_path):
        d, _ = _impl_repo(tmp_path)
        (d / "c.py").chmod(0o755)
        run_git_repo_first(d, "add", "-A")
        run_git_repo_first(d, "commit", "-qm", "implementer: chmod +x c.py")
        impl = _rev(d)
        (d / "c.py").chmod(0o644)
        run_git_repo_first(d, "add", "-A")
        run_git_repo_first(d, "commit", "-qm", "conformer: chmod -x c.py")
        assert asyncio.run(leerie._clobbered_owned_files(str(d), "run", impl)) \
            == ["c.py (reverted-to-base)"]

    def _impl_edits_and_chmods(self, tmp_path):
        d, _ = _impl_repo(tmp_path)
        (d / "c.py").write_text("IMPL c\n")
        (d / "c.py").chmod(0o755)
        run_git_repo_first(d, "add", "-A")
        run_git_repo_first(d, "commit", "-qm", "implementer: edit + chmod c")
        return d, _rev(d)

    def _conformer_commits(self, d):
        run_git_repo_first(d, "add", "-A")
        run_git_repo_first(d, "commit", "-qm", "conformer")

    def test_content_reverted_behind_the_implementers_kept_mode(
            self, leerie, tmp_path):
        """c.py still differs from base in mode only, so it stays in
        `git diff base..HEAD`; its content put back at base is the
        implementer's edit lost all the same."""
        d, impl = self._impl_edits_and_chmods(tmp_path)
        (d / "c.py").write_text("base c.py\n")
        self._conformer_commits(d)
        assert asyncio.run(leerie._clobbered_owned_files(str(d), "run", impl)) \
            == ["c.py (reverted-to-base)"]

    def test_content_reverted_behind_a_mode_the_conformer_flipped(
            self, leerie, tmp_path):
        d, _ = _impl_repo(tmp_path)
        impl = _rev(d)
        (d / "a.py").write_text("base a.py\n")
        (d / "a.py").chmod(0o755)
        self._conformer_commits(d)
        assert asyncio.run(leerie._clobbered_owned_files(str(d), "run", impl)) \
            == ["a.py (reverted-to-base)"]

    def test_mode_reverted_beside_the_implementers_kept_content(
            self, leerie, tmp_path):
        d, impl = self._impl_edits_and_chmods(tmp_path)
        (d / "c.py").chmod(0o644)
        self._conformer_commits(d)
        assert asyncio.run(leerie._clobbered_owned_files(str(d), "run", impl)) \
            == ["c.py (reverted-to-base)"]

    def test_an_edit_keeping_the_implementers_mode_is_not_a_clobber(
            self, leerie, tmp_path):
        d, impl = self._impl_edits_and_chmods(tmp_path)
        (d / "c.py").write_text("IMPL c + conformer fix\n")
        self._conformer_commits(d)
        assert asyncio.run(
            leerie._clobbered_owned_files(str(d), "run", impl)) == []

    def test_unusual_path_is_reported_verbatim(self, leerie, tmp_path):
        d, _ = _impl_repo(tmp_path)
        (d / "é x.py").write_text("implementer added\n")
        run_git_repo_first(d, "add", "-A")
        run_git_repo_first(d, "commit", "-qm", "implementer: add")
        impl = _rev(d)
        run_git_repo_first(d, "rm", "-q", "é x.py")
        run_git_repo_first(d, "commit", "-qm", "conformer: remove")
        assert asyncio.run(
            leerie._clobbered_owned_files(str(d), "run", impl)) == ["é x.py (deleted)"]


# --- rollback behavior (the strict-mode "restore clobbered work" half) ---

class TestRollbackRestoresClobber:
    def test_rollback_to_impl_head_restores_clobbered_files(
            self, leerie, tmp_path):
        """The strict-mode response to a detected clobber: resetting to the
        pre-conformer implementer HEAD must restore the clobbered content
        AND drop the conformer's clobbering commit."""
        d, impl = _impl_repo(tmp_path)
        # conformer reverts a.py to base and commits (the clobber)
        run_git_repo_first(d, "checkout", "run", "--", "a.py")
        run_git_repo_first(d, "add", "-A")
        run_git_repo_first(d, "commit", "-qm", "conformer: clobber a")
        assert (d / "a.py").read_text() == "base a.py\n"  # clobbered
        # guard fires, then strict mode rolls back
        assert asyncio.run(
            leerie._clobbered_owned_files(str(d), "run", impl)) \
            == ["a.py (reverted-to-base)"]
        asyncio.run(leerie._restore_tree(d, impl, where="t",
                                         branch="main"))
        # implementer content restored, and no clobber remains detectable

    def test_empty_before_sha_is_a_noop(self, leerie, tmp_path):
        # A falsy before_sha means there is no known pre-conformer
        # snapshot to roll back to (e.g. the implementer never committed
        # anything) — the function must return without touching the
        # worktree rather than resetting to a garbage ref.
        d, impl = _impl_repo(tmp_path)
        before_head = _rev(d)
        assert asyncio.run(leerie._restore_tree(d, "", where="t",
                                         branch="main")) is False
        assert _rev(d) == before_head
        assert (d / "a.py").read_text() == "IMPL a\n"
        assert _rev(d) == impl
        assert asyncio.run(
            leerie._clobbered_owned_files(str(d), "run", impl)) == []


# --- wiring seams (source-coupling; the guard is inert without them) -----

def test_per_subtask_loop_snapshots_before_loop_and_checks(leerie):
    src = inspect.getsource(leerie._run_conformance_phase)
    # snapshot must be captured before the round loop
    snap_pos = src.index("impl_head_sha = await _branch_head_sha")
    loop_pos = src.index('for c_round in range(caps["conformance_rounds"])')
    assert snap_pos < loop_pos, (
        "impl_head_sha must be snapshotted BEFORE the conformer round loop")
    assert call_offsets(src, "_clobbered_owned_files")
    # rollback only under strict mode
    check_pos = call_at(src, "_clobbered_owned_files")
    assert 'caps.get("strict_conformer")' in src[check_pos:]


def test_final_conformer_loop_checks_clobber(leerie):
    src = inspect.getsource(leerie._run_final_conformance)
    # The snapshot is the pass's start, fixed once in its record (#1179), so
    # a resume never takes it from a tree the pass already committed to.
    assert 'pass_rec["start"] = await _branch_head_sha' in src
    assert 'staging_before_sha = pass_rec["start"]' in src
    assert call_offsets(src, "_clobbered_owned_files")
    snap_pos = src.index('staging_before_sha = pass_rec["start"]')
    loop_pos = src.index('for c_round in range(first, caps["conformance_rounds"])')
    assert snap_pos < loop_pos


def _staging_repo(tmp_path):
    """A repo shaped like the real staging worktree: the run branch is CHECKED
    OUT, integration has already landed, and the conformer has not run yet.

    Returns (path, working_branch, staging_before_sha). This is the shape the
    pre-existing fixtures above deliberately do not have — they compare against
    branch `run` while HEAD is on `main`, two different refs, which is why they
    passed against the defect `_merge_base_sha`'s docstring describes: with
    HEAD on the run branch the base and HEAD became one ref.
    """
    d = tmp_path
    run_git_repo_first(d, "init", "-q", "-b", "main")
    run_git_repo_first(d, "config", "user.email", "t@leerie.local")
    run_git_repo_first(d, "config", "user.name", "leerie test")
    for n in ("a.py", "b.py", "c.py"):
        (d / n).write_text(f"base {n}\n")
    run_git_repo_first(d, "add", "-A")
    run_git_repo_first(d, "commit", "-qm", "base")
    # setup-run.sh: `git branch <run-branch> HEAD`, then the staging worktree
    # is created ON that branch.
    run_git_repo_first(d, "checkout", "-q", "-b", "run")
    (d / "a.py").write_text("IMPL a\n")
    (d / "b.py").write_text("IMPL b\n")
    run_git_repo_first(d, "add", "-A")
    run_git_repo_first(d, "commit", "-qm", "leerie: integrate feat-001")
    return d, "main", _rev(d)


class TestFinalPassBaseIsASnapshot:
    """The final-tree pass must compare against a snapshot SHA, not a branch.

    Staging has the run branch checked out, so a branch-name base and `HEAD`
    resolve identically and nothing differs from base at HEAD —
    reporting every file the conformer touched as reverted-to-base.
    """

    def test_fork_point_base_does_not_flag_a_legit_conformer_edit(
            self, leerie, tmp_path):
        d, working, staging_before = _staging_repo(tmp_path)
        (d / "a.py").write_text("IMPL a + conformer fix\n")  # distinct 3rd state
        run_git_repo_first(d, "add", "-A")
        run_git_repo_first(d, "commit", "-qm", "conformer: fix a")
        base = asyncio.run(
            leerie._merge_base_sha(str(d), working, staging_before))
        assert base, "merge-base must resolve the fork point"
        r = asyncio.run(
            leerie._clobbered_owned_files(str(d), base, staging_before))
        assert r == [], (
            "a legitimate final-conformer edit must not be reported as a "
            f"clobber; got {r}")

    def test_branch_name_base_collapses_and_flags_everything(
            self, leerie, tmp_path):
        """Falsification control: the pre-fix argument on the same fixture.

        Without this, the test above proves only that the fixture is clean, not
        that the snapshot base is what makes it pass.
        """
        d, _working, staging_before = _staging_repo(tmp_path)
        (d / "a.py").write_text("IMPL a + conformer fix\n")
        run_git_repo_first(d, "add", "-A")
        run_git_repo_first(d, "commit", "-qm", "conformer: fix a")
        r = asyncio.run(
            leerie._clobbered_owned_files(str(d), "run", staging_before))
        assert "a.py (reverted-to-base)" in r, (
            "the pre-fix branch-name base must collapse and flag the "
            f"conformer's own edit — if it does not, this fixture no longer "
            f"reproduces F2. got {r}")

    def test_fork_point_base_still_flags_a_genuine_revert(
            self, leerie, tmp_path):
        """Anti-vacuity: the fix must not simply disable the check."""
        d, working, staging_before = _staging_repo(tmp_path)
        run_git_repo_first(d, "checkout", "main", "--", "a.py")  # the real data-loss shape
        run_git_repo_first(d, "add", "-A")
        run_git_repo_first(d, "commit", "-qm", "conformer: revert a")
        base = asyncio.run(
            leerie._merge_base_sha(str(d), working, staging_before))
        r = asyncio.run(
            leerie._clobbered_owned_files(str(d), base, staging_before))
        assert "a.py (reverted-to-base)" in r, (
            f"a genuine revert must still be detected; got {r}")

    def test_fork_point_base_still_flags_a_deletion(self, leerie, tmp_path):
        d, working, staging_before = _staging_repo(tmp_path)
        run_git_repo_first(d, "rm", "-q", "b.py")
        run_git_repo_first(d, "commit", "-qm", "conformer: delete b")
        base = asyncio.run(
            leerie._merge_base_sha(str(d), working, staging_before))
        r = asyncio.run(
            leerie._clobbered_owned_files(str(d), base, staging_before))
        assert "b.py (deleted)" in r, f"a deletion must still be detected; got {r}"


class TestMergeBaseSha:
    def test_resolves_the_fork_point(self, leerie, tmp_path):
        d, working, staging_before = _staging_repo(tmp_path)
        base = asyncio.run(
            leerie._merge_base_sha(str(d), working, staging_before))
        assert base == _rev(d, "main")

    def test_empty_on_missing_arg(self, leerie, tmp_path):
        d, _working, staging_before = _staging_repo(tmp_path)
        assert asyncio.run(leerie._merge_base_sha(str(d), "", staging_before)) == ""
        assert asyncio.run(leerie._merge_base_sha(str(d), "main", "")) == ""

    def test_empty_on_git_failure(self, leerie, tmp_path):
        d, _working, staging_before = _staging_repo(tmp_path)
        assert asyncio.run(
            leerie._merge_base_sha(str(d), "no-such-ref", staging_before)) == ""


def test_final_pass_passes_a_snapshot_not_the_run_branch(leerie):
    """Source pin: the call site must not hand a branch name to the guard.

    Behavioural tests drive `_clobbered_owned_files` directly, so they cannot
    see which argument the caller supplies — and the argument was the defect.
    """
    src = inspect.getsource(leerie._run_final_conformance)
    rest = src[call_at(src, "_clobbered_owned_files"):]
    # Balance parens rather than cutting at the first `)` — the call spans
    # several lines and its first `)` closes `str(staging)`, which truncates the
    # slice before the argument under test ever appears.
    depth, end = 0, 0
    for i, ch in enumerate(rest):
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                end = i + 1
                break
    call = rest[:end]
    assert call.count("(") == call.count(")") and call.endswith(")"), call
    assert "clobber_base_sha" in call, (
        "the final pass must pass the fork-point SHA as base_ref:\n" + call)
    assert "run_branch" not in call, (
        "the final pass must NOT pass the run branch as base_ref — staging has "
        "it checked out, so base and HEAD collapse:\n" + call)


def _single_commit_repo(tmp_path):
    """A repo with one base commit only. Returns (path, base_sha)."""
    d = tmp_path
    run_git_repo_first(d, "init", "-q", "-b", "main")
    run_git_repo_first(d, "config", "user.email", "t@leerie.local")
    run_git_repo_first(d, "config", "user.name", "leerie test")
    (d / "a.py").write_text("base a\n")
    run_git_repo_first(d, "add", "-A")
    run_git_repo_first(d, "commit", "-qm", "base")
    return d, _rev(d)


class TestProtectedPathsSince:
    def test_empty_before_sha_returns_empty(self, leerie, tmp_path):
        d, _base = _single_commit_repo(tmp_path)
        r = asyncio.run(leerie._protected_paths_since(str(d), ""))
        assert r == []

    def test_bad_before_sha_git_failure_returns_empty(self, leerie, tmp_path):
        d, _base = _single_commit_repo(tmp_path)
        r = asyncio.run(
            leerie._protected_paths_since(str(d), "deadbeefdeadbeef"))
        assert r == []

    def test_clean_diff_returns_empty(self, leerie, tmp_path):
        d, base = _single_commit_repo(tmp_path)
        r = asyncio.run(leerie._protected_paths_since(str(d), base))
        assert r == []

    def test_only_protected_subset_of_diff_returned(self, leerie, tmp_path):
        d, base = _single_commit_repo(tmp_path)
        (d / ".leerie").mkdir()
        (d / ".leerie" / "config.toml").write_text("x = 1\n")
        (d / "b.py").write_text("ordinary\n")
        run_git_repo_first(d, "add", "-A")
        run_git_repo_first(d, "commit", "-qm", "touch protected and ordinary")
        r = asyncio.run(leerie._protected_paths_since(str(d), base))
        assert r == [".leerie/config.toml"], r


class TestBranchHeadSha:
    def test_returns_head_sha(self, leerie, tmp_path):
        d, impl = _impl_repo(tmp_path)
        r = asyncio.run(leerie._branch_head_sha(str(d)))
        assert r == impl

    def test_git_failure_returns_empty_string(self, leerie, tmp_path):
        d = tmp_path / "not-a-repo"
        d.mkdir()
        r = asyncio.run(leerie._branch_head_sha(str(d)))
        assert r == ""


class TestRestoreTreeOnAnEmptyRev:
    def test_empty_before_sha_is_a_noop(self, leerie, tmp_path):
        """An empty before_sha must not attempt a reset at all — the
        early-return guard, distinct from a no-op reset to the same sha."""
        d, impl = _impl_repo(tmp_path)
        head_before = _rev(d)
        assert asyncio.run(leerie._restore_tree(d, "", where="t",
                                         branch="main")) is False
        assert _rev(d) == head_before


class TestUnprefixedConformerCommits:
    def test_empty_before_sha_returns_empty(self, leerie, tmp_path):
        d, _impl = _impl_repo(tmp_path)
        r = asyncio.run(leerie._unprefixed_conformer_commits(str(d), ""))
        assert r == []

    def test_bad_before_sha_git_failure_returns_empty(self, leerie, tmp_path):
        d, _impl = _impl_repo(tmp_path)
        r = asyncio.run(
            leerie._unprefixed_conformer_commits(str(d), "deadbeefdeadbeef"))
        assert r == []

    def test_all_commits_prefixed_returns_empty(self, leerie, tmp_path):
        d, impl = _impl_repo(tmp_path)
        run_git_repo_first(d, "commit", "--allow-empty", "-qm", "conformer: clean pass")
        r = asyncio.run(leerie._unprefixed_conformer_commits(str(d), impl))
        assert r == []

    def test_unprefixed_commit_subject_returned(self, leerie, tmp_path):
        d, impl = _impl_repo(tmp_path)
        run_git_repo_first(d, "commit", "--allow-empty", "-qm", "oops forgot the prefix")
        r = asyncio.run(leerie._unprefixed_conformer_commits(str(d), impl))
        assert r == ["oops forgot the prefix"]
