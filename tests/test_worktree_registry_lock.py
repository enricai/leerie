"""Every change to a run repository's worktree registry holds the
repository-wide worktree lock (DESIGN §6 *One repository-wide lock, held by
every change to the registry*; #1334).

git does not serialise its own worktree verbs: `worktree add` and `worktree
remove` each walk every entry of `<git-common-dir>/worktrees/`, and an entry
another verb deletes mid-walk is fatal to the walker. The adds and prunes
held `leerie-worktree.lock`; a removal did not. Beside the whole-PR review
(#1330) the measurement pool's removal of its tree killed the review's add —
`fatal: Invalid path '<repo>/worktrees/run-r-measure-1': No such file or
directory` — so the shipped review had no findings and the re-decision
recorded no defect; the reverse left a deleted directory registered, and the
next add at that path failed as "a missing but already registered worktree".
"""
from __future__ import annotations

import ast
import asyncio
import fcntl
import os
import re
import subprocess
import threading
import time
import types
from pathlib import Path

from tests.conftest import run_git_out
from tests.model_time import HANG_SEC

REPO_ROOT = Path(__file__).resolve().parent.parent
REGISTRY_VERBS = ("add", "remove", "prune", "move", "repair")


def _world(leerie, tmp_path: Path):
    """A repository, its run directory and the run's own (bare) repository,
    where every tree of the run is registered."""
    repo = tmp_path / "repo"
    repo.mkdir()
    run_git_out(repo, "init", "-q", "-b", "main")
    (repo / "a.txt").write_text("a\n")
    run_git_out(repo, "add", "-A")
    run_git_out(repo, "commit", "-qm", "base",
                config=("user.email=t@t", "user.name=t"))
    run_dir = tmp_path / "state" / "runs" / "run-id"
    leerie._run_worktrees(run_dir).mkdir(parents=True)
    run_repo = leerie._run_repo_path(run_dir)
    run_git_out(tmp_path, "clone", "-q", "--bare", str(repo), str(run_repo))
    head = run_git_out(repo, "rev-parse", "HEAD")
    st = types.SimpleNamespace(repo_root=repo, run_dir=run_dir,
                               run_id="run-id")
    return st, run_repo, head


def _lock_file(run_repo: Path) -> Path:
    return run_repo / "leerie-worktree.lock"


