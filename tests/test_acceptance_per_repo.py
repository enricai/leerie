"""The held-out acceptance record per repository (IMPLEMENTATION Stage 3
*Held-out sets*): at several repositories each one's record has the N=1
shape in `_repo_record`, its sets carry `repo` and are indexed from 1, its
files live under `<run>/acceptance.<alias>/`, every step runs bound, and a
held no-work confirmation ends the run only when every repository's check on
HEAD does."""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest


@pytest.fixture
def two_repos(monkeypatch):
    monkeypatch.setenv("LEERIE_REPO_ALIASES", "alpha,beta")
    monkeypatch.delenv("LEERIE_REPO_ALIAS", raising=False)


def _state(leerie, tmp_path, *, scoped=("alpha", "beta"), **data):
    """A real `State` of a run of two repositories, each checkout with its
    own own-start HEAD and, when listed in `scoped`, a scoped test runner."""
    repos = {}
    for alias in ("alpha", "beta"):
        root = tmp_path / "work" / alias
        (root / ".leerie").mkdir(parents=True)
        if alias in scoped:
            (root / ".leerie" / "config.toml").write_text(
                'test_scoped = "python3 -m pytest -q {test_files}"\n')
        repos[alias] = {"root": str(root),
                        "repo_state_before_planning": {
                            "head": f"{alias[0]}" * 40}}
    state_root = tmp_path / "state"
    (state_root / "runs" / "run-now").mkdir(parents=True)
    st = leerie.State(state_root, "run-now", repo_root=tmp_path / "work")
    st.data = {"task": "fix the report", "categories": ["bug-fixing"],
               "worker_count": 0, "repos": repos, **data}
    st.save()
    return st


def _writer(leerie, monkeypatch, *, answer=None):
    """Stub the writer's worker and its tree build and validation run;
    record every collection with the repository bound when it ran."""
    seen: list[dict] = []

    async def build(caps, what, fn):
        return "", 1

    async def no_db(*a, **k):
        return False

    async def claude_p(**kw):
        assert kw["schema_key"] == "acceptance_writer"
        return {"repo": answer or leerie._repo_alias(),
                "files": [{"path": "t/test_x.py", "kind": "defect"}]}

    async def collect(k, st, caps, wt, base, res, refs, pre, log_path, name,
                      dest_name, view, *, measured=None):
        d = leerie._acceptance_dir(st) / dest_name
        seen.append({"repo": leerie._repo_alias(), "index": k, "base": base,
                     "dir": d})
        return {"valid": True, "dir": str(d), "defect_files": ["t/test_x.py"],
                "control_files": [], "support_files": []}
    monkeypatch.setattr(leerie, "_tree_build_with_backoff", build)
    monkeypatch.setattr(leerie, "_test_db_present", no_db)
    monkeypatch.setattr(leerie, "_untracked_listing",
                        lambda *a, **k: [])
    monkeypatch.setattr(leerie, "claude_p", claude_p)
    monkeypatch.setattr(leerie, "_collect_acceptance_set", collect)
    return seen


def _write(leerie, st, n=2):
    caps = {**leerie.DEFAULT_CAPS, "acceptance_sets": n}
    asyncio.run(leerie._acceptance_write_every_repo(
        st.data["task"], st, caps, {}, {}))


# --- the record is each repository's ----------------------------------------

@pytest.mark.covers("cap:acceptance_sets")
def test_each_repository_writes_its_own_record(leerie, two_repos, tmp_path,
                                               monkeypatch):
    st = _state(leerie, tmp_path)
    seen = _writer(leerie, monkeypatch)
    _write(leerie, st)
    assert "acceptance" not in st.data
    for alias in ("alpha", "beta"):
        acc = st.data["repos"][alias]["acceptance"]
        own = alias[0] * 40
        assert acc["validity_base"] == own
        assert [s_["index"] for s_ in acc["sets"]] == [1, 2]
        assert {s_["repo"] for s_ in acc["sets"]} == {alias}
        assert acc["written"] == 2
        for s_ in acc["sets"]:
            assert Path(s_["dir"]).parent == st.run_dir / f"acceptance.{alias}"
    # Every writer ran bound to its repository, at that repository's start.
    assert sorted((c["repo"], c["index"], c["base"]) for c in seen) == [
        ("alpha", 1, "a" * 40), ("alpha", 2, "a" * 40),
        ("beta", 1, "b" * 40), ("beta", 2, "b" * 40)]
    # Saved: the record is on disk, per repository.
    on_disk = leerie.json.loads(st.path.read_text())
    assert [s_["index"] for s_ in
            on_disk["repos"]["beta"]["acceptance"]["sets"]] == [1, 2]


def test_a_written_record_is_not_written_again(leerie, two_repos, tmp_path,
                                               monkeypatch):
    st = _state(leerie, tmp_path)
    st.data["repos"]["alpha"]["acceptance"] = {"skipped": "kept"}
    seen = _writer(leerie, monkeypatch)
    _write(leerie, st, n=1)
    assert st.data["repos"]["alpha"]["acceptance"] == {"skipped": "kept"}
    assert {c["repo"] for c in seen} == {"beta"}


