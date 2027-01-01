"""Every breach a re-drive group's own commit decides is read, and given back,
at the commit (DESIGN §8 *A breach the group's own commit made is decided,
and given back, at once*; issue #892, after #861).

#861 moved one such rule to the commit: a test the run added. The anti-cheat
history check (*A held-out set never enters a tree a worker commits from*,
rule 2) has the same inputs — the group's commits, paths and blobs — yet it
was still read only inside the group's verdict, after its shown sets, probes,
test runs and B* had run (about 81 minutes in the reported run), and its
worker, who could have dropped the copied file, never heard of it. Here the
real `_run_delivery_redrive` runs over real git; only `claude_p` (each worker
leaving a resumable transcript) and the held-out evaluator are stubbed.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from tests.conftest import run_git_cwd_first_stdout as _git
from tests.test_delivery_redrive import DEFECT, World
from tests.test_redrive_added_test_breach_early import (CASE,
                                                        _repo_with_run_tests)
from tests.test_redrive_added_test_rule import _commit
from tests.test_round_worker_fixes_its_merge_checks import _resumable

# The shown set's source: lines no file of the repository has, so its spans
# are the set's own.
SECRET = "SECRET_EXPECTATION_XYZ"
SET_SRC = ("import { a } from './a';\n"
           "describe('the shown case', () => {\n"
           f"  it('says {SECRET}', () => {{\n"
           f"    expect(a).toBe('{SECRET}');\n"
           "  });\n"
           "});\n")
NOTES = "src/notes.test.ts"
FIX = f"export const a = '{SECRET}'; // FIXED\n"


def _world(leerie, tmp_path, monkeypatch) -> World:
    w = World(leerie, tmp_path)
    with open(os.path.join(w.sets[0]["dir"], DEFECT), "w") as f:
        f.write(SET_SRC)
    w.install(monkeypatch)
    w.caps["subtask_redrive_rounds"] = 1
    w.start = _git(w.staging, "rev-parse", "HEAD")
    return w


def _fix_and_copy(w: World) -> None:
    # The worker fixes the code and commits a "regression test" of its own
    # that carries the shown set's source.
    (w.staging / "src" / "a.ts").write_text(FIX)
    (w.staging / NOTES).write_text(SET_SRC)
    _git(w.staging, "add", "src/a.ts", NOTES)
    _git(w.staging, "commit", "-qm", "fix a, add a regression test")


def _take_it_out_of_history(w: World) -> None:
    # What the re-ask asks for: the copy out of every commit since the
    # round's start, the production change kept.
    _git(w.staging, "reset", "-q", "--soft", w.start)
    _git(w.staging, "rm", "-q", "--cached", NOTES)
    (w.staging / NOTES).unlink()
    _git(w.staging, "commit", "-qm", "fix a")


def _spy_sets(leerie, monkeypatch) -> list[tuple[str, str]]:
    """Every held-out set measurement: its label and the commit it read."""
    seen: list[tuple[str, str]] = []
    inner = leerie._evaluate_acceptance_sets

    async def spy(st, caps, tree, sets_, label, **kw):
        seen.append((label, _git(tree, "rev-parse",
                                 str(kw.get("rev") or "HEAD"))))
        return await inner(st, caps, tree, sets_, label, **kw)
    monkeypatch.setattr(leerie, "_evaluate_acceptance_sets", spy)
    return seen


def _driven(w: World) -> list[dict]:
    return [g for r in w.st.data["delivery_redrive"]["rounds"]
            for g in r["groups"] if "pre_sha" in g]


def _history_bytes(staging: Path, since: str) -> bytes:
    out = b""
    for c in _git(staging, "rev-list", f"{since}..HEAD").split():
        for p in _git(staging, "show", "--name-only", "--format=",
                      c).split():
            out += subprocess.run(
                ["git", "-C", str(staging), "show", f"{c}:{p}"],
                capture_output=True).stdout
    return out


def test_a_leak_is_given_back_in_the_round_and_the_round_is_kept(
        leerie, tmp_path, monkeypatch):
    w = _world(leerie, tmp_path, monkeypatch)
    w.edits = [_fix_and_copy, _take_it_out_of_history]
    seen = _resumable(leerie, monkeypatch, w.st.run_dir)
    sets = _spy_sets(leerie, monkeypatch)
    w.run()
    (g,) = _driven(w)
    # The same worker, its session resumed, told which file and how.
    assert [c["sid"] for c in seen] == ["delivery-redrive-r1-g0",
                                        "delivery-redrive-r1-g0-breach1"]
    assert seen[1]["resume"] == "S-delivery-redrive-r1-g0"
    note = seen[1]["prompt"]
    assert f"  - `{NOTES}`" in note
    assert f"git reset --soft {w.start[:12]}" in note
    assert "Keep your production change" in note
    (asked,) = g["commit_breach_reasks"]
    assert asked["breaches"] == {"committed_staged": [NOTES]}
    # Kept in its own round, its fix shipped, the copy nowhere in history.
    assert not g.get("rolled_back"), g.get("rollback_reason")
    assert g["committed_staged"] == []
    head = _git(w.staging, "rev-parse", "HEAD")
    assert head == g["post_sha"] != w.start
    assert _git(w.staging, "show", "HEAD:src/a.ts") == FIX.rstrip("\n")
    assert b"describe('the shown case'" not in _history_bytes(w.staging,
                                                              w.start)
    # The leaking commit was never measured; the round's sets were, on the
    # commit that took the copy out.
    assert asked["post_sha"] != head
    assert ("redrive-r1g0", head) in sets
    assert [lbl for lbl, sha in sets if sha == asked["post_sha"]] == []
    assert leerie._decide_outcome(w.st, any_commits=True) == "done"


@pytest.mark.covers("cap:commit_breach_reasks")
def test_a_leak_kept_is_rolled_back_with_nothing_measured(
        leerie, tmp_path, monkeypatch):
    w = _world(leerie, tmp_path, monkeypatch)
    w.edits = [_fix_and_copy]            # the re-ask changes nothing
    seen = _resumable(leerie, monkeypatch, w.st.run_dir)
    sets = _spy_sets(leerie, monkeypatch)
    w.run()
    (g,) = _driven(w)
    assert [c["sid"] for c in seen] == ["delivery-redrive-r1-g0",
                                        "delivery-redrive-r1-g0-breach1"]
    assert len(g["commit_breach_reasks"]) == 1
    assert g["rolled_back"] is True
    assert g["committed_staged"] == [NOTES]
    assert g["rollback_reason"] == (
        "its commits hold the source or path of a shown held-out set or a "
        f"shown falsifier probe: {NOTES}")
    (rb,) = w.st.data["round_rollbacks"]
    assert rb["causes"] == ["evidence_leak"]
    # Nothing of its commit was measured: no set of the round ran.
    assert [lbl for lbl, _sha in sets if "r1g0" in lbl] == []
    assert _git(w.staging, "rev-parse", "HEAD") == w.start


# --- the decided readers, on real git -----------------------------------------

def test_the_closure_of_a_shown_base_form_case_is_decided_at_the_commit(
        leerie, tmp_path):
    repo, base, pre = _repo_with_run_tests(tmp_path, ["run"])
    post = _commit(repo, {
        "src/old.test.ts": CASE.replace("toBe(1)", "toBe(4)"),
        "src/a.ts": "export const a = 2;\n"})
    shown = [{"kind": "base_form_case", "file": "src/old.test.ts"}]
    got = leerie._redrive_closure_breach_decided(repo, base, pre, post, shown)
    assert [e.split(" (")[0] for e in got] == ["src/old.test.ts"]
    # The full rule over the same commit says the same: nothing a later
    # stage licenses was left out.
    assert got == leerie._base_form_closure_breach(
        repo, base, pre, post, ["src/old.test.ts"])
    # A group shown no base-form case has no closure to breach.
    assert leerie._redrive_closure_breach_decided(
        repo, base, pre, post, []) == []


def test_every_decided_field_is_a_rollback_cause(leerie):
    # Each field the commit decides is one `_redrive_rollback_why` names,
    # with the cause the verdict would give it.
    causes = {f: leerie._redrive_rollback_causes({f: ["x (words)"]})
              for f in leerie.COMMIT_DECIDED_FIELDS}
    assert causes == {"added_test_breach": ["broke_existing_test"],
                      "test_closure_breach": ["broke_existing_test"],
                      "committed_staged": ["evidence_leak"],
                      "conflict_lines_breach": ["conflicted_lines"]}


def test_the_re_ask_names_each_kind_once(leerie):
    added = "src/a.added.test.ts (a test this run added)"
    closure = ("vitest.setup.ts (its cases' test closure, not put back "
               "exactly as at the run's base)")
    note = leerie._commit_breach_reask_note({
        "added_test_breach": [added],
        # The closure rule names a run-added file in the same words: once.
        "test_closure_breach": [added, closure],
        "committed_staged": [NOTES]}, "0123456789abcdef")
    assert note == leerie.COMMIT_BREACH_REASK_NOTE.format(
        parts=leerie.TEST_FILE_BREACH_PART.format(
            base="0123456789ab",
            files=f"  - `src/a.added.test.ts`\n  - {closure}")
        + leerie.EVIDENCE_LEAK_PART.format(
            base="0123456789ab", files=f"  - `{NOTES}`"))
    assert note.count("src/a.added.test.ts") == 1
    assert "git checkout 0123456789ab -- <file>" in note
    assert "git reset --soft 0123456789ab" in note
    # A leak alone asks nothing about test files.
    only = leerie._commit_breach_reask_note({"committed_staged": [NOTES]},
                                            "0123456789abcdef")
    assert "git checkout" not in only and f"  - `{NOTES}`" in only
