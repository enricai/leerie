"""A wave over several repositories merges each subtask into its own
repository's staging, and a resume re-derives integration per repository.

DESIGN §6 *The run branch is the resume contract*; IMPLEMENTATION §0.5
*Stage 2: execution across repositories*.

Real git, `setup-run.sh`, `new-worktree.sh`, `integrate.sh`, `phase_execute`,
`integrate_wave` and integration gate; the implementer and the workers are
scripted. `b1` and `b2` (svc-b) conflict; `a` (svc-a) is alone."""
from __future__ import annotations

import asyncio
import json
import subprocess

import pytest

from tests.conftest import run_git_out as _git
from tests.conftest import worker_exit

ALIASES = ("svc-a", "svc-b")
RUN_ID = "20261203-abcdef-two"
SUBTASKS = {"a": "svc-a", "b1": "svc-b", "b2": "svc-b"}


class _Crash(BaseException):
    """A process death."""


def _setup(leerie, tmp_path, monkeypatch):
    monkeypatch.setenv("LEERIE_REPO_ALIASES", ",".join(ALIASES))
    monkeypatch.delenv("LEERIE_REPO_ALIAS", raising=False)
    monkeypatch.setattr(leerie, "_CURRENT_RUN_ID", None, raising=False)
    work = tmp_path / "work"
    for alias in ALIASES:
        repo = work / alias
        repo.mkdir(parents=True)
        _git(repo, "init", "-q", "-b", "main")
        _git(repo, "config", "user.email", "t@t")
        _git(repo, "config", "user.name", "t")
        (repo / "app.txt").write_text("base\n")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "base")
    root = tmp_path / "state"
    monkeypatch.setenv("LEERIE_STATE_DIR", str(root))
    monkeypatch.chdir(work)
    st = leerie.State(root, RUN_ID, repo_root=work)
    st.data = {"task": "t", "waves": [list(SUBTASKS)], "completed_waves": 0,
               "skip_base_baseline": True, "subtask_status": {},
               "repos": {a: {"root": str(work / a), "base_sha": "",
                             "working_branch": "main"} for a in ALIASES}}
    (st.run_dir / "subtasks").mkdir(parents=True, exist_ok=True)
    for sid, alias in SUBTASKS.items():
        (st.run_dir / "subtasks" / f"{sid}.json").write_text(json.dumps(
            {"id": sid, "repo": alias, "intent": sid, "criteria": [sid]}))
    st.save()
    return st


class _World:
    def __init__(self, leerie, st):
        self.leerie, self.st = leerie, st
        self.settled: list[str] = []
        self.merged: list[tuple[str, str]] = []
        self.scanned: list[str] = []
        self.prompts: list[tuple[str, str]] = []

    async def settle(self, sid, leerie_dir, caps, st, models, efforts,
                     redrive_note=None):
        self.settled.append(sid)
        r = await self.leerie._run_script("new-worktree.sh", sid, RUN_ID,
                                          st=st)
        assert r.returncode == 0, r.stderr
        wt = r.stdout.strip().splitlines()[-1]
        name = "a.txt" if sid == "a" else "app.txt"
        with open(f"{wt}/{name}", "w") as f:
            f.write(f"{sid}\n")
        _git(wt, "add", "-A")
        _git(wt, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q",
             "-m", sid)
        worker_exit(wt)
        st.data["subtask_status"][sid] = "complete"
        st.save()
        return {"subtask_id": sid, "status": "complete", "summary": "ok"}

    async def claude_p(self, **kw):
        self.prompts.append((kw["sid"], kw["user_prompt"]))
        staging = kw["cwd"]
        if kw["schema_key"] == "integration_judge":
            judged = sum(s == "integration_judge-b2" for s, _ in self.prompts)
            defect = {"repo": "svc-b", "kind": "dropped_change",
                      "location": "app.txt", "concrete_scenario": "b2 lost",
                      "why_broken": "b2 is gone"}
            return {"merge_reviewed": True, "rationale": "r",
                    "defects": [defect] if judged == 1 else []}
        repair = kw["sid"].startswith("integrator-repair-")
        with open(f"{staging}/app.txt", "w") as f:
            f.write("b1\nb2\nrepaired\n" if repair else "b1\nb2\n")
        _git(staging, "add", "app.txt")
        _git(staging, "-c", "user.email=t@t", "-c", "user.name=t", "commit",
             "-q", "-m", "resolve")
        worker_exit(staging)
        return {"repo": "svc-b", "incoming_subtask": "b2",
                "status": "resolved", "resolution_summary": "both",
                "superseded": [],
                "confidence": {"resolution": 9.0, "basis": "clean"}}


