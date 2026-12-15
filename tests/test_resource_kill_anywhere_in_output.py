"""A kill is no verdict wherever the output reports it (#533).

DESIGN §9 *A kill is no verdict wherever the output reports it*: a process
the container's limits killed gave no verdict on the code, but the command
around it keeps printing — a build its epilogue, a suite the rest of its run.
`_run_streaming` keeps only the last 40 lines, and every reader that decided
"the container's limits killed it" read that tail, so a kill followed by
more than 40 lines was recorded as a measured RED (a baseline axis in
`red_axes`, a held-out file failing).

Everything here runs the real path: real bash, real confinement, the real
`_run_streaming`, and the real `_capture_conformance_baseline` /
`_measure_axes` / `_measure_blt` / `_run_acceptance_file` /
`_acceptance_parse_probe`. Each path's kill-then-tail case is paired with a
control that has the same output and no kill, which must stay a measured
RED — the fix moves where a kill is seen, never what counts as one.
"""
from __future__ import annotations

import asyncio
import types

import pytest

from tests.conftest import measure_run_dir
from tests.test_acceptance_gate import _caps, _repo, _st as _acc_st

# A fixed fork-exhaustion line (`_FORK_EAGAIN_MARKERS`), with no quote in it
# so it survives the single quotes of a config-file command.
KILL = "bash: fork: retry: Resource temporarily unavailable"
KILL_THEN_TAIL = f"echo '{KILL}'; seq 1 200; exit 1"
TAIL_THEN_KILL = f"seq 1 200; echo '{KILL}'; exit 1"
PLAIN_RED = "seq 1 200; exit 1"
# A genuine failure whose output names a missing file early on: the runner
# was there and ran (DESIGN §9: the missing runner is read where it was).
MISSING_FILE_RED = ("echo 'FileNotFoundError: [Errno 2] No such file or "
                    "directory: data.csv'; seq 1 200; exit 1")


def _state(tmp_path, repo_root):
    run_dir = measure_run_dir(tmp_path)
    (run_dir / "logs").mkdir(parents=True)
    st = types.SimpleNamespace(state_root=run_dir.parent.parent,
                               run_dir=run_dir, repo_root=repo_root, data={})
    st.save = lambda: None
    return st


def _baseline(leerie, tmp_path, monkeypatch, cmd):
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    leerie_dir = tmp_path / "leerie_dir"
    (leerie._staging_path(leerie_dir)).mkdir(parents=True)
    monkeypatch.setattr(leerie, "resolve_blt",
                        lambda repo_root: {"build": "", "lint": "",
                                           "test": cmd})
    monkeypatch.setattr(leerie, "_write_run_json", lambda *a, **k: None)
    st = _state(tmp_path, repo_root)
    asyncio.run(leerie._capture_conformance_baseline(
        leerie_dir, st, {"measurement_budget_floor_sec": 60, "measurement_budget_max_sec": 60}))
    return st.data["conformance"]["_baseline"]


def _unmeasured_kill(ax: dict) -> tuple:
    return (ax["ran"], ax["measured"], ax["passed"],
            ax.get("unmeasured_reason"))


# ---- the baseline: `_measure_blt`'s `_run_contained` path ---------------

def test_a_kill_followed_by_a_long_tail_is_no_verdict_at_the_baseline(
        leerie, tmp_path, monkeypatch):
    b = _baseline(leerie, tmp_path, monkeypatch, KILL_THEN_TAIL)
    ax = b["axes"]["tests"]
    assert _unmeasured_kill(ax) == (True, False, None, "resource_killed")
    assert "tests" not in b["red_axes"]
    # What is shown is still the tail: the last line printed, not the kill.
    assert ax["summary"].endswith("200")


def test_a_kill_in_the_tail_is_no_verdict_as_before(leerie, tmp_path,
                                                    monkeypatch):
    b = _baseline(leerie, tmp_path, monkeypatch, TAIL_THEN_KILL)
    assert _unmeasured_kill(b["axes"]["tests"]) == (
        True, False, None, "resource_killed")
    assert "tests" not in b["red_axes"]


@pytest.mark.parametrize("cmd", [PLAIN_RED, MISSING_FILE_RED],
                         ids=["no-kill", "missing-file-text"])
