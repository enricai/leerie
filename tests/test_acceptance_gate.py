"""Held-out acceptance tests (DESIGN §8 *Held-out acceptance tests*).

Every verification layer before this graded a fix against tests the fixing
run wrote itself; on both v0.36.0 repeat runs the shipped fix failed on the
report's own input and 44 review calls missed it. An `acceptance_writer`
writes test sets from the report alone at the validity base; Python keeps
only files whose exit codes discriminate; after integration the sets gate the
tree, with at most two high-effort repair rounds that are shown case NAMES
only, a rollback if the repair turns the test axis red, and a non-blocking
residual handed to the next run.

These tests run the REAL validation and gate code against a real git repo
with a real pytest command (`test_scoped` in `.leerie/config.toml`); only
`claude_p` is stubbed, and the stubs write files the way the workers would.
"""
from __future__ import annotations

import sys as _sys0
from pathlib import Path as _P0
_sys0.path.insert(0, str(_P0(__file__).resolve().parent.parent / "orchestrator"))
import leerie  # noqa: E402
import asyncio
import hashlib
import inspect
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.conftest import needs_landlock, skip_without_landlock
from tests.conftest import run_git_cwd_first_stdout as _git

BUGGY = "def add(a, b):\n    return a - b\n"
FIXED = "def add(a, b):\n    return a + b\n"
DEFECT_TEST = ("from calc import add\n\n"
               "def test_add_sums():\n    assert add(2, 3) == 5\n")
CONTROL_TEST = ("from calc import add\n\n"
                "def test_add_zero():\n    assert add(0, 0) == 0\n")
NONDISCRIMINATING = ("from calc import add\n\n"
                     "def test_callable():\n    assert callable(add)\n")
FAILING_CONTROL = ("def test_always_fails():\n    assert False\n")

MODELS = {"acceptance_writer": "sonnet", "conformer": "sonnet"}
EFFORTS = {"acceptance_writer": "medium", "conformer": "low"}


@pytest.fixture(autouse=True)
def _confirm_at_once(leerie, monkeypatch):
    """A failing set file is confirmed without B*'s reruns here: each rerun
    re-ran real pytest files, and the file grew from 6m22s (fae7d99) to
    about thirteen minutes; with this stub it is back to about six and a
    half. B* itself is pinned with real reruns in
    tests/test_acceptance_own_start.py (a flaky set file is resource-affected,
    a consistent one confirmed) and tests/test_bstar_confirm.py."""
    real_confirm = leerie._confirm_new_failures

    async def confirm_all(candidates, run_base, run_final, caps, *, label,
                          **kw):
        if run_base is not None:
            return await real_confirm(candidates, run_base, run_final, caps,
                                      label=label, **kw)
        cand = sorted(set(candidates))
        return {"candidates": cand, "confirmed": cand,
                "resource_affected": [], "reruns_required": 0,
                "reruns_run": 0, "budget_exhausted": False, "gate": None}
    monkeypatch.setattr(leerie, "_confirm_new_failures", confirm_all)

    # Held-case discovery reruns every passing defect file up to ten times
    # (DESIGN §8 *A held case that fails again*); these fixtures are
    # deterministic, so it would find nothing and only cost time. Pinned
    # with real reruns in tests/test_acceptance_held_case_intermittent.py.
    async def discover_nothing(st, caps, wt, rels, *a, **_kw):
        return {"files": list(rels), "repeats_required": 0,
                "repeats_run": 0, "budget_exhausted": False, "found": [],
                "incomplete": False, "reason": ""}
    monkeypatch.setattr(leerie, "_acceptance_discover", discover_nothing)


@pytest.fixture(autouse=True)
def _no_set_audit(leerie, monkeypatch):
    """The post-repair set audit and rewrite has its own file
    (tests/test_acceptance_set_audit.py); the gate tests here pin the repair
    rounds, whose fakes answer only the conformer."""
    async def unchanged(st, caps, models, efforts, staging, final, sha,
                        **_kw):
        return final
    monkeypatch.setattr(leerie, "_acceptance_audit_and_rewrite", unchanged)


def _repo(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@x")
    _git(repo, "config", "user.name", "t")
    (repo / "calc.py").write_text(BUGGY)
    (repo / "conftest.py").write_text(
        "import sys, pathlib\nsys.path.insert(0, str(pathlib.Path(__file__).parent))\n")
    (repo / ".leerie").mkdir()
    (repo / ".leerie" / "config.toml").write_text(
        'test_scoped = "python3 -m pytest -q -p no:cacheprovider {test_files}"\n'
        'test = "python3 -m pytest -q -p no:cacheprovider"\n')
    (repo / "report.md").write_text("add(2, 3) returns -1; it must return 5\n")
    # Leerie's own test runs in staging write `__pycache__/`; until its
    # commands leave the tree as they found it (I2, DESIGN §6½) a repair
    # worker would be held to that output by the clean-tree gate (DESIGN §8
    # *A worker leaves its tree clean*). These tests are not about it.
    (repo / ".gitignore").write_text("__pycache__/\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    return repo, _git(repo, "rev-parse", "HEAD")


def _st(leerie, tmp_path, repo, head, **data):
    root = tmp_path / "state"
    run_dir = root / "runs" / "run-a"
    run_dir.mkdir(parents=True)
    (run_dir / "logs").mkdir()
    st = leerie.State(root, "run-a", repo_root=repo)
    st.data = {"task": "fix the bug in report.md", "verbosity": "quiet",
               "categories": ["bug-fixing"],
               "repo_state_before_planning": {"head": head},
               "defect_scope": {"applicable": True, "sites": [],
                                "defect_shape": "add subtracts"},
               "worker_count": 0}
    # The per-repo keys live in `repos[<alias>]`, never flat (DESIGN §6 *The
    # workspace*, *Per-repo state*).
    for key in ("working_branch", "base_sha", "pr_base_branch"):
        if key in data:
            st.repo_set(key, data.pop(key))
    st.data.update(data)
    st.save()
    # The run's own repository, as `_run_phases` makes it before any tree a
    # worker gets (DESIGN §6 *The run's own repository*).
    leerie._ensure_run_repo(st)
    return st


def _plus_control(wt, out: dict, rel: str = "acc/test_control_zero.py"
                  ) -> dict:
    """A valid set needs at least one passing control (DESIGN §8): a writer
    stub that declares only defect files adds this one."""
    p = Path(wt) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(CONTROL_TEST)
    out["files"].append({"path": rel, "kind": "control",
                         "cases": ["zero stays zero"],
                         "failure_mode": "assertion"})
    return out


def _writer_stub(leerie, monkeypatch, files_by_set):
    """A stub acceptance_writer: writes the files for its set index into its
    cwd and returns the declared list."""
    seen = []

    async def fake_claude_p(**kw):
        assert kw["schema_key"] == "acceptance_writer"
        k = int(kw["sid"].split("-")[-1])
        seen.append(kw)
        decl = []
        for rel, spec in files_by_set.get(k, {}).items():
            kind, text, cases = spec[:3]
            mode = spec[3] if len(spec) > 3 else "assertion"
            p = Path(kw["cwd"]) / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)
            decl.append({"path": rel, "kind": kind, "cases": cases,
                         "failure_mode": mode})
        return {"files": decl}

    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    return seen


def _caps(leerie, n):
    caps = dict(leerie.DEFAULT_CAPS)
    caps["acceptance_sets"] = n
    caps["worker_timeout_sec"] = 120
    return caps


# --- writing + mechanical validity -------------------------------------------

def test_valid_set_keeps_only_discriminating_defect_files(leerie, tmp_path,
                                                         monkeypatch):
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    _writer_stub(leerie, monkeypatch, {1: {
        "acc/test_defect_sum.py": ("defect", DEFECT_TEST, ["add sums two ints"]),
        "acc/test_defect_weak.py": ("defect", NONDISCRIMINATING, ["callable"]),
        "acc/test_control_zero.py": ("control", CONTROL_TEST, ["zero stays zero"]),
    }})
    acc = asyncio.run(leerie.phase_acceptance_write(
        st.data["task"], st, _caps(leerie, 1), MODELS, EFFORTS))
    assert acc["validity_base"] == head
    (s,) = acc["sets"]
    assert s["defect_files"] == ["acc/test_defect_sum.py"]   # weak one dropped
    assert s["control_files"] == ["acc/test_control_zero.py"]
    # The runner's case IDs, never the declared name (DESIGN §8 *A set's
    # cases are the ones its runner enumerated*).
    assert s["cases"] == {
        "acc/test_defect_sum.py": [
            "acc.test_defect_sum :: acc.test_defect_sum.test_add_sums"],
        "acc/test_control_zero.py": [
            "acc.test_control_zero :: acc.test_control_zero.test_add_zero"]}
    stored = Path(s["dir"]) / "acc" / "test_defect_sum.py"
    assert stored.read_text() == DEFECT_TEST
    assert "acceptance" in str(stored.relative_to(st.run_dir))
    # The disposable worktree is gone and the user's checkout is untouched.
    assert not leerie._helper_worktree_path(st, "acceptance-1").exists()
    assert _git(repo, "status", "--porcelain") == ""


def test_failing_control_or_no_discriminating_defect_discards_the_set(
        leerie, tmp_path, monkeypatch):
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    _writer_stub(leerie, monkeypatch, {
        1: {"a/test_defect.py": ("defect", DEFECT_TEST, ["x"]),
            "a/test_control.py": ("control", FAILING_CONTROL, ["y"])},
        2: {"b/test_defect.py": ("defect", NONDISCRIMINATING, ["z"])},
    })
    acc = asyncio.run(leerie.phase_acceptance_write(
        st.data["task"], st, _caps(leerie, 2), MODELS, EFFORTS))
    assert acc["sets"] == []


def test_unmeasurable_file_discards_the_set_with_an_honest_reason(
        leerie, tmp_path, monkeypatch, capsys):
    """A file the test command cannot run (here: not test-shaped, so the
    scoped template renders nothing) must never read as pass or fail."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    _writer_stub(leerie, monkeypatch, {1: {
        "acc/helper_check.py": ("defect", DEFECT_TEST, ["x"])}})
    acc = asyncio.run(leerie.phase_acceptance_write(
        st.data["task"], st, _caps(leerie, 1), MODELS, EFFORTS))
    assert acc["sets"] == []
    assert "could not run acc/helper_check.py" in capsys.readouterr().out


def test_writer_sees_the_report_contract_and_examples(leerie, tmp_path,
                                                     monkeypatch):
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    st.data["defect_scope"]["ground_truth"] = {"inline_examples": [
        {"literal": "add(2, 3)", "site_identifying": False,
         "trigger_tokens": [], "site_tokens": []}]}
    seen = _writer_stub(leerie, monkeypatch, {1: {}})
    asyncio.run(leerie.phase_acceptance_write(
        st.data["task"], st, _caps(leerie, 1), MODELS, EFFORTS))
    up = seen[0]["user_prompt"]
    assert "add subtracts" in up and "add(2, 3)" in up and "report.md" in up
    assert seen[0]["effort"] == "medium" and seen[0]["autonomous"] is True


@pytest.mark.parametrize("cats,skip,reason", [
    # N1-L: the audit's `applicable` no longer gates the sets; only a run
    # whose classification never triggered the audit is skipped.
    (["feature"], False, "not a defect-fix run"),
    (["bug-fixing"], True, "--skip-acceptance-check"),
])
def test_skips_are_recorded(leerie, tmp_path, cats, skip, reason):
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head, categories=cats,
             skip_acceptance_check=skip)
    acc = asyncio.run(leerie.phase_acceptance_write(
        "t", st, _caps(leerie, 1), MODELS, EFFORTS))
    assert reason in acc["skipped"]


def test_report_base_prefers_the_earliest_same_task_sibling(leerie, tmp_path):
    """The earliest same-task base is now informational (`report_reproduced`);
    the validity tree is the run's own start (DESIGN §8)."""
    repo, head = _repo(tmp_path)
    (repo / "calc.py").write_text(FIXED)
    _git(repo, "commit", "-qam", "later")
    later = _git(repo, "rev-parse", "HEAD")
    st = _st(leerie, tmp_path, repo, later)
    for name, started, h in (("run-old", "2026-01-01", head),
                             ("run-mid", "2026-02-01", later)):
        d = st.run_dir.parent / name
        d.mkdir()
        (d / "state.json").write_text(json.dumps({
            "task": st.data["task"], "started_at": started,
            "repo_state_before_planning": {"head": h}}))
    assert leerie._acceptance_report_base(st) == head
    # A sibling with no recorded start time cannot be ranked earliest ("" would
    # sort first): it is skipped, not chosen.
    d = st.run_dir.parent / "run-undated"
    d.mkdir()
    (d / "state.json").write_text(json.dumps({
        "task": st.data["task"], "repo_state_before_planning": {"head": later}}))
    assert leerie._acceptance_report_base(st) == head
    # A different task is ignored.
    st.data["task"] = "another task"
    assert leerie._acceptance_report_base(st) == later


# --- the gate on the integrated tree -----------------------------------------

def _make_sets(leerie, st, n):
    sets = []
    for k in range(1, n + 1):
        d = st.run_dir / "acceptance" / f"set-{k}"
        (d / "acc").mkdir(parents=True)
        (d / "acc" / f"test_defect_{k}.py").write_text(DEFECT_TEST)
        (d / "acc" / f"test_control_{k}.py").write_text(CONTROL_TEST)
        sets.append({"index": k, "valid": True, "dir": str(d),
                     "defect_files": [f"acc/test_defect_{k}.py"],
                     "control_files": [f"acc/test_control_{k}.py"],
                     "cases": {f"acc/test_defect_{k}.py": [f"case from set {k}"],
                               f"acc/test_control_{k}.py": ["control"]}})
    return sets


def _ran(k: int) -> str:
    """The title the runner reports for set `k`'s defect case: what a
    hand-off names, never the writer's declared "case from set k" (DESIGN §8
    *A hand-off names what failed on the commit it describes*)."""
    return f"acc.test_defect_{k}.test_add_sums"


def _staging(st, repo):
    staging = leerie._staging_path(st.run_dir)
    # On the run's own branch (`_compute_run_branch`), as setup-run.sh leaves
    # it: the clean-tree gate holds every worker there.
    _git(st.run_repo, "worktree", "add", "-q", "-b",
         f"leerie/runs/{st.run_id}", str(staging))
    return staging


def _tree_snapshot(tree: Path) -> list[tuple[str, bytes]]:
    return sorted((str(p.relative_to(tree)), p.read_bytes())
                  for p in tree.rglob("*") if p.is_file() and ".git" not in p.parts)


def test_evaluation_never_touches_the_tree_and_never_overwrites(
        leerie, tmp_path):
    """Round-4 M1: sets copied into staging survived a crash mid-run (no
    `finally` survives a SIGKILL). Each evaluation runs in the run's kept
    evaluation tree at the tree's HEAD, never in staging; the staging tree is
    never written, and a set's own files never reach the evaluation tree's
    disk either — they run in the per-command sandbox's overlay (DESIGN §6 *A
    held-out evaluation runs alone* — *The world that dies is the overlay,
    not the tree on disk*)."""
    repo, head = _repo(tmp_path)
    (repo / ".leerie" / "config.toml").write_text(
        'test_scoped = "python3 -m pytest -q {test_files}"\n')
    st = _st(leerie, tmp_path, repo, head)
    staging = _staging(st, repo)
    (staging / "acc").mkdir()
    (staging / "acc" / "test_defect_1.py").write_text("# the run's own file\n")
    _git(staging, "add", "-A")
    _git(staging, "commit", "-qm", "run's own test")
    sets = _make_sets(leerie, st, 2)
    before = _tree_snapshot(staging)
    seen_trees = []
    real = leerie._run_acceptance_file

    async def spy(st_, caps, tree, rel, *a, **k):
        seen_trees.append(tree)
        assert not (staging / rel).exists() or rel == "acc/test_defect_1.py"
        return await real(st_, caps, tree, rel, *a, **k)
    leerie_mp = pytest.MonkeyPatch()
    leerie_mp.setattr(leerie, "_run_acceptance_file", spy)
    try:
        res = asyncio.run(leerie._evaluate_acceptance_sets(
            st, _caps(leerie, 2), str(staging), sets, "t"))
    finally:
        leerie_mp.undo()
    # Set 1 collides with the run's own committed file: it could not run
    # that file, so it is unmeasured — never a pass (round-1 M1/M2).
    assert [(r["passed"], r["unmeasured"]) for r in res] == [
        (False, True), (False, False)]
    assert _tree_snapshot(staging) == before    # not a byte changed
    assert seen_trees and all(t != str(staging) for t in seen_trees)
    # The evaluation ran in the run's measurement pool's first tree, kept
    # for the run (not torn down between evaluations) and given back once
    # the sets ran, but set 2's own files — placed in the sandbox overlay,
    # never on disk — are not on its disk (set 1's defect path is the run's
    # own committed file, which the checkout rightly has).
    eval_tree = leerie._helper_worktree_path(st, "measure-1")
    assert set(seen_trees) == {str(eval_tree)}
    [lease] = [e for pool in leerie._MEASURE_POOLS.values() for e in pool
               if e["path"] == eval_tree]
    assert lease["lessees"] == 0
    assert eval_tree.is_dir()
    assert not (eval_tree / "acc" / "test_defect_2.py").exists()
    assert not (eval_tree / "acc" / "test_control_2.py").exists()


@pytest.mark.parametrize("committed,uncommitted,passes", [
    (FIXED, BUGGY, True), (BUGGY, FIXED, False)])
def test_the_final_remeasure_reads_the_committed_tree(
        leerie, tmp_path, committed, uncommitted, passes):
    """Review round 9 suspicion (b): staging is the re-measure's `tree`,
    and its working tree may differ from what ships. The verdict follows
    the commit either way (DESIGN §8 *Every post-execution verdict is of
    the committed tree*)."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    staging = _staging(st, repo)
    (staging / "calc.py").write_text(committed)
    _git(staging, "commit", "-q", "--allow-empty", "-am", "the change")
    sha = _git(staging, "rev-parse", "HEAD")
    (staging / "calc.py").write_text(uncommitted)        # does not ship
    sets = _make_sets(leerie, st, 1)
    assert asyncio.run(leerie._acceptance_remeasure_final(
        st, _caps(leerie, 1), str(staging), sets, sha, "final")) is True
    final = st.data["acceptance"]["gate"]["final"]
    assert [r["passed"] for r in final] == [passes]


def test_a_crashed_evaluations_worktree_is_replaced(leerie, tmp_path):
    """A worktree a crashed evaluation left (no reuse memo survives a new
    process) is replaced by a fresh checkout at the fix, not reused: what the
    crash left on its disk is gone. The path is kept for the run, so it is the
    clean checkout, never the crash's leftovers."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    staging = _staging(st, repo)
    # The pool's first tree, as a crashed process left it on disk: the
    # next process's pool finds it and takes it first.
    stale = leerie._helper_worktree_path(st, "measure-1")
    _git(st.run_repo, "worktree", "add", "-q", "--detach", str(stale), head)
    (stale / "acc").mkdir()
    (stale / "acc" / "test_defect_1.py").write_text("# left by a crash\n")
    _commit_fix(staging)
    res = asyncio.run(leerie._evaluate_acceptance_sets(
        st, _caps(leerie, 1), str(staging), _make_sets(leerie, st, 1), "t"))
    # The commit it measured and each file's passing cases: what a saved
    # probe's reading is recorded from (#850).
    assert res == [{"index": 1, "passed": True, "unmeasured": False,
                    "failing_files": [],
                    "sha": _git(staging, "rev-parse", "HEAD").strip(),
                    "passing_cases": {
                        "acc/test_defect_1.py": [
                            "acc.test_defect_1 :: "
                            "acc.test_defect_1.test_add_sums"],
                        "acc/test_control_1.py": [
                            "acc.test_control_1 :: "
                            "acc.test_control_1.test_add_zero"]}}]
    # The crash's leftover is gone — a fresh checkout at the fix, which does
    # not carry it (the install memo did not survive the new process, so the
    # tree was remade, not reused).
    assert not (stale / "acc" / "test_defect_1.py").exists()


@needs_landlock
@skip_without_landlock
def test_each_evaluation_installs_into_its_fresh_worktree(
        leerie, tmp_path, monkeypatch):
    """The evaluation tree's path is kept across evaluations; each
    evaluation still runs the recipe in it (a kept install incrementally,
    a remade one afresh), so both evaluations are measured — a memo that
    skipped the second evaluation's install would read as every test
    failing. The second is of a later commit: on the same commit the set's
    recorded result is taken and nothing runs (DESIGN §8 *A finished
    verdict is reused only on the commit it was measured on*, #1089)."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    staging = _staging(st, repo)
    real = leerie._ensure_worktree_deps
    installs = []

    async def spy(tree, *a, **k):
        before = len(leerie._DEPS_INSTALLED)
        ok = await real(tree, *a, **k)
        installs.append(len(leerie._DEPS_INSTALLED) > before)
        return ok
    monkeypatch.setattr(leerie, "_ensure_worktree_deps", spy)
    sets = _make_sets(leerie, st, 1)
    results = []
    for label in ("one", "two"):
        results.append(asyncio.run(leerie._evaluate_acceptance_sets(
            st, _caps(leerie, 1), str(staging), sets, label)))
        _git(staging, "commit", "-q", "--allow-empty", "-m", label)
    assert installs == [True, True]
    # The spy passes the install's verdict on, so both runs measured.
    assert all(not r[0]["unmeasured"] for r in results)


def _failing_recipe(st, *, fail: bool):
    st.data["provision"] = {"recipe": [{
        "kind": "install",
        "command": ["bash", "-c", "exit 3" if fail else "true"]}]}


def test_a_failed_install_is_no_evidence(leerie, tmp_path):
    """Round-5 M3: verdicts are by exit code, so a dependency install that
    failed in the evaluation worktree would read as every test failing."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    staging = _staging(st, repo)
    _commit_fix(staging)
    sets = _make_sets(leerie, st, 3)
    _failing_recipe(st, fail=True)
    res = asyncio.run(leerie._evaluate_acceptance_sets(
        st, _caps(leerie, 3), str(staging), sets, "t"))
    assert all(r["unmeasured"] for r in res)
    assert not leerie._acceptance_any_fails(res)
    _failing_recipe(st, fail=False)
    res = asyncio.run(leerie._evaluate_acceptance_sets(
        st, _caps(leerie, 3), str(staging), sets, "t2"))
    assert all(r["passed"] for r in res)


@pytest.mark.parametrize("failure", [
    {"command": ["bash", "-c", "exit 1"]},                       # non-zero
    {"command": ["bash", "-c", "sleep 5"], "timeout_s": 1},      # timeout
    {"command": ["no-such-binary-xyz"]},                         # raises
])
@pytest.mark.parametrize("kind,want", [("build", True), ("install", False)])
@needs_landlock
@skip_without_landlock
def test_only_a_failed_install_counts(leerie, tmp_path, failure, kind, want):
    """Round-6: a fix that breaks the build is evidence against the fix,
    not a missing dependency — whichever way the build step fails."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    st.data["provision"] = {"recipe": [
        {"kind": "install", "command": ["bash", "-c", "true"]},
        {"kind": kind, **failure}]}
    assert asyncio.run(leerie._ensure_worktree_deps(
        str(repo), st, _caps(leerie, 1),
        log_path=st.run_dir / "logs" / "d.log", verbosity="quiet")) is want


def test_an_evaluation_that_cannot_be_set_up_is_no_evidence(
        leerie, tmp_path, monkeypatch):
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    staging = _staging(st, repo)
    real = leerie.subprocess.run

    def eagain(argv, *a, **k):
        if "worktree" in argv and "add" in argv:
            raise BlockingIOError(11, "Resource temporarily unavailable")
        return real(argv, *a, **k)
    monkeypatch.setattr(leerie.subprocess, "run", eagain)
    res = asyncio.run(leerie._evaluate_acceptance_sets(
        st, _caps(leerie, 2), str(staging), _make_sets(leerie, st, 2), "t"))
    assert all(r["unmeasured"] for r in res)


def test_ensure_worktree_deps_reports_failure(leerie, tmp_path):
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    kw = dict(log_path=st.run_dir / "logs" / "d.log", verbosity="quiet")
    _failing_recipe(st, fail=True)
    assert asyncio.run(leerie._ensure_worktree_deps(
        str(repo), st, _caps(leerie, 1), **kw)) is False
    leerie._DEPS_INSTALLED.clear()
    _failing_recipe(st, fail=False)
    assert asyncio.run(leerie._ensure_worktree_deps(
        str(repo), st, _caps(leerie, 1), **kw)) is True


def test_a_set_that_cannot_be_placed_is_no_evidence(leerie, tmp_path,
                                                    monkeypatch):
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    staging = _staging(st, repo)
    # Nothing is copied onto disk any more (the sandbox places the set): a
    # set whose run cannot start (a full disk) is the placement failure.
    real = leerie._run_acceptance_file
    calls = []

    async def full(*a, **k):
        calls.append(a)
        if len(calls) == 1:
            raise OSError(28, "No space left on device")
        return await real(*a, **k)
    monkeypatch.setattr(leerie, "_run_acceptance_file", full)
    _commit_fix(staging)
    res = asyncio.run(leerie._evaluate_acceptance_sets(
        st, _caps(leerie, 2), str(staging), _make_sets(leerie, st, 2), "t"))
    assert [(r["passed"], r["unmeasured"]) for r in res] == [
        (False, True), (True, False)]


def test_sets_are_isolated_from_one_another(leerie, tmp_path):
    """Two sets carrying the same helper path: each set's files are gone
    before the next set's go in, or the second would collide."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    staging = _staging(st, repo)
    _commit_fix(staging)
    sets = _make_sets(leerie, st, 2)
    for s_ in sets:
        (Path(s_["dir"]) / "acc" / "helper_vals.py").write_text("X = 1\n")
        s_["support_files"] = ["acc/helper_vals.py"]
    res = asyncio.run(leerie._evaluate_acceptance_sets(
        st, _caps(leerie, 2), str(staging), sets, "t"))
    assert [(r["passed"], r["unmeasured"]) for r in res] == [
        (True, False), (True, False)]


def test_a_set_path_holding_an_equals_sign_is_evaluated(leerie, tmp_path):
    """A set's files beneath `year=2024/` (a path the writer chose) are
    placed whole and run: the fixed tree passes the set, measured."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    staging = _staging(st, repo)
    _commit_fix(staging)
    d = st.run_dir / "acceptance" / "set-1" / "acc" / "year=2024"
    d.mkdir(parents=True)
    (d / "test_defect_1.py").write_text(DEFECT_TEST)
    (d / "test_control_1.py").write_text(CONTROL_TEST)
    sets = [{"index": 1, "valid": True,
             "dir": str(st.run_dir / "acceptance" / "set-1"),
             "defect_files": ["acc/year=2024/test_defect_1.py"],
             "control_files": ["acc/year=2024/test_control_1.py"],
             "cases": {"acc/year=2024/test_defect_1.py": ["sums"],
                       "acc/year=2024/test_control_1.py": ["control"]}}]
    res = asyncio.run(leerie._evaluate_acceptance_sets(
        st, _caps(leerie, 1), str(staging), sets, "t"))
    assert [(r["passed"], r["unmeasured"]) for r in res] == [(True, False)]


def test_helper_beside_the_tests_travels_with_the_set(leerie, tmp_path,
                                                     monkeypatch):
    """Round-3 H2: a helper under a test-shaped directory (`tests/`) was
    dropped as "a test file", so a correct fix failed the set. Every
    undeclared new file travels; caches and bytecode never do, and nothing
    that existed before the writer ran (the dependency install's output)
    is the writer's."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    helper_test = ("from tests.acc_helpers import EXPECTED\n"
                   "from calc import add\n\n"
                   "def test_add_sums():\n    assert add(2, 3) == EXPECTED\n")

    async def fake_deps(tree, *a, **k):
        (Path(tree) / "provisioned.txt").write_text("from the install\n")
        return True
    monkeypatch.setattr(leerie, "_ensure_worktree_deps", fake_deps)

    async def fake_claude_p(**kw):
        wt = Path(kw["cwd"])
        (wt / "tests").mkdir()
        (wt / "tests" / "__init__.py").write_text("")
        (wt / "tests" / "acc_helpers.py").write_text("EXPECTED = 5\n")
        (wt / "tests" / "test_defect_h.py").write_text(helper_test)
        # What running the test leaves behind.
        subprocess.run([sys.executable, "-m", "pytest", "-q",
                        "tests/test_defect_h.py"], cwd=wt, capture_output=True)
        return _plus_control(wt, {"files": [
            {"path": "tests/test_defect_h.py", "kind": "defect",
             "cases": ["sums via helper"]}]}, "tests/test_control_zero.py")

    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    acc = asyncio.run(leerie.phase_acceptance_write(
        st.data["task"], st, _caps(leerie, 1), MODELS, EFFORTS))
    (s,) = acc["sets"]
    assert s["support_files"] == ["tests/__init__.py", "tests/acc_helpers.py"]
    staging = _staging(st, repo)
    _commit_fix(staging)
    # The run's own tests already ran in staging, leaving bytecode there.
    subprocess.run([sys.executable, "-c", "import calc"], cwd=staging,
                   env={**os.environ, "PYTHONPATH": str(staging)})
    res = asyncio.run(leerie._evaluate_acceptance_sets(
        st, _caps(leerie, 1), str(staging), acc["sets"], "t"))
    # Discovery always leaves its record (review round 4 L1); it found
    # nothing here.
    assert res[0].pop("discovery")["found"] == []
    assert res == [{"index": 1, "passed": True, "unmeasured": False,
                    "failing_files": [],
                    "sha": _git(staging, "rev-parse", "HEAD").strip(),
                    "passing_cases": {
                        "tests/test_defect_h.py": [
                            "tests.test_defect_h :: "
                            "tests.test_defect_h.test_add_sums"],
                        "tests/test_control_zero.py": [
                            "tests.test_control_zero :: "
                            "tests.test_control_zero.test_add_zero"]}}]


def test_cache_and_provision_paths(leerie):
    cache = leerie._acceptance_is_cache_path
    assert cache("__pycache__/calc.cpython-314.pyc")
    assert cache(".pytest_cache/v/cache/lastfailed")
    assert cache("tests/x.pyc")
    assert cache(".venv/lib/site.py") and cache("web/node_modules/a/b.js")
    assert not cache("tests/acc_helpers.py") and not cache("tests/conftest.py")
    # Too broad to drop (round-4 L3): a fixture may live under it.
    assert not cache("tests/.cache/fixture.json")


def test_a_runner_cache_in_the_tree_is_never_touched(
        leerie, tmp_path):
    """Round-3 M5: pytest's cache recorded the hidden tests' ids in the
    tree a fixer works in. Evaluation no longer runs in that tree."""
    repo, head = _repo(tmp_path)
    (repo / ".leerie" / "config.toml").write_text(
        'test_scoped = "python3 -m pytest -q {test_files}"\n')
    st = _st(leerie, tmp_path, repo, head)
    staging = _staging(st, repo)
    sets = _make_sets(leerie, st, 2)
    asyncio.run(leerie._evaluate_acceptance_sets(
        st, _caps(leerie, 2), str(staging), sets, "t"))
    assert not (staging / ".pytest_cache").exists()
    own = staging / ".pytest_cache" / "v" / "cache" / "lastfailed"
    own.parent.mkdir(parents=True)
    own.write_text('{"test_own.py::test_x": true}')
    asyncio.run(leerie._evaluate_acceptance_sets(
        st, _caps(leerie, 2), str(staging), sets, "t"))
    assert own.read_text() == '{"test_own.py::test_x": true}'
    left = subprocess.run(["git", "-C", str(staging), "ls-files", "--others"],
                          capture_output=True, text=True).stdout
    assert "test_defect_" not in left


_JUNIT_PASS = ('<testsuites><testsuite tests="1" errors="0">'
               '<testcase classname="t" name="test_a"/></testsuite>'
               '</testsuites>')
_JUNIT_NONE = '<testsuites><testsuite tests="0"/></testsuites>'
_JUNIT_SKIPPED = ('<testsuites><testsuite tests="1"><testcase classname="t" '
                  'name="test_a"><skipped/></testcase></testsuite>'
                  '</testsuites>')
# pytest's fixed messages (src/_pytest/junitxml.py): "collection failure"
# for a file it could not collect, 'failed on setup with "…"' for a setup
# error on a case that ran.
_JUNIT_COLLECT = ('<testsuites><testsuite tests="1" errors="1"><testcase '
                  'classname="" name="t"><error message="collection failure"/>'
                  '</testcase></testsuite></testsuites>')
_JUNIT_COLLECT_PREFIXED = (
    '<testsuites><testsuite tests="1" errors="1"><testcase classname="pfx" '
    'name="t"><error message="collection failure"/></testcase></testsuite>'
    '</testsuites>')
_JUNIT_SETUP = ('<testsuites><testsuite tests="1" errors="1"><testcase '
                'classname="t" name="test_a"><error message='
                '\'failed on setup with "boom"\'/></testcase></testsuite>'
                '</testsuites>')
_JEST_PASS = json.dumps({"testResults": [{"status": "passed",
    "assertionResults": [{"status": "passed"}, {"status": "failed"}]}]})
_JEST_NONE = json.dumps({"testResults": []})
_JEST_BROKEN = json.dumps({"testResults": [{"status": "failed",
    "assertionResults": [], "message": "Test suite failed to run"}]})


@pytest.mark.parametrize("kind,text,want", [
    ("junit", _JUNIT_PASS, {"executed": 1, "collection_error": False}),
    ("junit", _JUNIT_NONE, {"executed": 0, "collection_error": False}),
    ("junit", _JUNIT_SKIPPED, {"executed": 0, "collection_error": False}),
    ("junit", _JUNIT_COLLECT, {"executed": 0, "collection_error": True}),
    # `--junit-prefix` fills in the classname; the message still says it.
    ("junit", _JUNIT_COLLECT_PREFIXED,
     {"executed": 0, "collection_error": True}),
    # A setup error sits on a real, named case: a test that ran.
    ("junit", _JUNIT_SETUP, {"executed": 1, "collection_error": False}),
    ("jest-json", _JEST_PASS, {"executed": 2, "collection_error": False}),
    ("jest-json", _JEST_NONE, {"executed": 0, "collection_error": False}),
    ("jest-json", _JEST_BROKEN, {"executed": 0, "collection_error": True}),
    ("junit", "<not xml", None),
    ("jest-json", "{not json", None),
])
def test_runner_reports_are_read_mechanically(leerie, tmp_path, kind, text,
                                              want):
    p = tmp_path / "report"
    p.write_text(text)
    got = leerie._parse_runner_report(kind, p.read_bytes(), str(tmp_path))
    if want is None:
        assert got is None
    else:
        # The per-case statuses ride along (A1); their own test below.
        assert {k: got[k] for k in ("executed", "collection_error")} == want
        assert set(got["cases"].values()) <= {"passed", "failed", "skipped",
                                              "load_error"}
    assert leerie._parse_runner_report(kind, None, str(tmp_path)) is None


@pytest.mark.parametrize("cmd,placed", [
    ("cd web && npx jest acc/a.test.js", True),
    ("npx vitest run acc/a.test.ts", True),
    ("npx jest acc/a.test.js | tee log", False),
    ("npx jest acc/a.test.js > out.txt", False),
    ("npx jest acc/a.test.js && echo done", False),
    # The runner also appears after a separator: the flags would reach echo.
    ("npx jest acc/a.test.js; echo jest", False),
    ("npm test -- acc/a.test.js", False),
    ("(cd web && npx jest acc/a.test.js)", False),
    ("npx jest -- acc/a.test.js", False),
    # The wrapper names the runner as a package before its own `--`: the
    # runner proper comes after it, so the flags reach it (#284 review).
    ("npx -p jest -- jest acc/a.test.js", True),
    # A `$(…)` among the runner's arguments is not a subshell it runs in.
    ("npx jest --maxWorkers=$(nproc) acc/a.test.js", True),
    # Nested subshell parens close around the runner.
    ("((npx jest acc/a.test.js))", False),
    ("npx jest acc/a.test.js)&&echo", False),
    # A container's runner gets no request: it cannot write our path.
    ("docker compose run web npx jest acc/a.test.js", False),
    # A container an EARLIER command starts, or `docker` among the
    # runner's arguments, leaves the runner on the host.
    ("docker compose up -d db && npx jest acc/a.test.js", True),
    ("npx jest --rootDir docker acc/a.test.js", True),
    # A `))` closing a `$(…)` and the subshell at once: read per character.
    ("(cd w && npx jest $(echo acc/a.test.js))", False),
])
def test_report_flags_are_placed_only_where_they_reach_the_runner(
        leerie, tmp_path, cmd, placed):
    spec = leerie._acceptance_report_spec(cmd, tmp_path / "r.json")
    assert (spec is not None) is placed
    if placed:
        # jest's `--outputFile=`, vitest's `--outputFile.json=`.
        assert spec[0].startswith(cmd) and any(
            f in spec[0] for f in ("--outputFile=", "--outputFile.json="))
        assert spec[1] is None and spec[2] == "jest-json"


def test_pytest_is_asked_for_junit_through_its_environment(
        leerie, tmp_path, monkeypatch):
    monkeypatch.setenv("PYTEST_ADDOPTS", "-x")
    cmd = "cd sub && python3 -m pytest -q acc/test_a.py | cat"
    run_cmd, env, kind = leerie._acceptance_report_spec(
        cmd, tmp_path / "r.xml")
    assert run_cmd == cmd and kind == "junit"
    assert env["PYTEST_ADDOPTS"] == f"-x --junitxml={tmp_path / 'r.xml'}"


@pytest.mark.parametrize("cmd,placed", [
    ("python3 -m pytest -q --junitxml=own.xml {f}", True),
    ("pytest --junit-xml own.xml {f}", True),
    # Our flag cannot be placed after the runner's own: no report at all,
    # rather than an environment request the command would override.
    ("python3 -m pytest --junitxml=own.xml {f} | tee log", False),
    # Appended after `--` it is a file argument, after `)` a syntax error:
    # either turned a working template into a discarded set (#283 review).
    ("pytest --junitxml=own.xml -- {f}", False),
    ("(cd sub && python3 -m pytest --junitxml=own.xml {f})", False),
    # A wrapper's own `--` before the runner proper is not the runner's.
    ("uv run --with pytest -- pytest --junitxml=own.xml {f}", True),
    # A `/` outside the expansion means no builtin lookup: placed; without
    # one the word could be `eval`: refused (#286 round 4).
    ("$VENV/bin/python -m pytest --junitxml=own.xml {f}", True),
    ("$PYTHON -m pytest --junitxml=own.xml {f}", False),
    ("pytest --junitxml=own.xml $(echo -q) {f}", True),
    ("docker compose run app pytest --junitxml=own.xml {f}", False),
])
def test_a_command_naming_its_own_junit_path_gets_ours_appended(
        leerie, tmp_path, monkeypatch, cmd, placed):
    """The template's own --junitxml beats PYTEST_ADDOPTS (measured: pytest
    writes only the command line's), so the request moves to the end of
    the command, where pytest keeps the last one given."""
    monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)
    cmd = cmd.format(f="acc/test_a.py")
    spec = leerie._acceptance_report_spec(cmd, tmp_path / "r.xml")
    assert (spec is not None) is placed
    if placed:
        assert spec == (f"{cmd} --junitxml={tmp_path / 'r.xml'}", None,
                        "junit")


