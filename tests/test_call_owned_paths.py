"""A path a call makes is the call's own (DESIGN §6 *A path a call makes is
the call's own*; #1186).

The orchestrator is process 1 in its container and runs blocking work on
threads, so a scratch named by the process alone (`.claude-config.tmp-1`)
was every concurrent builder's: after a resume the workers that start
together each rebuilt the template into it, and a judge died twice with
`[Errno 17] File exists`. Real `_claude_config_template` / `_worker_dirs`
driven from several threads at once against a fixture configuration.

What calls share is made once (*What calls share is made once*; #1276): real
`_measure_dir_at` on worktrees of a real run repository, the interleaving
that lost a held-out set's directory forced, never waited for."""
from __future__ import annotations

import ast
import os
import threading
from pathlib import Path

import pytest

from tests.conftest import REPO_ROOT
from tests.conftest import run_git_cwd_first_stdout as _git

THREADS = 8
TRIALS = 5


@pytest.fixture()
def src(tmp_path, monkeypatch):
    """A configuration big enough that a copy takes long enough to overlap."""
    c = tmp_path / "claude"
    (c / "skills" / "s").mkdir(parents=True)
    for i in range(200):
        (c / "skills" / "s" / f"f{i}.md").write_text("x" * 1000)
    (c / "settings.json").write_text('{"model": "fixture"}')
    (c / ".credentials.json").write_text('{"k": 1}')
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(c))
    return c


@pytest.fixture()
def runs(tmp_path, leerie):
    r = tmp_path / "runs"
    r.mkdir()
    yield r
    leerie._rmtree_owned(r)   # the template is read-only


