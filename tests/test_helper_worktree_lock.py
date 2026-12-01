"""Helper worktrees follow the repository-wide worktree rules (DESIGN §6
*Never a repository-global git operation*; review r1 L3).

Subtask and planning worktrees were moved under the repository-wide lock
(`leerie_repo_lock`, `<git-common-dir>/leerie-worktree.lock`) and given
run-id-prefixed names, but the orchestrator's own helper worktrees —
`confirm-base`, `acceptance-eval`, `redrive-base`, the CI and integration
trees, the writer/falsifier checkouts' worktree fallback — still ran a bare
`git worktree add` under an unprefixed name: the add a concurrent prune of
the run could orphan, and an admin name every run shared.
"""
from __future__ import annotations

import sys as _sys0
from pathlib import Path as _P0
_sys0.path.insert(0, str(_P0(__file__).resolve().parent.parent / "orchestrator"))
import leerie  # noqa: E402
import ast
import fcntl
import functools
import inspect
import os
import subprocess
import threading
import time
import types
from pathlib import Path

import pytest

from tests.conftest import run_git_out  # noqa: E402


_git = functools.partial(run_git_out, strip=False)


def _st(tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@t")
    _git(repo, "config", "user.name", "t")
    (repo / "a.txt").write_text("a\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    run_id = "20261028-abcdef-0123"
    run_dir = tmp_path / "state" / "runs" / run_id
    (leerie._run_worktrees(run_dir)).mkdir(parents=True)
    # The run's own repository (DESIGN §6 *The run's own repository*):
    # every helper worktree is added there, under its lock.
    _git(tmp_path, "clone", "-q", "--bare", str(repo), str(leerie._run_repo_path(run_dir)))
    return types.SimpleNamespace(repo_root=repo, run_dir=run_dir,
                                 run_id=run_id)


def test_helper_paths_are_run_id_prefixed(leerie, tmp_path):
    st = _st(tmp_path)
    for name in ("confirm-base", "acceptance-eval", "redrive-base",
                 "ci-final", "integ-feat-001-ours", "falsifier-lane0"):
        p = leerie._helper_worktree_path(st, name)
        assert p.parent == leerie._run_worktrees(st.run_dir)
        assert p.name == "20261028-abc-" + name


def test_the_add_waits_for_the_repository_lock(leerie, tmp_path):
    """Hold the lock the scripts take; the add must not happen until it is
    released, then succeed."""
    st = _st(tmp_path)
    common = Path(_git(leerie._run_repo_path(st.run_dir), "rev-parse",
                       "--path-format=absolute", "--git-common-dir").strip())
    fd = os.open(str(common / "leerie-worktree.lock"),
                 os.O_WRONLY | os.O_CREAT, 0o644)
    fcntl.flock(fd, fcntl.LOCK_EX)
    wt = leerie._helper_worktree_path(st, "confirm-base")
    head = _git(st.repo_root, "rev-parse", "HEAD").strip()
    out: dict = {}
    t = threading.Thread(target=lambda: out.update(
        r=leerie._worktree_add_detached(st, wt, head)))
    t.start()
    time.sleep(1.0)
    assert t.is_alive() and not wt.exists(), "added while the lock was held"
    fcntl.flock(fd, fcntl.LOCK_UN)
    os.close(fd)
    t.join(30)
    assert out["r"].returncode == 0, out["r"].stderr
    assert (wt / "a.txt").is_file()
    listed = _git(leerie._run_repo_path(st.run_dir), "worktree", "list", "--porcelain")
    assert f"worktree {wt.resolve()}" in listed


def test_every_worktree_add_goes_through_the_locked_helper(leerie):
    """Structural, paired with the behavioural test above: no function but
    `_worktree_add_detached` builds a `worktree add` argv."""
    tree = ast.parse(inspect.getsource(leerie))
    owners = set()
    for f in ast.walk(tree):
        if not isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for n in ast.walk(f):
            if isinstance(n, ast.List):
                words = [e.value for e in n.elts
                         if isinstance(e, ast.Constant)]
                if any(words[i:i + 2] == ["worktree", "add"]
                       for i in range(len(words))):
                    owners.add(f.name)
            elif isinstance(n, ast.Call) and any(
                    isinstance(a, ast.Constant) and a.value == "worktree"
                    for a in n.args) and any(
                    isinstance(a, ast.Constant) and a.value == "add"
                    for a in n.args):
                owners.add(f.name)
    assert owners == {"_worktree_add_detached"}, owners


def test_the_add_does_not_block_the_event_loop(leerie, tmp_path):
    """Review r2 L3: the add busy-waited with `time.sleep` for up to 120 s
    on the event loop, stalling every worker's watchdog and stream reader
    while another run's script held the lock. Awaited from a coroutine, it
    now waits off the loop: a ticker keeps running while the lock is held,
    and the add still waits for the lock."""
    import asyncio
    st = _st(tmp_path)
    common = Path(_git(leerie._run_repo_path(st.run_dir), "rev-parse",
                       "--path-format=absolute", "--git-common-dir").strip())
    fd = os.open(str(common / "leerie-worktree.lock"),
                 os.O_WRONLY | os.O_CREAT, 0o644)
    fcntl.flock(fd, fcntl.LOCK_EX)
    wt = leerie._helper_worktree_path(st, "confirm-base")
    head = _git(st.repo_root, "rev-parse", "HEAD").strip()
    ticks: list[float] = []

    async def main():
        add = asyncio.ensure_future(
            leerie._worktree_add_detached_async(st, wt, head))
        for _ in range(10):
            await asyncio.sleep(0.05)
            ticks.append(time.monotonic())
        assert not add.done() and not wt.exists()
        fcntl.flock(fd, fcntl.LOCK_UN)
        return await asyncio.wait_for(add, 30)
    try:
        r = asyncio.run(main())
    finally:
        os.close(fd)
    assert len(ticks) == 10 and ticks[-1] - ticks[0] < 2.0
    assert r.returncode == 0, r.stderr
    assert (wt / "a.txt").is_file()


def _blocking_add_callers(tree: ast.Module) -> list[tuple[int, str, str]]:
    """Direct calls, from an `async def`, to `_worktree_add_detached` or to
    any sync function that reaches it — each blocks the event loop for the
    lock wait and the checkout."""
    fns = {n.name: n for n in ast.walk(tree)
           if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}

    def callees(fn: ast.AST) -> set[str]:
        return {c.func.id for c in ast.walk(fn) if isinstance(c, ast.Call)
                and isinstance(c.func, ast.Name)}
    blocking = {"_worktree_add_detached"}
    grew = True
    while grew:
        grew = False
        for name, fn in fns.items():
            if (isinstance(fn, ast.FunctionDef) and name not in blocking
                    and callees(fn) & blocking):
                blocking.add(name)
                grew = True
    bad = []
    for name, fn in fns.items():
        if not isinstance(fn, ast.AsyncFunctionDef):
            continue
        for c in ast.walk(fn):
            if (isinstance(c, ast.Call) and isinstance(c.func, ast.Name)
                    and c.func.id in blocking):
                bad.append((c.lineno, name, c.func.id))
    return bad


def test_no_coroutine_calls_the_blocking_add(leerie):
    """Structural, paired with the test above: every coroutine reaches the
    blocking add off the event loop (`_worktree_add_detached_async` runs it
    in the loop's default executor; or a sync checkout helper that calls
    it), never by a direct call in a coroutine."""
    assert _blocking_add_callers(ast.parse(inspect.getsource(leerie))) == []


def test_the_blocking_caller_scan_sees_a_transitive_call():
    src = ("def _worktree_add_detached(st, wt, rev):\n    pass\n"
           "def helper(st):\n    return _worktree_add_detached(st, 1, 2)\n"
           "async def bad(st):\n    helper(st)\n"
           "async def good(st):\n"
           "    await asyncio.to_thread(helper, st)\n")
    assert [b[1:] for b in _blocking_add_callers(ast.parse(src))] == [
        ("bad", "helper")]


def test_a_cancelled_tree_is_removed_after_its_add_not_before(
        leerie, tmp_path, monkeypatch):
    """A helper tree cancelled while its add waits in its thread (the run's
    sibling failed: `_gather_or_cancel`) is torn down after the add, never
    before it. A thread cannot be cancelled, so the add runs on; torn down
    first, the tree it then makes is left registered in the run's
    repository with nothing to remove it. Driven by the repository lock the
    add really waits on and by events, never by time."""
    import asyncio
    import contextlib
    st = _st(tmp_path)
    st.data = {}
    common = Path(_git(leerie._run_repo_path(st.run_dir), "rev-parse",
                       "--path-format=absolute", "--git-common-dir").strip())
    fd = os.open(str(common / "leerie-worktree.lock"),
                 os.O_WRONLY | os.O_CREAT, 0o644)
    fcntl.flock(fd, fcntl.LOCK_EX)
    head = _git(st.repo_root, "rev-parse", "HEAD").strip()
    wt = leerie._helper_worktree_path(st, "acceptance-1-view")
    started = threading.Event()
    real_add = leerie._worktree_add_detached

    made: list[int] = []

    def add(*a, **k):
        started.set()
        r = real_add(*a, **k)
        made.append(r.returncode)
        return r
    monkeypatch.setattr(leerie, "_worktree_add_detached", add)

    async def enter() -> None:
        async with leerie._acceptance_tree(st, {}, head, "acceptance-1-view",
                                           "set-1-view"):
            raise AssertionError("entered a tree whose add was cancelled")

    async def main() -> None:
        task = asyncio.ensure_future(enter())
        assert await asyncio.to_thread(started.wait, 30)
        task.cancel()
        # The cancellation reaches the task on the loop's next turns; a
        # teardown that does not wait for the add runs in them.
        for _ in range(5):
            await asyncio.sleep(0)
        fcntl.flock(fd, fcntl.LOCK_UN)
        with contextlib.suppress(asyncio.CancelledError):
            await task
    try:
        asyncio.run(main())     # joins the add's thread on the way out
    finally:
        os.close(fd)
    assert made == [0], "the add never made the tree"
    listed = _git(leerie._run_repo_path(st.run_dir), "worktree", "list", "--porcelain")
    assert not wt.exists(), "the cancelled tree was left on disk"
    assert str(wt) not in listed, listed


def test_acceptance_tree_raises_typed_error_when_add_fails(
        leerie, tmp_path, monkeypatch):
    """A failing worktree add is retried a bounded number of times, then
    surfaces as AcceptanceTreeError carrying the add's stderr."""
    import asyncio
    import subprocess as sp
    calls: list[int] = []

    async def bad_add(st, wt, rev):
        calls.append(1)
        return sp.CompletedProcess([], 128, "", "fatal: boom")

    st = type("S", (), {"data": {}, "run_dir": tmp_path})()
    monkeypatch.setattr(leerie, "_worktree_add_detached_async", bad_add)
    monkeypatch.setattr(leerie, "_helper_worktree_path",
                        lambda st, n: tmp_path / n)
    monkeypatch.setattr(leerie, "_run_repo", lambda st: tmp_path / "nogit")
    monkeypatch.setattr(leerie, "_rmtree_owned", lambda p: None)
    monkeypatch.setattr(leerie, "log", lambda *a, **k: None)

    async def go():
        async with leerie._acceptance_tree(st, {"deps_install_retries": 1},
                                           "HEAD", "t", "t"):
            raise AssertionError("entered")
    with pytest.raises(leerie.AcceptanceTreeError, match="boom"):
        asyncio.run(go())
    assert len(calls) == 2


# --- LEERIE_REPO_ALIAS layout + shell hygiene -----------------------------

_REPO_ROOT = Path(__file__).resolve().parent.parent
_SHELL_FILES = sorted([*(_REPO_ROOT / "scripts").glob("*.sh"),
                       _REPO_ROOT / "leerie"])


def _lib(script: str, alias: str | None) -> subprocess.CompletedProcess:
    env = {"PATH": "/usr/bin:/bin"}
    if alias is not None:
        env["LEERIE_REPO_ALIAS"] = alias
    return subprocess.run(
        ["bash", "-c", f". {_REPO_ROOT}/scripts/worktree-lib.sh; {script}"],
        env=env, capture_output=True, text=True, check=False)


def test_worktree_lib_paths_use_repo_alias():
    r = _lib("leerie_run_worktrees /r; leerie_run_repo /r", "myrepo")
    assert r.returncode == 0, r.stderr
    assert r.stdout.split() == ["/r/worktrees.myrepo", "/r/repo.myrepo"]


def test_worktree_lib_dies_without_alias():
    r = _lib("leerie_run_worktrees /r", None)
    assert r.returncode != 0
    assert "LEERIE_REPO_ALIAS" in r.stderr


@pytest.mark.parametrize("path", _SHELL_FILES, ids=lambda p: p.name)
def test_shell_files_parse(path):
    r = subprocess.run(["bash", "-n", str(path)], capture_output=True,
                       text=True, check=False)
    assert r.returncode == 0, r.stderr


@pytest.mark.parametrize("path", _SHELL_FILES, ids=lambda p: p.name)
def test_shell_files_shellcheck_clean(path):
    import shutil
    if shutil.which("shellcheck") is None:
        pytest.skip("shellcheck not installed")
    r = subprocess.run(["shellcheck", "-S", "warning", str(path)],
                       capture_output=True, text=True, check=False)
    assert r.returncode == 0, r.stdout
