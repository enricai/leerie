"""The coverage re-drive (DESIGN §9 *Changed lines no test executes are
re-driven*; plan row G, bench Q7/G v7 + v8).

Driven for real: a git repo, a subtask worktree on its own branch, and a
stand-in `node_modules/.bin/vitest` — a small executable that speaks the
two interfaces leerie reads (vitest's JSON reporter and the v8
`coverage-final.json`), so the parsing, the pass-only counting, the
importing-test settle, the threshold, the re-drive note and the rollback
all run unmodified. Only the broker cgroup is stubbed (commands run
uncontained). In the stand-in, a production line containing `STMT` is a
statement, a test executes `<file>:<line>` for each `covers <file>:<line>`
comment it carries, and a test containing `FAIL` fails.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.conftest import worker_exit
from tests.conftest import per_repo
from tests.conftest import REPO_ROOT, _run
from tests.conftest import run_git_out  # noqa: E402
from tests.vitest_stub import VITEST_CLI  # noqa: E402

FAKE_VITEST = VITEST_CLI + r'''
import json, os, pathlib, re
hits = {}
for f in inc:
    p = pathlib.Path(f)
    if p.is_file():
        hits[f] = {i + 1: 0 for i, l in enumerate(p.read_text().splitlines())
                   if "STMT" in l}
results, ok_all = [], True
for t in tests:
    p = pathlib.Path(t)
    text = p.read_text() if p.is_file() else ""
    ok = p.is_file() and "FAIL" not in text
    ok_all = ok_all and ok
    results.append({"name": os.path.abspath(t),
                    "status": "passed" if ok else "failed"})
    if ok:
        for f, ln in re.findall(r"covers (\S+):(\d+)", text):
            if f in hits and int(ln) in hits[f]:
                hits[f][int(ln)] += 1
if out:
    pathlib.Path(out).write_text(json.dumps({"testResults": results}))
if covon and cov:
    os.makedirs(cov, exist_ok=True)
    final = {}
    for f, lh in hits.items():
        ids = sorted(lh)
        final[os.path.abspath(f)] = {
            "statementMap": {str(i): {"start": {"line": ln}}
                             for i, ln in enumerate(ids)},
            "s": {str(i): lh[ln] for i, ln in enumerate(ids)}}
    pathlib.Path(cov, "coverage-final.json").write_text(json.dumps(final))
sys.exit(0 if ok_all else 1)
'''

A_BASE = "export function f(x) {\n  return x; // STMT\n}\n"
A_NEW = ("export function f(x) {\n  return x; // STMT\n}\n"
         "export function g(x) {\n  if (x) { // STMT\n    return 1; // STMT\n"
         "  }\n  return 2; // STMT\n}\n")
# Changed executable lines of A_NEW: 5, 6, 8.


_git = run_git_out


def _write(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)


def _install_fake(tree: Path) -> None:
    exe = tree / "node_modules" / ".bin" / "vitest"
    exe.parent.mkdir(parents=True, exist_ok=True)
    exe.write_text(FAKE_VITEST)
    exe.chmod(0o755)
    (tree / "node_modules" / "@vitest" / "coverage-v8").mkdir(parents=True)


@pytest.fixture
def env(leerie, tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@t")
    _git(repo, "config", "user.name", "t")
    _write(repo, {"src/a.ts": A_BASE, ".gitignore": ".leerie/\nnode_modules/\n",
                  "src/old.test.ts": 'import { f } from "./a";\n'})
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    run_id = "cov-001-abcdef"
    leerie_root = repo / ".leerie"
    run_dir = leerie_root / "runs" / run_id
    (run_dir / "logs").mkdir(parents=True)
    # The run's own repository and its run branch, as a real run makes them
    # (DESIGN §6 *The run's own repository*): the subtask tree's own
    # repository borrows from it, and leerie takes the tree's branch into it.
    st0 = leerie.State(leerie_root, run_id, repo_root=repo)
    st0.data = per_repo(working_branch="main")
    run_repo = leerie._ensure_run_repo(st0)
    _git(run_repo, "branch", f"leerie/runs/{run_id}", "main")
    # Created by the real script, so the fixture lives where a real run puts
    # it: a hand-built `worktrees/<sid>` (the pre-prefix layout) hid that
    # the re-drive looked there and never measured anything on a real run.
    made = subprocess.run(
        ["bash", str(REPO_ROOT / "scripts" / "new-worktree.sh"), "feat-001",
         run_id], cwd=run_repo, capture_output=True, text=True, check=True,
        env={**os.environ, "LEERIE_STATE_DIR": str(leerie_root),
             "LEERIE_GIT_DIR": str(run_repo)})
    tree = Path(made.stdout.strip().splitlines()[-1])
    assert tree == leerie._subtask_worktree_path(run_dir, "feat-001")
    assert tree != leerie._run_worktrees(run_dir) / "feat-001"
    _install_fake(tree)
    # Measurements run in the subtask's committed view, which leerie
    # installs from the recipe (DESIGN §8 *Every measurement reads the
    # committed view*): the recipe's install puts the same stand-in there.
    fake = tmp_path / "fake-vitest"
    fake.write_text(FAKE_VITEST)
    install = [sys.executable, "-c",
               "import os, shutil, sys; "
               "os.makedirs('node_modules/.bin', exist_ok=True); "
               "shutil.copy(sys.argv[1], 'node_modules/.bin/vitest'); "
               "os.chmod('node_modules/.bin/vitest', 0o755); "
               "os.makedirs('node_modules/@vitest/coverage-v8', "
               "exist_ok=True)", str(fake)]
    st = st0
    st.data = {"task": "x", "run_repo": "repo",
               "subtask_status": {"feat-001": "complete"},
               "provision": {"recipe": [{"kind": "install",
                                         "command": install,
                                         "working_dir": "."}]}}
    st.save()
    caps = dict(leerie.DEFAULT_CAPS)
    caps["worker_timeout_sec"] = 60
    monkeypatch.setattr(leerie, "_cgroup_create", lambda *a, **k: None)
    # Each vitest run's test files, recorded at leerie's own launch: the
    # confined runs keep nothing outside their trees, and each view is a
    # new tree (DESIGN §6 *Leerie's runs of the repository's commands are
    # confined too*).
    runs: list[list[str]] = []
    real = leerie._run_contained

    async def recorded(argv, **kw):
        if argv and str(argv[0]).endswith("vitest"):
            args = [str(a) for a in argv[1:]]
            if args and args[0] == "run":
                args = args[1:]
            runs.append([a for a in args if not a.startswith("-")])
        return await real(argv, **kw)
    monkeypatch.setattr(leerie, "_run_contained", recorded)
    return {"leerie": leerie, "repo": repo, "run_repo": run_repo,
            "run_dir": run_dir,
            "tree": tree, "st": st, "caps": caps,
            "base": f"leerie/runs/{run_id}", "runs": runs}


def _commit(tree: Path, files: dict[str, str], msg="work") -> None:
    _write(tree, files)
    _git(tree, "add", "-A")
    _git(tree, "commit", "-q", "-m", msg)
    worker_exit(tree)   # a worker's exit takes its tree's branch


def _measure(env):
    lr = env["leerie"]
    return _run(lr._measure_subtask_coverage(
        "feat-001", env["tree"], env["base"], env["st"], env["caps"]))


def _runs(env) -> list[list[str]]:
    return env["runs"]


# ---- the detector -----------------------------------------------------------

def test_uncovered_changed_lines_and_share(leerie, env):
    _commit(env["tree"], {
        "src/a.ts": A_NEW,
        "src/a.test.ts": ('import { g } from "./a";\n'
                          "// covers src/a.ts:5\n"),
        # A helper module under a test directory: neither production code
        # nor a test, so it is never run.
        "src/tests/helper.ts": "export const h = 1; // STMT\n"})
    rec = _measure(env)
    assert rec["measured"] is True
    assert rec["prods"] == ["src/a.ts"]
    assert rec["own_tests"] == ["src/a.test.ts"]
    assert rec["exec_changed"] == {"src/a.ts": 3}
    assert rec["uncovered"] == {"src/a.ts": [6, 8]}
    assert rec["share"] == round(2 / 3, 4)
    assert all("src/tests/helper.ts" not in r for r in _runs(env))
    # The baseline file is never left in the worktree.
    assert not (env["tree"] / leerie._COV_BASELINE_TEST).exists()
    assert _git(env["tree"], "status", "--porcelain") == ""


def test_a_failing_own_test_counts_for_nothing(leerie, env):
    _commit(env["tree"], {
        "src/a.ts": A_NEW,
        "src/a.test.ts": ('import { g } from "./a";\nFAIL\n'
                          "// covers src/a.ts:5\n// covers src/a.ts:6\n"
                          "// covers src/a.ts:8\n")})
    rec = _measure(env)
    assert rec["own_failed_twice"] == ["src/a.test.ts"]
    assert rec["uncovered"] == {"src/a.ts": [5, 6, 8]}
    assert rec["share"] == 1.0
    # run once with coverage, re-run once without: failed twice.
    assert _runs(env).count(["src/a.test.ts"]) == 2


def test_importing_test_settles_lines_but_a_mocking_one_does_not(leerie,
                                                                 env):
    # Tracked tests that predate the subtask (on the run branch): one
    # imports and executes line 6; one mocks the module away (and would
    # claim line 8).
    _commit(env["tree"], {
        "src/old.test.ts": ('import { f } from "./a";\n'
                            "// covers src/a.ts:6\n"),
        "src/mocked.test.ts": ('import { g } from "./a";\n'
                               'vi.mock("./a");\n// covers src/a.ts:8\n')},
        msg="pre-existing tests")
    # The run branch moves in the run repository, where leerie keeps it
    # (DESIGN §6 *A repository per committing tree (I6)*).
    _git(env["run_repo"], "branch", "-f", env["base"],
         _git(env["tree"], "rev-parse", "HEAD"))
    _commit(env["tree"], {
        "src/a.ts": A_NEW,
        "src/a.test.ts": 'import { g } from "./a";\n'})
    rec = _measure(env)
    assert rec["own_tests"] == ["src/a.test.ts"]
    assert rec["uncovered"] == {"src/a.ts": [5, 8]}
    assert rec["settled"] == {"src/a.ts": ["src/old.test.ts"]}
    assert all("src/mocked.test.ts" not in r for r in _runs(env))


def test_no_vitest_is_unmeasured(leerie, env):
    # The recipe installs no vitest into the view. The worker's own install
    # (the stand-in in its tree) is never measured through.
    env["st"].data["provision"] = {}
    assert (env["tree"] / "node_modules" / "@vitest").is_dir()
    _commit(env["tree"], {"src/a.ts": A_NEW})
    rec = _measure(env)
    assert rec["measured"] is False
    assert "vitest" in rec["why"]


def test_changed_line_numbers_read_the_hunk_headers(leerie, env):
    _commit(env["tree"], {"src/a.ts": A_NEW})
    # The base by commit, as leerie reads a subtask tree: its own
    # repository holds no run branch (DESIGN §6 *A repository per
    # committing tree (I6)*).
    base = leerie._branch_commit_for_tree(env["tree"], env["base"])
    got = _run(leerie._changed_line_numbers(env["tree"], base, "src/a.ts"))
    assert got == [4, 5, 6, 7, 8, 9]


def test_test_case_file_excludes_helpers(leerie):
    assert leerie._is_test_case_file("src/a.test.ts")
    assert leerie._is_test_case_file("tests/test_x.py")
    assert not leerie._is_test_case_file("src/tests/page-inventory.ts")
    assert leerie._is_test_file("src/tests/page-inventory.ts")
    assert leerie._is_test_case_file("x/y.ts", ["x/*.ts"])


# ---- the re-drive loop ------------------------------------------------------

def _redrive(env, settle):
    lr = env["leerie"]
    results = {"feat-001": {"subtask_id": "feat-001", "status": "complete",
                            "summary": "done"}}
    _run(lr._redrive_uncovered_subtasks(results, settle, env["st"],
                                        env["caps"], env["run_dir"]))
    return results, env["st"].data["coverage_redrive"]["feat-001"]


def test_redrive_closes_the_gap_and_round_two_says_why(leerie, env):
    _commit(env["tree"], {"src/a.ts": A_NEW,
                          "src/a.test.ts": 'import { g } from "./a";\n'})
    notes: list[str] = []

    async def settle(sid, note):
        notes.append(note)
        if len(notes) == 1:      # round 1 covers one line of three
            _commit(env["tree"], {"src/g.test.ts": (
                'import { g } from "./a";\n// covers src/a.ts:5\n')})
        else:                    # round 2 covers the rest
            _commit(env["tree"], {"src/g2.test.ts": (
                'import { g } from "./a";\n// covers src/a.ts:6\n'
                "// covers src/a.ts:8\n")})
        return {"subtask_id": sid, "status": "complete", "summary": "tests"}

    results, rec = _redrive(env, settle)
    assert len(notes) == 2
    assert "src/a.ts:5, src/a.ts:6, src/a.ts:8" in notes[0]
    assert "NOT ADDRESSED" not in notes[0]
    assert "round 2 of at most 2" in notes[1]
    assert ("NOT ADDRESSED by round 1: lines it was asked to cover are "
            "still executed by no test: src/a.ts:6, src/a.ts:8") in notes[1]
    assert rec["final"] == "covered"
    assert [r["round"] for r in rec["rounds"]] == [1, 2]
    assert rec["drawn"] == 2
    assert results["feat-001"]["summary"] == "tests"


@pytest.mark.covers("cap:coverage_uncovered_share")
def test_spent_budget_lists_untested_and_never_unconverges(leerie, env):
    _commit(env["tree"], {"src/a.ts": A_NEW})
    calls = []

    async def settle(sid, note):
        calls.append(note)
        return {"subtask_id": sid, "status": "complete", "summary": "noop"}

    results, rec = _redrive(env, settle)
    assert len(calls) == 2           # the shared counter's two rounds
    assert rec["final"] == "untested"
    assert rec["uncovered"] == {"src/a.ts": [5, 6, 8]}
    st = env["st"]
    assert st.data["subtask_status"]["feat-001"] == "complete"
    assert "feat-001" not in (st.data.get("unconverged_subtasks") or {})
    sec = leerie._format_pr_end_state_section(st.data)
    assert "- **feat-001**: `src/a.ts` lines 5, 6, 8" in sec


# ---- the coverage re-drive's own budget (DESIGN §13, #609) --------------------

def _noop_settle(calls: list[str]):
    async def settle(sid, note):
        calls.append(note)
        return {"subtask_id": sid, "status": "complete", "summary": "noop"}
    return settle


def test_coverage_rounds_leave_the_shared_counter_to_the_gating_redrives(
        leerie, env):
    """Two coverage rounds spend the coverage counter only: the delivery
    re-drive that comes later still finds both of the subtask's shared
    rounds (barnacle e49e97b0: an owner entered it with both spent on
    coverage, and the group holding an open defect was skipped `budget`)."""
    _commit(env["tree"], {"src/a.ts": A_NEW})
    calls: list[str] = []
    _results, rec = _redrive(env, _noop_settle(calls))
    st, caps = env["st"], env["caps"]
    assert len(calls) == 2
    assert rec["drawn"] == 2
    assert rec["final"] == "untested"
    assert (st.data.get("redrive_rounds") or {}).get("feat-001", 0) == 0
    assert leerie._redrive_allowed(st, caps, "feat-001") is True
    assert leerie._coverage_redrive_allowed(st, caps, "feat-001") is False
    # Persisted: a resume reads the same split.
    on_disk = json.loads((env["run_dir"] / "state.json").read_text())
    assert on_disk["coverage_redrive"]["feat-001"]["drawn"] == 2
    assert (on_disk.get("redrive_rounds") or {}).get("feat-001", 0) == 0


def test_a_spent_shared_counter_does_not_stop_the_coverage_redrive(
        leerie, env):
    """The converse: the gating re-drives' spent rounds are not the
    coverage re-drive's — it still takes its own two."""
    env["st"].data["redrive_rounds"] = {"feat-001": 2}
    _commit(env["tree"], {"src/a.ts": A_NEW})
    calls: list[str] = []
    _results, rec = _redrive(env, _noop_settle(calls))
    assert len(calls) == 2
    assert [r["round"] for r in rec["rounds"]] == [1, 2]
    assert env["st"].data["redrive_rounds"] == {"feat-001": 2}