def test_an_appended_junit_path_is_the_report_pytest_writes(
        leerie, tmp_path):
    """Behavioural: run the spec'd command and read the report back."""
    (tmp_path / "test_a.py").write_text("def test_a():\n    assert True\n")
    cmd = ("python3 -m pytest -q -p no:cacheprovider "
           "--junitxml=own.xml test_a.py")
    run_cmd, env, kind = leerie._acceptance_report_spec(
        cmd, tmp_path / "r.xml")
    subprocess.run(run_cmd, shell=True, cwd=tmp_path, env=env,
                   capture_output=True, check=False)
    assert leerie._parse_runner_report(
            kind, (tmp_path / "r.xml").read_bytes(), str(tmp_path)) == {
        "executed": 1, "collection_error": False,
        "cases": {"test_a :: test_a.test_a": "passed"}}


@pytest.mark.parametrize("cmd,rel", [
    ("pytest --junitxml=own.xml -- tests/pytest", "tests/pytest"),
    ("npx jest -- t/jest", "t/jest"),
    # Compared normalised: `./` does not make the file a runner.
    ("npx jest -- ./t/jest", "t/jest"),
])
def test_a_file_named_like_the_runner_is_never_the_runner(
        leerie, tmp_path, cmd, rel):
    """#284 review: a file argument named like the runner moved the stopper
    scan past the template's own `--`, so ours landed after it as a file
    argument (measured: pytest exit 4, no report). The rendered file is
    excluded; the `--` then stops placement — no report, never a broken
    run."""
    assert leerie._acceptance_report_spec(cmd, tmp_path / "r", [rel]) is None


def test_a_file_named_like_a_runner_does_not_borrow_its_exit_codes(leerie):
    """A repo script run over a file named `pytest` is not pytest: its exit
    5 must not read as pytest's "collected nothing" no-verdict."""
    cmd = "./run-tests tests/pytest"
    assert leerie._acceptance_no_verdict_exits(cmd, ["tests/pytest"]) == \
        frozenset()
    assert 5 in leerie._acceptance_no_verdict_exits(cmd)
    # Nor does a runner named only in a comment.
    assert leerie._acceptance_no_verdict_exits(
        "./run-tests acc/test_a.py  # wraps pytest") == frozenset()


@pytest.mark.parametrize("cmd,asked", [
    # The runner in a container even though it is not the last command.
    ("docker compose run --rm app pytest acc/test_a.py && docker compose down",
     False),
    ("docker run img pytest acc/test_a.py | tee out", False),
    # Any occurrence counts: here the host pytest only prints its version.
    ("pytest --version && docker run img pytest acc/test_a.py", False),
    ("docker-compose run app pytest acc/test_a.py", False),
    # A container queried for a value leaves the runner on the host.
    ("DB_PORT=$(docker port db 5432) pytest acc/test_a.py", True),
    ("DB_PORT=$(docker port db 5432) npx jest acc/a.test.js", True),
    # A redirect belongs to its command: it hides no container CLI
    # (#285 round-8 review).
    ("docker compose run --rm web 2>&1 npx jest acc/a.test.js", False),
    ("docker run -i img <in.txt npx jest acc/a.test.js", False),
    # `>|` is a redirect (noclobber override), not `>` and a pipe.
    ("docker run img >|out npx jest acc/a.test.js", False),
    ("finch run img npx jest acc/a.test.js", False),
    ("lima npx jest acc/a.test.js", False),
    # The environment route is withheld too.
    ("{docker,} run img pytest acc/test_a.py", False),
    # Bash brace-expands no `NAME=` assignment, so a JSON value is not one
    # (#286 round 5).
    ("TS_NODE_COMPILER_OPTIONS='{\"module\":\"commonjs\",\"strict\":true}' "
     "npx jest acc/a.test.js", True),
    # Another user's command: the environment is reset.
    ("sudo -u ci npx jest acc/a.test.js", False),
    ("incus exec box -- npx jest acc/a.test.js", False),
    ("ssh ci-host npx jest acc/a.test.js", False),
    ("{docker,} run img npx jest acc/a.test.js", False),
    ("apptainer exec img.sif npx jest acc/a.test.js", False),
    ("docker compose up -d db >|log && npx jest acc/a.test.js", True),
    ("docker compose up -d db 2>&1 && npx jest acc/a.test.js", True),
    # A subshell's `)` and a following `&&` end the container's command.
    ("(docker compose up -d db)&&pytest acc/test_a.py", True),
    # A separator inside a `$(…)` ends the substitution's command only —
    # whether the container CLI is inside it or before it.
    ("X=$(cd db; docker port db 5432) pytest acc/test_a.py", True),
    ("docker run img env T=$(date; true) pytest acc/test_a.py", False),
    # Backticks are the older spelling of `$(…)`.
    ("X=`cd db; docker port db` npx jest acc/a.test.js", True),
    ("docker run img env T=`date; true` pytest acc/test_a.py", False),
    # A line continuation does not end the container's command.
    ("docker run --rm \\\n  -v $PWD:/app img \\\n  pytest acc/test_a.py",
     False),
    ("docker compose run app \\\n  npx jest acc/a.test.js", False),
])
def test_only_a_container_that_starts_the_runner_withholds_the_report(
        leerie, tmp_path, monkeypatch, cmd, asked):
    monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)
    assert (leerie._acceptance_report_spec(cmd, tmp_path / "r")
            is not None) is asked


def test_a_newline_ends_the_runner_command(leerie, tmp_path):
    """Appended after `echo done`, the flags would never reach jest; a
    trailing newline alone does not count."""
    assert leerie._acceptance_report_spec(
        "npx jest acc/a.test.js\necho done", tmp_path / "r") is None
    cmd, _env, _kind = leerie._acceptance_report_spec(
        "npx jest acc/a.test.js\n", tmp_path / "r")
    assert cmd.startswith("npx jest acc/a.test.js --json ")


@pytest.mark.parametrize("cmd,placed", [
    # Continuations are read as joined lines, and the template still runs
    # exactly as written, the flags appended (#285 round-4 review: running
    # an unfolded rewrite ran whatever the lexer got wrong).
    ("npx jest \\\n  acc/a.test.js", True),
    ("npx jest acc/a.test.js \\\n  --ci", True),
    ("npx jest --testNamePattern=$(cat pat)#x acc/a.test.js", True),
    # Appended flags would be commented out, or joined into the last word.
    ("npx jest acc/a.test.js # c", False),
    ("npx jest acc/a.test.js \\", False),
    # A comment does not swallow the newline that ends the command.
    ("npx jest acc/a.test.js # c\necho done", False),
    # A heredoc body is text, not commands: never placed into — also when
    # `<<` follows another operator character in one run (`|<<`).
    ("cat > s.sh <<'EOF'\n# prep\nEOF\nnpx jest acc/a.test.js", False),
    ("(cat)<<EOF\nx\nEOF\nnpx jest acc/a.test.js", False),
    ("echo|<<EOF cat\nx\nEOF\nnpx jest acc/a.test.js", False),
    # A trailing continuation joins nothing; left bare, its backslash would
    # escape the space before the flags.
    ("npx jest acc/a.test.js \\\n", True),
    # A runner inside a substitution, or handed to a shell or `eval` as
    # text: refused.
    ("OUT=`npx jest acc/a.test.js`", False),
    ('echo "$(echo " ; npx jest acc/a.test.js "y)"', False),
    ("X=$(npx jest acc/a.test.js)", False),
    ("sh -c jest", False),
    ("sh -xc jest", False),
    ("eval jest \\;", False),
    # A shell, `eval`, `source` or `.` anywhere before the runner in its
    # command, a redirect in between or not.
    ("timeout 60 sh -c jest", False),
    ("sh 2>/dev/null -c jest", False),
    ("eval >o jest acc/a.test.js", False),
    (". run.sh jest acc/a.test.js", False),
    ("source run.sh jest acc/a.test.js", False),
    ("sh >|o -c jest", False),
    ("FOO=1 . run.sh jest acc/a.test.js", False),
    # The command word is found as bash finds it: past redirects, their fd
    # numbers, any assignment form, and `!`/`time`/`command`/`builtin`.
    (">o eval jest \\;", False),
    ("2>/dev/null eval jest \\;", False),
    ("<in . run.sh jest acc/a.test.js", False),
    ("! eval jest \\;", False),
    ("time -p eval jest acc/a.test.js", False),
    ("command . run.sh jest acc/a.test.js", False),
    ("A+=1 eval jest \\;", False),
    ("a[0]=1 eval jest acc/a.test.js", False),
    ("2>&1 npx jest acc/a.test.js", True),
    # A separator fused with a redirect in one operator run, a `{fd}`
    # redirect, prefix options and `coproc` hide no builtin either
    # (#286 round-2 review).
    ("true;>o eval jest \\;", False),
    ("false ||>o . ./run.sh jest acc/a.test.js", False),
    ("{fd}>x eval jest \\;", False),
    ("command -p eval jest \\;", False),
    ("time -p -- eval jest \\;", False),
    ("coproc eval jest \\;", False),
    ("true;>o npx jest acc/a.test.js", True),
    # A command word an expansion builds could be `eval` (#286 round 3).
    ("$(echo eval) jest \\;", False),
    ("E=eval; $E jest \\;", False),
    # A brace expansion builds names too (#286 round 4).
    ("{eval,} jest acc/a.test.js \\;", False),
    ("{sh,} -c jest", False),
    # An expansion-built command word could be anything: refused, at the
    # cost of the report.
    ("$NPX jest acc/a.test.js", False),
    # A `/` inside a nested expansion is not a literal one.
    ("${E:-${F}/} npx jest acc/a.test.js", False),
    # More shells take the runner as text.
    ("2>&1 ash -c jest acc/a.test.js", False),
    ("fish run.fish jest acc/a.test.js", False),
    # `.`, `source` and `eval` are builtins: only the command word counts,
    # and a bare `.` argument is just a path.
    ("npx --prefix . jest acc/a.test.js", True),
    # A `;` then `>` run is a separator then a redirect of the next command.
    ("ls ;>o npx jest acc/a.test.js", True),
    # A redirect in an earlier command ends nothing that matters here.
    ("cd web 2>/dev/null && npx jest acc/a.test.js", True),
    # An escaped quote inside `${…}` opens nothing: the runner's command
    # still ends at the `&&` (#285 round-7 review).
    ("T=a; npx jest ${T//\\'/} && cd ${T//\\'/}", False),
    # Substitutions among the runner's arguments are the substitutions'
    # words: placement goes ahead.
    ("npx jest --maxWorkers=`nproc` acc/a.test.js", True),
    ('npx jest -t "$(echo "a b")" acc/a.test.js', True),
])
def test_continuations_and_comments_are_read_as_bash_reads_them(
        leerie, tmp_path, cmd, placed):
    spec = leerie._acceptance_report_spec(cmd, tmp_path / "r")
    if not placed:
        assert spec is None
    else:
        assert spec[0] == (f"{leerie._strip_trailing_blank(cmd)} --json "
                           f"--outputFile={tmp_path / 'r'}")


