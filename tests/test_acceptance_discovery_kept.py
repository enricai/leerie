"""A rerun already paid for on a tree is not paid for again (DESIGN §8 *A
held case that fails again*, rule 2; #738).

Measured: a delivery re-drive stopped short of held-out discovery on the same
set in every round, each evaluation starting again at round 0 with the same
1800 s budget, so a file slower than a tenth of the budget never finished and
every measurement of the same tree re-paid what the last one had run clean.

Real git repository, real evaluation worktree and real pytest throughout;
only the budget is driven, by a clock the discovery reads, so a measurement
fits exactly N reruns. Each rerun the real `_run_acceptance_file` makes is
counted by its label."""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from tests.conftest import run_git_cwd_first_stdout as _git
from tests.test_acceptance_held_case_intermittent import (
    REL, _Counter, _base_for, _caps, _repo, _set, _st)

# One rerun costs this much on the driven clock; a budget of k * COST fits
# exactly k reruns.
COST = 100.0


@pytest.fixture(autouse=True)
def _no_pressure_wait(leerie, monkeypatch):
    async def gate(caps, **_kw):
        return {"waited_sec": 0.0, "timed_out": False, "psi": 0.0,
                "readable": True}
    monkeypatch.setattr(leerie, "_confirm_gate", gate)


@pytest.fixture
def reruns(leerie, monkeypatch):
    """Discovery reruns (by label) through the real runner, each advancing
    the clock discovery reads by COST."""
    seen: list[str] = []
    clock = {"t": 0.0}
    real_run = leerie._run_acceptance_file
    real_discover = leerie._acceptance_discover

    async def run(*a, **kw):
        label = a[5] if len(a) > 5 else kw.get("label", "")
        if "-discover" in label:
            seen.append(label)
            clock["t"] += COST
        return await real_run(*a, **kw)

    async def discover(*a, **kw):
        kw["clock"] = lambda: clock["t"]
        return await real_discover(*a, **kw)
    monkeypatch.setattr(leerie, "_run_acceptance_file", run)
    monkeypatch.setattr(leerie, "_acceptance_discover", discover)
    return seen


def _always_passing(s_: dict) -> None:
    f = Path(s_["dir"]) / REL
    f.write_text(f.read_text().replace("< 0.5:", "< -1:"))


def _evaluate(leerie, st, repo, s_, caps, label):
    (res,) = asyncio.run(leerie._evaluate_acceptance_sets(
        st, caps, str(repo), [s_], label))
    return res


def _setup(leerie, tmp_path):
    repo, own = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, own)
    s_, _cid = _set(leerie, st, repo, _Counter(st.run_dir, "runs"),
                    _base_for("P"))
    _always_passing(s_)
    return repo, st, s_


def test_a_second_measurement_of_the_tree_runs_only_the_rounds_owed(
        leerie, tmp_path, reruns):
    """The #738 shape: a budget that fits 6 of 10 rounds. The first
    measurement stops short at 6; the second, of the same commit, is
    credited those 6, runs the 4 owed and finishes — not 6 more from round
    0, stopping short again."""
    repo, st, s_ = _setup(leerie, tmp_path)
    caps = _caps(leerie, confirm_budget_sec=6 * COST)
    first = _evaluate(leerie, st, repo, s_, caps, "redrive-r7g0")
    d1 = first["discovery"]
    assert len(reruns) == 6
    assert d1["repeats_run"] == 6 and d1["incomplete"] is True
    assert d1["kept_runs"] == {}
    assert list(st.data["acceptance_discovery_kept"].values()) == [6]

    reruns.clear()
    second = _evaluate(leerie, st, repo, s_, caps, "redrive-final")
    d2 = second["discovery"]
    assert reruns == [f"acceptance-redrive-final-discover{i}"
                      for i in range(7, 11)]
    assert d2["kept_runs"] == {REL: 6}
    assert d2["repeats_run"] == 10 and d2["repeats_required"] == 10
    assert d2["incomplete"] is False and d2["budget_exhausted"] is False
    assert second["passed"] is True
    assert list(st.data["acceptance_discovery_kept"].values()) == [10]

    # A third measurement of the same tree reruns nothing at all: the
    # second's finished result is recorded on the commit and taken (DESIGN
    # §8 *A finished verdict is reused only on the commit it was measured
    # on*, #1089); the first's, cut short, was not.
    reruns.clear()
    third = _evaluate(leerie, st, repo, s_, caps, "head")
    assert reruns == []
    assert third == second
    assert third["discovery"]["repeats_run"] == 10
    assert third["discovery"]["incomplete"] is False


def test_a_changed_tree_is_credited_nothing(leerie, tmp_path, reruns):
    repo, st, s_ = _setup(leerie, tmp_path)
    caps = _caps(leerie, confirm_budget_sec=6 * COST)
    _evaluate(leerie, st, repo, s_, caps, "redrive-r7g0")
    (repo / "other.txt").write_text("a change\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "change")
    # The run's own repository holds the new commit, as a run's would.
    _git(leerie._run_repo(st), "fetch", "-q", str(repo),
         _git(repo, "rev-parse", "HEAD"))
    reruns.clear()
    d = _evaluate(leerie, st, repo, s_, caps, "redrive-r8g0")["discovery"]
    assert d["kept_runs"] == {}
    assert len(reruns) == 6 and d["repeats_run"] == 6
    assert d["incomplete"] is True
    assert sorted(st.data["acceptance_discovery_kept"].values()) == [6, 6]


def test_a_changed_set_file_is_credited_nothing(leerie, tmp_path, reruns):
    repo, st, s_ = _setup(leerie, tmp_path)
    caps = _caps(leerie, confirm_budget_sec=6 * COST)
    _evaluate(leerie, st, repo, s_, caps, "redrive-r7g0")
    ctl = Path(s_["dir"]) / s_["control_files"][0]
    ctl.write_text(ctl.read_text() + "\n\ndef test_more():\n    assert 1\n")
    reruns.clear()
    d = _evaluate(leerie, st, repo, s_, caps, "redrive-r8g0")["discovery"]
    assert d["kept_runs"] == {} and len(reruns) == 6


def test_a_run_that_showed_the_held_case_failing_is_never_kept(
        leerie, tmp_path, reruns):
    """Rule 3 reads only its own measurement's runs: a rerun where the held
    case failed (here found, with no resource signature) is not credited to
    a later measurement; the clean runs before it are."""
    repo, own = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, own)
    s_, _cid = _set(leerie, st, repo, _Counter(st.run_dir, "runs"),
                    _base_for("PPPF"))
    caps = _caps(leerie, confirm_budget_sec=20 * COST)
    res = _evaluate(leerie, st, repo, s_, caps, "redrive-r7g0")
    assert res["discovery"]["found"] == [REL]
    assert len(reruns) == 3          # P, P clean; F found
    assert list(st.data["acceptance_discovery_kept"].values()) == [2]