@pytest.mark.covers("cap:coverage_redrive_rounds")
def test_coverage_rounds_are_bounded_by_their_own_cap(leerie, env):
    env["caps"]["coverage_redrive_rounds"] = 1
    env["caps"]["subtask_redrive_rounds"] = 5
    _commit(env["tree"], {"src/a.ts": A_NEW})
    calls: list[str] = []
    results, rec = _redrive(env, _noop_settle(calls))
    assert len(calls) == 1
    assert "round 1 of at most 1" in calls[0]
    assert results["feat-001"]["status"] == "complete"
    assert rec["drawn"] == 1 and rec["final"] == "untested"


def test_a_coverage_round_in_flight_charges_its_own_counter(leerie, env):
    """The write-ahead marker names the coverage counter's draw, so a crash
    hands back the coverage round, never a shared one."""
    _commit(env["tree"], {"src/a.ts": A_NEW})
    seen: list[dict] = []

    async def settle(sid, note):
        st_ = env["st"]
        seen.append({"mark": list(st_.data["redrive_in_flight"][sid]
                                  ["charges"]),
                     "open": sorted(st_.data.get("round_charges") or {})})
        return {"subtask_id": sid, "status": "complete", "summary": "noop"}

    _redrive(env, settle)
    path = ["coverage_redrive", "feat-001", "drawn"]
    want = [leerie._round_draw_id(path, n) for n in (1, 2)]
    assert [s_["mark"] for s_ in seen] == [[w] for w in want]
    assert [s_["open"] for s_ in seen] == [[w] for w in want]
    # Re-open the last round's charge as a crash would leave it: the refund
    # takes the coverage count back, and the shared counter is untouched.
    st = env["st"]
    st.data["round_charges"] = {want[1]: {"cells": [{"path": path, "n": 2}]}}
    assert leerie._refund_round_charges(st, [want[1]]) == [want[1]]
    assert st.data["coverage_redrive"]["feat-001"]["drawn"] == 1
    assert (st.data.get("redrive_rounds") or {}).get("feat-001", 0) == 0