def _storm(fn) -> tuple[list, list[str]]:
    """`fn()` from THREADS threads released together: (results, errors)."""
    gate = threading.Barrier(THREADS)
    got, errs, lock = [], [], threading.Lock()

    def one():
        gate.wait()
        try:
            r = fn()
            with lock:
                got.append(r)
        except BaseException as e:   # noqa: BLE001 - the test's finding
            with lock:
                errs.append(repr(e))

    ts = [threading.Thread(target=one) for _ in range(THREADS)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    return got, errs


def test_threads_building_the_template_at_once_all_get_it(leerie, src, runs):
    for trial in range(TRIALS):
        run_dir = runs / f"run{trial}"
        run_dir.mkdir()
        got, errs = _storm(lambda: leerie._claude_config_template(run_dir))
        assert errs == []
        t = run_dir / leerie.CLAUDE_CONFIG_TEMPLATE
        assert got == [t] * THREADS
        assert (t / leerie._CLAUDE_CONFIG_TEMPLATE_MARK).is_file()
        assert (t / "settings.json").read_text() == '{"model": "fixture"}'
        assert len(list((t / "skills" / "s").iterdir())) == 200
        # Every later builder removed its own copy; only the template is left.
        assert sorted(p.name for p in run_dir.iterdir()) == [
            leerie.CLAUDE_CONFIG_TEMPLATE]


def test_workers_starting_together_on_a_resume_all_get_a_configuration(
        leerie, src, runs):
    """The issue's shape: no template yet (a resume removed it), and every
    worker that starts at once builds it on its way to its own
    configuration."""
    for trial in range(TRIALS):
        run_dir = runs / f"run{trial}"
        run_dir.mkdir()
        ids = iter(range(THREADS))
        lock = threading.Lock()

        def one():
            with lock:
                sid = f"judge-s{next(ids)}"
            return leerie._worker_dirs(run_dir, sid, None,
                                       private_tmp=False)[0]

        got, errs = _storm(one)
        assert errs == []
        assert sorted(c.parent.name.rsplit("-", 2)[0] for c in got) == [
            f"judge-s{k}" for k in range(THREADS)]
        for config in got:
            assert (config / "settings.json").read_text() == (
                '{"model": "fixture"}')
            assert (config / "skills").resolve() == (
                run_dir / leerie.CLAUDE_CONFIG_TEMPLATE / "skills")
        assert sorted(p.name for p in run_dir.iterdir()) == sorted(
            [leerie.CLAUDE_CONFIG_TEMPLATE, leerie.WORKERS_DIR])


def test_workers_given_one_sid_at_once_share_nothing(leerie, src, runs):
    """#1296: `sid` is a label several live calls may carry. Each call gets
    a configuration and a temporary directory no other has, and all are
    there once every call has made its own."""
    for trial in range(TRIALS):
        run_dir = runs / f"run{trial}"
        run_dir.mkdir()
        got, errs = _storm(lambda: leerie._worker_dirs(run_dir, "judge-x",
                                                       None))
        try:
            assert errs == []
            for k in (0, 1):
                made = {dirs[k] for dirs in got}
                assert len(made) == THREADS
                assert all(d.is_dir() for d in made)
        finally:
            leerie._remove_worker_dirs(run_dir)
        assert not any(tmp.exists() for _config, tmp in got)


@pytest.mark.parametrize("private_tmp", [True, False])
def test_a_session_still_running_is_not_resumed_over(leerie, src, runs,
                                                     private_tmp):
    """A resume runs in the directories of the session it continues. While
    that session's call still runs they are in use: the resume is refused
    and what the call has there stays. Once it returned, the resume runs in
    its configuration, in a new temporary directory."""
    run_dir = runs / "run"
    run_dir.mkdir()
    config, tmp = leerie._worker_dirs(run_dir, "impl", None, private_tmp)
    (config / "projects" / "cwd").mkdir(parents=True)
    (config / "projects" / "cwd" / "S1.jsonl").write_text("{}")
    (tmp / "in-use").write_text("x")
    try:
        with pytest.raises(leerie.WorkerError, match="S1.*impl-clean1"):
            leerie._worker_dirs(run_dir, "impl-clean1", "S1", private_tmp)
        assert (tmp / "in-use").read_text() == "x"
        leerie._rmtree_owned(tmp)                     # the call returned
        assert leerie._worker_dirs(run_dir, "impl-clean1", "S1",
                                   private_tmp) == (config, tmp)
        assert list(tmp.iterdir()) == []
    finally:
        leerie._remove_worker_dirs(run_dir)


def test_publish_keeps_what_another_call_published(leerie, tmp_path):
    dest, scratch = tmp_path / "d", tmp_path / ".d.tmp-x"
    dest.mkdir()
    (dest / "a").write_text("first")
    scratch.mkdir()
    (scratch / "a").write_text("second")
    leerie._publish_dir(scratch, dest)
    assert (dest / "a").read_text() == "first"
    assert not scratch.exists()


def test_scratch_names_never_repeat_in_one_process(leerie, tmp_path):
    dest = tmp_path / "claude-config"
    names = set()
    for _ in range(100):
        with leerie._scratch_beside(dest) as tmp:
            names.add(tmp.name)
    assert len(names) == 100
    assert all(n.startswith(".claude-config.tmp-") for n in names)


def test_a_stopped_builders_template_scratch_goes_with_the_template(
        leerie, src, runs):
    run_dir = runs / "run"
    run_dir.mkdir()
    leerie._claude_config_template(run_dir)
    left = run_dir / ".claude-config.tmp-1-7"
    (left / "x").mkdir(parents=True)
    (left / ".credentials.json").write_text('{"k": 1}')
    assert leerie._remove_worker_dirs(run_dir) is True
    assert list(run_dir.iterdir()) == []


@pytest.fixture()
def tree_at(leerie, tmp_path):
    """`tree_at(name)`: a worktree of a real run repository, made (again) at
    its path in the run's `worktrees/`, with `_git_dirs_of` it."""
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    src = tmp_path / "src"
    src.mkdir()
    _git(src, "init", "-q")
    (src / "a").write_text("x")
    _git(src, "add", "a")
    _git(src, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "a")
    repo = leerie._run_repo_path(run_dir)
    _git(src, "clone", "-q", "--bare", str(src), str(repo))

    def make(name):
        wt = leerie._run_worktrees(run_dir) / name
        if wt.exists():
            _git(repo, "worktree", "remove", "--force", str(wt))
        _git(repo, "worktree", "add", "-q", "--detach", str(wt), "HEAD")
        return wt, leerie._git_dirs_of(wt)
    make.run_dir = run_dir
    return make


def _tree_stores(leerie, run_dir: Path, name: str) -> Path:
    """Something in the tree's own stores, as a command in it leaves."""
    f = (leerie._stores_home(run_dir) / leerie.TREE_STORES_DIRNAME / name
         / "kept")
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text("x")
    return f


def force_first_readers_together(leerie, monkeypatch) -> None:
    """Every call that finds a tree with no measurement id waits there for a
    second one (a second at most), so two that can both find none do."""
    together, real = threading.Barrier(2), leerie._read_beneath

    def read(anchor, path, **kw):
        try:
            return real(anchor, path, **kw)
        except FileNotFoundError:
            if Path(path).name == leerie._MEASURE_ID_FILE:
                try:
                    together.wait(1)
                except threading.BrokenBarrierError:
                    pass
            raise
    monkeypatch.setattr(leerie, "_read_beneath", read)


def test_measurements_starting_together_on_a_new_tree_share_one_directory(
        leerie, tree_at, monkeypatch):
    """#1276: each gave the tree an id, and the next call's sweep removed
    the directory, reports and temp directory one of them was using."""
    wt, dirs = tree_at("measure-1")
    run_dir = tree_at.run_dir
    force_first_readers_together(leerie, monkeypatch)
    got, errs = _storm(lambda: leerie._measure_dir_at(run_dir, wt, dirs))
    assert errs == []
    assert len(got) == THREADS and len(set(got)) == 1
    own = got[0]
    leerie._measure_dir_at(run_dir, wt, dirs)         # sweeps
    assert (own / "reports").is_dir()
    assert leerie._private_tmp(own).is_dir()
    assert [p.name for p in own.parent.glob("*.tree")] == [f"{own.name}.tree"]


@pytest.mark.parametrize("how", ["a directory at its name", "no write bit"])
def test_an_id_that_cannot_be_kept_is_the_same_for_every_call(
        leerie, tree_at, how):
    """A worker writes its tree's git directory, so it can keep the id from
    being written. A fresh id per call then removed the last call's
    directory and emptied the tree's own stores under its command."""
    if how == "no write bit" and os.geteuid() == 0:
        pytest.skip("root writes whatever the mode")
    run_dir = tree_at.run_dir
    earlier = _tree_stores(leerie, run_dir, "t")
    wt, dirs = tree_at("t")
    id_dir = leerie._measure_id_dir(run_dir, wt, dirs)
    if how == "no write bit":
        id_dir.chmod(0o500)
    else:
        (id_dir / leerie._MEASURE_ID_FILE).mkdir()
    try:
        first = leerie._measure_dir_at(run_dir, wt, dirs)
        assert not earlier.exists()       # an earlier tree's, at this path
        stores = _tree_stores(leerie, run_dir, "t")
        (first / "reports" / "r").write_text("x")
        assert leerie._measure_dir_at(run_dir, wt, dirs) == first
        assert (first / "reports" / "r").read_text() == "x"
        assert stores.read_text() == "x"
    finally:
        id_dir.chmod(0o700)
    # A tree made again there is another tree.
    wt, dirs = tree_at("t")
    assert leerie._measure_dir_at(run_dir, wt, dirs) != first
    assert not stores.exists()


def test_what_a_call_sets_aside_is_its_own_to_remove(
        leerie, tree_at, monkeypatch):
    """One `.gone/` for every call was removed by one while another moved
    into it: `No such file or directory` out of the measurement's grant.
    An earlier call's removal is held until a later call moves its own: a
    name the two share is either still taken or, where it is made before
    the move, removed in between."""
    run_dir = tree_at.run_dir
    removals, real_rm = [], leerie._rmtree_owned

    def held_rm(path, *a, **kw):
        if Path(path).name.startswith(".gone"):
            removals.append(Path(path))           # held: run below
            return True
        return real_rm(path, *a, **kw)
    real_mkdir, earlier = leerie._mkdir_private, []

    def mkdir(path, top):
        real_mkdir(path, top)
        if Path(path).name.startswith(".gone"):
            for p in earlier:
                real_rm(p)
    monkeypatch.setattr(leerie, "_rmtree_owned", held_rm)
    monkeypatch.setattr(leerie, "_mkdir_private", mkdir)
    for name in ("t1", "t2"):
        stores = _tree_stores(leerie, run_dir, name)
        wt, dirs = tree_at(name)
        own = leerie._measure_dir_at(run_dir, wt, dirs)
        assert own.is_dir() and not stores.exists()
        leerie._STORES_REMOVING.pop(os.path.realpath(wt)).join()
        earlier[:] = removals
    assert len(set(removals)) == 2


def test_a_directory_its_command_made_read_only_is_set_aside_too(
        leerie, tree_at):
    """A command can take the write bit off a directory it is granted, and
    one without it moves to no other parent. That never keeps the sweep from
    the other trees' directories, nor fails a tree made again where an
    earlier one's stores were left so."""
    if os.geteuid() == 0:
        pytest.skip("root moves it whatever the mode")
    run_dir = tree_at.run_dir
    owns, tmps = [], []
    for name in ("t1", "t2", "t3"):
        wt, dirs = tree_at(name)
        owns.append(leerie._measure_dir_at(run_dir, wt, dirs))
        tmps.append(leerie._private_tmp(owns[-1]))
    owns[1].chmod(0o500)
    stores = _tree_stores(leerie, run_dir, "t2")
    stores.parent.chmod(0o500)
    try:
        made = [leerie._measure_dir_at(run_dir, *tree_at(name))
                for name in ("t1", "t2", "t3")]
        assert not stores.parent.exists()
        assert [d.exists() for d in owns + tmps] == [False] * 6
    finally:
        for d in (owns[1], stores.parent):      # pytest removes what is left
            if d.exists():
                d.chmod(0o700)
    assert sorted(p.name for p in made[0].parent.glob("*.tree")) == sorted(
        f"{d.name}.tree" for d in made)


def test_no_name_interpolates_the_process_id_but_call_name():
    """A name of the process alone is every concurrent call's name: the one
    place a name takes `os.getpid()` is `_call_name`, which adds the call's
    own number."""
    tree = ast.parse((REPO_ROOT / "orchestrator" / "leerie.py").read_text())
    owner: dict[int, str] = {}
    for fn in ast.walk(tree):
        if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for n in ast.walk(fn):
                owner.setdefault(id(n), fn.name)
    offenders = [
        f"{owner.get(id(n), '<module>')}:{n.lineno}"
        for n in ast.walk(tree)
        if isinstance(n, ast.JoinedStr)
        and any(isinstance(c, ast.Call)
                and ast.unparse(c.func) == "os.getpid"
                for c in ast.walk(n))
        and owner.get(id(n)) != "_call_name"]
    assert offenders == []