def test_a_trailing_carriage_return_stays_in_the_command_that_runs(
        leerie, tmp_path):
    """bash reads a trailing CR as part of the last word; validation must
    run that same word, not a stripped one (#285 round-7 review)."""
    cmd, _env, _kind = leerie._acceptance_report_spec(
        "npx jest acc/a.test.js\r", tmp_path / "r")
    assert cmd.startswith("npx jest acc/a.test.js\r --json ")


def test_a_carriage_return_is_part_of_a_word_as_in_bash(leerie):
    """bash splits words on space, tab and newline only: a CR stays in the
    word, so `jest\\r` is not jest."""
    tokens, _heredoc = leerie._shell_scan("echo a\r#b c")
    assert [t for _k, t, _d in tokens] == ["echo", "a\r#b", "c"]


@pytest.mark.parametrize("cmd", [
    "jest acc/a.test.js", "cd . && jest acc/a.test.js",
    # An earlier occurrence inside a substitution does not stop placement:
    # the flags reach the last one.
    "X=$(jest --version) jest acc/a.test.js",
    "X=`jest --version` jest acc/a.test.js",
    "jest \\\n  acc/a.test.js \\\n", "jest --maxWorkers=$(echo 2) acc/a.test.js",
    "jest acc/a.test.js\r\n",
])
def test_placed_flags_arrive_as_the_runners_last_arguments(leerie, tmp_path,
                                                           cmd):
    """Behavioural: run the placed command through real bash with `jest`
    defined to print its arguments; ours must be the last two."""
    run_cmd, _env, _kind = leerie._acceptance_report_spec(
        cmd, tmp_path / "r.json")
    out = subprocess.run(
        ["bash", "-c", "jest() { printf '%s\\n' \"$@\"; }\n" + run_cmd],
        capture_output=True, text=True, check=False).stdout.splitlines()
    assert out[-2:] == ["--json", f"--outputFile={tmp_path / 'r.json'}"]


def _bash_argv(args: str) -> list[str]:
    """The arguments bash passes for `args`, read back as bytes (a CR must
    survive the round trip). `IFS=` and `set -f` stop bash splitting and
    globbing the RESULT of an unquoted expansion — which the scan cannot
    know — so word boundaries come from the command's syntax alone."""
    out = subprocess.run(["bash", "-c",
                          "IFS=; set -f; printf '%s\\0' " + args],
                         capture_output=True, check=False).stdout
    # Bytes that are not UTF-8 (`$'\U00110000'`) survive as surrogates.
    return out.decode(errors="surrogateescape").split("\0")[:-1]


def _scanned_args(leerie, args: str) -> list[str]:
    tokens, _heredoc = leerie._shell_scan("printf '%s\\0' " + args)
    return [t for k, t, d in tokens if k == "word" and d == 0][2:]


@pytest.mark.parametrize("args", [
    "a \\\n  b", "a # c d", '"x\\\ny" z', "'p\\\nq' r", "u#v w",
    "a\\ #b c", "a\r#b c", "$'a\\'b # c' d", "'a b' c", "\"a'b\" c",
    # A quoted or escaped paren is a word, never an operator.
    '-t "(" x', "-t \\( x",
    # `$"…"` is a double-quoted string; a lone trailing backslash stays.
    '$"x y" z', "a \\",
    # `$'…'` escapes decode as bash decodes them; an unknown one keeps its
    # backslash.
    "$'\\t'x", "$'\\x41B'", "$'\\101'", "$'\\cA'", "$'\\e'",
    "$'\\}'", "$'\\q'",
    # `\c` with nothing to control, with a backslash, with `?`.
    "$'\\c' x", "$'\\c\\\\'", "$'\\c\\''", "$'\\c?'",
])
def test_scanned_words_are_the_words_bash_passes(leerie, args):
    """Literal words: the scan's top-level words are bash's argv exactly."""
    assert _scanned_args(leerie, args) == _bash_argv(args)


@pytest.mark.parametrize("args", [
    "$(echo m # n\n) o",
    # A substitution's `)` ends a word part; `<(…)` substitutes too.
    "$(echo a)#b", "<(echo a)#c d", "--w=`echo 2` x",
    # A `#` inside `${…}` or `$((…))` is an operator, never a comment.
    '"${x:-a #b}" c', '"${x#y}" z', "$# q", "$((16#ff))",
    # Quotes nest inside a substitution inside quotes.
    '"$(echo "a b")" c',
    # Escaped braces and quotes inside `${…}` are literal characters: an
    # escaped `}` does not end the expansion before the space.
    "${U:-x\\} y} c", "${U:-\\'q} c", '${U:-\\"q} c',
    # A comment inside backticks ends at the closing backtick.
    "`echo a #b` c",
    # `$$` is the PID parameter: `$${` opens no `${…}`.
    "$${ x",
    # Beyond Unicode, `\U` is still one word (bash emits bytes).
    "$'\\U00110000' x",
    # A backtick body is a command of its own once `\\` becomes `\`
    # there, so `\\"` in it is an escaped quote.
    '`echo a\\\\";` c',
])
def test_expanding_words_split_where_bash_splits_them(leerie, args):
    """Expanding words: the scan keeps a substitution as its brackets, so
    only the word boundaries are compared — one word per argument bash
    passes."""
    assert len(_scanned_args(leerie, args)) == len(_bash_argv(args))


@pytest.mark.parametrize("cmd,words", [
    # A `#` inside `${…}` is never a comment.
    ("echo ${x:-a #b} c", ["echo", "${x:-a #b}", "c"]),
    # `<(…)` substitutes, so its `)` ends a word part and `#c` is mid-word.
    ("echo <(echo a)#c d", ["echo", "<()#c", "d"]),
])
def test_expansions_keep_their_words_whole(leerie, cmd, words):
    tokens, _heredoc = leerie._shell_scan(cmd)
    assert [t for k, t, d in tokens if k == "word" and d == 0] == words


def test_a_subshell_paren_is_an_operator_and_a_comment_may_follow(leerie):
    tokens, _heredoc = leerie._shell_scan("(echo a)#b")
    assert tokens == [("op", "(", 0), ("word", "echo", 0),
                      ("word", "a", 0), ("op", ")", 0)]


@pytest.mark.parametrize("cmd,runner", [
    # The first three find no runner under plain `shlex.split`: `(pytest`,
    # `w&&pytest` and `(jest` are single words there.
    ("(pytest acc/test_a.py)", "pytest"),
    ("cd w&&pytest acc/test_a.py", "pytest"),
    ("(jest acc/a.test.js)", "jest"),
    # A shape the scan cannot close still names its runner — but not one
    # named only in a comment.
    ("X=$(case a in a) echo 1;; esac) pytest acc/t.py", "pytest"),
    ("X=$(case a in a) echo 1;; esac) go test ./... # pytest later", None),
    # ...nor is a quoted `'#x'` a comment there...
    ("X=$(case a in a) echo;; esac) '#x' pytest acc/t.py", "pytest"),
    # ...nor is a runner named inside a quoted word...
    ("X=$(case a in a) echo;; esac) go test -run='Foo pytest'", None),
    # ...and a quoted `#` does not hide a later runner.
    ("X=$(case a in a) echo;; esac) go test --x='a #b' && pytest x",
     "pytest"),
    # A comment ends at its newline: a runner on a later line counts
    # (#286 round 3).
    ("X=$(case a in a) echo;; esac)\n# run it\npytest acc/t.py", "pytest"),
    ("X=$(case a in a) echo;; esac)\ngo test # unit\npytest acc/t.py",
     "pytest"),
    # A `#` after a substitution's `)`, inside `${…}`, inside `$'…'` or
    # inside backticks does not hide the rest of the line.
    ("X=$(case a in a) echo;; esac) uvx --from git+$(echo u)#sub=py "
     "pytest acc/t.py", "pytest"),
    ("X=$(case a in a) echo;; esac) go ${A:-a #b} && pytest x", "pytest"),
    ("X=$(case a in a) echo;; esac) go $'a\\'b #c' && pytest x", "pytest"),
    ("X=$(case a in a) echo;; esac) go test `echo #x` pytest acc/t.py",
     "pytest"),
    # A backtick inside a comment is part of the comment (#286 round 4)...
    ("X=$(case a in a) echo;; esac)\n# see `foo`, don't\npytest acc/t.py",
     "pytest"),
    ("X=$(case a in a) echo;; esac)\n# don't run `x` pytest here\ntrue",
     None),
    # ...`$$'` is the PID then a quote, and a continuation keeps the word
    # boundary before it.
    ("X=$(case a in a) echo;; esac) echo $$'\\' #c\npytest x", "pytest"),
    ("X=$(case a in a) echo;; esac) echo $$'\\' # pytest\ntrue", None),
    # `$${` and `\${` open no `${…}` (#286 round 5).
    ("X=$(case a in a) echo;; esac) echo $${ #c don't\npytest y", "pytest"),
    ("X=$(case a in a) echo;; esac) echo a \\\n#c'\npytest x", "pytest"),
    # ...and a mid-word `#` there is not a comment either.
    ("X=$(case a in a) echo 1;; esac) uvx --from git+https://e.test/r.git"
     "#subdirectory=py pytest acc/t.py", "pytest"),
    # A `#` inside a word is not a comment (shlex's comment handling would
    # start one there).
    ("uvx --from git+https://e.test/r.git#subdirectory=py pytest acc/t.py",
     "pytest"),
])
def test_runner_detection_reads_operators_as_the_shell_does(
        leerie, cmd, runner):
    # The shell reading is the subject: the JS/Python runners only, since
    # `go` is a reported runner of its own now (A4) and these commands use
    # `go test` as the thing that is NOT pytest.
    known = {k: leerie._RUNNER_REPORTS[k] for k in ("pytest", "jest",
                                                    "vitest")}
    assert leerie._acceptance_runner(cmd, known) == runner


def test_go_and_cargo_are_reported_runners_now(leerie):
    assert leerie._acceptance_runner("go test ./...",
                                     leerie._RUNNER_REPORTS) == "go"
    assert leerie._acceptance_runner("cargo test --test a",
                                     leerie._RUNNER_REPORTS) == "cargo"


def test_a_containerised_pytest_gets_no_environment_request_either(
        leerie, tmp_path, monkeypatch):
    monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)
    assert leerie._acceptance_report_spec(
        "podman exec box python3 -m pytest acc/test_a.py",
        tmp_path / "r.xml") is None
    # A database container started first still leaves pytest on the host.
    spec = leerie._acceptance_report_spec(
        "docker compose up -d db && pytest acc/test_a.py",
        tmp_path / "r.xml")
    assert spec is not None and "--junitxml=" in spec[1]["PYTEST_ADDOPTS"]


def _validate(leerie, st, repo, rel, mode="assertion"):
    return asyncio.run(leerie._run_acceptance_file(
        st, _caps(leerie, 1), str(repo), rel, st.run_dir / "logs" / "v.log",
        "v", validating=True, failure_mode=mode))


def test_a_file_whose_tests_all_skip_is_no_verdict_while_validating(
        leerie, tmp_path):
    """Exit code 0, but nothing ran: only the report shows it. As a control
    it used to be accepted, proving nothing."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    (repo / "test_probe.py").write_text(
        "import pytest\n\n@pytest.mark.skip\ndef test_x():\n    pass\n")
    assert _validate(leerie, st, repo, "test_probe.py") is None
    # Evaluating a fix is unchanged: exit code alone.
    assert asyncio.run(leerie._run_acceptance_file(
        st, _caps(leerie, 1), str(repo), "test_probe.py",
        st.run_dir / "logs" / "v.log", "v")) is True


_IMPORT_DEFECT = ("from calc import mul\n\n"
                  "def test_mul():\n    assert mul(2, 3) == 6\n")


@pytest.mark.parametrize("mode,want", [("import", False),
                                       ("assertion", None)])
@needs_landlock
@skip_without_landlock
def test_a_declared_import_defect_counts_as_failing(leerie, tmp_path, mode,
                                                    want):
    """The report's defect is that `mul` does not exist: a defect file that
    cannot load on the base is showing it — but only when the writer said
    so (Language-to-JSON: the writer, not Python, reads the report)."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    (repo / "test_probe.py").write_text(_IMPORT_DEFECT)
    assert _validate(leerie, st, repo, "test_probe.py", mode) is want


def test_a_junit_prefix_does_not_turn_a_load_failure_into_a_run(
        leerie, tmp_path, monkeypatch):
    """`--junit-prefix` gave pytest's collection-error case a classname, so
    the old empty-classname rule read it as an executed test, and an
    assertion-mode defect file that could not even load counted as
    failing on the base."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    monkeypatch.setenv("PYTEST_ADDOPTS", "--junit-prefix=pfx")
    (repo / "test_probe.py").write_text(_IMPORT_DEFECT)
    assert _validate(leerie, st, repo, "test_probe.py") is None


def _import_writer(leerie, monkeypatch, files):
    async def fake_claude_p(**kw):
        wt = Path(kw["cwd"])
        decl = []
        for rel, (text, mode) in files.items():
            (wt / rel).parent.mkdir(parents=True, exist_ok=True)
            (wt / rel).write_text(text)
            if mode:
                decl.append({"path": rel, "kind": "defect",
                             "cases": ["mul exists"], "failure_mode": mode})
        control = ("acc/control_zero_test.py"
                   if any(r.endswith("_test.py") for r in files)
                   else "acc/test_control_zero.py")
        return _plus_control(wt, {"files": decl}, control)
    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)


@pytest.mark.parametrize("files", [
    # The test file itself does not parse.
    {"acc/test_defect_mul.py": ("from calc import mul(\n", "import")},
    # It parses, but a helper the writer wrote beside it does not.
    {"acc/test_defect_mul.py": (_IMPORT_DEFECT, "import"),
     "acc/helpers_mul.py": ("def broken(:\n    pass\n", None)},
])
def test_an_import_declaration_over_unparseable_writer_files_is_not_honoured(
        leerie, tmp_path, monkeypatch, capsys, files):
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    _import_writer(leerie, monkeypatch, files)
    acc = asyncio.run(leerie.phase_acceptance_write(
        st.data["task"], st, _caps(leerie, 1), MODELS, EFFORTS))
    assert acc["sets"] == []
    out = capsys.readouterr().out
    assert "declaration not honoured" in out and "does not parse" in out


def test_the_parse_check_runs_under_the_projects_own_interpreter(
        leerie, tmp_path, monkeypatch, capsys):
    """The scoped command runs the probe, so its interpreter decides. Here
    the project's "interpreter" (a wrapper) rejects the probe outright: an
    in-process check by the orchestrator's own Python would have passed."""
    repo, head = _repo(tmp_path)
    wrapper = tmp_path / "project-python"
    # The project's interpreter: it rejects the probe file, and otherwise
    # behaves as python3. Invoked as `<it> -m pytest`, so the runner (and
    # its report) is still recognised.
    wrapper.write_text(
        "#!/bin/sh\ncase \"$*\" in *leerie_probe*) exit 1;; esac\n"
        "exec python3 \"$@\"\n")
    wrapper.chmod(0o755)
    (repo / ".leerie" / "config.toml").write_text(
        f'test_scoped = "{wrapper} -m pytest -q -p no:cacheprovider '
        '{test_files}"\n')
    st = _st(leerie, tmp_path, repo, head)
    _import_writer(leerie, monkeypatch,
                   {"acc/test_defect_mul.py": (_IMPORT_DEFECT, "import")})
    acc = asyncio.run(leerie.phase_acceptance_write(
        st.data["task"], st, _caps(leerie, 1), MODELS, EFFORTS))
    assert acc["sets"] == []
    assert "declaration not honoured" in capsys.readouterr().out


def test_the_parse_probe_follows_a_repos_own_test_naming(
        leerie, tmp_path, monkeypatch):
    """PR #282 review: the probe was always `test_leerie_parse_probe_*.py`,
    which a `*_test.py` repo's scoped command will not render — so its
    import declarations were never honoured."""
    repo, head = _repo(tmp_path)
    (repo / ".leerie" / "config.toml").write_text(
        'test_file_globs = "*_test.py"\n'
        'test_scoped = "python3 -m pytest -q -p no:cacheprovider '
        '-o python_files=*_test.py {test_files}"\n')
    st = _st(leerie, tmp_path, repo, head)
    _import_writer(leerie, monkeypatch,
                   {"acc/defect_mul_test.py": (_IMPORT_DEFECT, "import")})
    acc = asyncio.run(leerie.phase_acceptance_write(
        st.data["task"], st, _caps(leerie, 1), MODELS, EFFORTS))
    (s,) = acc["sets"]
    assert s["modes"] == {"acc/defect_mul_test.py": "import"}


@pytest.mark.parametrize("globs,declared,want_end", [
    ("", "acc/test_defect_mul.py", "acc/test_defect_mul_leerie_probe_"),
    ("*_test.py", "acc/defect_mul_test.py", "acc/leerie_probe_"),
    ("**/*_test.py", "acc/defect_mul_test.py", "acc/leerie_probe_"),
    ("*.spec.py", "acc/defect_mul.spec.py", "acc/leerie_probe_"),
    ("check_*.py", "acc/defect_mul.py", None),
])
def test_the_probe_name_matches_the_declared_files_convention(
        leerie, tmp_path, globs, declared, want_end):
    repo, head = _repo(tmp_path)
    if globs:
        (repo / ".leerie" / "config.toml").write_text(
            f'test_file_globs = "{globs}"\n')
    st = _st(leerie, tmp_path, repo, head)
    got = leerie._acceptance_probe_rel(st, declared)
    shaped = leerie._is_test_file(got, leerie.resolve_test_file_globs(repo))
    if want_end is None:
        # No test-shaped candidate: the first is returned anyway, and a
        # `{test_files}` template then renders no command for it.
        assert not shaped
    else:
        assert got.startswith(want_end) and shaped


def test_a_long_declared_name_still_gets_a_probe_name(leerie, tmp_path):
    """A declared name near NAME_MAX cannot be extended; the probe falls
    back to a short hash-only name the globs still accept."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    got = leerie._acceptance_probe_rel(st, "tests/test_" + "a" * 233 + ".py")
    assert len(Path(got).name.encode()) <= 200
    assert leerie._is_test_file(got, [])


def test_a_probe_the_template_deselects_is_unrunnable_not_unparseable(
        leerie, tmp_path):
    """pytest exits 5 when a `-k` in the template deselects the probe:
    that says nothing about parsing."""
    repo, head = _repo(tmp_path)
    (repo / ".leerie" / "config.toml").write_text(
        'test_scoped = "python3 -m pytest -q -p no:cacheprovider '
        '-k nothing_matches {test_files}"\n')
    st = _st(leerie, tmp_path, repo, head)
    (repo / "test_probe_me.py").write_text("x = 1\n")
    got, why = asyncio.run(leerie._acceptance_parse_probe(
        st, _caps(leerie, 1), str(repo), "test_probe_me.py",
        ["test_probe_me.py"], st.run_dir / "logs" / "p.log", "p"))
    assert got is None and "collected or selected no test" in why
    assert "exit 5" in why


@pytest.mark.parametrize("conftest,addopts", [
    # pytest cannot load the conftest (exit 4) before the probe's body runs,
    # so the probe cannot judge parsing — None, not "does not parse".
    ("def broken(:\n    pass\n", ""),
    # Imports the very entry point an import defect lacks — every file
    # parses (post-merge review of 11e9431).
    ("from calc import mul\n", ""),
    ("", "--no-such-plugin-flag"),                    # unknown option: exit 4
])
@needs_landlock
@skip_without_landlock
def test_a_probe_that_never_reaches_its_check_says_so(leerie, tmp_path,
                                                     monkeypatch, conftest,
                                                     addopts):
    """pytest exits 2/3/4 before the probe's body runs, so whether the
    targets parse is unknown: None, with the exit code in the reason —
    never "does not parse"."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    (repo / "acc").mkdir()
    if conftest:
        (repo / "acc" / "conftest.py").write_text(conftest)
    if addopts:
        monkeypatch.setenv("PYTEST_ADDOPTS", addopts)
    (repo / "acc" / "test_defect_mul.py").write_text(_IMPORT_DEFECT)
    got, why = asyncio.run(leerie._acceptance_parse_probe(
        st, _caps(leerie, 1), str(repo), "acc/test_defect_mul.py",
        ["acc/test_defect_mul.py"], st.run_dir / "logs" / "p.log", "p"))
    assert got is None
    assert "before reaching the parse check" in why and "exit " in why
    assert "does not parse" not in why


_PASSING_THEN_TEARDOWN_FAILS = (
    "import pytest\n\n@pytest.fixture(autouse=True)\ndef boom():\n"
    "    yield\n    raise RuntimeError('teardown')\n")
_SKIPS_EVERYTHING = (
    "import pytest\n\ndef pytest_collection_modifyitems(items):\n"
    "    for item in items:\n"
    "        item.add_marker(pytest.mark.skip(reason='x'))\n")