@pytest.mark.covers("cap:coverage_uncovered_share")
def test_below_threshold_is_not_redriven(leerie, env):
    env["caps"]["coverage_uncovered_share"] = 0.7    # 2/3 unexecuted < 0.7
    _commit(env["tree"], {"src/a.ts": A_NEW, "src/a.test.ts": (
        'import { g } from "./a";\n// covers src/a.ts:5\n')})

    async def settle(sid, note):
        raise AssertionError("must not re-drive below the threshold")

    _results, rec = _redrive(env, settle)
    assert rec["final"] == "covered" and rec["rounds"] == []


def test_a_redrive_that_does_not_complete_is_rolled_back(leerie, env):
    _commit(env["tree"], {"src/a.ts": A_NEW})
    done_at = _git(env["tree"], "rev-parse", "HEAD")

    async def settle(sid, note):
        _commit(env["tree"], {"src/a.ts": "broken\n"})
        env["st"].data["subtask_status"][sid] = "blocked"
        env["st"].data["blocked"] = {sid: {"reason": "x"}}
        return {"subtask_id": sid, "status": "blocked", "blocker": "gave up"}

    results, rec = _redrive(env, settle)
    assert _git(env["tree"], "rev-parse", "HEAD") == done_at
    assert results["feat-001"]["status"] == "complete"
    assert env["st"].data["subtask_status"]["feat-001"] == "complete"
    assert "blocked" not in env["st"].data
    assert rec["final"] == "rolled_back"
    assert rec["rolled_back"] == {"status": "blocked", "reason": "gave up"}
    (row,) = env["st"].data["round_rollbacks"]
    assert (row["worker"], row["label"]) == ("coverage re-drive",
                                            "feat-001 round 1")
    assert row["reason"] == "it ended blocked: gave up"
    assert row["pre_sha"] == done_at


