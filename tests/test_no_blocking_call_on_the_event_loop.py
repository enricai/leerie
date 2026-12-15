"""Nothing waits on the event loop's thread (DESIGN §14, same name; #1163).

The orchestrator is one asyncio event loop. A synchronous call that waits —
a child process run to its end, a sleep, a blocking file lock, a walk, copy
or removal of a directory tree — made from a coroutine holds the loop for
its whole length, and every other coroutine of the run (worker stream
readers, idle watchdogs, timers) waits with it. Nine recorded stalls of 60
to 277 s were the delivery re-drive's ownership reading (`git log` per
subtask per cited item, on the loop), one of 644 s a measurement's grants
sweeping old directories.

The rule is one, over the whole module, enforced here by reading its call
graph, not per call site: every coroutine reaches what waits only through
`_off_loop` (or the async spawn path). Paired with run-path tests: the real
re-drive keeps the loop running while its ownership reading waits, and reads
history over a commit once.
"""
from __future__ import annotations

import ast
import asyncio
import inspect
import subprocess
import threading
import time
from pathlib import Path

import pytest

# A repo-wide guard: `pytest -m repo_guard` runs it before every change
# (CLAUDE.md *Testing*).
pytestmark = pytest.mark.repo_guard

PRIMITIVES = {("subprocess", "run"), ("subprocess", "check_output"),
              ("subprocess", "call"), ("subprocess", "check_call"),
              ("os", "walk"), ("time", "sleep"),
              ("shutil", "rmtree"), ("shutil", "copytree"),
              ("fcntl", "flock")}
# Leerie's own blocking primitives, called by name: `_copy_tree` is the
# directory copy that replaced `shutil.copytree` (#1212).
NAMED_PRIMITIVES = {"_copy_tree"}
# What hands a callable off the loop, and what runs one on it later.
OFF_LOOP = {"_off_loop", "run_in_executor", "Thread"}
ON_LOOP = {"add_done_callback", "call_soon", "call_later", "call_at"}
_DEFS = (ast.FunctionDef, ast.AsyncFunctionDef)


def _is_primitive(call: ast.Call) -> bool:
    f = call.func
    if isinstance(f, ast.Name) and f.id in NAMED_PRIMITIVES:
        return True
    if not (isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name)
            and (f.value.id, f.attr) in PRIMITIVES):
        return False
    if (f.value.id, f.attr) == ("fcntl", "flock") and len(call.args) > 1:
        ops = {n.attr for n in ast.walk(call.args[1])
               if isinstance(n, ast.Attribute)}
        return not ops & {"LOCK_NB", "LOCK_UN"}
    return True


