"""A case's origin is decided per case, not per file (DESIGN §8 *Delivery
re-drive* rule 4, *A test the run wrote is judged too*; #1004).

A target repository's run (leerie 0.113.201): an existing test file held a
case the run's base pinned. An earlier wave appended a new block of cases to
that file (55 insertions, 0 deletions) and left the base's case byte for
byte. Two re-drive rounds handed solution defects broke that base case. The
break selection read "the run changed this file" as "the run wrote this
case", so the intent resolver was asked about "a test case this run itself
wrote earlier — not a test the repository had at the run's base", answered
`yes`, the same-round follow-up rewrote the base's case, and the base-form
check rolled each round back for it (17.5 and 28.5 minutes spent).

Now a case of a file the run changed is run-written only when the run
created or changed that case: a case the base's file holds with the same
block (`_unchanged_case_ids`, the rule *A case the run left as it was counts
as an existing test does* already applies to evidence) is a pinned base
case, read at the base, never the run-written licence's.

The selection is driven on a real git repository; the re-drive on the #753
World (`tests/test_redrive_solution_defect_outranks_run_test.py`) with its
run-written test file present on the base: real git, the real group loop,
break classification, licence and rollback. Stubbed as there: `claude_p`
(implementer, intent resolver) and the ratchet's failing-test IDs.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

from tests import test_delivery_redrive as tdr
from tests import test_redrive_solution_defect_outranks_run_test as sd
from tests.conftest import run_git_cwd_first_stdout as _git

CASE_NAME = "composes month and year"
# The base's file: one case, the one the fix breaks (it asserts OLD).
BASE_SRC = ("describe(\"parse\", () => {\n"
            f"  it(\"{CASE_NAME}\", () => {{\n"
            "    // asserts OLD\n"
            "  });\n"
            "});\n")
# What the run's earlier wave appended: a new block, the base's case as is.
APPENDED = ("\n"
            "describe(\"ranges\", () => {\n"
            "  it(\"splits a range\", () => {\n"
            "    // asserts a range\n"
            "  });\n"
            "});\n")
RUN_SRC = BASE_SRC + APPENDED
BASE_CASE = f"{sd.RUN_REL} :: parse > {CASE_NAME}"
RUN_CASE = f"{sd.RUN_REL} :: ranges > splits a range"


def _commit(repo: Path, rel: str, text: str, msg: str) -> str:
    (repo / rel).parent.mkdir(parents=True, exist_ok=True)
    (repo / rel).write_text(text)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", msg)
    return _git(repo, "rev-parse", "HEAD")


def _repo(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / "r"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@x")
    _git(repo, "config", "user.name", "t")
    return repo, _commit(repo, sd.RUN_REL, BASE_SRC, "base")


def test_a_base_case_beside_cases_the_run_appended_is_a_base_case(
        leerie, tmp_path):
    """The run appended a block to a base file before the group; the group
    breaks both the base's case and the run's. The base's case is a pinned
    base case (`{id, file}`: read at the base); only the appended case is
    the run's (`form: run`, at the group's start)."""
    repo, base = _repo(tmp_path)
    pre = _commit(repo, sd.RUN_REL, RUN_SRC, "the run appends a block")
    post = _commit(repo, "src/a.ts", "export const a = 1; // FIXED\n",
                   "the group's fix")
    newv = {"new": [BASE_CASE, RUN_CASE],
            "files": {BASE_CASE: sd.RUN_REL, RUN_CASE: sd.RUN_REL}}
    assert leerie._redrive_pinned_breaks(repo, base, post, newv,
                                         pre_sha=pre) == [
        {"id": BASE_CASE, "file": sd.RUN_REL},
        {"id": RUN_CASE, "file": sd.RUN_REL, "rev": pre, "form": "run"}]


def test_a_base_case_the_run_changed_is_the_run_s(leerie, tmp_path):
    """The run changed the base case's own lines before the group: that
    form is the run's, read at the group's start."""
    repo, base = _repo(tmp_path)
    pre = _commit(repo, sd.RUN_REL,
                  RUN_SRC.replace("asserts OLD", "asserts the run's form"),
                  "the run rewrites the base's case")
    post = _commit(repo, "src/a.ts", "export const a = 1; // FIXED\n",
                   "the group's fix")
    newv = {"new": [BASE_CASE], "files": {BASE_CASE: sd.RUN_REL}}
    assert leerie._redrive_pinned_breaks(repo, base, post, newv,
                                         pre_sha=pre) == [
        {"id": BASE_CASE, "file": sd.RUN_REL, "rev": pre, "form": "run"}]


def test_a_defect_fix_breaking_a_base_case_is_never_licensed_as_the_run_s(
        leerie, tmp_path, monkeypatch):
    """#1004's shape on the real re-drive: the base's file holds the case
    the defect's fix breaks, and the run only appended a block to it. No
    run-case licence is asked, no follow-up rewrites the base's case, and
    the round is rolled back on it as an existing test's break. On main the
    intent resolver was asked about "a test case this run itself wrote
    earlier" and the follow-up was licensed to change it."""
    real_repo = tdr._repo

    def repo_with_the_file(tmp: Path) -> tuple[Path, str]:
        repo, _ = real_repo(tmp)
        return repo, _commit(repo, sd.RUN_REL, BASE_SRC,
                             "the repository's own test")
    monkeypatch.setattr(tdr, "_repo", repo_with_the_file)
    w = sd._defect_world(leerie, tmp_path, monkeypatch, answer="yes")
    # The run's earlier wave appended a block: replace `_defect_world`'s
    # whole-file rewrite by the append, so the base's case is as it was.
    (w.staging / sd.RUN_REL).write_text(RUN_SRC)
    _git(w.staging, "commit", "-qam", "the run appends a block")
    pre_base = _git(w.staging, "show", f"{w.base}:{sd.RUN_REL}")
    assert pre_base == BASE_SRC.rstrip()
    w.st.data["existing_behaviour"]["tree_sha"] = asyncio.run(
        leerie._view_tree_sha(w.st, w.staging))
    w.st.save()
    inner = leerie._ratchet_exec

    async def exec_(st, caps, staging, pre_sha, before, after, **kw):
        out = await inner(st, caps, staging, pre_sha, before, after, **kw)
        a = _git(staging, "show", "HEAD:src/a.ts")
        t = _git(staging, "show", f"HEAD:{sd.RUN_REL}")
        if "OLD" in t and "FIXED" in a:
            out.update(new=[BASE_CASE], files={BASE_CASE: sd.RUN_REL},
                       unmeasured=False)
        return out
    monkeypatch.setattr(leerie, "_ratchet_exec", exec_)
    start = _git(w.staging, "rev-parse", "HEAD")
    w.edits = [sd._fix, None, sd._fix, None]
    w.run()
    g = sd._group(w)
    # Never asked as the run's own test, never licensed, never followed up.
    assert w.resolved == []
    assert "intent_questions" not in w.st.data or not any(
        q.startswith("intent-run-case-")
        for q in w.st.data["intent_questions"])
    assert "run_test_change" not in g
    assert "SAME-ROUND FOLLOW-UP" not in w.calls[0]["prompt"]
    # Rolled back on the base's case, the base's case untouched.
    assert g["rolled_back"]
    assert BASE_CASE in g["rollback_reason"]
    assert _git(w.staging, "rev-parse", "HEAD") == start
    assert _git(w.staging, "show", f"HEAD:{sd.RUN_REL}") == RUN_SRC.rstrip()
    # The next attempt is told it broke an existing test, to keep passing,
    # never that the base's case is the run's own.
    [n] = [n for n in w.st.data["delivery_redrive"]["pending_controls"]
           if n["key"] == BASE_CASE]
    assert "broke this existing test" in n["detail"]
    assert "Keep it passing" in n["detail"]
    assert "this run itself wrote earlier" not in n["detail"]