def test_settled_record_is_skipped_on_resume(leerie, env):
    env["st"].data["coverage_redrive"] = {"feat-001": {"final": "covered"}}
    _commit(env["tree"], {"src/a.ts": A_NEW})

    async def settle(sid, note):
        raise AssertionError("resume must not re-measure a settled sid")

    _redrive(env, settle)
    assert env["runs"] == []


# ---- typed gaps ---------------------------------------------------------------

def _gap(gap, paths, settle_by="test"):
    return {"kind": "untested_change", "detail": f"{gap} on {paths}",
            "source": "implementer", "gap": gap, "where_paths": paths,
            "settle_by": settle_by, "addressed": False}


def test_test_missing_settles_on_a_passing_importing_test(leerie, env):
    _commit(env["tree"], {"src/a.ts": A_NEW, "src/a.test.ts": (
        'import { g } from "./a";\n// covers src/a.ts:5\n'
        "// covers src/a.ts:6\n// covers src/a.ts:8\n")})
    env["st"].data["risk_register"] = {"feat-001": [
        _gap("test_missing", ["src/a.ts"]),
        _gap("test_weak", ["src/a.ts"]),
        _gap("test_missing", [])]}   # no verified path: triggers nothing
    gaps = _run(leerie._settle_typed_gaps(
        "feat-001", env["tree"], env["st"], env["caps"],
        base_ref=leerie._compute_run_branch(env["st"].run_id),
        redrive_changed=set()))
    assert [(g["gap"], g["settled"]) for g in gaps] == [
        ("test_missing", True), ("test_weak", False)]
    assert gaps[0]["how"] == "src/a.test.ts imports it and passes"


def test_an_open_typed_gap_redrives_even_when_lines_are_covered(leerie,
                                                                env):
    _commit(env["tree"], {"src/a.ts": A_NEW, "src/a.test.ts": (
        'import { g } from "./a";\n// covers src/a.ts:5\n'
        "// covers src/a.ts:6\n// covers src/a.ts:8\n")})
    env["st"].data["risk_register"] = {"feat-001": [
        _gap("test_weak", ["src/a.ts"])]}
    notes = []

    async def settle(sid, note):
        notes.append(note)
        _commit(env["tree"], {"src/a.test.ts": (
            'import { g } from "./a";\n// covers src/a.ts:5\n'
            "// covers src/a.ts:6\n// covers src/a.ts:8\n// stronger\n")})
        return {"subtask_id": sid, "status": "complete", "summary": "s"}

    _results, rec = _redrive(env, settle)
    assert len(notes) == 1
    assert "- [test_weak] test_weak on ['src/a.ts'] (where: src/a.ts)" \
        in notes[0]
    # The re-drive changed a test importing the file, which passes.
    assert rec["final"] == "covered"


