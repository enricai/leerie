"""A round's checks run cheapest first (DESIGN §8 *A round's checks run
cheapest first*; issue #710).

Three rounds in three runs were rolled back only for a red lint or typecheck
that took minutes, after test closures of 68 minutes, 76 minutes and 2 h 26
minutes had run first, none of which fed the verdict. Here the same shape runs
for real: a real git repo, the real acceptance gate and the real re-drive, a
real pytest closure (one slow test file), real merge checks (a script), real
B* reruns. Only `claude_p` (the workers), the broker cgroup, the host-pressure
gate and the held-out sets' evaluator in the re-drive are stubbed. The
observers are pass-throughs: `_measure_blt` (which test runs happened) and
`_ci_measure` (which merge-check runs happened).
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

from tests.conftest import HAS_TREESITTER
from tests.conftest import run_git_cwd_first_stdout as _git
from tests.test_acceptance_gate import (FIXED, _caps, _make_sets, _repo,
                                        _st, _staging)
from tests.test_kept_rounds_keep_merge_checks_green import (
    GREEN, RED, _quiet_ci, _redrive_world)
from tests.test_round_charge_refund import (_die, _disk, _forked,
                                            _reload_world)

# The closure: one test file importing the changed module, slow enough that
# its recorded duration outweighs the merge checks' recorded wall.
SLOW_TEST = ("import time\n\nimport calc\n\n\n"
             "def test_slow():\n    time.sleep(3)\n"
             "    assert callable(calc.add)\n")
BREAKS = FIXED + "\n# BREAKS_BUILD\n"
BUILD = ("import pathlib, sys\n"
         "sys.exit(1 if 'BREAKS_BUILD' in pathlib.Path('calc.py').read_text()"
         " else 0)\n")


def _spy(leerie, monkeypatch) -> tuple[list[tuple[str, str]], list[str]]:
    """(tests-axis runs as (label_prefix, command), merge-check measurement
    labels), both observed through the real functions."""
    tests: list[tuple[str, str]] = []
    checks: list[str] = []
    real_blt, real_measure = leerie._measure_blt, leerie._ci_measure

    async def blt(axis, cmd, tree, **kw):
        if axis == "tests":
            tests.append((kw.get("label_prefix") or "", cmd))
        return await real_blt(axis, cmd, tree, **kw)

    async def measure(st, caps, wt, recs, *, label):
        checks.append(label)
        return await real_measure(st, caps, wt, recs, label=label)
    monkeypatch.setattr(leerie, "_measure_blt", blt)
    monkeypatch.setattr(leerie, "_ci_measure", measure)
    return tests, checks


def _acceptance(leerie, tmp_path, monkeypatch, *, check_wall: float,
                gate_raises: bool = False):
    repo, _ = _repo(tmp_path)
    (repo / "test_slow.py").write_text(SLOW_TEST)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "a slow test")
    head = _git(repo, "rev-parse", "HEAD")
    st = _st(leerie, tmp_path, repo, head, working_branch="main")
    staging = _staging(st, repo)
    st.data["acceptance"] = {"sets": _make_sets(leerie, st, 1)}
    script = tmp_path / "build.py"
    script.write_text(BUILD)
    # What the baseline recorded: the check's wall, and its tree's
    # preparation.
    st.data["ci_parity"] = {"baseline_done": True, "base_sha": head,
                            "prepare_sec": 0.0,
                            "checks": [{
                                "id": "build", "kind": "build", "cwd": ".",
                                "env": [], "prerequisites": [],
                                "requires": [], "strict_argv": [],
                                "argv": [sys.executable, str(script)],
                                "selected": True, "gate": "plain",
                                "base": {"rc": 0, "wall_sec": check_wall}}]}
    st.save()
    caps = _caps(leerie, 1)
    _quiet_ci(leerie, monkeypatch, caps)

    async def unchanged(st, caps, models, efforts, staging, final, sha,
                        **_kw):
        return final
    monkeypatch.setattr(leerie, "_acceptance_audit_and_rewrite", unchanged)
    fixers = [lambda wt: ((wt / "calc.py").write_text(BREAKS),
                          _git(wt, "commit", "-qam", "conformer: fix, break")),
              lambda wt: ((wt / "calc.py").write_text(FIXED),
                          _git(wt, "commit", "-qam", "conformer: fix add"))]

    async def workers(**kw):
        assert kw["schema_key"] == "conformer"
        fixers.pop(0)(Path(kw["cwd"]))
        return {}
    monkeypatch.setattr(leerie, "claude_p", workers)
    if gate_raises:
        # The round worker's gate (DESIGN §8 *A round's worker sees the
        # merge checks its commit broke*) is the first measurement of round
        # 1's commit; it raising leaves that commit unmeasured.
        real_round = leerie._ci_round_regressions
        calls: list[str] = []

        async def round_checks(st, caps, staging, pre, post, *, label):
            calls.append(label)
            if calls == ["acceptance-r1"]:
                raise OSError("no worktree")
            return await real_round(st, caps, staging, pre, post,
                                    label=label)
        monkeypatch.setattr(leerie, "_ci_round_regressions", round_checks)
    tests, checks = _spy(leerie, monkeypatch)
    asyncio.run(leerie._run_acceptance_gate(
        st.run_dir, st, caps, {"conformer": "sonnet"}, {"conformer": "low"}))
    return st, staging, tests, checks


def _round_runs(tests: list[tuple[str, str]], label: str) -> list[str]:
    return [cmd for lp, cmd in tests if lp.startswith(f"{label}-")]


def test_a_cheap_red_check_rejects_an_acceptance_round_before_its_tests(
        leerie, tmp_path, monkeypatch):
    st, staging, tests, checks = _acceptance(leerie, tmp_path, monkeypatch,
                                             check_wall=0.01)
    # The start was measured, and with it the slow file's duration.
    assert st.data["test_file_durations"]["test_slow.py"] >= 3
    r1, r2 = st.data["acceptance"]["gate"]["rounds"]
    assert r1["rolled_back"] is True
    assert r1["rollback_reason"].startswith(
        "turned the repository's merge check(s) red: build")
    assert [b["id"] for b in r1["ratchet"]["merge_checks_broke"]] == ["build"]
    # The round's tests never ran: the build decided it first.
    assert _round_runs(tests, "acceptance-r1") == []
    # Its checks ran once on its commit, and the ratchet read them.
    assert checks.count("acceptance-r1-post") == 1
    assert r1["ratchet"]["merge_checks"]["post_sha"] == r1["sha"]
    # The kept round: checks first (green), then its tests, its checks
    # measured once.
    assert not r2.get("rollback_reason")
    assert _round_runs(tests, "acceptance-r2") != []
    assert checks.count("acceptance-r2-post") == 1
    assert r2["ratchet"]["merge_checks"]["broke"] == []
    assert "BREAKS_BUILD" not in (staging / "calc.py").read_text()


def test_a_check_that_costs_more_than_the_tests_keeps_its_place(
        leerie, tmp_path, monkeypatch):
    # The order is a question only for a commit nothing has measured yet:
    # here the round's gate raised on it.
    st, _staging_, tests, checks = _acceptance(leerie, tmp_path, monkeypatch,
                                               check_wall=10_000.0,
                                               gate_raises=True)
    r1 = st.data["acceptance"]["gate"]["rounds"][0]
    # Rolled back for the same check, after its tests, as before.
    assert r1["rolled_back"] is True
    assert r1["rollback_reason"].startswith(
        "turned the repository's merge check(s) red: build")
    assert _round_runs(tests, "acceptance-r1") != []
    assert checks.count("acceptance-r1-post") == 1


def test_a_check_its_gate_measured_decides_first_whatever_it_costs(
        leerie, tmp_path, monkeypatch):
    """The round worker's gate already measured the commit (DESIGN §8 *A
    round's worker sees the merge checks its commit broke*): its red check is
    the early result at no further cost, so the round's tests never run,
    however much the check cost."""
    st, _staging_, tests, checks = _acceptance(leerie, tmp_path, monkeypatch,
                                               check_wall=10_000.0)
    r1 = st.data["acceptance"]["gate"]["rounds"][0]
    assert r1["rolled_back"] is True
    assert r1["rollback_reason"].startswith(
        "turned the repository's merge check(s) red: build")
    assert _round_runs(tests, "acceptance-r1") == []
    assert checks.count("acceptance-r1-post") == 1
    assert r1["ratchet"]["merge_checks"]["post_sha"] == r1["sha"]


def test_the_recorded_cost_is_the_newest_measurement_else_the_baseline(
        leerie, tmp_path):
    st = leerie.State(tmp_path / "state", "run-c", repo_root=tmp_path)
    rec = {"id": "lint", "selected": True, "gate": "plain",
           "base": {"rc": 0, "wall_sec": 40.0}}
    rec2 = {"id": "types", "selected": True, "gate": "plain",
            "base": {"rc": 0, "wall_sec": 60.0}}
    st.data["ci_parity"] = {"checks": [rec, rec2], "prepare_sec": 7.0}
    assert leerie._ci_recorded_sec(st) == 107.0
    leerie._ci_remember(st, "a" * 40, {"lint": {"wall_sec": 4.0},
                                       "types": {"wall_sec": 6.0}},
                        "repair r1", 1.5)
    assert leerie._ci_recorded_sec(st) == 11.5
    # A measurement missing a check is no record of the checks' cost.
    leerie._ci_remember(st, "b" * 40, {"lint": {"wall_sec": 1.0}},
                        "repair r2", 0.5)
    assert leerie._ci_recorded_sec(st) == 11.5
    rec2["base"].pop("wall_sec")
    st.data["ci_parity"].pop("measured")
    assert leerie._ci_recorded_sec(st) is None
    st.data["test_file_durations"] = {"a.py": 2.5, "b.py": 4.0}
    assert leerie._planned_test_sec(st, ["a.py", "c.py"]) == 2.5
    assert leerie._planned_test_sec(st, None) == 6.5


# --- the re-drive ----------------------------------------------------------

# Four real checks and their tree's preparation: seconds, as recorded here;
# the slow test outweighs them by its own recorded duration.
REDRIVE_SLOW_SEC = 15

def _slow_redrive_world(leerie, tmp_path, monkeypatch, *,
                        comment_only: bool):
    """A re-drive World whose test closure is one real slow file and whose
    four merge checks cost far less, with the group's edit queued."""
    real_ids = leerie._redrive_test_ids
    w = _redrive_world(leerie, tmp_path, monkeypatch, [])
    # The real closure, not World's stub, under the repository's own test
    # command.
    monkeypatch.setattr(leerie, "_redrive_test_ids", real_ids)
    cfg = w.repo / ".leerie" / "config.toml"
    cfg.write_text(cfg.read_text()
                   + 'test = "python3 -m pytest -q -p no:cacheprovider"\n')
    slow = w.staging / "test_slow.py"
    slow.write_text("import time\n\n\ndef test_slow():\n"
                    f"    time.sleep({REDRIVE_SLOW_SEC})\n    assert True\n")
    _git(w.staging, "add", "-A")
    _git(w.staging, "commit", "-qm", "a slow test")
    # The start's measurement records the slow file's duration, as the
    # group's own start measurement would.
    got = asyncio.run(leerie._redrive_test_ids(w.st, w.caps, w.staging,
                                               "start-ids"))
    assert got is not None and got["ids"] == []
    assert w.st.data["test_file_durations"]["test_slow.py"] >= \
        REDRIVE_SLOW_SEC
    # The final pass on that tree recorded the checks' cost: far below it.
    sha = _git(w.staging, "rev-parse", "HEAD")
    assert asyncio.run(leerie._run_ci_parity_final(w.dir, w.st, w.caps)) == []
    assert w.st.data["ci_parity"]["final"]["sha"] == sha
    cost = leerie._ci_recorded_sec(w.st)
    assert cost is not None and cost < REDRIVE_SLOW_SEC

    def edit(w):
        (w.staging / "src" / "a.ts").write_text(RED)
        # test_slow.py is a test the run added, which no re-drive round may
        # change beyond its comments (DESIGN §8 *No re-drive round changes a
        # test the run added*): the group's own change is production code
        # only, whose reach nobody can scope, so its closure is the whole
        # suite — the slow file.
        if comment_only:
            slow.write_text(slow.read_text() + "    # checked\n")
        _git(w.staging, "commit", "-qam", "fix: link-local mapped hosts")
    w.edits = [edit,
               lambda w: w.write(GREEN, "fix: narrowed")]
    return w


