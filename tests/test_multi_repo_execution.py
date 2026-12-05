"""One run over a two-repository workspace, from the state a fresh run seeds
to a resumed wave (DESIGN §6 *The workspace*, *A repository per committing
tree (I6)*, *The run branch is the resume contract*; IMPLEMENTATION §0.5
*Stage 2: execution across repositories*).

`two_repo_run` is the fixture: two real git repositories, `api` on `main`
and `web` on `develop`, and one run directory whose state the real
`_run_phases` seeds. Real git, `setup-run.sh`, `new-worktree.sh`,
`integrate.sh`, `phase_execute` and `integrate_wave`; the implementer and
the workers are scripted. Expected paths and branch names are literals, not
rebuilt from the helpers under test."""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.conftest import HAS_JQ, fake_claude_on_path, worker_exit
from tests.conftest import run_git_at as _git
from tests.launcher_stub_run import make_world, run_argv, run_to_end
from tests.test_resume_planning_reentry import _args, _caps

pytestmark = pytest.mark.real_planning_worktree

RUN_ID = "abcdef0123456789"
RUN_BRANCH_REF = "refs/heads/leerie/runs/abcdef0123456789"
SUBTASK_REFS = "refs/heads/leerie/subtasks/abcdef0123456789"
TREE_PREFIX = "abcdef012345-"
# alias -> the branch its user checkout is on; `web` names a `pr_base` too,
# as a manifest does.
BRANCHES = {"api": "main", "web": "develop"}
PR_BASES = {"api": "main", "web": "release"}
# Wave 1 changes both repositories; wave 2's one subtask is in `web` and
# depends on `api`'s.
SUBTASKS = {"feat-001": ("api", []),
            "feat-002": ("web", []),
            "feat-003": ("web", ["feat-001"])}
WAVES = [["feat-001", "feat-002"], ["feat-003"]]


class _Seeded(Exception):
    """The fresh run reached its first worker."""


class _Crash(BaseException):
    """A process death."""


def _user_repo(path: Path, branch: str) -> Path:
    path.mkdir(parents=True)
    _git(path, "init", "-q", "-b", branch)
    _git(path, "config", "user.email", "t@x")
    _git(path, "config", "user.name", "t")
    (path / f"{path.name}.py").write_text(f"NAME = '{path.name}'\n")
    _git(path, "add", "-A")
    _git(path, "commit", "-qm", f"base of {path.name}")
    return path


def _refs(repo: Path) -> tuple[str, str]:
    """Everything of a repository's refs: what HEAD names and every ref."""
    return (_git(repo, "symbolic-ref", "HEAD"),
            _git(repo, "for-each-ref", "--format=%(refname) %(objectname)"))