# ---- one evaluation measures each thing once (#955) ---------------------------
#
# DESIGN §9 *Changed lines no test executes are re-driven*: within one
# evaluation a measurement is identified by what it measures, never by the
# step that asks — a typed gap's settle reads the pass status the detector's
# own and settle runs already measured on the tree, and runs only the files
# none of them ran.

def _evaluate(env) -> dict:
    return _run(env["leerie"]._evaluate_subtask_coverage(
        "feat-001", env["st"], env["caps"], env["run_dir"]))


def test_a_gap_whose_tests_were_measured_runs_nothing_again(leerie, env):
    # The own test executes line 5 only, so the importing-test settle runs
    # `src/old.test.ts`; the gap's candidates are exactly those two files.
    _commit(env["tree"], {"src/a.ts": A_NEW, "src/a.test.ts": (
        'import { g } from "./a";\n// covers src/a.ts:5\n')})
    env["st"].data["risk_register"] = {"feat-001": [
        _gap("test_missing", ["src/a.ts"])]}
    rec = _evaluate(env)
    assert rec["measured"] is True, rec
    assert rec["uncovered"] == {"src/a.ts": [6, 8]}
    assert [(g["settled"], g["how"]) for g in rec["gaps"]] == [
        (True, "src/a.test.ts imports it and passes")]
    # Baseline, own, settle — and no fourth run: on main the gap re-ran
    # ["src/a.test.ts", "src/old.test.ts"] on the same tree.
    assert env["runs"] == [[leerie._COV_BASELINE_TEST], ["src/a.test.ts"],
                           ["src/old.test.ts"]]


def test_a_gap_runs_only_the_test_files_no_measurement_ran(leerie, env):
    # The own test executes every changed line, so no settle runs: of the
    # gap's two candidates only `src/old.test.ts` is unmeasured.
    _commit(env["tree"], {"src/a.ts": A_NEW, "src/a.test.ts": (
        'import { g } from "./a";\n// covers src/a.ts:5\n'
        "// covers src/a.ts:6\n// covers src/a.ts:8\n")})
    env["st"].data["risk_register"] = {"feat-001": [
        _gap("test_missing", ["src/a.ts"])]}
    rec = _evaluate(env)
    assert rec["uncovered"] == {} and rec["settled"] == {}
    assert [(g["settled"], g["how"]) for g in rec["gaps"]] == [
        (True, "src/a.test.ts imports it and passes")]
    assert env["runs"] == [[leerie._COV_BASELINE_TEST], ["src/a.test.ts"],
                           ["src/old.test.ts"]]


def test_a_file_that_failed_twice_stays_failed_without_a_rerun(leerie,
                                                               env):
    # The own test fails twice (B*), so every changed line stays open and
    # the settle runs `src/old.test.ts`. The gap reads both verdicts: the
    # failing file is never run a third time nor counted as passing, and
    # the gap settles on the importer.
    _commit(env["tree"], {"src/a.ts": A_NEW, "src/a.test.ts": (
        'import { g } from "./a";\n// covers src/a.ts:5\n// FAIL\n')})
    env["st"].data["risk_register"] = {"feat-001": [
        _gap("test_missing", ["src/a.ts"])]}
    rec = _evaluate(env)
    assert rec["own_failed_twice"] == ["src/a.test.ts"]
    assert [(g["settled"], g["how"]) for g in rec["gaps"]] == [
        (True, "src/old.test.ts imports it and passes")]
    assert env["runs"] == [[leerie._COV_BASELINE_TEST], ["src/a.test.ts"],
                           ["src/a.test.ts"], ["src/old.test.ts"]]


def test_typecheck_gap_needs_the_file_in_tscs_own_list(leerie, env):
    tree = env["tree"]
    (tree / "tsconfig.json").write_text("{}")
    tsc = tree / "node_modules" / ".bin" / "tsc"
    tsc.write_text("#!/bin/sh\necho \"$PWD/src/a.ts\"\nexit 0\n")
    tsc.chmod(0o755)
    _commit(tree, {"src/a.ts": A_NEW, "src/b.ts": "x\n"})
    lr = env["leerie"]
    assert _run(lr._tsc_lists_paths(tree, ["src/a.ts"], st=env["st"],
                                    caps=env["caps"], sid="feat-001"))
    # Passing, but src/b.ts is outside the axis's own file list.
    assert not _run(lr._tsc_lists_paths(tree, ["src/a.ts", "src/b.ts"],
                                        st=env["st"], caps=env["caps"],
                                        sid="feat-001"))
    tsc.write_text("#!/bin/sh\necho \"$PWD/src/a.ts\"\nexit 2\n")
    assert not _run(lr._tsc_lists_paths(tree, ["src/a.ts"], st=env["st"],
                                        caps=env["caps"], sid="feat-001"))


def test_coverage_cap_is_registered(leerie):
    assert leerie.DEFAULT_CAPS["coverage_uncovered_share"] == 0.25
    assert leerie.DEFAULT_CAPS["coverage_redrive_rounds"] == 2
    assert "coverage_redrive" in leerie.STATE_FIELDS


# ---- a settle leerie will not run is unmeasured, never open (#1076) ----------
#
# DESIGN §9 *Changed lines no test executes are re-driven*: on three runs of a
# task forbidding `vitest run`, every gap's settle was refused by the gate and
# read as open, so it fired coverage rounds no worker (its runs denied too) and
# no settle (refused again) could close; the line measurement read the refused
# runs as every test failing.