def test_a_set_naming_another_repository_is_discarded(
        leerie, two_repos, tmp_path, monkeypatch):
    st = _state(leerie, tmp_path)
    _writer(leerie, monkeypatch, answer="alpha")
    _write(leerie, st, n=1)
    assert [s_["repo"] for s_ in
            st.data["repos"]["alpha"]["acceptance"]["sets"]] == ["alpha"]
    beta = st.data["repos"]["beta"]["acceptance"]
    assert beta["sets"] == []
    assert beta["discarded"][0]["index"] == 1
    assert "'alpha'" in beta["discarded"][0]["reason"]


def test_a_repository_without_a_scoped_runner_skips_alone(
        leerie, two_repos, tmp_path, monkeypatch):
    st = _state(leerie, tmp_path, scoped=("beta",))
    _writer(leerie, monkeypatch)
    _write(leerie, st, n=1)
    assert st.data["repos"]["alpha"]["acceptance"]["skipped"] == (
        "no scoped test command")
    assert [s_["index"] for s_ in
            st.data["repos"]["beta"]["acceptance"]["sets"]] == [1]


def test_unbound_access_raises(leerie, two_repos, tmp_path):
    st = _state(leerie, tmp_path)
    with pytest.raises(leerie.RepoUnbound):
        leerie._acceptance_dir(st)
    with pytest.raises(leerie.RepoUnbound):
        asyncio.run(leerie._acceptance_measure_unmeasured(
            "t", st, dict(leerie.DEFAULT_CAPS), {}, {}))
    with leerie._bound_repo("beta"):
        assert leerie._acceptance_dir(st) == st.run_dir / "acceptance.beta"
        assert leerie._acceptance_path("sets") == [
            "repos", "beta", "acceptance", "sets"]


def test_one_repository_keeps_the_plain_shape(leerie, tmp_path):
    """N=1: the record is `st.data["acceptance"]` and its files
    `<run>/acceptance/`, exactly as before."""
    st = _state(leerie, tmp_path)
    assert leerie._acceptance_dir(st) == st.run_dir / "acceptance"
    assert leerie._acceptance_path("sets") == ["acceptance", "sets"]
    assert leerie._acceptance_holders(st.data) == [(None, st.data)]


def test_measured_trees_never_hold_any_repositorys_sets(leerie, two_repos):
    private = leerie._measure_private()
    assert "acceptance.alpha" in private and "acceptance.beta" in private
    assert "acceptance" not in private


# --- the no-work rule --------------------------------------------------------

_SETS = [{"index": 1, "cases": {"t/test_a.py": ["case one", "passing a"]}}]


def _settle_setup(leerie, monkeypatch, tmp_path, fails: set[str]):
    trees = {a: tmp_path / f"planning-{a}" for a in ("alpha", "beta")}
    for t in trees.values():
        t.mkdir()
    st = _state(leerie, tmp_path, planning_worktrees={
        a: str(t) for a, t in trees.items()},
        no_work_pending=True,
        no_work_confirmation={"classifier_evidence": "c",
                              "judge_evidence": "j"})
    for alias in ("alpha", "beta"):
        st.data["repos"][alias]["acceptance"] = {
            "sets": [dict(s_, repo=alias) for s_ in _SETS]}
    evaluated: list[tuple[str, str, list]] = []

    async def evaluate(st_, caps, tree, sets, label, *, rev="HEAD"):
        alias = next(a for a, t in trees.items() if str(t) == str(tree))
        evaluated.append((leerie._repo_alias(), alias,
                          [s_["repo"] for s_ in sets]))
        fail = alias in fails
        # As the runner reports it: the failing case IDs it measured, never
        # every case the writer declared ("passing a" passes).
        return [{"index": s_["index"], "passed": not fail,
                 "failing_files": list(s_["cases"]) if fail else [],
                 **({"failing_cases": {rel: [f"{rel} :: {names[0]}"]
                                       for rel, names in s_["cases"].items()}}
                    if fail else {})}
                for s_ in sets]

    async def sha(path):
        return "f" * 40 if "alpha" in str(path) else "e" * 40

    async def no_wt(st_):
        return None

    async def nothing_unmet(*a, **k):
        return []
    finished: list[dict] = []
    monkeypatch.setattr(leerie, "_evaluate_acceptance_sets", evaluate)
    monkeypatch.setattr(leerie, "_branch_head_sha", sha)
    monkeypatch.setattr(leerie, "_ensure_planning_worktree", no_wt)
    monkeypatch.setattr(leerie, "_falsify_no_work", nothing_unmet)
    monkeypatch.setattr(leerie, "_finish_no_work_run",
                        lambda st_, m, **k: finished.append(m))
    return st, evaluated, finished