class _CallGraph:
    """A module's functions, each call resolved lexically (a nested `def`
    before a module one; methods are their class's, not followed)."""

    def __init__(self, tree: ast.Module):
        self.defs: list[ast.AST] = []
        self.scope: dict[ast.AST, dict[str, ast.AST]] = {}
        self.parent: dict[ast.AST, ast.AST | None] = {}
        self.module = {n.name: n for n in tree.body if isinstance(n, _DEFS)}
        self._index(tree, None)

    def _index(self, node: ast.AST, owner: ast.AST | None) -> None:
        for ch in ast.iter_child_nodes(node):
            if isinstance(ch, _DEFS):
                self.defs.append(ch)
                self.parent[ch], self.scope[ch] = owner, {}
                if owner is not None:
                    self.scope[owner][ch.name] = ch
                self._index(ch, ch)
            else:
                self._index(ch, None if isinstance(ch, ast.ClassDef)
                            else owner)

    def resolve(self, name: str, at: ast.AST | None) -> ast.AST | None:
        while at is not None:
            if name in self.scope[at]:
                return self.scope[at][name]
            at = self.parent[at]
        return self.module.get(name)

    def events(self, fn: ast.AST) -> list[tuple[ast.Call, str, object]]:
        """What `fn`'s own body does that may wait: `(call, "prim", None)`,
        `(call, "call", def)`, `(call, "pass", def | (lambda, scope))` — a
        callable handed to a synchronous call or to a loop callback."""
        out: list[tuple[ast.Call, str, object]] = []

        def visit(node: ast.AST, off: bool) -> None:
            if isinstance(node, _DEFS):
                for d in node.decorator_list + node.args.defaults:
                    visit(d, off)
                return
            if isinstance(node, ast.Lambda):
                return
            if isinstance(node, ast.Call):
                name = (node.func.attr if isinstance(node.func, ast.Attribute)
                        else getattr(node.func, "id", None))
                d = (self.resolve(node.func.id, fn)
                     if isinstance(node.func, ast.Name) else None)
                if not off and _is_primitive(node):
                    out.append((node, "prim", None))
                if not off and d is not None:
                    out.append((node, "call", d))
                if not off and name not in OFF_LOOP and (
                        (isinstance(node.func, ast.Name)
                         and not isinstance(d, ast.AsyncFunctionDef))
                        or name in ON_LOOP):
                    for a in [*node.args, *(k.value for k in node.keywords)]:
                        if isinstance(a, ast.Name) and isinstance(
                                self.resolve(a.id, fn), ast.FunctionDef):
                            out.append((node, "pass", self.resolve(a.id, fn)))
                        elif isinstance(a, ast.Lambda):
                            out.append((node, "pass", (a, fn)))
                visit(node.func, off)
                for a in [*node.args, *(k.value for k in node.keywords)]:
                    visit(a, off or name in OFF_LOOP)
                return
            for ch in ast.iter_child_nodes(node):
                visit(ch, off)

        for ch in ast.iter_child_nodes(fn):
            visit(ch, False)
        return out

    def _lambda_events(self, lam: ast.Lambda, at: ast.AST):
        holder = ast.FunctionDef(name="<lambda>", args=lam.args,
                                 body=[ast.Expr(lam.body)],
                                 decorator_list=[], returns=None,
                                 type_comment=None)
        self.parent[holder], self.scope[holder] = at, {}
        return self.events(holder)

    def _waits(self, kind: str, target: object, waiting: set) -> bool:
        if kind == "prim":
            return True
        if isinstance(target, tuple):
            return any(self._waits(k, t, waiting)
                       for _, k, t in self._lambda_events(*target))
        return isinstance(target, ast.FunctionDef) and target in waiting

    def violations(self) -> list[tuple[str, int, str]]:
        ev = {d: self.events(d) for d in self.defs}
        waiting: set = set()
        grew = True
        while grew:
            grew = False
            for d in self.defs:
                if (isinstance(d, ast.FunctionDef) and d not in waiting
                        and any(self._waits(k, t, waiting)
                                for _, k, t in ev[d])):
                    waiting.add(d)
                    grew = True
        return [(d.name, call.lineno, ast.unparse(call.func))
                for d in self.defs if isinstance(d, ast.AsyncFunctionDef)
                or any(getattr(x, "id", None) == "_on_loop"
                       for x in d.decorator_list)
                for call, k, t in ev[d] if self._waits(k, t, waiting)]


def _waits_on_the_loop(src: str) -> list[tuple[str, int, str]]:
    return _CallGraph(ast.parse(src)).violations()


# ---- the module ----------------------------------------------------------

def test_no_coroutine_waits_on_the_loops_thread(leerie):
    """Every coroutine of the orchestrator reaches what waits off the loop.
    On the commit before this rule, 312 calls in 136 coroutines did not."""
    bad = _waits_on_the_loop(Path(inspect.getsourcefile(leerie)).read_text())
    assert bad == [], "\n".join(f"{fn}:{ln} calls {what} on the loop"
                                for fn, ln, what in bad[:40])


def test_one_way_off_the_loop(leerie):
    """`_off_loop` is the one way: a bare `asyncio.to_thread` gives its
    caller back while its thread still runs (below)."""
    tree = ast.parse(Path(inspect.getsourcefile(leerie)).read_text())
    to_thread = [n.lineno for n in ast.walk(tree)
                 if isinstance(n, ast.Attribute) and n.attr == "to_thread"]
    assert to_thread == []


# ---- the reading ---------------------------------------------------------