_FORBID_VITEST = {"entries": [{"command": "vitest run", "scope": "any",
                               "evidence_quote": "never vitest run"}]}
# A scoped runner leerie may run: fails when a named file holds FAIL.
_SCOPED = ("import sys\n"
           "sys.exit(1 if any('FAIL' in open(f).read() for f in "
           "sys.argv[1:]) else 0)\n")


def _forbid_vitest(env, tmp_path, **extra) -> None:
    """The task forbids `vitest run`. The view's install is a script file,
    so the gate reads its argv, never a `-c` body naming vitest."""
    installer = tmp_path / "install_fake.py"
    installer.write_text(
        "import os, shutil, sys\n"
        "os.makedirs('node_modules/.bin', exist_ok=True)\n"
        "shutil.copy(sys.argv[1], 'node_modules/.bin/vitest')\n"
        "os.chmod('node_modules/.bin/vitest', 0o755)\n"
        "os.makedirs('node_modules/@vitest/coverage-v8', exist_ok=True)\n")
    st = env["st"]
    st.data["provision"]["recipe"][0]["command"] = [
        sys.executable, str(installer), str(tmp_path / "fake-vitest")]
    st.data["process_constraints"] = {**_FORBID_VITEST, **extra}


def _scoped_runner(env, tmp_path) -> None:
    script = tmp_path / "scoped.py"
    script.write_text(_SCOPED)
    cfg = env["repo"] / ".leerie" / "config.toml"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text(f'test_files_scoped = "{sys.executable} {script} '
                   '{test_files}"\n')


def _shell_runs(env, monkeypatch) -> list[str]:
    """Every `bash -c` command leerie launches confined."""
    lr = env["leerie"]
    cmds: list[str] = []
    inner = lr._run_contained

    async def rec(argv, **kw):
        if list(argv[:2]) == ["bash", "-c"]:
            cmds.append(argv[2])
        return await inner(argv, **kw)
    monkeypatch.setattr(lr, "_run_contained", rec)
    return cmds


def _settle_gaps(env) -> list[dict]:
    return _run(env["leerie"]._settle_typed_gaps(
        "feat-001", env["tree"], env["st"], env["caps"],
        base_ref=env["leerie"]._compute_run_branch(env["st"].run_id),
        redrive_changed=set()))


_OWN_TEST = {"src/a.ts": A_NEW, "src/a.test.ts": (
    'import { g } from "./a";\n// covers src/a.ts:5\n'
    "// covers src/a.ts:6\n// covers src/a.ts:8\n")}


def test_a_forbidden_settle_with_no_runner_left_is_unmeasured(leerie, env,
                                                             tmp_path):
    _commit(env["tree"], _OWN_TEST)
    _forbid_vitest(env, tmp_path)
    env["st"].data["risk_register"] = {"feat-001": [
        _gap("test_missing", ["src/a.ts"])]}
    [row] = _settle_gaps(env)
    assert (row["checkable"], row["settled"], row["skip_kind"]) == (
        False, False, "no_scoped_runner")
    assert row["how"].startswith("not run: the task forbids `vitest run`")
    assert env["runs"] == []        # nothing refused was launched


def test_a_forbidden_line_measurement_is_unmeasured_not_failed(leerie,
                                                                env,
                                                                tmp_path):
    _commit(env["tree"], _OWN_TEST)
    _forbid_vitest(env, tmp_path)
    rec = _measure(env)
    assert rec == {"measured": False,
                   "why": "not run — the task forbids `vitest run`",
                   "skip_kind": "forbidden_by_task"}
    assert env["runs"] == []


def test_an_unmeasurable_gap_fires_no_round_and_reaches_the_pr(leerie, env,
                                                               tmp_path):
    _commit(env["tree"], _OWN_TEST)
    _forbid_vitest(env, tmp_path)
    env["st"].data["risk_register"] = {"feat-001": [
        _gap("test_missing", ["src/a.ts"])]}
    calls: list[str] = []
    _results, rec = _redrive(env, _noop_settle(calls))
    assert calls == []
    assert rec.get("drawn", 0) == 0 and rec["rounds"] == []
    assert rec["final"] == "unmeasured"
    assert [(g["gap"], g["skip_kind"]) for g in rec["unmeasured_gaps"]] == [
        ("test_missing", "no_scoped_runner")]
    groups = leerie._pr_not_verified(env["st"].data, lambda _s: True)
    [line] = groups["Reported test gaps the run could not measure"]
    assert line.startswith("- [ ] **feat-001**: [test_missing] "
                           "test_missing on ['src/a.ts']")
    assert "the task forbids `vitest run`" in line


def test_a_forbidden_settle_uses_the_scoped_runner(leerie, env, tmp_path,
                                                   monkeypatch):
    _commit(env["tree"], _OWN_TEST)
    _scoped_runner(env, tmp_path)
    _forbid_vitest(env, tmp_path)
    env["st"].data["risk_register"] = {"feat-001": [
        _gap("test_missing", ["src/a.ts"])]}
    cmds = _shell_runs(env, monkeypatch)
    [row] = _settle_gaps(env)
    assert (row["checkable"], row["settled"], row["how"]) == (
        True, True, "its scoped runner passed over src/a.test.ts, "
        "src/old.test.ts")
    assert len(cmds) == 1 and cmds[0].endswith(
        "src/a.test.ts src/old.test.ts")
    assert env["runs"] == []