def test_one_repository_failing_on_head_makes_it_work(
        leerie, two_repos, tmp_path, monkeypatch):
    st, evaluated, finished = _settle_setup(leerie, monkeypatch, tmp_path,
                                            {"beta"})
    assert asyncio.run(leerie._settle_pending_no_work(
        st, dict(leerie.DEFAULT_CAPS))) is False
    assert finished == []
    # Each repository's sets, bound, on its own planning tree.
    assert evaluated == [("alpha", "alpha", ["alpha"]),
                         ("beta", "beta", ["beta"])]
    dispute = st.data["acceptance_dispute"]
    assert (dispute["failing_sets"], dispute["total_sets"]) == (1, 1)
    assert dispute["cases"] == ["beta:case one"]
    assert set(st.data["no_work_acceptance"]["results"]) == {"beta"}
    assert "no_work_pending" not in st.data
    assert asyncio.run(leerie._held_out_shows_no_work_on_head(
        st, dict(leerie.DEFAULT_CAPS))) is False
    assert asyncio.run(leerie._fix_ids_held_out_sets_protect(
        st, dict(leerie.DEFAULT_CAPS), {"s1"})) == {"s1"}


def test_every_repository_passing_on_head_is_no_work(
        leerie, two_repos, tmp_path, monkeypatch):
    st, _evaluated, finished = _settle_setup(leerie, monkeypatch, tmp_path,
                                             set())
    assert asyncio.run(leerie._settle_pending_no_work(
        st, dict(leerie.DEFAULT_CAPS))) is True
    assert len(finished) == 1
    rec = st.data["no_work_acceptance"]
    assert rec["verdict"] == "every repository"
    assert {a: r["verdict"] for a, r in rec["repos"].items()} == {
        "alpha": "pass", "beta": "pass"}
    assert asyncio.run(leerie._held_out_shows_no_work_on_head(
        st, dict(leerie.DEFAULT_CAPS))) is True
    assert asyncio.run(leerie._fix_ids_held_out_sets_protect(
        st, dict(leerie.DEFAULT_CAPS), {"s1"})) == set()


def test_a_repository_with_no_evidence_does_not_show_no_work(
        leerie, two_repos, tmp_path, monkeypatch):
    """`_held_out_shows_no_work_on_head` needs every repository's sets to
    show it: one with none is no evidence, so not no work."""
    st, _e, _f = _settle_setup(leerie, monkeypatch, tmp_path, set())
    st.data["repos"]["beta"]["acceptance"] = {"sets": []}
    assert asyncio.run(leerie._held_out_shows_no_work_on_head(
        st, dict(leerie.DEFAULT_CAPS))) is False


def test_the_hold_reads_no_repository_test_command(
        leerie, two_repos, tmp_path, monkeypatch):
    """At two repositories, neither declaring a test command and none read
    yet (phase 1), a confirmed claim on a defect-fix run is held: whether
    any repository's sets can be written is learned after phase 1½ (DESIGN
    §8 *No work is declared on executed evidence*)."""
    monkeypatch.setattr(leerie, "_DISCOVERED_BLTS", {})
    finished = []
    monkeypatch.setattr(leerie, "_finish_no_work_run",
                        lambda st, m, **k: finished.append(m))

    async def judge(**kw):
        return {"confirmed": True, "evidence": "verified on HEAD"}

    async def no_reset(st_):
        return None
    monkeypatch.setattr(leerie, "claude_p", judge)
    monkeypatch.setattr(leerie, "_ensure_planning_worktree", no_reset)
    st = _state(leerie, tmp_path, scoped=(),
                likely_already_satisfied=True,
                likely_already_satisfied_evidence="commit abc fixed it")
    for alias in ("alpha", "beta"):
        with leerie._bound_repo(alias):
            assert leerie.resolve_test_files_scoped(st.repo_root) is None
    assert asyncio.run(leerie._confirm_no_work_on_converged_gate(
        st.data["task"], st, dict(leerie.DEFAULT_CAPS), {}, {})) is False
    assert finished == [] and st.data["no_work_pending"] is True


# --- every repository's record is read where the whole run is --------------

def test_outcome_and_pr_read_every_repository(leerie, two_repos, tmp_path):
    st = _state(leerie, tmp_path)
    st.data["repos"]["alpha"]["acceptance"] = {
        "sets": [{"index": 1, "defect_files": ["t/a.py"]}],
        "gate": {"final": [{"index": 1, "passed": True}]}}
    st.data["repos"]["beta"]["acceptance"] = {
        "sets": [{"index": 1, "defect_files": ["t/b.py"]}],
        "gate": {"final": [{"index": 1, "passed": False,
                            "failing_files": ["t/b.py"]},
                           ]}}
    leerie._decide_outcome(st, any_commits=True)
    reasons = st.data["outcome_reasons"]
    assert "1 held-out acceptance set(s) in beta still fail" in reasons
    assert not any("in alpha" in r for r in reasons)
    st.data["repos"]["alpha"]["acceptance"]["gate"]["final"] = [
        {"index": 1, "passed": False, "unmeasured": True}]
    lines = leerie._acceptance_unmeasured_lines(st.data)
    assert len(lines) == 1 and lines[0].startswith("- [ ] `alpha`: ")