def _run(leerie, st, world, monkeypatch, die_before_merging=None):
    async def _noop(*a, **k):
        return None

    async def _false(*a, **k):
        return False

    async def _no_tests(*a, **k):
        return {"test_failure": [], "stale_by_other_side": [], "scope": [],
                "skipped": "no test command"}

    real_merge, real_scan = leerie._integrate_merge, leerie._scan_conflict_markers

    async def merge(staging, st_, sid):
        if sid == die_before_merging:
            raise _Crash(sid)
        assert staging.parent.name == f"worktrees.{leerie._repo_alias()}"
        world.merged.append((sid, leerie._repo_alias()))
        return await real_merge(staging, st_, sid)

    async def scan(staging):
        world.scanned.append(staging.parent.name)
        return await real_scan(staging)

    for name, fake in (("_assert_repo_unchanged", _noop),
                       ("_redrive_uncovered_subtasks", _noop),
                       ("_finish_if_every_fix_absent_on_base", _false),
                       ("_integration_test_failures", _no_tests),
                       ("_settle_subtask", world.settle),
                       ("claude_p", world.claude_p),
                       ("_integrate_merge", merge),
                       ("_scan_conflict_markers", scan),
                       ("_warn_scoped_degraded_once", lambda *a, **k: None),
                       ("_disk_free_ratio", lambda *a: 1.0)):
        monkeypatch.setattr(leerie, name, fake)
    try:
        asyncio.run(leerie.phase_execute(
            st.run_dir, st, dict(leerie.DEFAULT_CAPS),
            {"integrator": "sonnet", "integration_judge": "sonnet"},
            {"integrator": "low", "integration_judge": "medium"}))
    finally:
        monkeypatch.setattr(leerie, "_integrate_merge", real_merge)
        monkeypatch.setattr(leerie, "_scan_conflict_markers", real_scan)


def _subjects(st, alias):
    return _git(st.run_dir, "--git-dir", str(st.run_dir / f"repo.{alias}"),
                "log", "--first-parent", "--format=%s",
                f"leerie/runs/{RUN_ID}").splitlines()


def test_a_wave_is_grouped_by_repository_in_workspace_order(
        leerie, tmp_path, monkeypatch):
    st = _setup(leerie, tmp_path, monkeypatch)
    try:
        assert leerie._wave_by_repo(st.run_dir, ["b2", "a", "b1"]) == [
            ("svc-a", ["a"]), ("svc-b", ["b2", "b1"])]
        assert leerie._integration_repo_line("svc-b") == \
            "Repository (`repo`): svc-b\n"
    finally:
        st.release_lock()


def test_a_crash_between_repositories_merges_only_what_is_missing(
        leerie, tmp_path, monkeypatch):
    st = _setup(leerie, tmp_path, monkeypatch)
    first = _World(leerie, st)
    with pytest.raises(_Crash):
        _run(leerie, st, first, monkeypatch, die_before_merging="b1")
    assert first.merged == [("a", "svc-a")]
    st.release_lock()
    st2 = leerie.State(st.run_dir.parent.parent, RUN_ID,
                       repo_root=tmp_path / "work")
    assert st2.load()
    assert st2.data["completed_waves"] == 0
    second = _World(leerie, st2)
    _run(leerie, st2, second, monkeypatch)
    assert second.settled == []
    assert second.merged == [("b1", "svc-b"), ("b2", "svc-b")]
    assert second.scanned[-2:] == ["worktrees.svc-a", "worktrees.svc-b"]
    assert st2.data["completed_waves"] == 1
    assert "leerie: integrate a" in _subjects(st2, "svc-a")
    assert "leerie: integrate b2" in _subjects(st2, "svc-b")
    assert "leerie: integrate a" not in _subjects(st2, "svc-b")
    # The integrator, the judge and the repair are each told their
    # repository, and only that repository's integrated subtasks.
    assert {s for s, _ in second.prompts} == {
        "integrator-b2", "integration_judge-b2", "integrator-repair-b2"}
    for sid, prompt in second.prompts:
        assert "Repository (`repo`): svc-b\n" in prompt, sid
    integrator = second.prompts[0][1]
    assert "Already-integrated subtasks it may conflict with: b1" in integrator
    st2.release_lock()