def _held(lock: Path) -> bool:
    """Whether some open file description holds `lock` now."""
    fd = os.open(str(lock), os.O_WRONLY | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    finally:
        os.close(fd)
    return False


def _watch_registry(monkeypatch, lock: Path) -> list[tuple[str, bool]]:
    """Every `git ... worktree <registry verb>` leerie runs, with whether the
    repository's worktree lock was held while it ran."""
    seen: list[tuple[str, bool]] = []
    real = subprocess.run

    def run(argv, *a, **k):
        args = [str(x) for x in argv] if isinstance(argv, list) else []
        if "worktree" in args[:-1]:
            verb = args[args.index("worktree") + 1]
            if verb in REGISTRY_VERBS:
                seen.append((verb, _held(lock)))
        return real(argv, *a, **k)
    monkeypatch.setattr(subprocess, "run", run)
    return seen


def _registered(run_repo: Path, wt: Path) -> bool:
    listed = run_git_out(run_repo, "worktree", "list", "--porcelain")
    return f"worktree {wt}" in listed.splitlines()


def test_a_trees_add_and_removal_each_hold_the_lock(leerie, tmp_path,
                                                    monkeypatch):
    """The real add and the real removal of a helper tree: each git command
    that changes the registry runs while the lock is held, and the tree and
    its registration are gone afterwards."""
    st, run_repo, head = _world(leerie, tmp_path)
    seen = _watch_registry(monkeypatch, _lock_file(run_repo))
    wt = leerie._helper_worktree_path(st, "measure-1")
    r = leerie._worktree_add_detached(st, wt, head)
    assert r.returncode == 0, r.stderr
    assert _registered(run_repo, wt)
    leerie._remove_worktree(["--git-dir", str(run_repo)], wt)
    assert seen == [("add", True), ("remove", True)]
    assert not wt.exists() and not _registered(run_repo, wt)
    # The lock is the command's alone: given back after it.
    assert not _held(_lock_file(run_repo))


def test_a_subtask_trees_reset_and_prune_hold_the_lock(leerie, tmp_path,
                                                       monkeypatch):
    """A subtask tree's prune and reset ran `git worktree remove` with no
    lock, beside sibling subtasks' adds; each now removes its tree's
    directory and then its registration under the lock."""
    st, run_repo, head = _world(leerie, tmp_path)
    monkeypatch.chdir(st.repo_root)
    trees = {sid: leerie._subtask_worktree_path(st.run_dir, sid)
             for sid in ("sid-a", "sid-b")}
    for wt in trees.values():
        r = leerie._worktree_add_detached(st, wt, head)
        assert r.returncode == 0, r.stderr
    seen = _watch_registry(monkeypatch, _lock_file(run_repo))
    asyncio.run(leerie._prune_subtask_worktree("sid-a", st.run_dir))
    asyncio.run(leerie._reset_subtask_worktree("sid-b", st.run_dir,
                                               "run-id"))
    removals = [held for verb, held in seen if verb == "remove"]
    assert removals == [True, True], seen
    assert all(held for _verb, held in seen), seen
    for wt in trees.values():
        assert not wt.exists() and not _registered(run_repo, wt)


def test_the_abnormal_exit_cleanup_holds_the_lock(leerie, tmp_path,
                                                  monkeypatch):
    """The abnormal-exit sweep's per-tree removal and its prune hold the
    lock too."""
    st, run_repo, head = _world(leerie, tmp_path)
    wts = [leerie._helper_worktree_path(st, f"measure-{n}") for n in (1, 2)]
    for wt in wts:
        assert leerie._worktree_add_detached(st, wt, head).returncode == 0
    seen = _watch_registry(monkeypatch, _lock_file(run_repo))
    leerie._cleanup_on_abnormal_exit(st, full_purge=False)
    assert [v for v, _h in seen if v == "remove"] == ["remove", "remove"]
    assert all(held for _verb, held in seen), seen
    for wt in wts:
        assert not wt.exists() and not _registered(run_repo, wt)


def test_a_timeout_bounds_the_wait_for_the_lock_too(leerie, monkeypatch):
    """A removal given a timeout (the abnormal-exit cleanup's deadline) waits
    for the lock no longer than that timeout, and git gets only what the
    wait left: a stuck holder must not stretch one 240 s cleanup to 120 s
    per tree. The clock is the test's, so no verdict rests on host speed."""
    now = [1000.0]
    waits: list[float] = []
    timeouts: list[float | None] = []

    @leerie.contextlib.contextmanager
    def stuck_lock(at, wait):
        waits.append(wait)
        now[0] += wait  # a holder that never lets go: the whole wait passes
        yield False

    def run(argv, *a, **k):
        timeouts.append(k.get("timeout"))
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(leerie, "time", types.SimpleNamespace(
        monotonic=lambda: now[0], sleep=time.sleep))
    monkeypatch.setattr(leerie, "_worktree_registry_lock", stuck_lock)
    monkeypatch.setattr(leerie.subprocess, "run", run)
    leerie._worktree_registry_git(["--git-dir", "r"], "remove", "--force",
                                  "w", timeout=5.0)
    leerie._worktree_registry_git(["--git-dir", "r"], "remove", "--force",
                                  "w", timeout=200.0)
    leerie._worktree_registry_git(["--git-dir", "r"], "add", "w", "HEAD")
    assert waits == [5.0, leerie._WORKTREE_ADD_LOCK_WAIT_SEC,
                     leerie._WORKTREE_ADD_LOCK_WAIT_SEC]
    assert timeouts[0] <= 0.01
    assert timeouts[1] == 200.0 - leerie._WORKTREE_ADD_LOCK_WAIT_SEC
    assert timeouts[2] is None


def test_a_removal_beside_a_holder_waits_for_it(leerie, tmp_path):
    """The interleaving itself: while another holder (a script's or a
    sibling's add) has the lock, a removal takes the tree's directory but
    leaves the registry alone until the lock is given back."""
    st, run_repo, head = _world(leerie, tmp_path)
    wt = leerie._helper_worktree_path(st, "measure-1")
    assert leerie._worktree_add_detached(st, wt, head).returncode == 0
    entry = run_repo / "worktrees" / wt.name
    assert entry.is_dir()
    fd = os.open(str(_lock_file(run_repo)), os.O_WRONLY | os.O_CREAT, 0o644)
    fcntl.flock(fd, fcntl.LOCK_EX)
    t = threading.Thread(target=leerie._remove_worktree,
                         args=(["--git-dir", str(run_repo)], wt))
    try:
        t.start()
        deadline = time.monotonic() + HANG_SEC
        while wt.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert not wt.exists()
        # The directory is gone; the registration waits for the lock.
        assert entry.is_dir() and t.is_alive()
    finally:
        os.close(fd)
    t.join(HANG_SEC)
    assert not t.is_alive()
    assert not entry.exists() and not _registered(run_repo, wt)


def _registry_argvs(tree: ast.AST) -> list[tuple[int, str, str]]:
    """Each list or tuple literal of leerie.py naming `worktree` then a
    registry verb, with the function it is built in."""
    owner: dict[int, str] = {}
    for fn in ast.walk(tree):
        if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for node in ast.walk(fn):
                owner[id(node)] = fn.name
    out = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.List, ast.Tuple)):
            continue
        words = [e.value for e in node.elts
                 if isinstance(e, ast.Constant) and isinstance(e.value, str)]
        if "worktree" in words[:-1]:
            verb = words[words.index("worktree") + 1]
            if verb in REGISTRY_VERBS:
                out.append((node.lineno, owner.get(id(node), ""), verb))
    return out