def test_the_scoped_settle_runs_no_test_that_is_not_evidence(
        leerie, env, tmp_path, monkeypatch):
    """#1396 on the scoped runner's path: the run's own src/a.test.ts has no
    case that fails on the base, so the settle runs only the existing
    src/old.test.ts, and names the other in the row."""
    _commit(env["tree"], _OWN_TEST)
    _scoped_runner(env, tmp_path)
    _forbid_vitest(env, tmp_path)
    env["st"].data["risk_register"] = {"feat-001": [
        _gap("test_missing", ["src/a.ts"])]}
    asked: list[str] = []

    async def base_status(st, caps, tree, base_ref, **kw):
        asked.append(base_ref)
        return {"measured": True, "files": {"src/a.test.ts": {
            "cases": {"src/a.test.ts :: k": "passes"}, "unchanged": []}}}
    monkeypatch.setattr(leerie, "_run_written_case_base_status", base_status)
    cmds = _shell_runs(env, monkeypatch)
    [row] = _settle_gaps(env)
    assert (row["settled"], row["how"], row["uncounted"]) == (
        True, "its scoped runner passed over src/old.test.ts",
        {"src/a.test.ts": ["passes"]})
    assert len(cmds) == 1 and "src/a.test.ts" not in cmds[0]
    assert asked == [leerie._compute_run_branch(env["st"].run_id)]


def test_the_scoped_settle_runs_only_touched_tests_under_the_limit(
        leerie, env, tmp_path, monkeypatch):
    # src/old.test.ts imports src/a.ts but the run never touched it.
    _commit(env["tree"], _OWN_TEST)
    _scoped_runner(env, tmp_path)
    _forbid_vitest(env, tmp_path, test_selection_limit={
        "limit": "touched_only", "evidence_quote": "only touched tests"})
    env["st"].data["risk_register"] = {"feat-001": [
        _gap("test_missing", ["src/a.ts"])]}
    cmds = _shell_runs(env, monkeypatch)
    [row] = _settle_gaps(env)
    assert (row["settled"], row["how"]) == (
        True, "its scoped runner passed over src/a.test.ts")
    assert len(cmds) == 1 and "src/old.test.ts" not in cmds[0]


def test_a_scoped_settle_that_fails_twice_stays_open(leerie, env, tmp_path,
                                                     monkeypatch):
    _commit(env["tree"], {"src/a.ts": A_NEW, "src/a.test.ts": (
        'import { g } from "./a";\n// FAIL\n')})
    _scoped_runner(env, tmp_path)
    _forbid_vitest(env, tmp_path)
    env["st"].data["risk_register"] = {"feat-001": [
        _gap("test_missing", ["src/a.ts"])]}
    cmds = _shell_runs(env, monkeypatch)
    [row] = _settle_gaps(env)
    assert (row["checkable"], row["settled"], row["skip_kind"]) == (
        True, False, "")
    assert len(cmds) == 2           # B*: one re-run before it counts


def _launches(env, monkeypatch) -> list[list[str]]:
    """Every argv leerie launches confined."""
    lr = env["leerie"]
    argvs: list[list[str]] = []
    inner = lr._run_contained

    async def rec(argv, **kw):
        argvs.append([str(a) for a in argv])
        return await inner(argv, **kw)
    monkeypatch.setattr(lr, "_run_contained", rec)
    return argvs


def test_a_forbidden_typecheck_settle_is_unmeasured(leerie, env, tmp_path,
                                                    monkeypatch):
    # The view's install puts a passing tsc there too; the task forbids it.
    installer = tmp_path / "install_tsc.py"
    installer.write_text(
        "import os, sys\n"
        "os.makedirs('node_modules/.bin', exist_ok=True)\n"
        "p = 'node_modules/.bin/tsc'\n"
        "open(p, 'w').write('#!/bin/sh\\nexit 0\\n')\n"
        "os.chmod(p, 0o755)\n")
    st = env["st"]
    st.data["provision"]["recipe"][0]["command"] = [sys.executable,
                                                   str(installer)]
    st.data["process_constraints"] = {"entries": [{
        "command": "tsc", "scope": "any", "evidence_quote": "never tsc"}]}
    st.data["risk_register"] = {"feat-001": [
        _gap("test_missing", ["src/a.ts"], settle_by="typecheck")]}
    _commit(env["tree"], {"src/a.ts": A_NEW, "tsconfig.json": "{}\n"})
    argvs = _launches(env, monkeypatch)
    [row] = _settle_gaps(env)
    # On the code before #1076 the gap came back checkable, so open.
    assert (row["checkable"], row["settled"]) == (False, False)
    assert (row["skip_kind"], row["how"]) == (
        "forbidden_by_task", "not run: the task forbids `tsc`")
    assert not [a for a in argvs if a and a[0].endswith("/tsc")]


def test_a_forbidden_install_settle_is_unmeasured(leerie, env, monkeypatch):
    st = env["st"]
    st.data["provision"]["recipe"][0]["command"] = [
        "pnpm", "install", "--frozen-lockfile"]
    st.data["process_constraints"] = {"entries": [{
        "command": "pnpm install", "scope": "any",
        "evidence_quote": "never pnpm install"}]}
    st.data["risk_register"] = {"feat-001": [
        _gap("test_missing", ["src/a.ts"], settle_by="install")]}
    _commit(env["tree"], {"src/a.ts": A_NEW})
    argvs = _launches(env, monkeypatch)
    [row] = _settle_gaps(env)
    # On the code before #1076 the gap came back checkable, so open.
    assert (row["checkable"], row["settled"]) == (False, False)
    assert (row["skip_kind"], row["how"]) == (
        "forbidden_by_task", "not run: the task forbids `pnpm install`")
    assert not [a for a in argvs if a[:2] == ["pnpm", "install"]]


# ---- a re-drive's settle keeps the risks earlier passes disclosed (#1395) ----
#
# DESIGN §9 *A subtask's risks outlive the pass that disclosed them*. Every
# pass runs through the REAL `_settle_subtask` (its implementer and
# conformance phase stubbed), so the register the evaluation reads is the
# one the producer wrote — the tests above set it by hand and cannot see it.