@pytest.mark.parametrize("src,bad", [
    # A primitive in a coroutine's body.
    ("async def c():\n    subprocess.run(['git'])\n",
     [("c", 2, "subprocess.run")]),
    # Through a synchronous helper, two deep.
    ("def a():\n    shutil.rmtree('x')\n"
     "def b():\n    return a()\n"
     "async def c():\n    b()\n", [("c", 6, "b")]),
    # Off the loop: no violation, though the helper waits.
    ("def b():\n    time.sleep(1)\n"
     "async def c():\n    await _off_loop(b)\n", []),
    # A nested def shadows a module one of the same name.
    ("def h():\n    time.sleep(1)\n"
     "async def c():\n    def h():\n        return 1\n    h()\n", []),
    ("def h():\n    return 1\n"
     "async def c():\n    def h():\n        os.walk('.')\n    h()\n",
     [("c", 6, "h")]),
    # A lambda handed to a synchronous call runs there...
    ("def apply(f):\n    return f()\n"
     "async def c():\n    apply(lambda: subprocess.run(['x']))\n",
     [("c", 4, "apply")]),
    # ...and one a loop callback runs, runs on the loop.
    ("def drop():\n    shutil.rmtree('x')\n"
     "async def c(fut):\n    fut.add_done_callback(lambda _f: drop())\n",
     [("c", 4, "fut.add_done_callback")]),
    # One handed to a coroutine is that coroutine's to take off the loop.
    ("def chk(r):\n    subprocess.run(['x'])\n"
     "async def loop_(check):\n    await _off_loop(check, 1)\n"
     "async def c():\n    await loop_(chk)\n", []),
    # A lock that cannot wait, and a release, do not wait.
    ("async def c(fd):\n    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
     "    fcntl.flock(fd, fcntl.LOCK_UN)\n", []),
    ("async def c(fd):\n    fcntl.flock(fd, fcntl.LOCK_EX)\n",
     [("c", 2, "fcntl.flock")]),
    # What work off the loop hands back to it runs there.
    ("@_on_loop\ndef p():\n    time.sleep(1)\n"
     "def w():\n    p()\n"
     "async def c():\n    await _off_loop(w)\n", [("p", 3, "time.sleep")]),
    # A thread of its own is off the loop.
    ("def rm():\n    shutil.rmtree('x')\n"
     "async def c():\n    threading.Thread(target=rm).start()\n", []),
])
def test_the_reading_names_each_waiting_call(src, bad):
    assert _waits_on_the_loop(src) == bad


# ---- the one way off the loop -------------------------------------------

def test_a_cancelled_caller_returns_only_once_its_thread_has(leerie):
    """A thread cannot be cancelled: a caller that returned at once would
    let go of what it holds for the work (the execution lock, a tree it
    tears down) while the work still runs."""
    started, release = threading.Event(), threading.Event()
    order: list[str] = []

    def work() -> None:
        started.set()
        release.wait(10)
        order.append("work ended")

    async def main() -> None:
        task = asyncio.ensure_future(leerie._off_loop(work))
        assert await leerie._off_loop(started.wait, 10)
        task.cancel()
        for _ in range(5):
            await asyncio.sleep(0)
        assert not task.done(), "the caller returned while its thread ran"
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        order.append("caller cancelled")
    asyncio.run(main())
    assert order == ["work ended", "caller cancelled"]


def test_the_thread_runs_in_the_callers_context(leerie):
    """The execution lock a confined spawn checks, the purpose a command
    records, the repository bound: context variables, carried over."""
    import contextvars
    var: contextvars.ContextVar[str] = contextvars.ContextVar("v")

    async def main() -> str:
        var.set("the caller's")
        return await leerie._off_loop(var.get)
    assert asyncio.run(main()) == "the caller's"


# ---- the run path: the re-drive's ownership reading ----------------------

def _redrive_world(leerie, tmp_path, monkeypatch):
    from tests.test_redrive_conformer_lines_owned import _world
    return _world(leerie, tmp_path, monkeypatch)


def test_the_loop_runs_while_the_redrives_ownership_reading_waits(
        leerie, tmp_path, monkeypatch):
    """The stalls of #1163: `_redrive_location_owners`, reached from the
    re-drive coroutine through its item notes, ran git per subtask per item
    on the loop. Here it waits on an event only a coroutine on the loop
    sets: on the loop's thread it can never be set, and the wait times
    out."""
    w = _redrive_world(leerie, tmp_path, monkeypatch)
    real = leerie._redrive_location_owners
    loop_ran: list[bool] = []
    waiting, ticked = threading.Event(), threading.Event()

    def owners(*a, **k):
        if not loop_ran:
            # Only a tick after the wait began counts: one before it says
            # nothing about whether the loop runs meanwhile.
            waiting.set()
            loop_ran.append(ticked.wait(10))
        return real(*a, **k)
    monkeypatch.setattr(leerie, "_redrive_location_owners", owners)

    async def ticker(done: asyncio.Event) -> None:
        while not done.is_set():
            if waiting.is_set():
                ticked.set()
            await asyncio.sleep(0.005)

    async def main() -> None:
        done = asyncio.Event()
        t = asyncio.ensure_future(ticker(done))
        try:
            await leerie._run_delivery_redrive(
                w.dir, w.st, w.caps, {"implementer": "sonnet"},
                {"implementer": "low"})
        finally:
            done.set()
            await t
    asyncio.run(main())
    assert loop_ran == [True]
    # And the routing it serves is unchanged (the run-path test of #772).
    drives = [c for c in w.calls if c["sid"].startswith("delivery-redrive-")]
    assert [c["prompt"].split("`")[1] for c in drives] == ["s1"]
    [g0, g1] = w.st.data["delivery_redrive"]["rounds"][0]["groups"]
    assert g1["members"] == ["s2"] and g1["closed"] == ["item-1"]