@pytest.mark.parametrize("conftest,want_reason", [
    # The check passed ("ok"), then a teardown failed the run.
    (_PASSING_THEN_TEARDOWN_FAILS, "passed but the test run failed"),
    # Exit 0, but the probe's body never ran.
    (_SKIPS_EVERYTHING, "collected or selected no test"),
])
def test_a_probe_failure_that_is_not_about_parsing_says_what_it_was(
        leerie, tmp_path, conftest, want_reason):
    """Post-merge review of 5f22a2e: a teardown error after the body read as
    "does not parse"; a probe skipped by the repo read as True."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    (repo / "acc").mkdir()
    (repo / "acc" / "conftest.py").write_text(conftest)
    (repo / "acc" / "test_defect_mul.py").write_text(_IMPORT_DEFECT)
    got, why = asyncio.run(leerie._acceptance_parse_probe(
        st, _caps(leerie, 1), str(repo), "acc/test_defect_mul.py",
        ["acc/test_defect_mul.py"], st.run_dir / "logs" / "p.log", "p"))
    assert got is None and want_reason in why


def test_a_probe_whose_runner_does_not_exist_was_not_made(leerie, tmp_path):
    """Exit 127 blames no conftest, and says nothing of the declaration: the
    check raises, so the set is unmeasured (#1281)."""
    repo, head = _repo(tmp_path)
    (repo / ".leerie" / "config.toml").write_text(
        'test_scoped = "no-such-runner-xyz {test_files}"\n')
    st = _st(leerie, tmp_path, repo, head)
    (repo / "acc").mkdir()
    (repo / "acc" / "test_defect_mul.py").write_text(_IMPORT_DEFECT)
    with pytest.raises(leerie.WorkerError,
                       match=r"could not be run \(exit 127\)"):
        asyncio.run(leerie._acceptance_parse_probe(
            st, _caps(leerie, 1), str(repo), "acc/test_defect_mul.py",
            ["acc/test_defect_mul.py"], st.run_dir / "logs" / "p.log", "p"))


def test_the_parse_probe_never_touches_its_marker_on_disk(leerie, tmp_path):
    """The marker is the sandbox's report, a path inside the sandbox only:
    leerie neither writes nor removes it on disk, where its directory is the
    tree's measurement directory, which confined code writes. Here a
    measurement left `reports/` a link to a directory holding a file at the
    marker's name; leerie used to truncate and remove it, "proving" the
    directory writable (DESIGN §6 *Leerie never writes through a path
    confined code shaped*)."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    (repo / "acc").mkdir()
    (repo / "acc" / "test_defect_mul.py").write_text(_IMPORT_DEFECT)
    reports = leerie._measure_dir(st, repo) / "reports"
    victim = tmp_path / "victim"
    victim.mkdir()
    name = ("p-probe-" + hashlib.sha256(
        b"acc/test_defect_mul.py").hexdigest()[:12])
    (victim / name).write_text("someone else's\n")
    reports.rmdir()
    reports.symlink_to(victim)
    asyncio.run(leerie._acceptance_parse_probe(
        st, _caps(leerie, 1), str(repo), "acc/test_defect_mul.py",
        ["acc/test_defect_mul.py"], st.run_dir / "logs" / "p.log", "p"))
    assert (victim / name).read_text() == "someone else's\n"


def test_a_target_that_does_not_compile_is_a_parse_failure(leerie, tmp_path):
    """The probe's body ran (its marker exists) and a target failed to
    compile: that, and only that, is "does not parse"."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    (repo / "acc").mkdir()
    (repo / "acc" / "test_defect_mul.py").write_text(_IMPORT_DEFECT)
    (repo / "acc" / "helpers_mul.py").write_text("def broken(:\n")
    got, why = asyncio.run(leerie._acceptance_parse_probe(
        st, _caps(leerie, 1), str(repo), "acc/test_defect_mul.py",
        ["acc/test_defect_mul.py", "acc/helpers_mul.py"],
        st.run_dir / "logs" / "p.log", "p"))
    assert got is False and "does not parse" in why


def test_a_files_template_runs_the_probe_whatever_its_name(leerie, tmp_path):
    """A `{files}` template renders any name, so the probe runs even where
    no candidate is test-shaped (round-18 LOW: it had returned None)."""
    repo, head = _repo(tmp_path)
    (repo / ".leerie" / "config.toml").write_text(
        'test_file_globs = "check_*.py"\n'
        'test_scoped = "python3 -m pytest -q -p no:cacheprovider {files}"\n')
    st = _st(leerie, tmp_path, repo, head)
    (repo / "src").mkdir()
    (repo / "src" / "defect_mul.py").write_text("x = 1\n")
    assert asyncio.run(leerie._acceptance_parse_probe(
        st, _caps(leerie, 1), str(repo), "src/defect_mul.py",
        ["src/defect_mul.py"], st.run_dir / "logs" / "p.log", "p")) == (
            True, "")


def test_an_unrunnable_probe_is_reported_as_such(leerie, tmp_path,
                                                monkeypatch, capsys):
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)

    async def unrunnable(*a, **k):
        return None, "no test command here could run the parse check"
    monkeypatch.setattr(leerie, "_acceptance_parse_probe", unrunnable)
    _import_writer(leerie, monkeypatch,
                   {"acc/test_defect_mul.py": (_IMPORT_DEFECT, "import")})
    asyncio.run(leerie.phase_acceptance_write(
        st.data["task"], st, _caps(leerie, 1), MODELS, EFFORTS))
    out = capsys.readouterr().out
    assert "no test command here could run the parse check" in out
    assert "does not parse" not in out


def test_the_parse_probe_leaves_nothing_in_the_set(leerie, tmp_path,
                                                  monkeypatch):
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    _import_writer(leerie, monkeypatch, {
        "acc/test_defect_mul.py": (_IMPORT_DEFECT, "import"),
        "acc/helpers_mul.py": ("VALUE = 6\n", None)})
    acc = asyncio.run(leerie.phase_acceptance_write(
        st.data["task"], st, _caps(leerie, 1), MODELS, EFFORTS))
    (s,) = acc["sets"]
    assert s["defect_files"] == ["acc/test_defect_mul.py"]
    assert s["support_files"] == ["acc/helpers_mul.py"]
    stored = sorted(str(p.relative_to(s["dir"]))
                    for p in Path(s["dir"]).rglob("*") if p.is_file())
    assert not any("leerie_probe" in p for p in stored)


def test_import_cases_are_named_as_import_failures_in_the_repair_section(
        leerie):
    sets = [{"index": 1, "modes": {"acc/test_defect_mul.py": "import"},
             "cases": {"acc/test_defect_mul.py": ["mul exists"],
                       "acc/test_defect_add.py": ["add sums"]}}]
    res = [{"index": 1, "passed": False,
            "failing_files": ["acc/test_defect_mul.py",
                              "acc/test_defect_add.py"],
            "failing_cases": {
                "acc/test_defect_mul.py": ["acc/test_defect_mul.py :: "
                                           "mul exists"],
                "acc/test_defect_add.py": ["acc/test_defect_add.py :: "
                                           "add sums"]}}]
    text = leerie._format_acceptance_failures_section(res, sets, {1}, 1, "x")
    # A fact about the UNFIXED tree, never a claim about the current one
    # (final review of #282: the entry point may exist by now).
    head, _, tail = text.partition("could not even load against the UNFIXED")
    assert "  - add sums" in head and "mul exists" not in head
    assert "  - mul exists" in tail
    # The import file still does not load here: the runner names none of
    # its cases, and its declared ones are not named in their place.
    still = leerie._format_acceptance_failures_section(
        [{**res[0], "failing_cases": {
            "acc/test_defect_add.py": res[0]["failing_cases"][
                "acc/test_defect_add.py"]}}], sets, {1}, 1, "x")
    _h, _, tail = still.partition("could not even load against the UNFIXED")
    assert "mul exists" not in still
    assert "runner named no failing case of such a file" in tail


def test_an_unhonourable_import_declaration_drops_only_its_file(
        leerie, tmp_path, monkeypatch, capsys):
    """PR #282 review round 2: a non-Python file declared "import" cannot
    load, which made its verdict None and discarded the WHOLE set — the
    valid defect file and control with it — while the prompt promised only
    the file was lost. It is now dropped alone, before running."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    _writer_stub(leerie, monkeypatch, {1: {
        "acc/test_defect_sum.py": ("defect", DEFECT_TEST, ["sums"]),
        "acc/mul.test.ts": ("defect", "import { mul } from '../mathx';\n",
                            ["mul exists"], "import"),
        "acc/test_control_zero.py": ("control", CONTROL_TEST, ["zero"])}})
    acc = asyncio.run(leerie.phase_acceptance_write(
        st.data["task"], st, _caps(leerie, 1), MODELS, EFFORTS))
    (s,) = acc["sets"]
    assert s["defect_files"] == ["acc/test_defect_sum.py"]
    assert s["control_files"] == ["acc/test_control_zero.py"]
    assert "acc/mul.test.ts" not in s["support_files"]
    assert "honoured only for Python test files" in capsys.readouterr().out


def test_the_writer_prompt_example_matches_the_schema(leerie):
    """test_prompt_schema_parity checks field NAMES appear in the prompt;
    this checks the example's file items carry exactly the schema's fields
    with values its enums allow."""
    import re
    prompt = leerie._load_prompt("acceptance_writer")
    example = json.loads(re.search(r"```json\n(.*?)```", prompt,
                                   re.S).group(1))
    item = leerie.SCHEMAS["acceptance_writer"]["properties"]["files"][
        "items"]
    for f in example["files"]:
        assert set(f) == set(item["properties"])
        assert set(item["required"]) <= set(f)
        for key, spec in item["properties"].items():
            if "enum" in spec:
                assert f[key] in spec["enum"]


def test_a_declared_import_defect_that_loaded_is_recorded_as_an_assertion(
        leerie, tmp_path, monkeypatch):
    """Final review of #282: `modes` stored the writer's declaration as-is,
    so a file that loaded fine on the base and failed an assertion was
    later described to the repair rounds as an import failure."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    _import_writer(leerie, monkeypatch,
                   {"acc/test_defect_sum.py": (DEFECT_TEST, "import")})
    acc = asyncio.run(leerie.phase_acceptance_write(
        st.data["task"], st, _caps(leerie, 1), MODELS, EFFORTS))
    (s,) = acc["sets"]
    assert s["defect_files"] == ["acc/test_defect_sum.py"]
    assert s["modes"] == {"acc/test_defect_sum.py": "assertion"}


def test_an_import_defect_set_validates_and_passes_on_the_fix(
        leerie, tmp_path, monkeypatch):
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    _writer_stub(leerie, monkeypatch, {1: {
        "acc/test_defect_mul.py": ("defect", _IMPORT_DEFECT, ["mul exists"],
                                   "import"),
        "acc/test_control_add.py": ("control", CONTROL_TEST, ["add zero"])}})
    acc = asyncio.run(leerie.phase_acceptance_write(
        st.data["task"], st, _caps(leerie, 1), MODELS, EFFORTS))
    (s,) = acc["sets"]
    assert s["defect_files"] == ["acc/test_defect_mul.py"]
    assert s["modes"] == {"acc/test_defect_mul.py": "import"}
    staging = _staging(st, repo)
    (staging / "calc.py").write_text(
        BUGGY + "\n\ndef mul(a, b):\n    return a * b\n")
    _git(staging, "commit", "-qam", "conformer: add mul")
    res = asyncio.run(leerie._evaluate_acceptance_sets(
        st, _caps(leerie, 1), str(staging), acc["sets"], "t"))
    assert res[0]["passed"] is True


def test_any_failing_set_fails(leerie):
    """Rewritten from the majority rule (A2): every failing validated set is
    repaired, so one failing set of three fails."""
    f = leerie._acceptance_any_fails
    assert f([{"passed": False}, {"passed": False}, {"passed": True}])
    assert f([{"passed": True}, {"passed": True}, {"passed": False}])
    assert f([{"passed": False}, {"passed": True}])
    assert not f([{"passed": True}, {"passed": True}])
    # Unmeasured sets are not evidence, and nothing measured is "no
    # evidence", never a failure (or a pass).
    assert not f([{"passed": True}, {"passed": False, "unmeasured": True}])
    assert not f([{"passed": False, "unmeasured": True}])
    assert not f([])


def test_unrunnable_files_never_count_as_passing(leerie, tmp_path):
    """Round-1 M1: a runner that cannot run the file must not read as a
    pass — that would end a run as "no work" on tests that never ran."""
    repo, head = _repo(tmp_path)
    (repo / ".leerie" / "config.toml").write_text(
        'test_scoped = "no-such-runner-xyz {test_files}"\n')
    st = _st(leerie, tmp_path, repo, head)
    staging = _staging(st, repo)
    res = asyncio.run(leerie._evaluate_acceptance_sets(
        st, _caps(leerie, 3), str(staging), _make_sets(leerie, st, 3), "t"))
    assert all(r["unmeasured"] and not r["passed"] for r in res)
    assert leerie._acceptance_measured(res) == []


def test_undeclared_helper_travels_with_the_set(leerie, tmp_path,
                                               monkeypatch):
    """Round-2 M1: a fixture module the writer created but did not declare
    was present at validation and absent at evaluation, so a CORRECT fix
    failed the set. It is now a support file copied with the set."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    helper_test = ("from acc.helper_vals import EXPECTED\nfrom calc import add\n\n"
                   "def test_add_sums():\n    assert add(2, 3) == EXPECTED\n")

    async def fake_claude_p(**kw):
        wt = Path(kw["cwd"])
        (wt / "acc").mkdir()
        (wt / "acc" / "__init__.py").write_text("")
        (wt / "acc" / "helper_vals.py").write_text("EXPECTED = 5\n")
        (wt / "acc" / "test_defect_h.py").write_text(helper_test)
        return _plus_control(wt, {"files": [
            {"path": "acc/test_defect_h.py", "kind": "defect",
             "cases": ["sums via helper"]}]})

    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    acc = asyncio.run(leerie.phase_acceptance_write(
        st.data["task"], st, _caps(leerie, 1), MODELS, EFFORTS))
    (s,) = acc["sets"]
    assert s["support_files"] == ["acc/__init__.py", "acc/helper_vals.py"]
    staging = _staging(st, repo)
    _commit_fix(staging)
    res = asyncio.run(leerie._evaluate_acceptance_sets(
        st, _caps(leerie, 1), str(staging), acc["sets"], "t"))
    # Discovery always leaves its record (review round 4 L1); it found
    # nothing here.
    assert res[0].pop("discovery")["found"] == []
    assert res == [{"index": 1, "passed": True, "unmeasured": False,
                    "failing_files": [],
                    "sha": _git(staging, "rev-parse", "HEAD").strip(),
                    "passing_cases": {
                        "acc/test_defect_h.py": [
                            "acc.test_defect_h :: "
                            "acc.test_defect_h.test_add_sums"],
                        "acc/test_control_zero.py": [
                            "acc.test_control_zero :: "
                            "acc.test_control_zero.test_add_zero"]}}]


def test_writer_editing_a_tracked_file_discards_the_set(leerie, tmp_path,
                                                       monkeypatch):
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)

    async def fake_claude_p(**kw):
        wt = Path(kw["cwd"])
        # An edit to a tracked file that does not change the verdicts: only
        # the tracked-file check can reject this set.
        (wt / "conftest.py").write_text(
            (wt / "conftest.py").read_text() + "# tweaked by the writer\n")
        (wt / "acc").mkdir()
        (wt / "acc" / "test_defect_x.py").write_text(DEFECT_TEST)
        return {"files": [{"path": "acc/test_defect_x.py", "kind": "defect",
                           "cases": ["x"]}]}

    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    acc = asyncio.run(leerie.phase_acceptance_write(
        st.data["task"], st, _caps(leerie, 1), MODELS, EFFORTS))
    assert acc["sets"] == []


def test_writer_editing_an_existing_file_is_not_kept(leerie, tmp_path,
                                                    monkeypatch):
    """Round-1 M2: "new files only" is enforced in code, not left to the
    prompt."""
    repo, head = _repo(tmp_path)
    (repo / "tests").mkdir()
    (repo / "tests" / "test_calc.py").write_text(CONTROL_TEST)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "existing test")
    head = _git(repo, "rev-parse", "HEAD")
    st = _st(leerie, tmp_path, repo, head)
    _writer_stub(leerie, monkeypatch, {1: {
        "tests/test_calc.py": ("defect", DEFECT_TEST, ["edits existing"])}})
    acc = asyncio.run(leerie.phase_acceptance_write(
        st.data["task"], st, _caps(leerie, 1), MODELS, EFFORTS))
    assert acc["sets"] == []


def test_absolute_path_is_rejected_and_one_writer_cannot_sink_the_rest(
        leerie, tmp_path, monkeypatch):
    """Round-1 M3: an absolute declared path (models often report them)
    used to raise SameFileError out of asyncio.gather and lose every set.
    Set 1 also declares a valid relative file: with the absolute entry
    rejected the set survives on it; without the rejection, copying the
    absolute entry onto itself discards the whole set."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    calls = []

    async def fake_claude_p(**kw):
        k = int(kw["sid"].split("-")[-1])
        calls.append(k)
        p = Path(kw["cwd"]) / "acc" / f"test_defect_{k}.py"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(DEFECT_TEST)
        if k == 1:
            q = Path(kw["cwd"]) / "acc" / "test_defect_1b.py"
            q.write_text(DEFECT_TEST)
            return _plus_control(kw["cwd"], {"files": [
                {"path": str(p), "kind": "defect", "cases": ["a"]},
                {"path": "acc/test_defect_1b.py", "kind": "defect",
                 "cases": ["b"]}]})
        if k == 2:
            raise OSError("writer 2 blew up")
        return _plus_control(kw["cwd"], {"files": [
            {"path": f"acc/test_defect_{k}.py", "kind": "defect",
             "cases": ["c"]}]})

    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    acc = asyncio.run(leerie.phase_acceptance_write(
        st.data["task"], st, _caps(leerie, 3), MODELS, EFFORTS))
    assert [s["index"] for s in acc["sets"]] == [1, 3]
    assert acc["sets"][0]["defect_files"] == ["acc/test_defect_1b.py"]
    assert sorted(calls) == [1, 2, 3]


def test_dot_slash_declared_paths_are_not_also_support_files(
        leerie, tmp_path, monkeypatch):
    """Round-4 M2: a declared `./x` was compared unnormalised against git's
    `x`, carried as a support file too, and collided with itself."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    _writer_stub(leerie, monkeypatch, {1: {
        "acc/test_defect_sum.py": ("defect", DEFECT_TEST, ["sums"]),
        "acc/test_control_zero.py": ("control", CONTROL_TEST, ["zero"])}})
    real = leerie.claude_p

    async def dotted(**kw):
        out = await real(**kw)
        # Round-5 L2: `a/./b` and `a//b` too, not only a leading `./`.
        for f, form in zip(out["files"], ("./{}", "acc/./{}")):
            f["path"] = form.format(f["path"].split("/", 1)[1]) \
                if form.startswith("acc") else form.format(f["path"])
        return out
    monkeypatch.setattr(leerie, "claude_p", dotted)
    acc = asyncio.run(leerie.phase_acceptance_write(
        st.data["task"], st, _caps(leerie, 1), MODELS, EFFORTS))
    (s,) = acc["sets"]
    assert s["support_files"] == []
    staging = _staging(st, repo)
    _commit_fix(staging)
    res = asyncio.run(leerie._evaluate_acceptance_sets(
        st, _caps(leerie, 1), str(staging), acc["sets"], "t"))
    assert res[0]["passed"] is True


def test_ignored_build_output_elsewhere_does_not_travel(leerie, tmp_path,
                                                        monkeypatch):
    """Round-5 (claims) LOW: build output from the UNFIXED tree, ignored and
    away from the tests, would shadow a correct fix."""
    repo, head = _repo(tmp_path)
    (repo / ".gitignore").write_text("dist/\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "ignore dist")
    head = _git(repo, "rev-parse", "HEAD")
    st = _st(leerie, tmp_path, repo, head)

    async def fake_claude_p(**kw):
        wt = Path(kw["cwd"])
        (wt / "dist").mkdir()
        (wt / "dist" / "calc_built.py").write_text(BUGGY)
        (wt / "acc").mkdir()
        (wt / "acc" / "test_defect_x.py").write_text(DEFECT_TEST)
        return _plus_control(wt, {"files": [
            {"path": "acc/test_defect_x.py", "kind": "defect",
             "cases": ["sums"]}]})
    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    acc = asyncio.run(leerie.phase_acceptance_write(
        st.data["task"], st, _caps(leerie, 1), MODELS, EFFORTS))
    (s,) = acc["sets"]
    assert s["support_files"] == []


def test_a_gitignored_helper_still_travels(leerie, tmp_path, monkeypatch):
    """Round-4 M5: `git status` does not list ignored files."""
    repo, head = _repo(tmp_path)
    (repo / ".gitignore").write_text("*.json\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "ignore json")
    head = _git(repo, "rev-parse", "HEAD")
    st = _st(leerie, tmp_path, repo, head)
    reader = ("import json, pathlib\nfrom calc import add\n\n"
              "def test_add_sums():\n"
              "    want = json.loads((pathlib.Path(__file__).parent / "
              "'cases.json').read_text())['want']\n"
              "    assert add(2, 3) == want\n")

    async def fake_claude_p(**kw):
        wt = Path(kw["cwd"])
        (wt / "acc").mkdir()
        (wt / "acc" / "cases.json").write_text('{"want": 5}')
        (wt / "acc" / "test_defect_j.py").write_text(reader)
        return _plus_control(wt, {"files": [
            {"path": "acc/test_defect_j.py", "kind": "defect",
             "cases": ["sums per cases.json"]}]})
    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    acc = asyncio.run(leerie.phase_acceptance_write(
        st.data["task"], st, _caps(leerie, 1), MODELS, EFFORTS))
    (s,) = acc["sets"]
    assert s["support_files"] == ["acc/cases.json"]
    staging = _staging(st, repo)
    _commit_fix(staging)
    res = asyncio.run(leerie._evaluate_acceptance_sets(
        st, _caps(leerie, 1), str(staging), acc["sets"], "t"))
    assert res[0]["passed"] is True


@pytest.mark.parametrize("body,want", [
    # A missing-file defect prints "No such file or directory" when its test
    # fails; that is a failure, not an unrunnable runner (round-4 M4).
    ("def test_x():\n    open('/nonexistent/acceptance/input')\n", False),
    ("def test_x():\n    assert True\n", True),
])
def test_verdict_is_by_exit_code(leerie, tmp_path, body, want):
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    (repo / "test_probe.py").write_text(body)
    got = asyncio.run(leerie._run_acceptance_file(
        st, _caps(leerie, 1), str(repo), "test_probe.py",
        st.run_dir / "logs" / "p.log", "p"))
    assert got is want


def test_evaluation_records_failing_cases_and_keeps_the_exit_verdict(
        leerie, tmp_path):
    """Evaluation asks the runner for its report only to name the failing
    cases (has-work is decided per case, DESIGN §8); the verdict stays the
    exit code — a file that cannot load still fails, and names nothing."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    (repo / "test_two.py").write_text(
        "def test_counted():\n    assert True\n\n"
        "def test_variant():\n    assert False\n")
    (repo / "test_broken.py").write_text("import no_such_module\n")
    obs: dict = {}
    got = asyncio.run(leerie._run_acceptance_file(
        st, _caps(leerie, 1), str(repo), "test_two.py",
        st.run_dir / "logs" / "p.log", "p", cases_out=obs))
    assert got is False
    assert len(obs["failing_cases"]) == 1
    assert "test_variant" in obs["failing_cases"][0]
    obs2: dict = {}
    got2 = asyncio.run(leerie._run_acceptance_file(
        st, _caps(leerie, 1), str(repo), "test_broken.py",
        st.run_dir / "logs" / "p.log", "p2", cases_out=obs2))
    assert got2 is False and "failing_cases" not in obs2


def test_a_failing_sets_result_names_its_failing_cases(leerie, tmp_path):
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    staging = _staging(st, repo)
    sets = _make_sets(leerie, st, 1)
    res = asyncio.run(leerie._evaluate_acceptance_sets(
        st, _caps(leerie, 1), str(staging), sets, "cases"))
    assert res[0]["failing_files"] == ["acc/test_defect_1.py"]
    ids = res[0]["failing_cases"]["acc/test_defect_1.py"]
    assert len(ids) == 1 and "test_add_sums" in ids[0]
    # The id is the one validation records, so the scope judge's counted
    # cases compare to it.
    obs: dict = {}
    (repo / "acc").mkdir(exist_ok=True)
    (repo / "acc" / "test_defect_1.py").write_text(DEFECT_TEST)
    asyncio.run(leerie._run_acceptance_file(
        st, _caps(leerie, 1), str(repo), "acc/test_defect_1.py",
        st.run_dir / "logs" / "v.log", "v", validating=True, observed=obs))
    assert obs["failing_cases"] == ids