_CONTRACT_WEAK = {"kind": "external_contract_assumption",
                  "detail": "relies on a fixed list of filler words",
                  "gap": "test_weak", "where_paths": ["src/a.ts"],
                  "where": "src/a.ts"}


def _real_settle(env, monkeypatch, passes: list[dict]):
    """`settle(sid, note)` running the real `_settle_subtask`, each call
    taking the next `passes` entry: `commit` (files the implementer
    commits), `risks` (its `self_reported_risks`), `dispositions` and
    `conf_evidence` (the conformer's `production_evidence`)."""
    lr = env["leerie"]
    seen: list[dict] = []

    async def _impl(sid, leerie_dir, caps, st, models, efforts,
                    continuation=False, note=""):
        p = passes[len(seen)]
        seen.append(p)
        _commit(env["tree"], p["commit"])
        return {"subtask_id": sid, "status": "complete", "summary": "did it",
                "confidence": {"root_cause": 9.5, "solution": 9.5,
                               "basis": "ran it", "falsifiers_tested": ["x"],
                               "contradictions_reconciled": []},
                "production_evidence": {"exercised": True, "how": "ran it",
                                        "observed": "ok"},
                "self_reported_risks": p.get("risks", [])}

    async def _conf(sid, leerie_dir, worktree, subtask, caps, st, models,
                    efforts, impl_res=None):
        p = seen[-1]
        # What the real conformance phase hands its conformer.
        p["challenge"] = lr._format_self_reported_risks(lr._open_risks(
            (st.data.get("risk_register") or {}).get(sid), impl_res))
        out = {"subtask_id": sid, "solution_defects": [], "file_updates": [],
               "risk_dispositions": p.get("dispositions", [])}
        if p.get("conf_evidence"):
            out["production_evidence"] = p["conf_evidence"]
        return out, [], None
    monkeypatch.setattr(lr, "_run_implementer", _impl)
    monkeypatch.setattr(lr, "_run_conformance_phase", _conf)
    models = {w: "sonnet" for w in lr.WORKER_TYPES}

    async def settle(sid, note):
        with lr._bound_subtask(env["run_dir"], sid):
            return await lr._settle_subtask(sid, env["run_dir"], env["caps"],
                                            env["st"], models, {},
                                            redrive_note=note)
    return settle, seen


def test_a_redrive_settle_keeps_the_risk_the_first_pass_disclosed(
        leerie, env, monkeypatch):
    """The first pass discloses a `test_weak` contract risk its conformer
    accepts; the coverage re-drive's pass strengthens the test and
    discloses nothing. The entry survives the re-drive's settle, is put to
    its conformer again, settles by its own rule (a test the re-drive
    changed, importing the file, passes) and still reaches the contract
    check. On main the re-drive's settle rewrote the register from its own
    pass: `last.gaps` was [] and `_contract_risks` returned nothing."""
    covering = ('import { g } from "./a";\n// covers src/a.ts:5\n'
                "// covers src/a.ts:6\n// covers src/a.ts:8\n")
    settle, seen = _real_settle(env, monkeypatch, [
        {"commit": {"src/a.ts": A_NEW, "src/a.test.ts": covering},
         "risks": [_CONTRACT_WEAK], "dispositions": ["accepted"]},
        {"commit": {"src/a.test.ts": covering + "// asserts the readout\n"},
         "conf_evidence": {"exercised": False,
                           "unexercisable_reason": "no real browser"}}])
    first = _run(settle("feat-001", None))
    assert first["status"] == "complete", first
    reg = env["st"].data["risk_register"]["feat-001"]
    assert [(e["kind"], e["disposition"]) for e in reg] == [
        ("external_contract_assumption", "accepted")]

    results, rec = _redrive(env, settle)
    assert results["feat-001"]["status"] == "complete", results
    assert len(seen) == 2
    # Put to the re-drive's conformer, though its implementer said nothing.
    assert "relies on a fixed list of filler words" in seen[1]["challenge"]
    reg = env["st"].data["risk_register"]["feat-001"]
    assert [(e["kind"], e["source"], e["gap"]) for e in reg] == [
        ("external_contract_assumption", "implementer", "test_weak"),
        ("unexercised_behavior", "conformer", "test_missing")]
    assert reg[0]["where_paths"] == ["src/a.ts"]
    assert reg[0]["addressed"] is False
    # Its gap settled by its own rule, not by vanishing.
    assert [(g["gap"], g["settled"], g["how"]) for g in rec["last"]["gaps"]] \
        == [("test_weak", True, "src/a.test.ts imports it and passes")]
    assert rec["final"] == "covered"
    assert [(k, sid, i) for k, sid, i, _r in leerie._contract_risks(
        env["st"])] == [("feat-001#0", "feat-001", 0)]


def test_a_rolled_back_coverage_round_takes_its_risks_back(leerie, env):
    """A re-drive round that does not end `complete` is rolled back, and the
    risks its pass disclosed about the commits rolled back go with them: the
    register is the one the round started from."""
    _commit(env["tree"], {"src/a.ts": A_NEW})
    before = [dict(_gap("test_weak", ["src/a.ts"]), disposition="accepted")]
    env["st"].data["risk_register"] = {"feat-001": [dict(before[0])]}

    async def settle(sid, note):
        _commit(env["tree"], {"src/b.ts": "export const b = 1; // STMT\n"})
        env["st"].data["risk_register"][sid].append(
            _gap("test_missing", ["src/b.ts"]))
        return {"subtask_id": sid, "status": "blocked", "blocker": "stuck"}

    _results, rec = _redrive(env, settle)
    assert rec["final"] == "rolled_back"
    assert env["st"].data["risk_register"]["feat-001"] == before