def test_the_same_output_without_a_kill_stays_measured_red(
        leerie, tmp_path, monkeypatch, cmd):
    b = _baseline(leerie, tmp_path, monkeypatch, cmd)
    ax = b["axes"]["tests"]
    assert (ax["ran"], ax["measured"], ax["passed"]) == (True, True, False)
    assert "unmeasured_reason" not in ax
    assert b["red_axes"] == ["tests"]


# ---- a later measurement: `_measure_blt`'s `_run_streaming` path ----------

@pytest.mark.parametrize("cmd,want", [
    (KILL_THEN_TAIL, (True, False, None, "resource_killed")),
    (PLAIN_RED, (True, True, False, None)),
], ids=["kill-then-tail", "no-kill"])
def test_a_later_measurement_reads_the_kill_anywhere(leerie, tmp_path, cmd,
                                                     want):
    tree = tmp_path / "leerie_dir" / "worktrees" / "staging"
    tree.mkdir(parents=True)
    st = _state(tmp_path, tmp_path / "repo")
    axes = asyncio.run(leerie._measure_axes(
        str(tree), {"tests": cmd}, st, {"measurement_budget_floor_sec": 60, "measurement_budget_max_sec": 60},
        log_path=st.run_dir / "logs" / "m.log", verbosity="quiet",
        memo=False))
    assert _unmeasured_kill(axes["tests"]) == want


# ---- `_run_streaming` keeps one kill line, however many are printed --------

def test_the_kill_line_is_kept_once_from_a_flood(leerie, tmp_path):
    tree = tmp_path / "leerie_dir" / "worktrees" / "staging"
    tree.mkdir(parents=True)
    st = _state(tmp_path, tmp_path / "repo")
    kill_lines: list[str] = []
    rc, tail = asyncio.run(leerie._run_streaming(
        ["bash", "-c",
         f"echo first; for i in $(seq 1 10000); do echo '{KILL} '$i; done;"
         " seq 1 100; exit 1"],
        grants=leerie._measurement_grants(st, tree), cwd=str(tree),
        timeout=60, log_path=st.run_dir / "logs" / "s.log",
        verbosity="quiet", kill_lines=kill_lines))
    assert rc == 1
    assert kill_lines == [f"{KILL} 1"]
    assert len(tail.splitlines()) == 40 and KILL not in tail


# ---- a held-out file: `_run_acceptance_file` ---------------------------------

@pytest.mark.parametrize("body,want", [
    (KILL_THEN_TAIL, None),
    (PLAIN_RED, False),
], ids=["kill-then-tail", "no-kill"])
def test_a_held_out_run_killed_before_a_long_tail_is_no_verdict(
        leerie, tmp_path, body, want):
    repo, head = _repo(tmp_path)
    (repo / ".leerie" / "config.toml").write_text(
        f'test_scoped = "{body}; ' + '{test_files}"\n')
    st = _acc_st(leerie, tmp_path, repo, head)
    (repo / "test_probe.py").write_text("def test_x():\n    pass\n")
    got = asyncio.run(leerie._run_acceptance_file(
        st, _caps(leerie, 1), str(repo), "test_probe.py",
        st.run_dir / "logs" / "p.log", "p"))
    assert got is want


# ---- the held-out parse probe: `_acceptance_parse_probe_run` ----------------

@pytest.mark.parametrize("body,killed,reason", [
    (KILL_THEN_TAIL, True,
     "the test command was killed by the container's limits"),
    (PLAIN_RED, False, "failed before reaching the parse check"),
], ids=["kill-then-tail", "no-kill"])
def test_a_parse_probe_killed_before_a_long_tail_says_it_was_killed(
        leerie, tmp_path, body, killed, reason):
    """The command never reaches the probe's body (it exits first). A kill,
    a long tail after it or not, is a check that was not made, so it raises
    (the set is unmeasured); the project's own failure is the verdict None."""
    repo, head = _repo(tmp_path)
    (repo / ".leerie" / "config.toml").write_text(
        f'test_scoped = "{body}; ' + '{test_files}"\n')
    st = _acc_st(leerie, tmp_path, repo, head)
    (repo / "test_probe_me.py").write_text("x = 1\n")
    probe = leerie._acceptance_parse_probe(
        st, _caps(leerie, 1), str(repo), "test_probe_me.py",
        ["test_probe_me.py"], st.run_dir / "logs" / "p.log", "p")
    if killed:
        with pytest.raises(leerie.WorkerError, match=reason):
            asyncio.run(probe)
        return
    got, why = asyncio.run(probe)
    assert got is None
    assert reason in why