def _first_code_line(lines: list[str], pred) -> int | None:
    for n, line in enumerate(lines, 1):
        code = line.split("#", 1)[0]
        if pred(code):
            return n
    return None


def test_every_registry_change_goes_through_the_locked_function():
    """Repository-wide: leerie.py builds a `git worktree <add|remove|prune|
    move|repair>` argv only inside `_worktree_registry_git` (`worktree`
    then its arguments) and the scoped prune, which runs with the lock held
    (`_prune_leerie_worktrees_locked`); a script changes a run repository's
    registry only after `leerie_repo_lock` — itself, or (the library's
    `leerie_tree`) in every script that calls it — and `cleanup.sh` never
    runs `git worktree remove` (it removes directories and lets its locked
    prune drop the registrations). `host-finalize.sh` is the host's, in a
    scratch repository of its own (DESIGN §6 *Finalization*)."""
    src = (REPO_ROOT / "orchestrator" / "leerie.py").read_text()
    tree = ast.parse(src)
    found = _registry_argvs(tree)
    assert [(fn, verb) for _l, fn, verb in found] == [
        ("_prune_leerie_worktrees_locked", "prune")], found
    # The one function holds the lock around its command.
    fn = next(n for n in ast.walk(tree)
              if isinstance(n, ast.FunctionDef)
              and n.name == "_worktree_registry_git")
    withs = [w for w in ast.walk(fn) if isinstance(w, ast.With)]
    assert any(isinstance(i.context_expr, ast.Call)
               and getattr(i.context_expr.func, "id", "")
               == "_worktree_registry_lock"
               for w in withs for i in w.items)
    changes = re.compile(r"\bworktree\s+(?:%s)\b" % "|".join(REGISTRY_VERBS))
    scripts = REPO_ROOT / "scripts"
    lib = (scripts / "worktree-lib.sh").read_text().splitlines()
    tree_fn = _first_code_line(lib, lambda c: c.startswith("leerie_tree()"))
    assert tree_fn is not None
    checked = 0
    for sh in sorted(scripts.rglob("*.sh")):
        if sh.name in ("host-finalize.sh", "worktree-lib.sh"):
            continue
        lines = sh.read_text().splitlines()
        first = _first_code_line(
            lines, lambda c: changes.search(c)
            or re.search(r"(^|\s)leerie_tree\s", c))
        if first is None:
            continue
        checked += 1
        lock = _first_code_line(lines,
                                lambda c: "leerie_repo_lock" in c)
        assert lock is not None and lock <= first, (
            f"{sh.name}:{first} changes the registry before "
            "`leerie_repo_lock`")
    # setup-run.sh, new-worktree.sh, planning-worktree.sh.
    assert checked == 3, checked
    cleanup = [ln.split("#", 1)[0]
               for ln in (scripts / "cleanup.sh").read_text().splitlines()]
    assert not any("worktree remove" in c for c in cleanup)
    prunes = [c for c in cleanup if "prune_leerie_worktrees" in c]
    assert prunes and all("leerie_repo_lock" in c for c in prunes), prunes