@pytest.fixture()
def two_repo_run(leerie, tmp_path, monkeypatch):
    """Two user repositories under `work/` and one run directory, its state
    seeded by a fresh `_run_phases` stopped at the first worker."""
    monkeypatch.setenv("LEERIE_REPO_ALIASES", ",".join(BRANCHES))
    monkeypatch.delenv("LEERIE_REPO_ALIAS", raising=False)
    monkeypatch.setenv(
        "LEERIE_REPO_PR_BASES", f"web={PR_BASES['web']}")
    monkeypatch.setenv("LEERIE_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(leerie, "_CURRENT_RUN_ID", None, raising=False)
    monkeypatch.setattr(leerie, "_PEER_VIEWS", {})
    work = tmp_path / "work"
    users = {a: _user_repo(work / a, b) for a, b in BRANCHES.items()}
    monkeypatch.chdir(work)
    fake_claude_on_path(tmp_path, monkeypatch)
    before = {a: _refs(r) for a, r in users.items()}
    st = leerie.State(tmp_path / "state", RUN_ID, repo_root=work)

    async def _noop(*_a, **_k):
        return None

    async def _first_worker(*_a, **_k):
        raise _Seeded()

    with monkeypatch.context() as m:
        m.setattr(leerie, "_enforce_and_record_cgroup_containment",
                  lambda *a, **k: None)
        m.setattr(leerie, "_select_active_oauth_token", _noop)
        m.setattr(leerie, "preflight", _noop)
        m.setattr(leerie, "phase_classify", _first_worker)
        with pytest.raises(_Seeded):
            asyncio.run(leerie._run_phases(
                _args(resume=False, task="a task across both"),
                _caps(leerie), st.leerie_root, st, "both", "quiet",
                {"classifier": "sonnet"}, {"classifier": "low"}))
    run = SimpleNamespace(
        st=st, dir=tmp_path / "state" / "runs" / RUN_ID, work=work,
        users=users, before=before,
        base={a: _git(r, "rev-parse", "HEAD") for a, r in users.items()})
    yield run
    run.st.release_lock()


def _plan(run) -> None:
    """The schedule and specs planning would have left."""
    st = run.st
    st.data.update({"waves": WAVES, "completed_waves": 0,
                    "subtask_status": {}, "skip_base_baseline": True})
    (run.dir / "subtasks").mkdir(parents=True, exist_ok=True)
    specs = {sid: {"id": sid, "repo": alias, "depends_on": deps,
                   "intent": sid, "criteria": [sid]}
             for sid, (alias, deps) in SUBTASKS.items()}
    for sid, spec in specs.items():
        (run.dir / "subtasks" / f"{sid}.json").write_text(json.dumps(spec))
    (run.dir / "plan.json").write_text(json.dumps({"subtasks": specs}))
    st.save()


def _resume(leerie, run) -> None:
    """A new process over the same run directory."""
    run.st.release_lock()
    run.st = leerie.State(run.dir.parent.parent, RUN_ID, repo_root=run.work)
    assert run.st.load()


class _World:
    """The scripted implementer, and what it saw in each tree."""

    def __init__(self, leerie, run):
        self.leerie, self.run = leerie, run
        self.settled: list[str] = []
        self.merged: list[tuple[str, str]] = []
        # sid -> (its tree, the tree's HEAD as cut, each run branch's tip)
        self.cut: dict[str, tuple[Path, str, dict[str, str]]] = {}
        # What the peer-view check read, for the subtask that has a provider.
        self.peer: dict = {}

    async def settle(self, sid, leerie_dir, caps, st, models, efforts,
                     redrive_note=None):
        leerie, run = self.leerie, self.run
        alias = SUBTASKS[sid][0]
        self.settled.append(sid)
        made = await leerie._run_script("new-worktree.sh", sid, RUN_ID, st=st)
        assert made.returncode == 0, made.stderr
        tree = Path(made.stdout.strip().splitlines()[-1])
        tips = {a: _git(run.dir / f"repo.{a}", "rev-parse", RUN_BRANCH_REF)
                for a in BRANCHES}
        self.cut[sid] = (tree, _git(tree, "rev-parse", "HEAD"), tips)
        assert _git(tree, "symbolic-ref", "HEAD") == f"{SUBTASK_REFS}/{sid}"
        assert Path(_git(tree, "rev-parse", "--path-format=absolute",
                         "--git-common-dir")).resolve() \
            == (run.dir / f"tree-repos.{alias}" / tree.name).resolve()
        await leerie._make_peer_views(st, leerie_dir, sid, tree)
        self._look_at_peers(sid, st, tree)
        await self._before_commit(sid, leerie_dir, st, tree)
        (tree / f"{sid}.py").write_text(f"DONE = '{sid}'\n")
        _git(tree, "add", "-A")
        _git(tree, "-c", "user.email=t@x", "-c", "user.name=t", "commit",
             "-qm", sid)
        worker_exit(tree)
        st.data["subtask_status"][sid] = "complete"
        st.save()
        return {"subtask_id": sid, "status": "complete", "summary": "ok"}

    async def _before_commit(self, sid, leerie_dir, st, tree: Path) -> None:
        """For a subclass: the tree is cut and its peer views made."""

    def _worker_env(self, sid) -> dict[str, str]:
        env = {}
        for var in self.leerie._WORKER_ENV_DIRS:
            env[var] = str(self.run.dir / "workers" / sid / var.lower())
            Path(env[var]).mkdir(parents=True, exist_ok=True)
        return env

    def _look_at_peers(self, sid, st, tree: Path) -> None:
        views = self.leerie._peer_view_paths(tree)
        if not views:
            return
        run_dir = self.run.dir
        env = self._worker_env(sid)
        self.peer[sid] = {
            "views": views,
            "files": sorted(p.name for p in views[0].glob("*.py")),
            "head": _git(views[0], "rev-parse", "HEAD"),
            "worker": self.leerie._worker_grants(
                run_dir=run_dir, state=st.data, schema_key="implementer",
                cwd=tree, allowed_tools=self.leerie.ACT_TOOLS, env=env,
                state_root=run_dir.parent.parent, extra_reads=views),
            "measurement": self.leerie._measurement_grants(st, tree),
        }

    async def claude_p(self, **kw):
        # Nothing conflicts here, so the one worker that may be asked is the
        # integration judge, which finds nothing.
        assert kw["schema_key"] == "integration_judge", kw["sid"]
        return {"merge_reviewed": True, "rationale": "r", "defects": []}


def _execute(leerie, run, world, die_before_merging=None) -> None:
    async def _noop(*_a, **_k):
        return None

    real_merge = leerie._integrate_merge

    async def merge(staging, st, sid):
        if sid == die_before_merging:
            raise _Crash(sid)
        world.merged.append((sid, staging.parent.name))
        return await real_merge(staging, st, sid)

    with pytest.MonkeyPatch.context() as m:
        for name, fake in (("_assert_repo_unchanged", _noop),
                           ("_settle_subtask", world.settle),
                           ("claude_p", world.claude_p),
                           ("_integrate_merge", merge),
                           ("_disk_free_ratio", lambda *a: 1.0)):
            m.setattr(leerie, name, fake)
        asyncio.run(leerie.phase_execute(
            run.st.run_dir, run.st, dict(leerie.DEFAULT_CAPS),
            {"integrator": "sonnet", "integration_judge": "sonnet"},
            {"integrator": "low", "integration_judge": "medium"}))


def _integrated(run, alias: str) -> list[str]:
    """The subtasks merged into `alias`'s run branch, oldest first."""
    subjects = _git(run.dir / f"repo.{alias}", "log", "--first-parent",
                    "--reverse", "--format=%s", RUN_BRANCH_REF).splitlines()
    return [s.removeprefix("leerie: integrate ") for s in subjects
            if s.startswith("leerie: integrate ")]


def _not_integrated(leerie, run, alias: str, sids: list[str]) -> list[str]:
    with leerie._bound_repo(alias):
        return asyncio.run(leerie._wave_sids_not_integrated(
            run.dir / f"worktrees.{alias}" / "staging", RUN_ID, sids,
            run.st.data.get("settled_heads")))


def test_state_holds_one_entry_per_repository(two_repo_run):
    run = two_repo_run
    on_disk = json.loads((run.dir / "state.json").read_text())
    for data in (run.st.data, on_disk):
        assert list(data["repos"]) == ["api", "web"]
        for alias, entry in data["repos"].items():
            assert entry["root"] == str(run.work / alias)
            assert entry["working_branch"] == BRANCHES[alias]
            assert entry["pr_base_branch"] == PR_BASES[alias]
            # Empty until that repository's run branch is cut.
            assert entry["base_sha"] == ""
        for flat in ("working_branch", "pr_base_branch", "base_sha"):
            assert flat not in data


def test_each_alias_has_its_own_siblings_and_no_repos_directory(
        leerie, two_repo_run):
    run = two_repo_run
    _plan(run)
    _execute(leerie, run, _World(leerie, run))
    for alias in BRANCHES:
        # The base is the tip of that repository's own working branch.
        assert run.st.data["repos"][alias]["base_sha"] == run.base[alias]
        with leerie._bound_repo(alias):
            # A ref-less clone in the run's trees: what fills `clone-gits`.
            wt = run.dir / f"worktrees.{alias}" / f"{TREE_PREFIX}probe"
            assert leerie._acceptance_writer_checkout(
                run.st, wt, run.base[alias], writer=None) == "clone"
        assert (run.dir / f"repo.{alias}" / "HEAD").is_file()
        assert (run.dir / f"worktrees.{alias}" / "staging").is_dir()
        assert (run.dir / f"tree-repos.{alias}" / "staging" / "HEAD").is_file()
        assert (run.dir / f"clone-gits.{alias}" / wt.name / "HEAD").is_file()
    assert run.base["api"] != run.base["web"]
    assert not (run.dir / "repos").exists()
    for bare in ("repo", "worktrees", "tree-repos", "clone-gits"):
        assert not (run.dir / bare).exists(), bare


def test_a_tree_is_cut_from_its_own_run_branch_tip(leerie, two_repo_run):
    run = two_repo_run
    _plan(run)
    world = _World(leerie, run)
    _execute(leerie, run, world)
    for sid, (alias, _) in SUBTASKS.items():
        tree, head, tips = world.cut[sid]
        assert tree == (run.dir / f"worktrees.{alias}"
                        / f"{TREE_PREFIX}{sid}").resolve()
        assert head == tips[alias]
        assert head != tips["web" if alias == "api" else "api"]
    # Wave 2's tree holds `web`'s wave 1, and none of `api`'s.
    _, head, _ = world.cut["feat-003"]
    assert head != run.base["web"]
    web = run.dir / "repo.web"
    files = _git(web, "ls-tree", "--name-only", head).splitlines()
    assert "feat-002.py" in files and "feat-001.py" not in files


def test_each_repository_integrates_only_its_own_subtasks(leerie,
                                                          two_repo_run):
    run = two_repo_run
    _plan(run)
    world = _World(leerie, run)
    _execute(leerie, run, world)
    assert world.merged == [("feat-001", "worktrees.api"),
                            ("feat-002", "worktrees.web"),
                            ("feat-003", "worktrees.web")]
    assert _integrated(run, "api") == ["feat-001"]
    assert _integrated(run, "web") == ["feat-002", "feat-003"]
    assert run.st.data["completed_waves"] == 2
    for alias, user in run.users.items():
        assert _refs(user) == run.before[alias], alias
        assert _git(user, "status", "--porcelain") == ""


def test_a_provider_view_is_read_and_never_written(leerie, two_repo_run):
    run = two_repo_run
    _plan(run)
    world = _World(leerie, run)
    _execute(leerie, run, world)
    # Only the subtask with a predecessor in the other repository.
    assert list(world.peer) == ["feat-003"]
    seen = world.peer["feat-003"]
    view = (run.dir / "worktrees.api" / f"{TREE_PREFIX}peer-feat-003")
    assert seen["views"] == [view]
    assert seen["head"] == _git(run.dir / "repo.api", "rev-parse",
                                RUN_BRANCH_REF)
    assert "feat-001.py" in seen["files"]
    for kind in ("worker", "measurement"):
        grants = seen[kind]
        for path in (view, run.dir / "repo.api"):
            assert str(path.resolve()) in grants.ro, (kind, path)
        for path in (view, run.dir / "repo.api",
                     run.dir / "worktrees.api" / "staging"):
            assert str(path.resolve()) not in grants.rw, (kind, path)
    # The view goes when the subtask settles.
    assert not view.exists()


def test_a_crash_between_repositories_is_re_entered(leerie, two_repo_run):
    """`api` merged, the process died before `web` did: git ancestry alone
    says what is left, and the resume merges only that."""
    run = two_repo_run
    _plan(run)
    first = _World(leerie, run)
    with pytest.raises(_Crash):
        _execute(leerie, run, first, die_before_merging="feat-002")
    assert first.merged == [("feat-001", "worktrees.api")]
    _resume(leerie, run)
    assert run.st.data["completed_waves"] == 0
    assert _not_integrated(leerie, run, "api", ["feat-001"]) == []
    assert _not_integrated(leerie, run, "web", ["feat-002"]) == ["feat-002"]
    assert _integrated(run, "web") == []
    api_tip = _git(run.dir / "repo.api", "rev-parse", RUN_BRANCH_REF)

    second = _World(leerie, run)
    _execute(leerie, run, second)
    # Wave 1 is re-entered without running either implementer again.
    assert second.settled == ["feat-003"]
    assert second.merged == [("feat-002", "worktrees.web"),
                             ("feat-003", "worktrees.web")]
    assert _git(run.dir / "repo.api", "rev-parse", RUN_BRANCH_REF) == api_tip
    assert _integrated(run, "api") == ["feat-001"]
    assert _integrated(run, "web") == ["feat-002", "feat-003"]
    assert run.st.data["completed_waves"] == 2
    for alias, user in run.users.items():
        assert _refs(user) == run.before[alias], alias


def test_one_repository_keeps_its_paths_and_branch_names(leerie, tmp_path,
                                                         monkeypatch):
    """The one-repository case of the same scripts, spelled out;
    tests/test_single_repo_equivalence.py pins the rest of it."""
    monkeypatch.setenv("LEERIE_REPO_ALIASES", "api")
    monkeypatch.setenv("LEERIE_REPO_ALIAS", "api")
    monkeypatch.setenv("LEERIE_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(leerie, "_CURRENT_RUN_ID", None, raising=False)
    user = _user_repo(tmp_path / "api", "main")
    monkeypatch.chdir(user)
    st = leerie.State(tmp_path / "state", RUN_ID, repo_root=user)
    st.data = {"repos": {"api": {"root": str(user), "base_sha": "",
                                 "working_branch": "main"}}}
    try:
        asyncio.run(leerie._ensure_run_repo_or_die(st))
        for argv in (("setup-run.sh", RUN_ID, "main"),
                     ("new-worktree.sh", "feat-001", RUN_ID)):
            proc = asyncio.run(leerie._run_script(*argv, st=st))
            assert proc.returncode == 0, proc.stderr
    finally:
        st.release_lock()
    run = tmp_path / "state" / "runs" / RUN_ID
    tree = run / "worktrees.api" / f"{TREE_PREFIX}feat-001"
    assert Path(proc.stdout.strip()).resolve() == tree.resolve()
    assert _git(tree, "symbolic-ref", "HEAD") == f"{SUBTASK_REFS}/feat-001"
    assert _git(run / "worktrees.api" / "staging", "symbolic-ref",
                "HEAD") == RUN_BRANCH_REF
    assert (run / "repo.api" / "HEAD").is_file()
    assert (run / "tree-repos.api" / tree.name / "HEAD").is_file()
    assert not (run / "repos").exists()


class _Spawned(BaseException):
    """`claude_p` reached the CLI start; nothing is started."""


class _GrantWorld(_World):
    """`_World` that, in each tree, derives the grants with and without its
    peer views and spawns the implementer through the real `claude_p`, up to
    the CLI start. For the subtask with a provider it then moves `api`'s run
    branch and spawns the next attempt."""

    def __init__(self, leerie, run, monkeypatch):
        super().__init__(leerie, run)
        # Taken before `_execute` replaces it with the scripted one.
        self.real_claude_p = leerie.claude_p
        self.spawns: dict[str, list[SimpleNamespace]] = {}
        self.grants: dict[str, SimpleNamespace] = {}

        async def start(cmd, *_a, **kw):
            raise _Spawned(cmd, kw["grants"])

        monkeypatch.setattr(leerie, "_invoke_admitted", start)

    async def _before_commit(self, sid, leerie_dir, st, tree: Path) -> None:
        self.spawns[sid] = [await self._spawn(sid, st, tree)]
        views = self.leerie._peer_view_paths(tree)
        if not views:
            return
        self.grants[sid] = self._derive(sid, st, tree, views)
        # The provider commits again; the next attempt is shown that.
        repo = self.run.dir / "repo.api"
        new = _git(repo, "-c", "user.email=t@x", "-c", "user.name=t",
                   "commit-tree", f"{RUN_BRANCH_REF}^{{tree}}", "-p",
                   RUN_BRANCH_REF, "-m", "later")
        old = _git(repo, "rev-parse", RUN_BRANCH_REF)
        _git(repo, "update-ref", RUN_BRANCH_REF, new)
        await self.leerie._make_peer_views(st, leerie_dir, sid, tree)
        self.spawns[sid].append(await self._spawn(sid, st, tree))
        # Put back: integration is `api`'s own history.
        _git(repo, "update-ref", RUN_BRANCH_REF, old)
        self.provider_tips = (old, new)

    async def _spawn(self, sid, st, tree: Path) -> SimpleNamespace:
        try:
            await self.real_claude_p(
                user_prompt="implement", system_prompt="sys",
                schema_key="implementer", cwd=str(tree),
                allowed_tools=self.leerie.ACT_TOOLS, max_turns=1,
                autonomous=True, caps=dict(self.leerie.DEFAULT_CAPS), st=st,
                model="haiku", sid=sid)
        except _Spawned as spawned:
            cmd, grants = spawned.args
        else:
            raise AssertionError(f"{sid}: no spawn")
        add_dirs = [cmd[i + 1] for i, a in enumerate(cmd) if a == "--add-dir"]
        return SimpleNamespace(
            add_dirs=add_dirs, grants=grants,
            heads=[_git(Path(d), "rev-parse", "HEAD") for d in add_dirs])

    def _derive(self, sid, st, tree: Path, views) -> SimpleNamespace:
        leerie, run_dir = self.leerie, self.run.dir
        env = self._worker_env(sid)

        def worker(**kw):
            return leerie._worker_grants(
                run_dir=run_dir, state=st.data, schema_key="implementer",
                cwd=tree, allowed_tools=leerie.ACT_TOOLS, env=env,
                state_root=run_dir.parent.parent, **kw)

        # With no record of the views, a measurement has only what it is
        # handed.
        with pytest.MonkeyPatch.context() as m:
            m.setattr(leerie, "_PEER_VIEWS", {})
            measure = leerie._measurement_grants(st, tree)
            measure_extra = leerie._measurement_grants(
                st, tree, extra_reads=views)
        return SimpleNamespace(
            worker=(worker(), worker(extra_reads=views)),
            measurement=(measure, measure_extra),
            recorded=leerie._measurement_grants(st, tree))


def _covered(paths, target: Path) -> bool:
    """Whether a grant among `paths` reaches `target`."""
    target = target.resolve()
    return any(target.is_relative_to(p) for p in paths)


def test_a_peer_view_adds_reads_of_it_alone_and_no_write(
        leerie, two_repo_run, monkeypatch):
    run = two_repo_run
    _plan(run)
    held_out = run.dir / "acceptance" / "set-1" / "test_held.py"
    held_out.parent.mkdir(parents=True)
    held_out.write_text("held\n")
    world = _GrantWorld(leerie, run, monkeypatch)
    _execute(leerie, run, world)
    assert list(world.grants) == ["feat-003"]
    got = world.grants["feat-003"]
    view = run.dir / "worktrees.api" / f"{TREE_PREFIX}peer-feat-003"
    repo = run.dir / "repo.api"
    # The view, and the run repository its git metadata is in.
    added = {str(view.resolve()), str(repo.resolve())}
    pairs = {"worker": got.worker, "measurement": got.measurement,
             "recorded": (got.measurement[0], got.recorded)}
    for kind, (base, with_view) in pairs.items():
        assert set(with_view.rw) == set(base.rw), kind
        assert set(with_view.ro) - set(base.ro) == added, kind
        assert set(base.ro) <= set(with_view.ro), kind
        assert not added & set(with_view.rw), kind
        # Neither the view nor the provider's refs, by any grant above them.
        for path in (view, repo / "refs", repo / "packed-refs"):
            assert not _covered(with_view.rw, path), (kind, path)
            assert not _covered(base.ro + base.rw, path), (kind, path)
        for path in (run.dir / "state.json", held_out,
                     run.dir / "worktrees.api" / "staging",
                     run.dir / "tree-repos.api" / "staging"):
            assert not _covered(with_view.ro + with_view.rw, path), (
                kind, path)


def test_only_a_cross_repo_dependent_is_handed_the_providers_fresh_view(
        leerie, two_repo_run, monkeypatch):
    run = two_repo_run
    _plan(run)
    world = _GrantWorld(leerie, run, monkeypatch)
    _execute(leerie, run, world)
    for sid in ("feat-001", "feat-002"):
        [spawn] = world.spawns[sid]
        assert spawn.add_dirs == [], sid
        assert not _covered(
            spawn.grants.ro + spawn.grants.rw,
            run.dir / ("repo.web" if sid == "feat-001" else "repo.api")), sid
    view = run.dir / "worktrees.api" / f"{TREE_PREFIX}peer-feat-003"
    first, second = world.spawns["feat-003"]
    integrated, later = world.provider_tips
    assert integrated != run.base["api"]
    assert integrated != later
    for spawn, tip in ((first, integrated), (second, later)):
        assert spawn.add_dirs == [str(view)]
        assert spawn.heads == [tip]
        assert str(view.resolve()) in spawn.grants.ro
        assert not _covered(spawn.grants.rw, view)
    # The first view holds what the provider's subtask committed.
    assert _git(run.dir / "repo.api", "show",
                f"{integrated}:feat-001.py") == "DONE = 'feat-001'"


@pytest.mark.skipif(not sys.platform.startswith("linux") or not HAS_JQ,
                    reason="drives the launcher: reads /proc, needs jq")
def test_two_repositories_under_one_alias_die_in_the_launcher(tmp_path):
    w = make_world(tmp_path)
    other = _user_repo(w["world"] / "other", "main")
    rc, out = run_to_end(
        w, ["--no-push", "--repo", "api=repo", "--repo", f"api={other}",
            "a task"], cwd=w["world"])
    assert rc == 1, out
    assert "two repositories are both 'api'" in out
    assert str(w["repo"].resolve()) in out and str(other.resolve()) in out
    # Before any container.
    assert run_argv(w) == []
