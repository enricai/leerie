"""The stage-2 boundary of a run of several repositories (IMPLEMENTATION
§0.5 *Stage 2: the boundary at N>1*): what is not delivered is recorded
unavailable, never passed, and the outcome claims no verified delivery."""
from __future__ import annotations

import asyncio
import contextlib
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
    (True, {}, "unconverged"),
    (False, {}, "no_work"),
    (False, {"subtask_status": {"s1": "unconverged"}}, "unconverged"),
    (False, {"unclean_trees": {"conformer:s1": {
        "worker": "conformer", "where": "s1", "lines": [" M a"]}}},
     "unconverged"),
])
def test_outcome_at_n_over_one_is_never_done(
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


def test_finalize_verifies_only_changed_repositories_and_never_pushes(
        leerie, two_repos, tmp_path, monkeypatch):
    bound: list[str] = []
    scripts: list[tuple] = []
    choices: list[tuple] = []

    @contextlib.contextmanager
    def bound_repo(alias):
        bound.append(alias)
        yield

    async def run_proc(cmd, **_):
        return types.SimpleNamespace(
            returncode=0, stderr="",
            stdout="2\n" if bound[-1] == "alpha" else "0\n")

    async def run_script(name, *args, **_):
        scripts.append((bound[-1], name))
        return types.SimpleNamespace(returncode=0, stderr="")

    async def cleanup(st):
        cleaned.append({k: st.data.get(k)
                        for k in ("finished_at", "outcome")})

    cleaned: list[dict] = []
    for name, value in (
            ("_bound_repo", bound_repo), ("_run_proc", run_proc),
            ("_run_script", run_script),
            ("_cleanup_run_worktrees", cleanup),
            ("_diff_base", lambda st: "base"),
            ("_run_repo", lambda st: tmp_path / "repo"),
            ("_record_run_health", lambda st: None),
            ("_record_run_push_choice",
             lambda st, choice, **f: choices.append((choice, f)))):
        monkeypatch.setattr(leerie, name, value)
    st = _state(tmp_path)
    st.run_id = "r1"
    asyncio.run(leerie._finalize_workspace_run(st, False))
    assert scripts == [("alpha", "finalize.sh")]
    assert st.data["outcome"] == "unconverged"
    # The trees go only after the terminal state (DESIGN §6 *Removing a
    # finished run's trees never holds back its outcome*).
    assert cleaned == [{"finished_at": st.data["finished_at"],
                        "outcome": "unconverged"}]
    assert st.data["current_phase"] == "phase 6: finalize"
    assert st.data["unavailable_steps"]["delivery"] == 4
    assert choices[0][0] is True
    assert "working_branch" not in choices[0][1]


def test_an_unavailable_step_is_recorded_with_the_stage_its_caller_names(
        leerie, two_repos, tmp_path):
    # After stage 3 no step is unavailable for want of stage 3: a caller
    # that names no stage records nothing, rather than a stale default.
    st = _state(tmp_path)
    with pytest.raises(TypeError):
        leerie._record_unavailable(st, "delivery")
    assert "unavailable_steps" not in st.data
    leerie._record_unavailable(st, "chain", stage=5)
    assert st.data["unavailable_steps"] == {"chain": 5}