def _slow_redrive(leerie, tmp_path, monkeypatch, *, comment_only: bool):
    w = _slow_redrive_world(leerie, tmp_path, monkeypatch,
                            comment_only=comment_only)
    tests, checks = _spy(leerie, monkeypatch)
    w.run()
    g1 = w.st.data["delivery_redrive"]["rounds"][0]["groups"][0]
    return w, g1, tests, checks


def test_a_cheap_red_check_rejects_a_redrive_group_before_its_tests(
        leerie, tmp_path, monkeypatch):
    w, g1, tests, checks = _slow_redrive(leerie, tmp_path, monkeypatch,
                                         comment_only=False)
    assert g1["rolled_back"] is True
    assert sorted(g1["merge_checks_broke"]) == sorted(
        ["typecheck", "prepush-typecheck", "build", "smoke-load-dist"])
    assert "turned the repository's merge check(s) red" in \
        g1["rollback_reason"]
    assert g1["tests_not_run"] == "a merge check rejected the round first"
    assert _round_runs(tests, "redrive-r1g0") == []
    assert checks.count("redrive-r1g0-post") == 1
    # The next group is still told which check broke.
    notes = {n["key"] for n in
             w.st.data["delivery_redrive"]["pending_controls"]}
    assert {"ci-typecheck", "ci-build"} <= notes