@pytest.mark.parametrize("body", [
    "x = 1\n",                         # no test collected: pytest exit 5
    "def test_x(:\n    pass\n",        # the test file itself broken: 2
])
def test_a_file_that_ran_no_test_is_no_verdict(leerie, tmp_path, body):
    """Round-5 L1: a defect file that never ran must not count as failing on
    the base — it would fail on every fix forever. Round 7: only while
    VALIDATING; evaluating a fix, the same exit is a failure (the file ran
    on the base, so the fix is what stopped it)."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    (repo / "test_probe.py").write_text(body)
    run = lambda validating: asyncio.run(leerie._run_acceptance_file(
        st, _caps(leerie, 1), str(repo), "test_probe.py",
        st.run_dir / "logs" / "p.log", "p", validating=validating))
    assert run(True) is None
    assert run(False) is False


def test_a_fork_exhaustion_kill_is_no_verdict(leerie, tmp_path):
    repo, head = _repo(tmp_path)
    (repo / ".leerie" / "config.toml").write_text(
        'test_scoped = "echo \'bash: fork: retry: Resource temporarily '
        'unavailable\'; exit 1; {test_files}"\n')
    st = _st(leerie, tmp_path, repo, head)
    (repo / "test_probe.py").write_text("def test_x():\n    pass\n")
    assert asyncio.run(leerie._run_acceptance_file(
        st, _caps(leerie, 1), str(repo), "test_probe.py",
        st.run_dir / "logs" / "p.log", "p")) is None


@needs_landlock
@skip_without_landlock
def test_a_timeout_fails(leerie, tmp_path):
    """A hung test is the fix failing to finish, not "no verdict"."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    (repo / "test_probe.py").write_text(
        "import time\n\ndef test_x():\n    time.sleep(30)\n")
    caps = _caps(leerie, 1)
    caps["worker_timeout_sec"] = 2
    assert asyncio.run(leerie._run_acceptance_file(
        st, caps, str(repo), "test_probe.py",
        st.run_dir / "logs" / "p.log", "p")) is False


@pytest.mark.parametrize("module", [
    "def f():\n    return 1\n",           # a fix that removed the entry point
    "def add(a, b):\n    return a +\n",  # a fix that broke the module
])
@needs_landlock
@skip_without_landlock
def test_an_unimportable_module_under_test_is_a_failure(leerie, tmp_path,
                                                        module):
    """Round-6 M1: pytest's collection error (exit 2) is also what a fix
    that broke the module produces — at evaluation that is evidence, not
    "ran no test"."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    (repo / "calcmod.py").write_text(module)
    (repo / "test_probe.py").write_text(
        "from calcmod import g\n\ndef test_g():\n    assert g() == 2\n")
    assert asyncio.run(leerie._run_acceptance_file(
        st, _caps(leerie, 1), str(repo), "test_probe.py",
        st.run_dir / "logs" / "p.log", "p")) is False


@needs_landlock
@skip_without_landlock
def test_a_broken_module_a_conftest_imports_is_a_failure(leerie, tmp_path):
    """Round-7 M1: pytest reports a conftest ImportError as exit 4 — at
    evaluation, still the fix's doing."""
    repo, head = _repo(tmp_path)
    (repo / "conftest.py").write_text(
        "import sys, pathlib\nsys.path.insert(0, str(pathlib.Path(__file__)"
        ".parent))\nimport calc\n")
    (repo / "calc.py").write_text("def add(a, b):\n    return a +\n")
    st = _st(leerie, tmp_path, repo, head)
    (repo / "test_probe.py").write_text(DEFECT_TEST)
    assert asyncio.run(leerie._run_acceptance_file(
        st, _caps(leerie, 1), str(repo), "test_probe.py",
        st.run_dir / "logs" / "p.log", "p")) is False


def test_a_writer_file_broken_in_itself_discards_the_set(
        leerie, tmp_path, monkeypatch):
    """Round-7 M2: a defect file with a syntax error (or a missing library)
    "fails" on the base by its own fault and could never pass anywhere."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    _writer_stub(leerie, monkeypatch, {1: {
        "acc/test_defect_x.py": ("defect", "def test_add(:\n    pass\n",
                                 ["broken"])}})
    acc = asyncio.run(leerie.phase_acceptance_write(
        st.data["task"], st, _caps(leerie, 1), MODELS, EFFORTS))
    assert acc["sets"] == []


def test_no_verdict_exits_are_matched_on_command_tokens(leerie):
    f = leerie._acceptance_no_verdict_exits
    assert f("python3 -m pytest -q acc/test_a.py") == frozenset({2, 3, 4, 5})
    assert f("uv run /usr/bin/pytest x") == frozenset({2, 3, 4, 5})
    assert f("npx jest acc/a.test.js") == frozenset()
    assert f("echo pytestish") == frozenset()


def test_an_unrunnable_command_is_no_verdict(leerie, tmp_path):
    repo, head = _repo(tmp_path)
    (repo / ".leerie" / "config.toml").write_text(
        'test_scoped = "no-such-runner-xyz {test_files}"\n')
    st = _st(leerie, tmp_path, repo, head)
    (repo / "test_probe.py").write_text("def test_x():\n    pass\n")
    assert asyncio.run(leerie._run_acceptance_file(
        st, _caps(leerie, 1), str(repo), "test_probe.py",
        st.run_dir / "logs" / "p.log", "p")) is None


def test_runner_output_never_reaches_the_orchestrator_log(
        leerie, tmp_path, capsys):
    """Round-4 M3: at `stream` verbosity a set's failing output was echoed
    through `log()` into orchestrator.log."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head, verbosity="stream")
    staging = _staging(st, repo)
    asyncio.run(leerie._evaluate_acceptance_sets(
        st, _caps(leerie, 1), str(staging), _make_sets(leerie, st, 1), "t"))
    out = capsys.readouterr().out
    assert "assert add(2, 3) == 5" not in out
    assert "test_defect_1" not in out


@needs_landlock
@skip_without_landlock
def test_a_failed_install_in_the_writer_discards_the_set(
        leerie, tmp_path, monkeypatch, capsys):
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    _failing_recipe(st, fail=True)
    _writer_stub(leerie, monkeypatch, {1: {
        "acc/test_defect_sum.py": ("defect", DEFECT_TEST, ["sums"])}})
    acc = asyncio.run(leerie.phase_acceptance_write(
        st.data["task"], st, _caps(leerie, 1), MODELS, EFFORTS))
    assert acc["sets"] == []
    assert "dependency install failed" in capsys.readouterr().out


@pytest.mark.covers("cap:max_total_workers")
def test_writer_budget_exhaustion_propagates(leerie, tmp_path, monkeypatch):
    """`bump_workers` sits outside the writer's try: an exhausted budget
    stops the run instead of reading as an invalid set."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    _writer_stub(leerie, monkeypatch, {})
    caps = _caps(leerie, 2)
    caps["max_total_workers"] = 0
    with pytest.raises(leerie.WorkerBudgetExhausted, match="budget exhausted"):
        asyncio.run(leerie.phase_acceptance_write(
            st.data["task"], st, caps, MODELS, EFFORTS))


def test_write_or_skip_lets_budget_exhaustion_stop_the_run(
        leerie, tmp_path, monkeypatch):
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)

    async def budget(*a, **k):
        raise leerie.WorkerBudgetExhausted("worker budget exhausted (3)")

    async def other(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(leerie, "phase_acceptance_write", budget)
    with pytest.raises(leerie.WorkerBudgetExhausted):
        asyncio.run(leerie._acceptance_write_or_skip(
            "t", st, _caps(leerie, 1), MODELS, EFFORTS))
    monkeypatch.setattr(leerie, "phase_acceptance_write", other)
    assert asyncio.run(leerie._acceptance_write_or_skip(
        "t", st, _caps(leerie, 1), MODELS, EFFORTS)) == {
            "skipped": "error: OSError"}


@pytest.mark.covers("cap:max_total_workers")
def test_budget_exhaustion_cancels_the_other_writers(
        leerie, tmp_path, monkeypatch, model_time):
    """`_gather_or_cancel`, not `asyncio.gather`: once one writer stops the
    run, the others must not keep spending workers in the background."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    finished = []

    async def slow_claude_p(**kw):
        await asyncio.sleep(0.5)
        finished.append(kw["sid"])
        return {"files": []}
    monkeypatch.setattr(leerie, "claude_p", slow_claude_p)
    caps = _caps(leerie, 2)
    caps["max_parallel"] = 2
    caps["max_total_workers"] = 1

    async def drive():
        with pytest.raises(leerie.WorkerBudgetExhausted):
            await leerie.phase_acceptance_write(st.data["task"], st, caps,
                                                MODELS, EFFORTS)
        await asyncio.sleep(1.0)
    asyncio.run(drive())
    assert finished == []


def test_writers_respect_max_parallel(leerie, tmp_path, monkeypatch):
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    live, peak = [0], [0]

    async def fake_claude_p(**kw):
        live[0] += 1
        peak[0] = max(peak[0], live[0])
        await asyncio.sleep(0.05)
        live[0] -= 1
        return {"files": []}

    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    caps = _caps(leerie, 3)
    caps["max_parallel"] = 1
    asyncio.run(leerie.phase_acceptance_write(
        st.data["task"], st, caps, MODELS, EFFORTS))
    assert peak[0] == 1


def test_failures_section_is_names_only_and_hides_the_holdout(leerie, tmp_path):
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    sets = _make_sets(leerie, st, 5)
    results = [{"index": k, "passed": False,
                "failing_files": [f"acc/test_defect_{k}.py"],
                "failing_cases": {f"acc/test_defect_{k}.py": [
                    f"acc/test_defect_{k}.py :: {_ran(k)}"]}}
               for k in range(1, 6)]
    text = leerie._format_acceptance_failures_section(
        results, sets, {1, 2, 3}, 1, "add subtracts")
    assert f"  - {_ran(1)}" in text and f"  - {_ran(3)}" in text
    assert _ran(4) not in text and _ran(5) not in text
    assert "case from set" not in text              # never the declared list
    assert "assert add(2, 3) == 5" not in text      # never the test source
    assert "add subtracts" in text


def _script_axes(leerie, monkeypatch, fake) -> None:
    """Script the gate's own test-axis measurements. The delivery ratchet
    measures through `_measure_axes` too, and its verdict is not what these
    tests script: it stays real, or it would eat the scripted sequence."""
    real = leerie._measure_axes

    async def routed(tree, axes, st_, caps, **kw):
        if kw.get("log_prefix") == "delivery ratchet":
            return await real(tree, axes, st_, caps, **kw)
        return await fake(tree, axes, st_, caps, **kw)
    monkeypatch.setattr(leerie, "_measure_axes", routed)


def _run_gate(leerie, monkeypatch, st, fixer, measured=None,
              confirm_red=True):
    """`measured` scripts the test axis; a red post-repair axis is then
    confirmed (`confirm_red`) or not by a stubbed B* confirmation — its
    real behaviour is pinned in tests/test_acceptance_red_axis_confirm.py."""
    calls = []

    async def fake_claude_p(**kw):
        calls.append(kw)
        fixer(Path(kw["cwd"]))
        return {}

    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    if measured is not None:
        seq = list(measured)

        async def fake_axes(tree, axes, st_, caps, **kw):
            return {"tests": seq.pop(0)}
        _script_axes(leerie, monkeypatch, fake_axes)

        async def fake_confirm(*a, **kw):
            return (("turned the test axis red", {"new": ["t::x"]})
                    if confirm_red else ("", {"new": []}))
        monkeypatch.setattr(leerie, "_acceptance_confirm_red_axis",
                            fake_confirm)
    asyncio.run(leerie._run_acceptance_gate(
        st.run_dir, st, _caps(leerie, 5), MODELS, EFFORTS))
    return calls


def _commit_fix(staging: Path):
    (staging / "calc.py").write_text(FIXED)
    _git(staging, "commit", "-qam", "conformer: fix add")


def test_gate_repairs_at_high_effort_and_records_a_clean_final(
        leerie, tmp_path, monkeypatch):
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head, working_branch="main")
    _staging(st, repo)
    st.data["acceptance"] = {"sets": _make_sets(leerie, st, 5)}
    calls = _run_gate(leerie, monkeypatch, st, _commit_fix)
    assert len(calls) == 1                      # fixed in round 1
    assert calls[0]["effort"] == "high" == leerie.EFFORT_ACCEPTANCE_REPAIR
    assert calls[0]["schema_key"] == "conformer"
    up = calls[0]["user_prompt"]
    assert f"  - {_ran(1)}" in up and _ran(5) not in up
    assert "case from set" not in up                # never the declared list
    gate = st.data["acceptance"]["gate"]
    assert all(r["passed"] for r in gate["final"]) and "residual" not in gate
    # The commit `final` describes: the repaired HEAD, not the start — what
    # the delivery re-drive compares before reusing the verdict.
    staging = leerie._staging_path(st.run_dir)
    assert gate["final_sha"] == _git(staging, "rev-parse", "HEAD")
    assert gate["final_sha"] != gate["initial_sha"]


@needs_landlock
@skip_without_landlock
def test_unfixed_tree_ships_with_a_residual_after_two_rounds(
        leerie, tmp_path, monkeypatch):
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head, working_branch="main")
    _staging(st, repo)
    st.data["acceptance"] = {"sets": _make_sets(leerie, st, 5)}
    calls = _run_gate(leerie, monkeypatch, st, lambda _p: None)
    assert len(calls) == 2                      # at most two rounds
    res = st.data["acceptance"]["gate"]["residual"]
    assert res["failing_sets"] == 5 and _ran(1) in res["cases"]
    assert not any("case from set" in c for c in res["cases"])


def test_repair_that_turns_the_test_axis_red_is_rolled_back(
        leerie, tmp_path, monkeypatch):
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head, working_branch="main")
    staging = _staging(st, repo)
    st.data["acceptance"] = {"sets": _make_sets(leerie, st, 5)}
    before = _git(staging, "rev-parse", "HEAD")
    _run_gate(leerie, monkeypatch, st, _commit_fix,
              measured=[{"passed": True, "measured": True},
                        {"passed": False, "measured": True}])
    gate = st.data["acceptance"]["gate"]
    assert gate["rolled_back"] is True
    assert _git(staging, "rev-parse", "HEAD") == before
    assert gate["residual"]["failing_sets"] == 5


def test_an_unconfirmed_red_test_axis_keeps_the_repair(
        leerie, tmp_path, monkeypatch):
    """The gate-wide rule resets only a confirmed regression: one red run
    with no failure confirmed new under B* (a flake) keeps the repair's
    fixes (DESIGN §8)."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head, working_branch="main")
    staging = _staging(st, repo)
    st.data["acceptance"] = {"sets": _make_sets(leerie, st, 5)}
    before = _git(staging, "rev-parse", "HEAD")
    _run_gate(leerie, monkeypatch, st, _commit_fix,
              measured=[{"passed": True, "measured": True},
                        {"passed": False, "measured": True}],
              confirm_red=False)
    gate = st.data["acceptance"]["gate"]
    assert "rolled_back" not in gate
    assert gate["post_tests_confirm"] == {"new": []}
    assert _git(staging, "rev-parse", "HEAD") != before
    assert (staging / "calc.py").read_text() == FIXED


def test_a_confirmation_that_raises_is_no_verdict_and_keeps_the_repair(
        leerie, tmp_path, monkeypatch):
    """A red-axis confirm that raises is no verdict, as on every other path
    (DESIGN §8, §9): the repair's commit stays and the error is recorded.
    It used to be read as red, resetting the repair; no recorded run ever
    took that path (S9-R9 step B, M7: 0 of the records)."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head, working_branch="main")
    staging = _staging(st, repo)
    st.data["acceptance"] = {"sets": _make_sets(leerie, st, 5)}
    before = _git(staging, "rev-parse", "HEAD")

    async def boom(*a, **kw):
        raise RuntimeError("no base worktree")
    seq = [{"passed": True, "measured": True},
           {"passed": False, "measured": True}]

    async def fake_axes(tree, axes, st_, caps, **kw):
        return {"tests": seq.pop(0)}

    async def fake_claude_p(**kw):
        _commit_fix(Path(kw["cwd"]))
        return {}
    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    _script_axes(leerie, monkeypatch, fake_axes)
    monkeypatch.setattr(leerie, "_acceptance_confirm_red_axis", boom)
    asyncio.run(leerie._run_acceptance_gate(
        st.run_dir, st, _caps(leerie, 5), MODELS, EFFORTS))
    gate = st.data["acceptance"]["gate"]
    assert "rolled_back" not in gate and "rollback_reason" not in gate
    assert gate["post_tests_confirm"]["error"].startswith("RuntimeError")
    assert gate["post_tests_confirm"]["no_verdict"] is True
    assert _git(staging, "rev-parse", "HEAD") != before
    assert (staging / "calc.py").read_text() == FIXED


@needs_landlock
@skip_without_landlock
def test_resume_mid_repair_still_rolls_back_a_red_repair(
        leerie, tmp_path, monkeypatch):
    """Round-2 M2: the pre-repair verdict is persisted, so a resume after a
    red repair round still rolls back, and spent rounds count against the
    cap."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head, working_branch="main")
    staging = _staging(st, repo)
    before = _git(staging, "rev-parse", "HEAD")
    sets = _make_sets(leerie, st, 5)
    # State as an interrupted round 1 left it: baseline green, one round
    # spent, its (bad) commit on staging, no final verdict.
    (staging / "calc.py").write_text("def add(a, b):\n    raise SystemExit(3)\n")
    _git(staging, "commit", "-qam", "conformer: r1")
    st.data["acceptance"] = {"sets": sets, "gate": {
        "before_sha": before, "pre_tests_passed": True,
        "rounds": [{"round": 1, "results": []}]}}
    calls = _run_gate(leerie, monkeypatch, st, lambda _p: None,
                      measured=[{"passed": False, "measured": True}])
    gate = st.data["acceptance"]["gate"]
    assert len(calls) == 1                      # only round 2 left
    assert gate["rolled_back"] is True
    assert _git(staging, "rev-parse", "HEAD") == before


@pytest.mark.covers("cap:acceptance_repair_rounds")
@needs_landlock
@skip_without_landlock
def test_repair_rounds_follow_the_cap(leerie, tmp_path, monkeypatch):
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head, working_branch="main")
    _staging(st, repo)
    st.data["acceptance"] = {"sets": _make_sets(leerie, st, 5)}
    calls = []

    async def fake_claude_p(**kw):
        calls.append(kw)
        return {}
    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    caps = _caps(leerie, 5)
    caps["acceptance_repair_rounds"] = 1
    asyncio.run(leerie._run_acceptance_gate(st.run_dir, st, caps, MODELS,
                                            EFFORTS))
    assert len(calls) == 1
    assert "round 1 of 1" in calls[0]["user_prompt"]


@needs_landlock
@skip_without_landlock
def test_pre_repair_state_is_persisted_before_the_first_round(
        leerie, tmp_path, monkeypatch):
    """A resume reads before_sha and pre_tests_passed from disk, so both
    must be saved before any repair can commit. before_sha is checked as
    the pre-repair test run starts — before anything else saves state."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head, working_branch="main")
    staging = _staging(st, repo)
    before = _git(staging, "rev-parse", "HEAD")
    st.data["acceptance"] = {"sets": _make_sets(leerie, st, 5)}
    on_disk = []

    def _disk_gate():
        return (json.loads((st.run_dir / "state.json").read_text())
                ["acceptance"].get("gate") or {})

    def fixer(p):
        on_disk.append(_disk_gate())
        _commit_fix(p)
    seq = [{"passed": True, "measured": True},
           {"passed": True, "measured": True}]
    at_pre = []

    async def fake_axes(tree, axes, st_, caps, **kw):
        if not at_pre:
            at_pre.append(_disk_gate())
        return {"tests": seq.pop(0)}

    async def fake_claude_p(**kw):
        fixer(Path(kw["cwd"]))
        return {}
    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    _script_axes(leerie, monkeypatch, fake_axes)
    asyncio.run(leerie._run_acceptance_gate(
        st.run_dir, st, _caps(leerie, 5), MODELS, EFFORTS))
    assert at_pre[0].get("before_sha") == before
    assert on_disk[0]["before_sha"] == before
    assert on_disk[0]["pre_tests_passed"] is True


def test_evaluation_installs_deps_before_running(leerie, tmp_path, monkeypatch):
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head, working_branch="main")
    staging = _staging(st, repo)
    st.data["acceptance"] = {"sets": _make_sets(leerie, st, 1)}
    events = []
    real_run_file = leerie._run_acceptance_file

    async def fake_deps(tree, *a, **k):
        events.append(("deps", tree))
        return True

    async def spy_run_file(st_, caps, tree, *a, **k):
        events.append(("run", tree))
        return await real_run_file(st_, caps, tree, *a, **k)
    monkeypatch.setattr(leerie, "_ensure_worktree_deps", fake_deps)
    monkeypatch.setattr(leerie, "_run_acceptance_file", spy_run_file)
    _run_gate(leerie, monkeypatch, st, _commit_fix)
    # Deps are installed in the evaluation worktree before its first
    # held-out file runs there — never in staging. The evaluation worktree
    # is the run's measurement pool's first tree.
    eval_wt = str(leerie._helper_worktree_path(st, "measure-1"))
    assert events[0] == ("deps", eval_wt)
    assert events[1] == ("run", eval_wt)