def test_history_over_a_commit_is_read_once(leerie, tmp_path, monkeypatch):
    """The re-drive read the whole first-parent history once per subtask
    for every cited item (`_integration_commit`), and the same commit
    ranges again for every item: history over a commit cannot change, so
    each (repository, commit) is read once."""
    w = _redrive_world(leerie, tmp_path, monkeypatch)
    real_run = subprocess.run
    reads: list[tuple[str, ...]] = []

    def counting(argv, *a, **k):
        if (isinstance(argv, list) and argv[:1] == ["git"]
                and ("rev-list" in argv or (
                    "log" in argv and "--first-parent" in argv))):
            reads.append(tuple(argv))
        return real_run(argv, *a, **k)
    monkeypatch.setattr(subprocess, "run", counting)
    w.run()
    # Three cited items over two subtasks read history; none twice.
    assert reads, "the ownership reading read no history"
    assert len(reads) == len(set(reads)), [
        r[-3:] for r in reads if reads.count(r) > 1]
    # Every whole-history read names a commit, never a moving ref.
    for r in reads:
        assert "HEAD" not in r[-1], r


def test_a_failed_history_read_is_read_again(leerie, tmp_path):
    """Only what git read is history: a range naming a commit the repository
    does not hold yet reads as empty, and once the commit is there the same
    range reads it — a failure memoised would say empty for the process's
    life."""
    from tests.conftest import init_git_repo
    repo = init_git_repo(tmp_path / "repo")
    other = tmp_path / "other"
    subprocess.run(["git", "clone", "-q", str(repo), str(other)], check=True)
    (other / "b.txt").write_text("b\n")
    for argv in (["add", "."], ["-c", "user.email=t@x", "-c", "user.name=t",
                                "commit", "-qm", "b"]):
        subprocess.run(["git", "-C", str(other), *argv], check=True)

    def sha(tree: Path) -> str:
        return subprocess.run(["git", "-C", str(tree), "rev-parse", "HEAD"],
                              capture_output=True, text=True,
                              check=True).stdout.strip()
    base, new = sha(repo), sha(other)
    args = ("-C", str(repo))
    rng = f"{base}..{new}"

    def read() -> tuple[frozenset, tuple]:
        return (leerie._history(leerie._rev_set, args, rng,
                                empty=frozenset()),
                leerie._history(leerie._integrate_merges_in, args, rng,
                                empty=()))
    assert read() == (frozenset(), ())
    subprocess.run(["git", "-C", str(repo), "fetch", "-q", str(other),
                    "main"], check=True)
    assert read() == (frozenset({new}), ())


@pytest.mark.parametrize("teardown", ["_kept_teardown",
                                      "_remove_acceptance_checkout"])
def test_a_teardown_cancelled_mid_removal_still_forgets_the_tree(
        leerie, tmp_path, monkeypatch, teardown):
    """The removal runs off the loop and the tree's records are dropped on
    it, after the removal: a cancellation landing while the removal runs
    must not keep a deleted tree's install recorded, or a tree made again at
    the path skips its install."""
    wt = tmp_path / "run" / "worktrees" / "tree"
    wt.mkdir(parents=True)
    real = str(wt.resolve())
    monkeypatch.setattr(leerie, "_DEPS_INSTALLED", {real})
    started, release = threading.Event(), threading.Event()
    real_rmtree = leerie._rmtree_owned

    def slow_rmtree(path):
        started.set()
        release.wait(10)
        return real_rmtree(path)
    monkeypatch.setattr(leerie, "_rmtree_owned", slow_rmtree)
    monkeypatch.setattr(leerie, "_run_repo", lambda st: tmp_path / "no-repo")
    call = (leerie._kept_teardown(tmp_path / "no-repo", wt)
            if teardown == "_kept_teardown"
            else leerie._remove_acceptance_checkout(object(), wt))

    async def main() -> None:
        task = asyncio.ensure_future(call)
        assert await leerie._off_loop(started.wait, 10)
        task.cancel()
        await asyncio.sleep(0)
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
    asyncio.run(main())
    assert not wt.exists()
    assert real not in leerie._DEPS_INSTALLED
