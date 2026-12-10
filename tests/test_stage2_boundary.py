"""The stage-2 boundary of a run of several repositories (IMPLEMENTATION
§0.5 *Stage 2: the boundary at N>1*), as stages 3 and 4 left it: every step
runs per repository, and the outcome is decided from the verdicts as at N=1
(*Stage 3*, **The outcome at N>1**) — `done` only when every one holds."""
from __future__ import annotations

import asyncio
import types
from pathlib import Path

import pytest


@pytest.fixture
def two_repos(monkeypatch):
    monkeypatch.setenv("LEERIE_REPO_ALIASES", "alpha,beta")
    monkeypatch.delenv("LEERIE_REPO_ALIAS", raising=False)


def _state(tmp_path, **data):
    return types.SimpleNamespace(data=dict(data), run_dir=tmp_path,
                                 save=lambda: None)


@pytest.mark.parametrize("any_commits,data,expected", [
    (True, {}, "done"),
    (True, {"subtask_status": {"s1": "unconverged"}}, "unconverged"),
    (False, {}, "no_work"),
    (False, {"subtask_status": {"s1": "unconverged"}}, "unconverged"),
    (False, {"unclean_trees": {"conformer:s1": {
        "worker": "conformer", "where": "s1", "lines": [" M a"]}}},
     "unconverged"),
])
def test_outcome_at_n_over_one_is_decided_from_its_verdicts(
        leerie, two_repos, tmp_path, any_commits, data, expected):
    st = _state(tmp_path, **data)
    assert leerie._decide_outcome(st, any_commits=any_commits) == expected
    if data.get("unclean_trees"):
        assert any("unclean" in r for r in st.data["outcome_reasons"])


def test_unverified_couplings_are_recorded_and_named(
        leerie, two_repos, tmp_path):
    st = _state(tmp_path, unverified_couplings=[["alpha", "beta"]])
    leerie._decide_outcome(st, any_commits=True)
    assert leerie._coupling_line(["alpha", "beta"]) in st.data[
        "outcome_reasons"]


@pytest.mark.parametrize("before,after", [
    # A pair an earlier link could not apply stays; the schedule's own is
    # added after it.
    ([["gamma", "beta"]], [["gamma", "beta"], ["alpha", "beta"]]),
    # One already recorded is listed once, where it was.
    ([["alpha", "beta"], ["gamma", "beta"]],
     [["alpha", "beta"], ["gamma", "beta"]]),
    (None, [["alpha", "beta"]]),
])
def test_unverified_couplings_of_the_schedule_add_to_the_recorded(
        leerie, monkeypatch, tmp_path, before, after):
    monkeypatch.setenv("LEERIE_REPO_ALIASES", "alpha,beta,gamma")
    monkeypatch.delenv("LEERIE_REPO_ALIAS", raising=False)
    st = _state(tmp_path, **({"unverified_couplings": before}
                             if before is not None else {}))
    subtasks = {"s1": {"repo": "alpha"}, "s2": {"repo": "beta"}}
    leerie._record_unverified_couplings(st, subtasks,
                                        {"s1": set(), "s2": {"s1"}})
    assert st.data["unverified_couplings"] == after


@pytest.mark.parametrize("bound,skipped", [
    ("alpha", "no test command"),
    ("beta", "no test in the conflicted area"),
])
def test_integration_tests_are_measured_per_repository(
        leerie, two_repos, tmp_path, monkeypatch, bound, skipped):
    """Stage 3: the step reads the bound repository's own test command and
    records nothing unavailable. The two repositories' commands differ:
    alpha declares none, beta its own runner."""
    roots = {}
    for alias, test in (("alpha", ""), ("beta", "runner-beta --all")):
        roots[alias] = tmp_path / "work" / alias
        (roots[alias] / ".leerie").mkdir(parents=True)
        (roots[alias] / ".leerie" / "config.toml").write_text(
            f'test = "{test}"\n')
    (tmp_path / "state" / "runs" / "r1").mkdir(parents=True)
    st = leerie.State(tmp_path / "state", "r1", repo_root=tmp_path / "work")
    st.data = {"repos": {a: {"root": str(r)} for a, r in roots.items()}}
    real, read = leerie.resolve_blt, []

    def spy(root, *a, **k):
        got = real(root, *a, **k)
        read.append((Path(root), got.get("test")))
        return got

    monkeypatch.setattr(leerie, "resolve_blt", spy)
    with leerie._bound_repo(bound):
        out = asyncio.run(leerie._integration_test_failures(
            st, "s1", tmp_path, "p1", "p2", "merge", {},
            log_path=tmp_path / "log", parent_cache={}))
    st.release_lock()
    assert read == [(roots[bound],
                     {"alpha": "", "beta": "runner-beta --all"}[bound])]
    assert out["skipped"] == skipped
    assert "unavailable_steps" not in st.data


def test_every_fix_absent_never_ends_the_run(leerie, two_repos, tmp_path):
    assert asyncio.run(leerie._finish_if_every_fix_absent_on_base(
        _state(tmp_path), {}, {}, {})) is False


def test_preflight_names_the_dirty_repository(
        leerie, two_repos, tmp_path, monkeypatch):
    seen: list[str] = []

    async def run_proc(cmd, cwd=None, **_):
        # The repository each command names (`_git_at`: `-C <checkout>`).
        at = cmd[cmd.index("-C") + 1]
        seen.append(at)
        dirty = "status" in cmd and at.endswith("beta")
        return types.SimpleNamespace(
            returncode=1 if "show-ref" in cmd else 0, stderr="",
            stdout=" M f" if dirty else ("" if "status" in cmd else "x"))

    def die(msg, *a, **k):
        raise SystemExit(msg)

    monkeypatch.setattr(leerie, "_run_proc", run_proc)
    monkeypatch.setattr(leerie, "_run_config_root", lambda: tmp_path)
    monkeypatch.setattr(leerie, "die", die)
    with pytest.raises(SystemExit, match="in repository beta"):
        asyncio.run(leerie._preflight_repo())
    assert str(tmp_path / "alpha") in seen