@needs_landlock
@skip_without_landlock
def test_budget_exhaustion_mid_repair_still_rolls_back(leerie, tmp_path,
                                                      monkeypatch):
    """Round 1 commits a repair that turns the test axis red; round 2's
    `bump_workers` exhausts the budget, which stops the run (DESIGN §13 *An
    exhausted budget stops the run*). Round 1's rollback check has run by
    then: the repair fixes no failing case either, so the per-round rule
    resets it before round 2 counts its worker, and the stop leaves no
    unchecked commit on staging."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head, working_branch="main")
    staging = _staging(st, repo)
    before = _git(staging, "rev-parse", "HEAD")
    st.data["acceptance"] = {"sets": _make_sets(leerie, st, 5)}
    calls = []

    async def fake_claude_p(**kw):
        calls.append(kw)
        (Path(kw["cwd"]) / "calc.py").write_text(
            "def add(a, b):\n    return a * b\n")
        _git(kw["cwd"], "commit", "-qam", "conformer: r1")
        return {}
    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    seq = [{"passed": True, "measured": True},
           {"passed": False, "measured": True}]

    async def fake_axes(tree, axes, st_, caps, **kw):
        return {"tests": seq.pop(0)}
    _script_axes(leerie, monkeypatch, fake_axes)
    caps = _caps(leerie, 5)
    caps["max_total_workers"] = 1
    with pytest.raises(leerie.WorkerBudgetExhausted,
                       match=r"^worker budget exhausted \(1\)\. State saved"):
        asyncio.run(leerie._run_acceptance_gate(st.run_dir, st, caps, MODELS,
                                                EFFORTS))
    gate = st.data["acceptance"]["gate"]
    assert len(calls) == 1
    assert [r["round"] for r in gate["rounds"]] == [1]
    assert gate["rounds"][0]["rollback_reason"] == "fixed no failing case"
    assert gate["rounds"][0]["rolled_back"] is True
    assert _git(staging, "rev-parse", "HEAD") == before


@needs_landlock
@skip_without_landlock
def test_no_hidden_sets_means_no_claim_of_hidden_tests(leerie, tmp_path,
                                                      monkeypatch, capsys):
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head, working_branch="main")
    _staging(st, repo)
    st.data["acceptance"] = {"sets": _make_sets(leerie, st, 3)}
    calls = _run_gate(leerie, monkeypatch, st, _commit_fix)
    up = calls[0]["user_prompt"]
    assert "not shown" not in up
    assert f"  - {_ran(3)}" in up                   # every set is shown
    assert "none is held back" in capsys.readouterr().out
    sets = [{"index": k, "cases": {f"acc/test_defect_{k}.py": [f"c{k}"]}}
            for k in range(1, 6)]
    res = [{"index": k, "passed": False,
            "failing_files": [f"acc/test_defect_{k}.py"],
            "failing_cases": {f"acc/test_defect_{k}.py": [
                f"acc/test_defect_{k}.py :: c{k}"]}} for k in range(1, 6)]
    held = leerie._format_acceptance_failures_section(
        res, sets, {1, 2, 3}, 1, "x", held_back=True)
    assert "further tests you are not shown" in held


def test_a_section_with_only_hidden_failures_promises_no_names(leerie):
    """Only held-back sets fail: the round is told every failing test is
    one it is not shown, never that names follow an empty list."""
    sets = [{"index": k, "cases": {f"acc/test_defect_{k}.py": [f"c{k}"]}}
            for k in range(1, 6)]
    res = [{"index": k, "passed": k <= 3,
            "failing_files": [] if k <= 3 else [f"acc/test_defect_{k}.py"]}
           for k in range(1, 6)]
    text = leerie._format_acceptance_failures_section(
        res, sets, {1, 2, 3}, 1, "the contract", held_back=True)
    assert "named below" not in text
    assert "Every failing test is one you are not shown" in text
    assert "c4" not in text and "c5" not in text
    assert text.rstrip().endswith("DEFECT CONTRACT: the contract")


def test_a_shown_set_naming_no_cases_is_not_called_hidden(leerie):
    """A shown set failing on a file whose runner named no failing case has
    nothing to name, but nothing is hidden either (#283 review) — and its
    declared cases are not named in their place."""
    sets = [{"index": k, "cases": {f"acc/test_defect_{k}.py": ["declared"]}}
            for k in range(1, 4)]
    res = [{"index": 1, "passed": False,
            "failing_files": ["acc/test_defect_1.py"]},
           {"index": 2, "passed": True, "failing_files": []},
           {"index": 3, "passed": True, "failing_files": []}]
    text = leerie._format_acceptance_failures_section(
        res, sets, {1, 2, 3}, 1, "c", held_back=False)
    assert "not shown" not in text and "named below" not in text
    assert "runner named none of the failing cases" in text
    assert "declared" not in text


def test_an_unmeasured_shown_set_is_not_a_failure_without_names(leerie):
    """A shown set with no verdict on HEAD (`passed: False, unmeasured`) is
    not a failing shown set: with only held-back sets failing, the section
    still says every failing test is unseen (#284 review)."""
    sets = [{"index": k, "cases": {f"acc/test_defect_{k}.py": [f"c{k}"]}}
            for k in range(1, 5)]
    res = [{"index": 1, "passed": False, "unmeasured": True,
            "failing_files": []},
           {"index": 2, "passed": True, "failing_files": []},
           {"index": 3, "passed": False,
            "failing_files": ["acc/test_defect_3.py"]},
           {"index": 4, "passed": False,
            "failing_files": ["acc/test_defect_4.py"]}]
    text = leerie._format_acceptance_failures_section(
        res, sets, {1, 2}, 1, "c", held_back=True)
    assert "Every failing test is one you are not shown" in text
    assert "runner named none" not in text


def test_mixed_named_and_unnamed_failures_say_the_list_is_partial(leerie):
    sets = [{"index": 1, "cases": {"acc/test_a.py": ["c1", "c2"],
                                   "acc/test_u.py": ["u1"]}}]
    res = [{"index": 1, "passed": False,
            "failing_files": ["acc/test_a.py", "acc/test_u.py"],
            "failing_cases": {"acc/test_a.py": ["acc/test_a.py :: c1"]}}]
    text = leerie._format_acceptance_failures_section(
        res, sets, {1}, 1, "c", held_back=False)
    assert "  - c1" in text
    assert "c2" not in text and "u1" not in text     # passed / not named
    assert "runner named no failing case of other failing tests" in text
    # Only import-mode names: the note still follows them, never precedes.
    imp = [{"index": 1, "modes": {"acc/test_a.py": "import"},
            "cases": sets[0]["cases"]}]
    imp_text = leerie._format_acceptance_failures_section(
        res, imp, {1}, 1, "c", held_back=False)
    assert imp_text.index("  - c1") < imp_text.index(
        "runner named no failing case of other failing tests")
    only_named = leerie._format_acceptance_failures_section(
        [dict(res[0], failing_files=["acc/test_a.py"])], sets, {1}, 1, "c",
        held_back=False)
    assert "runner named no" not in only_named


def test_shown_indices_hold_back_the_two_highest_from_four(leerie):
    def sets(*ix):
        return [{"index": i} for i in ix]
    assert leerie._acceptance_shown_indices(sets(1, 2, 3)) == {1, 2, 3}
    assert leerie._acceptance_shown_indices(sets(4, 1, 3, 2)) == {1, 2}
    assert leerie._acceptance_shown_indices(sets(1, 2, 3, 5, 7)) == {1, 2, 3}


def test_residual_counts_only_measured_sets(leerie, tmp_path, monkeypatch):
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head, working_branch="main")
    staging = _staging(st, repo)
    sets = _make_sets(leerie, st, 5)
    # Set 5 cannot run: the run's own tree already holds its file.
    (staging / "acc").mkdir()
    (staging / "acc" / "test_defect_5.py").write_text("# the run's own\n")
    _git(staging, "add", "-A")
    _git(staging, "commit", "-qm", "run's own test")
    st.data["acceptance"] = {"sets": sets}
    _run_gate(leerie, monkeypatch, st, lambda _p: None)
    res = st.data["acceptance"]["gate"]["residual"]
    assert (res["failing_sets"], res["total_sets"]) == (4, 4)


async def _no_sleep(*a, **k):
    return None


class _Killed(BaseException):
    """A process kill, as the gate sees it: not an `Exception`, so nothing
    the gate catches on purpose can absorb it."""


def _passing(n):
    return [{"index": k, "passed": True, "unmeasured": False,
             "failing_files": []} for k in range(1, n + 1)]


def _no_cases(results):
    """A measured verdict without the runner's per-case IDs, messages and
    the basis of each failing file's verdict, its passing cases and the
    commit it ran on (which only the evaluation knows), for comparing with
    `_failing`/`_passing`."""
    return [{k: v for k, v in r.items()
             if k not in ("failing_cases", "failing_case_evidence",
                          "failing_basis", "failing_run_messages",
                          "passing_cases", "sha")}
            for r in results]


def _failing(n):
    return [{"index": k, "passed": False, "unmeasured": False,
             "failing_files": [f"acc/test_defect_{k}.py"]}
            for k in range(1, n + 1)]


@pytest.mark.parametrize("with_initial", [True, False])
def test_resume_after_a_passing_but_red_round_still_rolls_back(
        leerie, tmp_path, monkeypatch, with_initial):
    """Round-3 H1: round 1 made the sets pass but turned the test axis red,
    then the process died before the rollback check. Re-measured on resume,
    `initial` read the repaired tree as passing and skipped the check. Now
    `initial` is persisted, and a recorded before_sha alone resumes the
    repair (the `with_initial=False` case)."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head, working_branch="main")
    staging = _staging(st, repo)
    before = _git(staging, "rev-parse", "HEAD")
    _commit_fix(staging)
    gate = {"before_sha": before, "pre_tests_passed": True,
            "rounds": [{"round": 1, "results": _passing(5)}]}
    if with_initial:
        gate["initial"] = _failing(5)
    st.data["acceptance"] = {"sets": _make_sets(leerie, st, 5), "gate": gate}
    calls = _run_gate(leerie, monkeypatch, st, lambda _p: None,
                      measured=[{"passed": False, "measured": True}])
    gate = st.data["acceptance"]["gate"]
    assert calls == []                  # the round already passed
    assert gate["rolled_back"] is True
    assert _git(staging, "rev-parse", "HEAD") == before
    if with_initial:
        # What ships is the pre-repair tree, so its persisted verdict — not
        # one re-measured on the repaired tree — is the record.
        assert _no_cases(gate["final"]) == _failing(5)
        assert gate["residual"]["failing_sets"] == 5


def test_the_pre_repair_verdict_is_on_disk_before_round_one(
        leerie, tmp_path, monkeypatch):
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head, working_branch="main")
    _staging(st, repo)
    st.data["acceptance"] = {"sets": _make_sets(leerie, st, 5)}

    async def dies(**kw):
        raise _Killed("killed during round 1")

    async def axes(tree, axes_, st_, caps, **kw):
        return {"tests": {"passed": True, "measured": True}}
    monkeypatch.setattr(leerie, "claude_p", dies)
    _script_axes(leerie, monkeypatch, axes)
    monkeypatch.setattr(leerie.State, "bump_workers", lambda self, caps: None)
    with pytest.raises(_Killed):
        asyncio.run(leerie._run_acceptance_gate(
            st.run_dir, st, _caps(leerie, 5), MODELS, EFFORTS))
    disk = json.loads((st.run_dir / "state.json").read_text())
    assert _no_cases(disk["acceptance"]["gate"]["initial"]) == _failing(5)


def test_resume_after_a_passing_round_runs_no_further_round(
        leerie, tmp_path, monkeypatch):
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head, working_branch="main")
    staging = _staging(st, repo)
    before = _git(staging, "rev-parse", "HEAD")
    _commit_fix(staging)
    st.data["acceptance"] = {"sets": _make_sets(leerie, st, 5), "gate": {
        "before_sha": before, "pre_tests_passed": True,
        "initial": _failing(5),
        "rounds": [{"round": 1, "results": _passing(5)}]}}
    calls = _run_gate(leerie, monkeypatch, st, lambda _p: None,
                      measured=[{"passed": True, "measured": True}])
    gate = st.data["acceptance"]["gate"]
    assert calls == [] and "rolled_back" not in gate
    assert "residual" not in gate


def test_every_round_is_on_disk_before_the_rollback_check(
        leerie, tmp_path, monkeypatch):
    """A crash between the last round and the rollback check must not lose
    the round, or a resume would run it again past the cap."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head, working_branch="main")
    _staging(st, repo)
    st.data["acceptance"] = {"sets": _make_sets(leerie, st, 5)}
    seq = [{"passed": True, "measured": True}]

    async def axes(tree, axes_, st_, caps, **kw):
        if seq:
            return {"tests": seq.pop(0)}
        raise _Killed("killed before the post-repair measurement")

    async def fixer_claude_p(**kw):
        _commit_fix(Path(kw["cwd"]))
        return {}
    _script_axes(leerie, monkeypatch, axes)
    monkeypatch.setattr(leerie, "claude_p", fixer_claude_p)
    with pytest.raises(_Killed):
        asyncio.run(leerie._run_acceptance_gate(
            st.run_dir, st, _caps(leerie, 5), MODELS, EFFORTS))
    disk = json.loads((st.run_dir / "state.json").read_text())
    assert [r["round"] for r in disk["acceptance"]["gate"]["rounds"]] == [1]
    assert _no_cases(disk["acceptance"]["gate"]["initial"]) == _failing(5)


def test_resume_after_the_rollback_decision_finishes_the_reset(
        leerie, tmp_path, monkeypatch):
    """Round-4 L1: the decision is saved before the reset, so a crash
    between them resumes into the reset — never a pass recorded for the
    reset tree."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head, working_branch="main")
    staging = _staging(st, repo)
    before = _git(staging, "rev-parse", "HEAD")
    _commit_fix(staging)
    st.data["acceptance"] = {"sets": _make_sets(leerie, st, 5), "gate": {
        "before_sha": before, "pre_tests_passed": True,
        "initial": _failing(5), "rolled_back": True,
        "rollback_reason": "broke the existing test suite",
        "rollback_causes": ["broke_existing_test"],
        "rounds": [{"round": 1, "results": _passing(5)}]}}
    calls = _run_gate(leerie, monkeypatch, st, lambda _p: None,
                      measured=[])
    gate = st.data["acceptance"]["gate"]
    assert calls == []
    assert _git(staging, "rev-parse", "HEAD") == before
    assert _no_cases(gate["final"]) == _failing(5) and gate["residual"]["failing_sets"] == 5


def test_a_recorded_rollback_runs_no_further_round(leerie, tmp_path,
                                                   monkeypatch):
    """Rollback decided after an errored round with rounds still under the
    cap: a resume must finish the reset, not repair the reset tree again."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head, working_branch="main")
    staging = _staging(st, repo)
    before = _git(staging, "rev-parse", "HEAD")
    _commit_fix(staging)
    st.data["acceptance"] = {"sets": _make_sets(leerie, st, 5), "gate": {
        "before_sha": before, "pre_tests_passed": True,
        "initial": _failing(5), "rolled_back": True,
        "rollback_reason": "broke the existing test suite",
        "rollback_causes": ["broke_existing_test"],
        "rounds": [{"round": 1, "results": _failing(5)},
                   {"round": 2, "error": "budget"}]}}
    calls = []

    async def fake_claude_p(**kw):
        calls.append(kw)
        return {}
    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    caps = _caps(leerie, 5)
    caps["acceptance_repair_rounds"] = 3
    asyncio.run(leerie._run_acceptance_gate(st.run_dir, st, caps, MODELS,
                                            EFFORTS))
    assert calls == []
    assert _git(staging, "rev-parse", "HEAD") == before


def test_the_rollback_decision_is_on_disk_before_the_reset(
        leerie, tmp_path, monkeypatch):
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head, working_branch="main")
    _staging(st, repo)
    st.data["acceptance"] = {"sets": _make_sets(leerie, st, 5)}
    real_run = subprocess.run
    at_reset = []

    def spy(argv, *a, **k):
        if "reset" in argv and "--hard" in argv:
            at_reset.append(json.loads(
                (st.run_dir / "state.json").read_text())
                ["acceptance"]["gate"].get("rolled_back"))
        return real_run(argv, *a, **k)
    monkeypatch.setattr(leerie.subprocess, "run", spy)
    _run_gate(leerie, monkeypatch, st, _commit_fix,
              measured=[{"passed": True, "measured": True},
                        {"passed": False, "measured": True}])
    assert at_reset == [True]


def test_an_errored_round_is_saved_and_the_round_before_still_counts(
        leerie, tmp_path, monkeypatch):
    """Round-4: an errored round is on disk before the rollback check, and a
    resume after it reads the last round WITH results, not `initial`."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head, working_branch="main")
    _staging(st, repo)
    st.data["acceptance"] = {"sets": _make_sets(leerie, st, 5)}
    seq = [{"passed": True, "measured": True}]

    async def axes(tree, axes_, st_, caps, **kw):
        if seq:
            return {"tests": seq.pop(0)}
        raise _Killed("killed before the post-repair measurement")

    async def fails(**kw):
        # Commits, then errors: the rollback check then measures, and the
        # process dies there.
        _commit_fix(Path(kw["cwd"]))
        raise leerie.WorkerError("conformer crashed")
    _script_axes(leerie, monkeypatch, axes)
    monkeypatch.setattr(leerie, "claude_p", fails)
    caps = _caps(leerie, 5)
    caps["acceptance_repair_rounds"] = 1
    with pytest.raises(_Killed):
        asyncio.run(leerie._run_acceptance_gate(st.run_dir, st, caps, MODELS,
                                                EFFORTS))
    disk = json.loads((st.run_dir / "state.json").read_text())
    assert "error" in disk["acceptance"]["gate"]["rounds"][0]
    # Resume shape: round 1 with results, round 2 errored.
    round1 = _failing(5)
    round1[0] = dict(round1[0], passed=True, failing_files=[])
    st.data["acceptance"]["gate"] = {
        "before_sha": _git(leerie._staging_path(st.run_dir),
                           "rev-parse", "HEAD"),
        "pre_tests_passed": False, "initial": _failing(5),
        "rounds": [{"round": 1, "results": round1},
                   {"round": 2, "error": "x"}]}
    _run_gate(leerie, monkeypatch, st, lambda _p: None)
    assert st.data["acceptance"]["gate"]["residual"]["failing_sets"] == 4


def test_a_round_that_commits_then_errors_is_measured_again(
        leerie, tmp_path, monkeypatch):
    """Round-5 M1: the conformer committed a correct fix and then failed
    (a schema miss); the gate kept the stale failing verdict and handed a
    false residual to the next run."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head, working_branch="main")
    _staging(st, repo)
    st.data["acceptance"] = {"sets": _make_sets(leerie, st, 5)}

    async def commits_then_fails(**kw):
        _commit_fix(Path(kw["cwd"]))
        raise leerie.WorkerError("schema-valid output twice: no")
    monkeypatch.setattr(leerie, "claude_p", commits_then_fails)

    async def axes(tree, axes_, st_, caps, **kw):
        return {"tests": {"passed": True, "measured": True}}
    _script_axes(leerie, monkeypatch, axes)
    asyncio.run(leerie._run_acceptance_gate(
        st.run_dir, st, _caps(leerie, 5), MODELS, EFFORTS))
    gate = st.data["acceptance"]["gate"]
    assert gate["rounds"][0]["error"] and gate["rounds"][0]["results"]
    assert all(r["passed"] for r in gate["final"])
    assert "residual" not in gate


def test_a_red_repair_rolls_back_even_when_evaluation_breaks(
        leerie, tmp_path, monkeypatch):
    """Round-5 M2: an exception while placing a set after a red repair
    escaped the gate before the rollback check, and the red repair
    shipped."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head, working_branch="main")
    staging = _staging(st, repo)
    before = _git(staging, "rev-parse", "HEAD")
    st.data["acceptance"] = {"sets": _make_sets(leerie, st, 5)}
    real = leerie.shutil.copy2
    repaired = []

    def full(src, dst, *a, **k):
        if repaired:
            raise OSError(28, "No space left on device")
        return real(src, dst, *a, **k)
    monkeypatch.setattr(leerie.shutil, "copy2", full)

    def fixer(p):
        _commit_fix(p)
        repaired.append(1)
    _run_gate(leerie, monkeypatch, st, fixer,
              measured=[{"passed": True, "measured": True},
                        {"passed": False, "measured": True}])
    gate = st.data["acceptance"]["gate"]
    assert gate["rolled_back"] is True
    assert _git(staging, "rev-parse", "HEAD") == before


@needs_landlock
@skip_without_landlock
def test_a_red_repair_rolls_back_when_evaluation_cannot_be_set_up(
        leerie, tmp_path, monkeypatch):
    """Round-6 M2: an exception setting up the evaluation worktree after a
    repair commit escaped the gate before the rollback check."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head, working_branch="main")
    staging = _staging(st, repo)
    before = _git(staging, "rev-parse", "HEAD")
    st.data["acceptance"] = {"sets": _make_sets(leerie, st, 5)}
    real = leerie.subprocess.run
    repaired = []

    def eagain(argv, *a, **k):
        if repaired and "worktree" in argv and "add" in argv:
            raise BlockingIOError(11, "Resource temporarily unavailable")
        return real(argv, *a, **k)
    monkeypatch.setattr(leerie.subprocess, "run", eagain)

    def fixer(p):
        _commit_fix(p)
        repaired.append(1)
    _run_gate(leerie, monkeypatch, st, fixer,
              measured=[{"passed": True, "measured": True},
                        {"passed": False, "measured": True}])
    gate = st.data["acceptance"]["gate"]
    assert gate["rolled_back"] is True
    assert _git(staging, "rev-parse", "HEAD") == before


@needs_landlock
@skip_without_landlock
def test_an_unmeasurable_final_keeps_the_last_measured_residual(
        leerie, tmp_path, monkeypatch):
    """A final tree that cannot be measured at all (here: no repair commit,
    and the round's evaluation fails) must not erase the failing verdict
    the next run's planner needs."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head, working_branch="main")
    _staging(st, repo)
    st.data["acceptance"] = {"sets": _make_sets(leerie, st, 5)}
    real = leerie._evaluate_acceptance_sets_inner
    calls = []

    async def second_unmeasured(st_, caps, tree, sets, label, **kw):
        calls.append(label)
        if len(calls) == 1:
            return await real(st_, caps, tree, sets, label, **kw)
        return [{"index": s_["index"], "passed": False, "unmeasured": True,
                 "failing_files": []} for s_ in sets]
    monkeypatch.setattr(leerie, "_evaluate_acceptance_sets_inner",
                        second_unmeasured)
    _run_gate(leerie, monkeypatch, st, lambda _p: None)
    res = st.data["acceptance"]["gate"]["residual"]
    assert res["failing_sets"] == 5 and res["unmeasured_final"] is True


@needs_landlock
@skip_without_landlock
def test_two_unreadable_heads_still_count_as_moved(leerie, tmp_path,
                                                   monkeypatch):
    """The verdict's commit and the HEAD after an errored round both
    unreadable: "" == "" must not read as "unchanged", so the tree is
    measured again."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head, working_branch="main")
    _staging(st, repo)
    st.data["acceptance"] = {"sets": _make_sets(leerie, st, 5)}
    real = leerie._branch_head_sha
    n = []

    async def flaky(wt):
        n.append(1)
        # 1: the initial verdict's sha, 3: HEAD after the errored round —
        # both unreadable; 2 (before_sha) and later reads are real.
        return "" if len(n) in (1, 3) else await real(wt)
    monkeypatch.setattr(leerie, "_branch_head_sha", flaky)

    async def fails(**kw):
        raise leerie.WorkerError("schema miss")
    monkeypatch.setattr(leerie, "claude_p", fails)

    async def axes(tree, axes_, st_, caps, **kw):
        return {"tests": {"passed": True, "measured": True}}
    _script_axes(leerie, monkeypatch, axes)
    asyncio.run(leerie._run_acceptance_gate(
        st.run_dir, st, _caps(leerie, 5), MODELS, EFFORTS))
    assert st.data["acceptance"]["gate"]["rounds"][0].get("results")


def test_a_resumed_round_after_a_lost_commit_is_measured_again(
        leerie, tmp_path, monkeypatch):
    """Post-merge review M: round 1 committed, the process died before the
    round was saved, and the resumed round 1 failed without committing.
    HEAD at the resumed round's start already held the lost commit, so a
    "did this round move HEAD" check saw nothing and kept the stale
    verdict — a false residual for a correct fix. The comparison is now
    against the commit the verdict was measured on."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head, working_branch="main")
    staging = _staging(st, repo)
    st.data["acceptance"] = {"sets": _make_sets(leerie, st, 5)}

    async def axes(tree, axes_, st_, caps, **kw):
        return {"tests": {"passed": True, "measured": True}}
    _script_axes(leerie, monkeypatch, axes)

    async def commits_then_dies(**kw):
        _commit_fix(Path(kw["cwd"]))
        raise _Killed("interrupted mid-round")
    monkeypatch.setattr(leerie, "claude_p", commits_then_dies)
    with pytest.raises(_Killed):
        asyncio.run(leerie._run_acceptance_gate(
            st.run_dir, st, _caps(leerie, 5), MODELS, EFFORTS))
    # Resume: state as saved on disk, the lost commit still on staging.
    st.data = json.loads((st.run_dir / "state.json").read_text())
    assert st.data["acceptance"]["gate"]["rounds"] == []

    async def fails(**kw):
        raise leerie.WorkerError("worker timed out")
    monkeypatch.setattr(leerie, "claude_p", fails)
    asyncio.run(leerie._run_acceptance_gate(
        st.run_dir, st, _caps(leerie, 5), MODELS, EFFORTS))
    gate = st.data["acceptance"]["gate"]
    assert _git(staging, "log", "-1", "--format=%s") == "conformer: fix add"
    assert gate["rounds"][0]["results"] and all(
        r["passed"] for r in gate["final"])
    assert "residual" not in gate


def test_branch_head_sha_never_raises(leerie, tmp_path, monkeypatch):
    async def eagain(*a, **k):
        raise BlockingIOError(11, "Resource temporarily unavailable")
    monkeypatch.setattr(leerie, "_run_proc", eagain)
    assert asyncio.run(leerie._branch_head_sha(str(tmp_path))) == ""


@needs_landlock
@skip_without_landlock
def test_a_fork_failure_reading_head_after_a_repair_still_rolls_back(
        leerie, tmp_path, monkeypatch):
    """Round-7 M3: reading HEAD after a red repair raised EAGAIN out of the
    gate, past the rollback check."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head, working_branch="main")
    staging = _staging(st, repo)
    before = _git(staging, "rev-parse", "HEAD")
    st.data["acceptance"] = {"sets": _make_sets(leerie, st, 5)}
    real = leerie._run_proc
    repaired, failed = [], []

    async def eagain_once(argv, *a, **k):
        # Wherever the subcommand sits: leerie names the tree's
        # repository before it (`_tree_git_args`).
        if (repaired and not failed and argv[:1] == ["git"]
                and "rev-parse" in argv):
            failed.append(1)
            raise BlockingIOError(11, "Resource temporarily unavailable")
        return await real(argv, *a, **k)
    monkeypatch.setattr(leerie, "_run_proc", eagain_once)

    async def commits_then_fails(**kw):
        (Path(kw["cwd"]) / "calc.py").write_text(
            "def add(a, b):\n    return 99\n")
        _git(kw["cwd"], "commit", "-qam", "conformer: bad")
        repaired.append(1)
        raise leerie.WorkerError("schema miss")
    monkeypatch.setattr(leerie, "claude_p", commits_then_fails)
    seq = [{"passed": True, "measured": True},
           {"passed": False, "measured": True}]

    async def axes(tree, axes_, st_, caps, **kw):
        return {"tests": seq.pop(0)}
    _script_axes(leerie, monkeypatch, axes)
    asyncio.run(leerie._run_acceptance_gate(
        st.run_dir, st, _caps(leerie, 5), MODELS, EFFORTS))
    assert failed == [1]
    gate = st.data["acceptance"]["gate"]
    # The bad commit fixed no failing case: reset by the per-round rule,
    # through the errored-round path.
    assert gate["rounds"][0]["rollback_reason"] == "fixed no failing case"
    assert gate["rounds"][0]["rolled_back"] is True
    assert _git(staging, "rev-parse", "HEAD") == before