# A test's comment-only change is read through its parse tree.
@pytest.mark.skipif(not HAS_TREESITTER,
                    reason="no working tree-sitter parser on this host")
def test_a_group_whose_test_comments_go_back_keeps_the_checks_after_its_tests(
        leerie, tmp_path, monkeypatch):
    # Putting the comment back is measured against the merge checks, so the
    # group's own commit is not the one that ships: no check runs first.
    w, g1, tests, checks = _slow_redrive(leerie, tmp_path, monkeypatch,
                                         comment_only=True)
    assert g1["rolled_back"] is True
    assert not g1.get("tests_not_run")
    assert _round_runs(tests, "redrive-r1g0") != []
    assert "typecheck" in g1["merge_checks_broke"]


def test_a_resume_reads_the_check_that_rejected_first_and_measures_nothing_again(
        leerie, tmp_path, monkeypatch):
    # The merge checks' early result is a measurement of the group's commit,
    # on record with the group's other steps (DESIGN §6 *A delivery re-drive
    # group whose commit is on record is finished, never redone*): a process
    # killed after it, inside the ratchet that reads it, is finished on
    # resume from that record — neither the checks nor the tests run again.
    w = _slow_redrive_world(leerie, tmp_path, monkeypatch,
                            comment_only=False)
    armed = tmp_path / "armed"
    real_ratchet = leerie._delivery_ratchet

    async def ratchet(*a, **kw):
        if armed.exists():
            _die()
        return await real_ratchet(*a, **kw)
    monkeypatch.setattr(leerie, "_delivery_ratchet", ratchet)
    armed.write_text("1")
    assert _forked(w.run) == "killed"
    vrec = _disk(w.st)["delivery_redrive"]["in_flight"]["verdict"]
    (held,) = [v for k, v in vrec["steps"].items()
               if k.startswith("merge_checks_first@")]
    assert sorted(b["id"] for b in held["merge_checks"]["broke"]) == sorted(
        ["typecheck", "prepush-typecheck", "build", "smoke-load-dist"])
    assert vrec["steps"][f"near@{vrec['drive_sha']}"] is None
    armed.unlink()
    _reload_world(leerie, w, tmp_path)

    tests, checks = _spy(leerie, monkeypatch)
    w.run()
    g1 = w.st.data["delivery_redrive"]["rounds"][0]["groups"][0]
    assert g1["rolled_back"] is True
    assert sorted(g1["merge_checks_broke"]) == sorted(
        ["typecheck", "prepush-typecheck", "build", "smoke-load-dist"])
    assert g1["tests_not_run"] == "a merge check rejected the round first"
    assert _round_runs(tests, "redrive-r1g0") == []
    assert "redrive-r1g0-post" not in checks