@needs_landlock
@skip_without_landlock
def test_a_failure_spawning_a_later_round_still_rolls_back(
        leerie, tmp_path, monkeypatch):
    """Round-8 M1: `claude_p` lets an OSError spawning the worker through;
    raised in round 2 after round 1's red commit, it escaped the gate past
    the rollback check."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head, working_branch="main")
    staging = _staging(st, repo)
    before = _git(staging, "rev-parse", "HEAD")
    st.data["acceptance"] = {"sets": _make_sets(leerie, st, 5)}
    calls = []

    async def red_then_eagain(**kw):
        calls.append(1)
        if len(calls) == 2:
            raise BlockingIOError(11, "Resource temporarily unavailable")
        (Path(kw["cwd"]) / "calc.py").write_text(
            "def add(a, b):\n    return 99\n")
        _git(kw["cwd"], "commit", "-qam", "conformer: red")
        return {}
    monkeypatch.setattr(leerie, "claude_p", red_then_eagain)
    seq = [{"passed": True, "measured": True},
           {"passed": False, "measured": True}]

    async def axes(tree, axes_, st_, caps, **kw):
        return {"tests": seq.pop(0)}
    _script_axes(leerie, monkeypatch, axes)
    asyncio.run(leerie._run_acceptance_gate(
        st.run_dir, st, _caps(leerie, 5), MODELS, EFFORTS))
    gate = st.data["acceptance"]["gate"]
    assert len(calls) == 2 and "error" in gate["rounds"][1]
    # Round 1's red commit fixed no failing case: the per-round rule reset
    # it before round 2's spawn failure.
    assert gate["rounds"][0]["rolled_back"] is True
    assert _git(staging, "rev-parse", "HEAD") == before


def test_a_repair_that_breaks_the_install_is_rolled_back(
        leerie, tmp_path, monkeypatch):
    """Round-7 M4: staging's memoised install never noticed; every set went
    unmeasured and the broken manifest shipped."""
    repo, head = _repo(tmp_path)
    (repo / "requirements.txt").write_text("ok\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "manifest")
    head = _git(repo, "rev-parse", "HEAD")
    st = _st(leerie, tmp_path, repo, head, working_branch="main")
    st.data["provision"] = {"recipe": [{"kind": "install", "command": [
        "bash", "-c", "grep -qx ok requirements.txt"]}]}
    staging = _staging(st, repo)
    before = _git(staging, "rev-parse", "HEAD")
    st.data["acceptance"] = {"sets": _make_sets(leerie, st, 5)}

    def breaks_manifest(p):
        (p / "requirements.txt").write_text("nonexistent-pkg==0.0.0\n")
        _git(p, "commit", "-qam", "conformer: deps")
    _run_gate(leerie, monkeypatch, st, breaks_manifest,
              measured=[{"passed": False, "measured": True}])
    gate = st.data["acceptance"]["gate"]
    assert gate["rolled_back"] is True
    assert gate["rollback_reason"] == "left the held-out sets unmeasurable"
    assert _git(staging, "rev-parse", "HEAD") == before
    (row,) = st.data["round_rollbacks"]
    assert (row["worker"], row["label"]) == ("acceptance repair", "whole gate")
    assert row["reason"] == "left the held-out sets unmeasurable"
    assert gate["residual"]["failing_sets"] == 5


def _failing_installs(leerie, monkeypatch, st, fails) -> None:
    """The install of each evaluation whose label `fails(label)` fails, by
    the evaluation it is for — never by how many installs ran before it: a
    kept view moved to a tip whose install inputs are unchanged runs no
    install (DESIGN §8 *A view moves to the next tip when the install's
    inputs are unchanged*), so a launch count says nothing of which
    evaluation it is. Every evaluation passes through its tree's install
    step (`_prepare_eval_tree` → `_ensure_worktree_deps`) whether its install
    is kept or run; a failed one is `deps_failed`."""
    st.data["provision"] = {"recipe": [{"kind": "install",
                                        "command": ["true"]}]}
    real = leerie._ensure_worktree_deps

    async def failing(tree, st_, caps, *, label_prefix="baseline", **kw):
        label = label_prefix.removeprefix("acceptance-")
        if label != label_prefix and fails(label):
            return False
        return await real(tree, st_, caps, label_prefix=label_prefix, **kw)
    monkeypatch.setattr(leerie, "_ensure_worktree_deps", failing)


def test_a_one_off_install_failure_keeps_a_correct_repair(
        leerie, tmp_path, monkeypatch):
    """Round-8 M1: the unmeasurable-sets rollback reset a correct fix when
    the post-repair evaluation's fresh install failed once."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head, working_branch="main")
    staging = _staging(st, repo)
    st.data["acceptance"] = {"sets": _make_sets(leerie, st, 5)}
    _failing_installs(leerie, monkeypatch, st,           # the round-1 evaluation fails
                      lambda label: label == "gate-r1")
    _run_gate(leerie, monkeypatch, st, _commit_fix,
              measured=[{"passed": True, "measured": True},
                        {"passed": True, "measured": True}])
    gate = st.data["acceptance"]["gate"]
    assert "rolled_back" not in gate
    assert _git(staging, "log", "-1", "--format=%s") == "conformer: fix add"
    assert all(r["passed"] for r in gate["final"]) and "residual" not in gate
    # The measured retry replaces the round's unmeasured record.
    assert all(r["passed"] for r in gate["rounds"][-1]["results"])


def test_a_lasting_environment_failure_keeps_the_repair(
        leerie, tmp_path, monkeypatch, capsys):
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head, working_branch="main")
    staging = _staging(st, repo)
    st.data["acceptance"] = {"sets": _make_sets(leerie, st, 5)}
    _failing_installs(leerie, monkeypatch, st,           # every later install fails
                      lambda label: label != "gate-initial")
    _run_gate(leerie, monkeypatch, st, _commit_fix,
              measured=[{"passed": True, "measured": True},
                        {"passed": True, "measured": True}])
    gate = st.data["acceptance"]["gate"]
    assert "rolled_back" not in gate
    assert _git(staging, "log", "-1", "--format=%s") == "conformer: fix add"
    assert "an environment failure" in capsys.readouterr().out
    assert gate["residual"]["unmeasured_final"] is True


def test_a_failed_reset_stops_the_run_with_gits_error(leerie, tmp_path,
                                                      monkeypatch, capsys):
    """Round-7 L1: a stale index.lock makes `reset --hard` fail; the gate
    recorded `rolled_back` while the red repair shipped. Since #825 a reset
    the gate decided and that did not land is pending, never an outcome
    (DESIGN §6 *A reset that does not land is pending*): the run stops with
    git's own error, the reset's target stays written ahead (so the
    bring-back holds the repair back), and no residual says the repair
    shipped."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head, working_branch="main")
    staging = _staging(st, repo)
    st.data["acceptance"] = {"sets": _make_sets(leerie, st, 5)}
    before = _git(staging, "rev-parse", "HEAD")

    def red_and_locked(p):
        _commit_fix(p)
        (Path(_git(p, "rev-parse", "--git-dir")) / "index.lock").write_text("")
    with pytest.raises(SystemExit):
        _run_gate(leerie, monkeypatch, st, red_and_locked,
                  measured=[{"passed": True, "measured": True},
                            {"passed": False, "measured": True}])
    err = capsys.readouterr().err
    assert "acceptance gate rollback" in err and "index.lock" in err
    assert "leerie resume" in err
    disk = json.loads(Path(st.path).read_text())
    assert disk["unsettled"]["rewind"] == before
    row = disk["round_rollbacks"][-1]
    assert row["rolled_back"] is False and "index.lock" in row["error"]
    gate = disk["acceptance"]["gate"]
    assert gate["rolled_back"] is True and "residual" not in gate


def test_an_unmeasurable_repair_whose_reset_fails_stops_the_run(
        leerie, tmp_path, monkeypatch, capsys):
    """Round-9 M: the residual read "environment failure" when a repair had
    broken the measurement and its rollback then failed. Since #825 the
    rollback that does not land stops the run with git's error instead of
    handing the next run a residual about a repair that shipped."""
    repo, head = _repo(tmp_path)
    (repo / "requirements.txt").write_text("ok\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "manifest")
    head = _git(repo, "rev-parse", "HEAD")
    st = _st(leerie, tmp_path, repo, head, working_branch="main")
    st.data["provision"] = {"recipe": [{"kind": "install", "command": [
        "bash", "-c", "grep -qx ok requirements.txt"]}]}
    staging = _staging(st, repo)
    st.data["acceptance"] = {"sets": _make_sets(leerie, st, 5)}
    before = _git(staging, "rev-parse", "HEAD")

    def breaks_and_locks(p):
        (p / "requirements.txt").write_text("nonexistent-pkg==0.0.0\n")
        _git(p, "commit", "-qam", "conformer: deps")
        (Path(_git(p, "rev-parse", "--git-dir")) / "index.lock").write_text("")
    monkeypatch.setattr(leerie.asyncio, "sleep", _no_sleep)
    with pytest.raises(SystemExit):
        _run_gate(leerie, monkeypatch, st, breaks_and_locks,
                  measured=[{"passed": False, "measured": True}])
    assert "index.lock" in capsys.readouterr().err
    disk = json.loads(Path(st.path).read_text())
    assert disk["unsettled"]["rewind"] == before
    assert "residual" not in disk["acceptance"]["gate"]


def test_a_reset_that_cannot_spawn_is_tried_again(leerie, tmp_path,
                                                 monkeypatch):
    repo, head = _repo(tmp_path)
    before = _git(repo, "rev-parse", "HEAD")
    _commit_fix(repo)
    real = leerie.subprocess.run
    n = []

    def eagain_once(argv, *a, **k):
        if "reset" in argv and not n:
            n.append(1)
            raise BlockingIOError(11, "Resource temporarily unavailable")
        return real(argv, *a, **k)
    monkeypatch.setattr(leerie.subprocess, "run", eagain_once)
    monkeypatch.setattr(leerie.asyncio, "sleep", _no_sleep)
    assert asyncio.run(leerie._restore_tree(repo, before, where="t",
                                           branch="main"))
    assert _git(repo, "rev-parse", "HEAD") == before


def test_an_unreadable_head_after_a_reset_is_read_again(leerie, tmp_path,
                                                        monkeypatch):
    repo, head = _repo(tmp_path)
    staging = repo
    before = _git(repo, "rev-parse", "HEAD")
    _commit_fix(repo)
    real = leerie._branch_head_sha
    n = []

    async def blip(wt):
        n.append(1)
        return "" if len(n) == 1 else await real(wt)
    monkeypatch.setattr(leerie, "_branch_head_sha", blip)
    monkeypatch.setattr(leerie.asyncio, "sleep", _no_sleep)
    assert asyncio.run(leerie._restore_tree(staging, before, where="t",
                                           branch="main"))
    assert _git(repo, "rev-parse", "HEAD") == before


@pytest.mark.parametrize("raises_on", ["pre", "post"])
def test_a_test_axis_measurement_that_raises_never_escapes(
        leerie, tmp_path, monkeypatch, raises_on):
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head, working_branch="main")
    _staging(st, repo)
    st.data["acceptance"] = {"sets": _make_sets(leerie, st, 5)}
    n = []

    async def axes(tree, axes_, st_, caps, **kw):
        n.append(1)
        if raises_on == "pre" or len(n) == 2:
            raise BlockingIOError(11, "Resource temporarily unavailable")
        return {"tests": {"passed": True, "measured": True}}
    _script_axes(leerie, monkeypatch, axes)
    _run_gate(leerie, monkeypatch, st, _commit_fix)
    assert st.data["acceptance"]["gate"]["final"] is not None


@needs_landlock
@skip_without_landlock
def test_no_rollback_target_means_no_repair(leerie, tmp_path, monkeypatch):
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head, working_branch="main")
    _staging(st, repo)
    st.data["acceptance"] = {"sets": _make_sets(leerie, st, 5)}

    async def unreadable(wt):
        return ""
    monkeypatch.setattr(leerie, "_branch_head_sha", unreadable)
    calls = _run_gate(leerie, monkeypatch, st, _commit_fix,
                      measured=[{"passed": True, "measured": True}])
    gate = st.data["acceptance"]["gate"]
    assert calls == []
    assert gate["residual"]["failing_sets"] == 5


def test_a_one_off_install_failure_mid_loop_keeps_the_next_round(
        leerie, tmp_path, monkeypatch):
    """Round-9 LOW: the round's own evaluation failed to install once, read
    as "nothing measured", and the loop stopped with a round left. It is
    measured again inside the loop now."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head, working_branch="main")
    _staging(st, repo)
    st.data["acceptance"] = {"sets": _make_sets(leerie, st, 5)}
    # The round commits, so its evaluation is of a commit nothing measured
    # yet: the pre-repair commit's result would be taken from the record
    # (#1089).
    _failing_installs(leerie, monkeypatch, st,           # round 1's evaluation fails
                      lambda label: label == "gate-r1")
    calls = _run_gate(leerie, monkeypatch, st, lambda p: _git(
        p, "commit", "-q", "--allow-empty", "-m", "conformer: no fix"),
                      measured=[{"passed": True, "measured": True}])
    gate = st.data["acceptance"]["gate"]
    assert len(calls) == 2
    assert gate["rounds"][0]["retried"] is True
    assert leerie._acceptance_measured(gate["rounds"][0]["results"])


def test_a_commit_already_retried_in_the_loop_is_not_retried_again(
        leerie, tmp_path, monkeypatch):
    """The post-loop retry is skipped for a commit the round's own retry
    already measured: straight to the pre-repair control."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head, working_branch="main")
    _staging(st, repo)
    st.data["acceptance"] = {"sets": _make_sets(leerie, st, 5)}
    _failing_installs(leerie, monkeypatch, st,           # every later install fails
                      lambda label: label != "gate-initial")
    labels = []
    real = leerie._evaluate_acceptance_sets_inner

    async def spy(st_, caps, tree, sets, label, **kw):
        labels.append(label)
        return await real(st_, caps, tree, sets, label, **kw)
    monkeypatch.setattr(leerie, "_evaluate_acceptance_sets_inner", spy)
    _run_gate(leerie, monkeypatch, st, _commit_fix,
              measured=[{"passed": True, "measured": True},
                        {"passed": True, "measured": True}])
    assert labels == ["gate-initial", "gate-r1", "gate-r1-retry",
                      "gate-before"]


def test_gate_is_resume_idempotent(leerie, tmp_path, monkeypatch):
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head, working_branch="main")
    _staging(st, repo)
    st.data["acceptance"] = {"sets": _make_sets(leerie, st, 1),
                             "gate": {"final": [], "final_sha": head}}
    measured: list = []

    async def no_eval(*a, **kw):
        measured.append(a)
        return []
    monkeypatch.setattr(leerie, "_evaluate_acceptance_sets", no_eval)
    assert _run_gate(leerie, monkeypatch, st, _commit_fix) == []
    assert measured == []
    assert st.data["acceptance"]["gate"] == {"final": [], "final_sha": head}


def test_a_finished_gate_of_another_commit_is_measured_again(
        leerie, tmp_path, monkeypatch):
    # DESIGN §8 *A finished verdict is reused only on the commit it was
    # measured on*: a passing `final` of a tree that no longer ships (a
    # re-drive group moved HEAD before a crash) is measured again on HEAD —
    # with no repair round.
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head, working_branch="main")
    _staging(st, repo)
    stale = [{"index": 1, "passed": True, "unmeasured": False,
              "failing_files": []}]
    st.data["acceptance"] = {"sets": _make_sets(leerie, st, 1),
                             "gate": {"final": stale, "final_sha": "0" * 40,
                                      "rounds": []}}
    assert _run_gate(leerie, monkeypatch, st, _commit_fix) == []
    gate = st.data["acceptance"]["gate"]
    assert gate["final_sha"] == head
    assert [(r["index"], r["passed"]) for r in gate["final"]] == [(1, False)]
    assert gate["final"][0]["failing_files"] == ["acc/test_defect_1.py"]
    assert gate["residual"]["failing_sets"] == 1
    assert gate["rounds"] == []
    leerie._decide_outcome(st, any_commits=True)
    assert ("1 held-out acceptance set(s) still fail"
            in st.data["outcome_reasons"])


# --- cross-run residual, hiding, wiring --------------------------------------

def test_residual_reaches_the_next_runs_planner_ctx(leerie, tmp_path):
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    d = st.run_dir.parent / "run-prev"
    d.mkdir()
    (d / "orchestrator.exit_code").write_text("0")
    (d / "state.json").write_text(json.dumps({
        "task": st.data["task"],
        "acceptance": {
            "sets": [{"index": i} for i in (1, 2, 3)],
            "gate": {"residual": {
                "failing_sets": 1, "total_sets": 3,
                "cases": ["add sums two ints"], "sets": [1],
                "failing_cases_by_set": {"1": {"acc/test_sum.py": [
                    "acc/test_sum.py :: add sums two ints"]}}}}}}))
    res = leerie._prior_delivery_residual(st)
    assert res["acceptance_unmet"]["cases"] == ["add sums two ints"]
    assert res["acceptance_unmet"]["held_back_failing_sets"] == 0
    assert res["acceptance_unmet"]["unmeasured_final"] is False
    assert "acceptance_unmet" in leerie._load_prompt("planner")


@pytest.mark.parametrize("fixer", ["implementer", "conformer",
                                   "surrogate_fixer", "falsifier"])
def test_fixers_cannot_read_the_sets(leerie, tmp_path, fixer):
    """No fixer's grant (I5) reaches the sets or any run file that records
    them (DESIGN §8 *Hidden from the fixers*): Landlock refuses them to the
    Read tool and a shell `cat` alike, which the CLI `Read` denies this
    replaced never did (`tests/test_worker_confinement.py` probes it in a
    real confined shell)."""
    run_dir = tmp_path / "runs" / "r"
    own = run_dir / "workers" / f"{fixer}-1"
    env = {"CLAUDE_CONFIG_DIR": str(own / "config"),
           "TMPDIR": str(own / "tmp")}
    for p in env.values():
        Path(p).mkdir(parents=True)
    cwd = tmp_path / "fixer-tree"
    cwd.mkdir()
    g = leerie._worker_grants(
        run_dir=run_dir, state_root=Path(run_dir).resolve().parent.parent, state={}, schema_key=fixer, cwd=cwd,
        allowed_tools=leerie.ACT_TOOLS, env=env,
        notes_id="s1" if fixer == "implementer" else None)
    granted = [os.path.realpath(p) for p in g.rw + g.ro]
    for hidden in ("acceptance/set-1/test_x.py",
                   # run-id-prefixed: the run directory's name is the run id
                   "worktrees/r-measure-1/test_x.py",
                   # the writers' stream transcripts carry the test source
                   "logs/acceptance-1.log", "orchestrator.log",
                   "calls.ndjson", "state.json",
                   "workers/acceptance_writer-1/config/projects/s.jsonl"):
        real = os.path.realpath(run_dir / hidden)
        assert not any(Path(real).is_relative_to(p) for p in granted), (
            fixer, hidden)


def test_wiring_order_in_run_phases(leerie):
    from tests.source_calls import call_sites, first_call, source_tree
    fn = source_tree(leerie._run_phases)
    # Two write sites (DESIGN §8 *Done is a fixed bar per task*, §6
    # *Held-out sets at N>1*): the settled bar's, first, only when every
    # repository's bar holds at its own start (`_settled_bar_holds_first`) —
    # it records `acceptance` and ends the run before the registry or the
    # audit — and the ordinary held-out write, after the audit and before
    # the plan.
    writes = call_sites(fn, "_acceptance_write_every_repo")
    assert len(writes) == 2
    assert '.get("status") != "holds"' in inspect.getsource(
        leerie._settled_bar_holds_first)
    order = [first_call(fn, "_settled_bar_holds_first"), writes[0],
             first_call(fn, "phase_artifact_registry"),
             first_call(fn, "phase_defect_scope_audit"),
             first_call(fn, "_settle_scope_reading", "st"), writes[-1],
             first_call(fn, "phase_plan")]
    assert order == sorted(order)
    # The delivering path's finalize, the last: a run of several
    # repositories finalizes earlier, on its own path.
    assert (first_call(fn, "_run_delivery_recheck")
            < first_call(fn, "_run_acceptance_gate")
            < call_sites(fn, "phase_finalize")[-1])


# --- per-round rollback: a repair round that fixes nothing (DESIGN §8 *A
# repair round that fixes nothing is rolled back*) -----------------------

def _hedge(staging: Path):
    """What the replayed rounds did: a change that fixes no failing case."""
    (staging / "calc.py").write_text(
        BUGGY + "\n\ndef _fallback(a, b):\n    return a - b\n")
    _git(staging, "commit", "-qam", "conformer: defensive fallback")


def test_a_round_that_fixes_no_failing_case_is_reset_to_its_own_start(
        leerie, tmp_path, monkeypatch):
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head, working_branch="main")
    staging = _staging(st, repo)
    st.data["acceptance"] = {"sets": _make_sets(leerie, st, 5)}
    start = _git(staging, "rev-parse", "HEAD")
    # Round 1 hedges, round 2 fixes: round 2 starts from the tree before
    # round 1, and its fix is kept.
    fixers = [_hedge, _commit_fix]
    calls = _run_gate(leerie, monkeypatch, st, lambda p: fixers.pop(0)(p))
    assert len(calls) == 2
    gate = st.data["acceptance"]["gate"]
    r1, r2 = gate["rounds"]
    assert r1["pre_sha"] == start and r1["fixed_cases"] == []
    assert r1["rollback_reason"] == "fixed no failing case"
    assert r1["rolled_back"] is True
    assert r2["pre_sha"] == start and r2["fixed_cases"]
    assert not r2.get("rollback_reason")
    log = _git(staging, "log", "--format=%s", f"{start}..HEAD")
    assert log == "conformer: fix add"           # the hedge is gone
    assert "_fallback" not in (staging / "calc.py").read_text()
    assert all(r["passed"] for r in gate["final"])
    assert "round_pre" not in gate


@needs_landlock
@skip_without_landlock
def test_two_rounds_that_fix_nothing_leave_the_tree_they_started_from(
        leerie, tmp_path, monkeypatch):
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head, working_branch="main")
    staging = _staging(st, repo)
    st.data["acceptance"] = {"sets": _make_sets(leerie, st, 5)}
    start = _git(staging, "rev-parse", "HEAD")
    _run_gate(leerie, monkeypatch, st, _hedge)
    gate = st.data["acceptance"]["gate"]
    assert [r["rollback_reason"] for r in gate["rounds"]] == [
        "fixed no failing case"] * 2
    assert _git(staging, "rev-parse", "HEAD") == start
    # The residual is the measured verdict of the tree that ships.
    assert gate["residual"]["failing_sets"] == 5
    assert gate["final_sha"] == start


TWO_CASES = ("from calc import add\n\n"
             "def test_two_and_three():\n    assert add(2, 3) == 5\n\n"
             "def test_one_and_one():\n    assert add(1, 1) == 2\n")
HALF_FIX = ("def add(a, b):\n"
            "    return a + b if a == 2 else a - b\n")


def test_a_round_that_fixes_one_case_of_a_failing_file_is_kept(
        leerie, tmp_path, monkeypatch):
    """Counted in cases: the file still fails, but one of its two failing
    cases passes now — progress."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head, working_branch="main")
    staging = _staging(st, repo)
    sets = _make_sets(leerie, st, 1)
    (Path(sets[0]["dir"]) / "acc" / "test_defect_1.py").write_text(TWO_CASES)
    st.data["acceptance"] = {"sets": sets}

    def half(p):
        (p / "calc.py").write_text(HALF_FIX)
        _git(p, "commit", "-qam", "conformer: half")
    fixers = [half, lambda p: None]
    _run_gate(leerie, monkeypatch, st, lambda p: fixers.pop(0)(p))
    r1 = st.data["acceptance"]["gate"]["rounds"][0]
    assert len(r1["fixed_cases"]) == 1
    assert "test_two_and_three" in r1["fixed_cases"][0]
    assert not r1.get("rollback_reason")
    assert (staging / "calc.py").read_text() == HALF_FIX


MIXED_CASES = ("from calc import add\n\n"
               "def test_two_and_three():\n    assert add(2, 3) == 5\n\n"
               "def test_three_and_zero():\n    assert add(3, 0) == 3\n\n"
               "def test_four_and_zero():\n    assert add(4, 0) == 4\n")
# Fixes add(2, 3) and breaks add(3, 0) and add(4, 0), which passed before.
TRADE_FIX = ("def add(a, b):\n"
             "    return a + b if a == 2 else a * b\n")


def test_a_round_that_fixes_one_case_by_breaking_passing_ones_is_reset(
        leerie, tmp_path, monkeypatch):
    """Review round 1 M4: worse is counted in cases, like progress. The round
    fixes one failing case and makes two passing cases of the same set fail;
    counted in files nothing changed (one failing file before and after),
    and the round stood with the held-out verdict strictly worse."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head, working_branch="main")
    staging = _staging(st, repo)
    start = _git(staging, "rev-parse", "HEAD")
    sets = _make_sets(leerie, st, 1)
    (Path(sets[0]["dir"]) / "acc" / "test_defect_1.py").write_text(
        MIXED_CASES)
    st.data["acceptance"] = {"sets": sets}

    def trade(p):
        (p / "calc.py").write_text(TRADE_FIX)
        _git(p, "commit", "-qam", "conformer: trade")
    fixers = [trade, lambda p: None]
    _run_gate(leerie, monkeypatch, st, lambda p: fixers.pop(0)(p))
    r1 = st.data["acceptance"]["gate"]["rounds"][0]
    assert len(r1["fixed_cases"]) == 1
    assert "test_two_and_three" in r1["fixed_cases"][0]
    assert len(r1["broken_cases"]) == 2
    assert all("zero" in c for c in r1["broken_cases"])
    assert r1["rollback_reason"] == "broke previously passing held-out case(s)"
    assert r1["rolled_back"] is True
    assert _git(staging, "rev-parse", "HEAD") == start
    assert (staging / "calc.py").read_text() == BUGGY


def test_acceptance_broken_cases_counts_a_passing_set_that_fails(leerie):
    """The reviewer's case: set 1 trades c1 for c2/c3 and set 2, passing
    before, fails after — every newly failing case is counted, the fixed one
    is still reported as fixed."""
    before = [{"index": 1, "passed": False, "failing_files": ["a.test.ts"],
               "failing_cases": {"a.test.ts": ["c1"]}},
              {"index": 2, "passed": True, "failing_files": []}]
    after = [{"index": 1, "passed": False, "failing_files": ["a.test.ts"],
              "failing_cases": {"a.test.ts": ["c2", "c3"]}},
             {"index": 2, "passed": False, "failing_files": ["b.test.ts"],
              "failing_cases": {"b.test.ts": ["x"]}}]
    assert leerie._acceptance_fixed_cases(before, after) == [
        "1:a.test.ts::c1"]
    assert leerie._acceptance_broken_cases(before, after) == [
        "1:a.test.ts::c2", "1:a.test.ts::c3", "2:b.test.ts::x"]
    # Nothing newly failing: an honest partial fix.
    assert leerie._acceptance_broken_cases(before, before) == []


def test_acceptance_broken_cases_counts_a_file_that_fails_as_a_whole(
        leerie):
    """Review round 2 M4 (the reviewer's probe): set 1's case is fixed and
    set 2's file, failing before with a named case, fails after with no
    case list — a collection error. Every case of it that passed now
    fails: worse, counted as the file's key."""
    before = [{"index": 1, "passed": False, "unmeasured": False,
               "failing_files": ["a.py"], "failing_cases": {"a.py": ["c1"]}},
              {"index": 2, "passed": False, "unmeasured": False,
               "failing_files": ["b.py"], "failing_cases": {"b.py": ["d1"]}}]
    after = [{"index": 1, "passed": True, "unmeasured": False,
              "failing_files": []},
             {"index": 2, "passed": False, "unmeasured": False,
              "failing_files": ["b.py"]}]
    assert leerie._acceptance_fixed_cases(before, after) == ["1:a.py::c1"]
    assert leerie._acceptance_broken_cases(before, after) == ["2:b.py"]
    # Whole-file on both sides, or whole-file to named: not on its own worse.
    whole = [dict(after[1])]
    assert leerie._acceptance_broken_cases(whole, whole) == []
    assert leerie._acceptance_broken_cases(whole, [before[1]]) == []


HELPER_BUGGY = "def mul(a, b):\n    return a + b\n"
HELPER_TEST = ("from helper import mul\n\n"
               "def test_mul():\n    assert mul(2, 3) == 6\n\n"
               "def test_mul_zero():\n    assert mul(0, 0) == 0\n")


def test_a_round_that_fixes_a_case_by_making_a_set_file_unimportable_is_reset(
        leerie, tmp_path, monkeypatch):
    """Review round 2 M4, end to end: the round fixes one case of set 1 and
    deletes the module set 2 imports, so set 2's file — failing one named
    case and passing another before — now fails to collect. Counted only
    by name, nothing newly failed and the round stood."""
    repo, head = _repo(tmp_path)
    (repo / "helper.py").write_text(HELPER_BUGGY)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "helper")
    head = _git(repo, "rev-parse", "HEAD")
    st = _st(leerie, tmp_path, repo, head, working_branch="main")
    staging = _staging(st, repo)
    start = _git(staging, "rev-parse", "HEAD")
    sets = _make_sets(leerie, st, 2)
    (Path(sets[0]["dir"]) / "acc" / "test_defect_1.py").write_text(TWO_CASES)
    (Path(sets[1]["dir"]) / "acc" / "test_defect_2.py").write_text(
        HELPER_TEST)
    st.data["acceptance"] = {"sets": sets}

    def half_and_break(p):
        (p / "calc.py").write_text(HALF_FIX)
        (p / "helper.py").unlink()
        _git(p, "commit", "-qam", "conformer: half, drop helper")
    fixers = [half_and_break, lambda p: None]
    _run_gate(leerie, monkeypatch, st, lambda p: fixers.pop(0)(p))
    r1 = st.data["acceptance"]["gate"]["rounds"][0]
    assert any("test_two_and_three" in c for c in r1["fixed_cases"])
    assert r1["broken_cases"] == ["2:acc/test_defect_2.py"]
    assert r1["rollback_reason"] == "broke previously passing held-out case(s)"
    assert r1["rolled_back"] is True
    assert _git(staging, "rev-parse", "HEAD") == start
    assert (staging / "helper.py").read_text() == HELPER_BUGGY


def _timeout_first_after_run(leerie, monkeypatch, rel: str, nth: int,
                             seen: list):
    """Make the `nth` first-run (not a confirm or discovery rerun) of `rel`
    time out; every other run is real. `seen` collects the labels."""
    real = leerie._run_streaming
    count = {"n": 0}

    async def spy(argv, **kw):
        label = kw.get("label") or ""
        if rel in label and "confirm" not in label and "discover" not in label:
            count["n"] += 1
            seen.append(label)
            if count["n"] == nth:
                raise subprocess.TimeoutExpired(argv, 1.0)
        return await real(argv, **kw)
    monkeypatch.setattr(leerie, "_run_streaming", spy)


def test_a_first_run_timeout_then_an_ordinary_failure_does_not_roll_back(
        leerie, tmp_path, monkeypatch):
    """Review round 3 L1, end to end with real pytest: the round fixes one
    case of set 1 and leaves set 2's file failing the same named case it
    failed before. On the repaired tree set 2's first run times out and the
    confirming rerun fails in the ordinary way, naming that case. The
    file's cases come from every run of the vote, so nothing newly fails:
    the good round is kept. Read from the first run alone, the file was a
    whole-file collapse and the round was rolled back as worse."""
    repo, head = _repo(tmp_path)
    (repo / "helper.py").write_text(HELPER_BUGGY)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "helper")
    head = _git(repo, "rev-parse", "HEAD")
    st = _st(leerie, tmp_path, repo, head, working_branch="main")
    staging = _staging(st, repo)
    sets = _make_sets(leerie, st, 2)
    (Path(sets[0]["dir"]) / "acc" / "test_defect_1.py").write_text(TWO_CASES)
    (Path(sets[1]["dir"]) / "acc" / "test_defect_2.py").write_text(
        HELPER_TEST)
    st.data["acceptance"] = {"sets": sets}
    labels: list = []
    reruns: list = []

    paired = leerie._confirm_new_failures

    async def confirm_by_one_real_rerun(candidates, run_base, run_final,
                                        caps, *, label, **kw):
        # B* with one real rerun (the autouse stub confirms with none, and
        # this defect needs the confirming rerun to happen).
        if run_base is not None:
            return await paired(candidates, run_base, run_final, caps,
                                label=label, **kw)
        cand = sorted(set(candidates))
        still = await run_final(600.0)
        reruns.append((label, cand, sorted(still or [])))
        ok = [c for c in cand if still is not None and c in still]
        return {"candidates": cand, "confirmed": ok,
                "resource_affected": [c for c in cand if c not in ok],
                "reruns_required": 1, "reruns_run": 1,
                "budget_exhausted": False, "gate": None}
    monkeypatch.setattr(leerie, "_confirm_new_failures",
                        confirm_by_one_real_rerun)
    # Call 1 is the start's evaluation; call 2 the repaired tree's.
    _timeout_first_after_run(leerie, monkeypatch, "acc/test_defect_2.py", 2,
                             labels)

    def half(p):
        (p / "calc.py").write_text(HALF_FIX)
        _git(p, "commit", "-qam", "conformer: half")
    fixers = [half, lambda p: None]
    _run_gate(leerie, monkeypatch, st, lambda p: fixers.pop(0)(p))
    assert len(labels) >= 2                 # the timeout really fired
    # ... and the confirming rerun on the repaired tree failed set 2's file
    # in the ordinary way.
    assert any(c == ["acc/test_defect_2.py"] == s for _l, c, s in reruns[2:])
    r1 = st.data["acceptance"]["gate"]["rounds"][0]
    assert any("test_two_and_three" in c for c in r1["fixed_cases"])
    assert r1["broken_cases"] == []
    assert "rollback_reason" not in r1
    assert not r1.get("rolled_back")
    assert _git(staging, "rev-parse", "HEAD") != _git(repo, "rev-parse",
                                                      "main")
    assert (staging / "calc.py").read_text() == HALF_FIX
    # Round 1's own verdict on set 2's file names the case the confirming
    # rerun saw failing (round 2's evaluation ran with no timeout).
    assert labels[1].startswith("acceptance-gate-r1-")
    after = {r["index"]: r for r in r1["results"]}
    (case,) = after[2]["failing_cases"]["acc/test_defect_2.py"]
    assert case.endswith("test_mul")
    assert "no_case_evidence_files" not in after[2]


def test_run_acceptance_file_marks_a_timeout_as_a_resource_run(
        leerie, tmp_path, monkeypatch):
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    (repo / "acc").mkdir()
    (repo / "acc" / "test_x.py").write_text(DEFECT_TEST)

    async def boom(argv, **kw):
        raise subprocess.TimeoutExpired(argv, 1.0)
    monkeypatch.setattr(leerie, "_run_streaming", boom)
    obs: dict = {}
    assert asyncio.run(leerie._run_acceptance_file(
        st, _caps(leerie, 5), str(repo), "acc/test_x.py",
        st.run_dir / "logs" / "x.log", "t", cases_out=obs)) is False
    # `timed_out` tells a timeout from a signal death for the PR's line on
    # an unmeasured set (DESIGN §8 *A held-out set the final tree leaves
    # unmeasured is never silent*).
    assert obs == {"resource": True, "timed_out": True}
    assert leerie._acceptance_run_case_evidence(obs) is None


def test_rc_is_resource_signal(leerie):
    assert leerie._rc_is_resource_signal(-9)
    assert leerie._rc_is_resource_signal(137)       # 128 + SIGKILL
    assert leerie._rc_is_resource_signal(139)       # 128 + SIGSEGV
    assert not leerie._rc_is_resource_signal(1)
    assert not leerie._rc_is_resource_signal(2)
    assert not leerie._rc_is_resource_signal(0)


def test_acceptance_vote_cases_reads_every_run(leerie):
    """Review round 3 L1: the cases come from every failing run of the
    vote, and a run with a resource signature gives no case evidence."""
    timeout = {"resource": True}
    named = {"failing_cases": ["t::a"],
             "failing_messages": {"t::a": "AssertionError: 1 != 2"}}
    signed = {"failing_cases": ["t::b"],
              "failing_messages": {"t::b": "Failed: Timeout >5.0s"}}
    collection = {}
    # The first run timed out: the rerun's cases, not a whole-file failure.
    assert leerie._acceptance_vote_cases([timeout, named]) == ["t::a"]
    assert leerie._acceptance_vote_cases([named, timeout]) == ["t::a"]
    # A run whose every failing case carries a resource signature is none.
    assert leerie._acceptance_vote_cases([signed, named]) == ["t::a"]
    # Every run resource-signed: no case evidence at all.
    assert leerie._acceptance_vote_cases([timeout, signed]) is None
    assert leerie._acceptance_vote_cases([]) is None
    # An ordinary failure naming no case is a whole-file failure ...
    assert leerie._acceptance_vote_cases([timeout, collection]) == []
    # ... unless another run named cases.
    assert leerie._acceptance_vote_cases([collection, named]) == ["t::a"]
    # A case named by every run; all of them when none is.
    ab = {"failing_cases": ["t::a", "t::c"]}
    assert leerie._acceptance_vote_cases([named, ab]) == ["t::a"]
    assert leerie._acceptance_vote_cases(
        [{"failing_cases": ["t::c"]}, named]) == ["t::a", "t::c"]
    # A case with no message is named evidence, never a signature.
    assert leerie._acceptance_vote_cases(
        [{"failing_cases": ["t::d"]}]) == ["t::d"]


def test_a_file_with_no_case_evidence_is_not_a_collapse(leerie):
    """Every run after carried a resource signature: failing, but no
    evidence it lost its named cases — not worse. A collection error (an
    ordinary failure naming nothing) still is (review round 2 M4)."""
    before = [{"index": 2, "passed": False, "unmeasured": False,
               "failing_files": ["b.py"], "failing_cases": {"b.py": ["d1"]}}]
    blind = [{"index": 2, "passed": False, "unmeasured": False,
              "failing_files": ["b.py"], "no_case_evidence_files": ["b.py"]}]
    whole = [{"index": 2, "passed": False, "unmeasured": False,
              "failing_files": ["b.py"]}]
    assert leerie._acceptance_broken_cases(before, blind) == []
    assert leerie._acceptance_broken_cases(before, whole) == ["2:b.py"]
    # A file that passed before and fails after is still worse, blind or not.
    passed = [{"index": 2, "passed": True, "unmeasured": False,
               "failing_files": []}]
    assert leerie._acceptance_broken_cases(passed, blind) == ["2:b.py"]
    # The delivery re-drive's keys carry the mark too.
    keys, _ = leerie._redrive_failing(
        blind, [{"index": 2, "defect_files": ["b.py"],
                 "control_files": []}], {2})
    assert keys["2:b.py"]["no_case_evidence"] is True
    assert leerie._redrive_broken_cases(
        {"2:b.py": {"failing_cases": ["d1"]}}, keys) == []


@needs_landlock
@skip_without_landlock
def test_a_resume_finishes_a_decided_round_rollback(leerie, tmp_path,
                                                    monkeypatch):
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head, working_branch="main")
    staging = _staging(st, repo)
    start = _git(staging, "rev-parse", "HEAD")
    _hedge(staging)
    hedged = _git(staging, "rev-parse", "HEAD")
    sets = _make_sets(leerie, st, 5)
    st.data["acceptance"] = {"sets": sets, "gate": {
        "before_sha": start, "initial": _failing(5), "initial_sha": start,
        "pre_tests_passed": False,
        "rounds": [{"round": 1, "results": _failing(5), "sha": hedged,
                    "pre_sha": start, "fixed_cases": [],
                    "rollback_reason": "fixed no failing case",
                    "rollback_causes": ["no_progress"]}]}}
    calls = _run_gate(leerie, monkeypatch, st, lambda p: None)
    gate = st.data["acceptance"]["gate"]
    assert gate["rounds"][0]["rolled_back"] is True
    assert len(calls) == 1                       # round 2 only
    assert _git(staging, "rev-parse", "HEAD") == start


# --- repair rounds see the task and its required items (lane A 3d item 3) --

@needs_landlock
@skip_without_landlock
def test_repair_rounds_get_the_task_and_required_items_not_held_data(
        leerie, tmp_path, monkeypatch):
    """Not blind: the task text and every required item, with its typed
    parts, come before the failure names — and the held-out discipline
    stands (no held-back names, no test source)."""
    repo, head = _repo(tmp_path)
    items = [{"item": "add returns the sum", "span": "S1",
              "verifiability": "tree",
              "parts": ["Root-cause fix with no defensive code",
                        "No regressions in existing functionality"]},
             "a plain-string item"]
    st = _st(leerie, tmp_path, repo, head, working_branch="main",
             required_items=items)
    _staging(st, repo)
    st.data["acceptance"] = {"sets": _make_sets(leerie, st, 5)}
    calls = _run_gate(leerie, monkeypatch, st, _commit_fix)
    up = calls[0]["user_prompt"]
    i_task = up.index("TASK (")
    i_items = up.index("REQUIRED ITEMS (")
    i_fail = up.index("ACCEPTANCE FAILURES")
    assert i_task < i_items < i_fail
    assert "fix the bug in report.md" in up[i_task:i_items]
    block = up[i_items:i_fail]
    entries = json.loads(block[block.index("["):block.rindex("]") + 1])
    assert entries == [
        {"item_index": 0, "item": "add returns the sum",
         "parts": ["Root-cause fix with no defensive code",
                   "No regressions in existing functionality"]},
        {"item_index": 1, "item": "a plain-string item"}]
    assert _ran(4) not in up and _ran(5) not in up
    assert "case from set 4" not in up and "case from set 5" not in up
    assert "assert add(2, 3) == 5" not in up


def test_task_section_without_items_names_the_task_only(leerie):
    text = leerie._format_acceptance_task_section("do the thing", [])
    assert text.startswith("TASK (") and "do the thing" in text
    assert "REQUIRED ITEMS" not in text


# --- _acceptance_tree: bounded retry and typed failure ------------------------

def _tree_run(leerie, st, caps, rev):
    async def go():
        async with leerie._acceptance_tree(st, caps, rev, "acc-tree-t",
                                           "t") as wt:
            return Path(wt).is_dir()
    return asyncio.run(go())


def test_a_transient_worktree_add_failure_is_retried(
        leerie, tmp_path, monkeypatch):
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    real = leerie._worktree_add_detached_async
    calls = []

    async def flaky(st_, wt, rev, **kw):
        calls.append(1)
        if len(calls) == 1:
            return subprocess.CompletedProcess(["git"], 128, "", "boom")
        return await real(st_, wt, rev, **kw)
    monkeypatch.setattr(leerie, "_worktree_add_detached_async", flaky)
    assert _tree_run(leerie, st, _caps(leerie, 1), head) is True
    assert len(calls) == 2
    assert not leerie._helper_worktree_path(st, "acc-tree-t").exists()


def test_a_persistent_add_failure_is_a_typed_error_with_stderr(
        leerie, tmp_path, monkeypatch):
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    caps = _caps(leerie, 1)
    caps["deps_install_retries"] = 2
    calls = []

    async def bad(st_, wt, rev, **kw):
        calls.append(1)
        return subprocess.CompletedProcess(["git"], 128, "", "no space left")
    monkeypatch.setattr(leerie, "_worktree_add_detached_async", bad)
    with pytest.raises(leerie.AcceptanceTreeError) as ei:
        _tree_run(leerie, st, caps, head)
    assert len(calls) == 3
    assert "128" in str(ei.value) and "no space left" in str(ei.value)
    assert not leerie._helper_worktree_path(st, "acc-tree-t").exists()


def test_a_failed_install_is_retried_then_typed_with_its_reason(
        leerie, tmp_path, monkeypatch):
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    caps = _caps(leerie, 1)
    caps["deps_install_retries"] = 1
    calls = []

    async def no_deps(wt, *a, **k):
        calls.append(1)
        leerie._DEPS_FAIL_REASON[os.path.realpath(wt)] = "install timed out"
        return False
    monkeypatch.setattr(leerie, "_ensure_worktree_deps", no_deps)
    with pytest.raises(leerie.AcceptanceTreeError) as ei:
        _tree_run(leerie, st, caps, head)
    assert len(calls) == 2
    assert "install timed out" in str(ei.value)
    assert not leerie._helper_worktree_path(st, "acc-tree-t").exists()


def test_the_audit_caller_skips_on_a_failed_build(
        leerie, tmp_path, monkeypatch):
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    caps = _caps(leerie, 1)
    caps["deps_install_retries"] = 0

    async def bad(st_, wt, rev, **kw):
        return subprocess.CompletedProcess(["git"], 7, "", "denied")
    monkeypatch.setattr(leerie, "_worktree_add_detached_async", bad)
    async def audit():
        async with leerie._acceptance_reader_trees(st, caps) as tree_of:
            return await leerie._acceptance_audit_on_rev(
                st, caps, {}, {}, tree_of, head, {}, "t",
                tree_note=leerie.ACCEPTANCE_AUDIT_TREE_AFTER_REPAIR)
    res = asyncio.run(audit())
    assert res["samples"] == 0 and res["failing_cases"] == []
    assert "audit tree not set up" in res["skipped"]
    assert "denied" in res["skipped"]


def test_the_bar_caller_reports_unmeasured_on_a_failed_build(
        leerie, tmp_path, monkeypatch):
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    caps = _caps(leerie, 1)
    caps["deps_install_retries"] = 0
    key = "k" * 16
    leerie._save_settled_bar(Path(st.leerie_root), key, {"entries": [
        {"run": "run-x", "set": 1, "defect": {"t.py": ["a"]}}]})

    async def bad(st_, wt, rev, **kw):
        return subprocess.CompletedProcess(["git"], 9, "", "bar denied")
    monkeypatch.setattr(leerie, "_worktree_add_detached_async", bad)
    rec = asyncio.run(leerie._settled_bar_check(key, st, caps, [], head))
    assert rec["status"] == "unmeasured"
    assert "bar denied" in rec["error"]
