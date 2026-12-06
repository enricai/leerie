"""A `_judge_checkout` checkout is one call's own (DESIGN §8 *Such a
checkout is one call's own*, #754).

Its path was `_helper_worktree_path(st, name)`, named after the kind of
worker alone, and each call removes its path before adding the checkout and
again on exit. Three falsifier probes asked the `intent_resolver` to settle
their readings within one second; one resolver's set-up deleted the tree the
other's worker ran in, the confined launch found no working directory, and
the run stopped as a refused confinement. These drive the real
`_judge_checkout` (real git, the run's own repository, `setup-run.sh`'s
staging) with two calls of one name in flight.
"""
from __future__ import annotations

import sys as _sys0
from pathlib import Path as _P0
_sys0.path.insert(0, str(_P0(__file__).resolve().parent.parent / "orchestrator"))
import leerie  # noqa: E402
import asyncio
from pathlib import Path

from tests.test_run_repo import _setup_run, env  # noqa: F401
from tests.conftest import run_git_at

_git = run_git_at


def _overlapping(st, staging: Path, name: str) -> dict:
    """Two `_judge_checkout(name)` calls: the first holds its checkout while
    the second enters and leaves; what the first's tree holds afterwards."""
    seen: dict = {}

    async def first(entered: asyncio.Event, left: asyncio.Event) -> None:
        async with leerie._judge_checkout(st, staging, name) as cwd:
            seen["first"] = cwd
            entered.set()
            await left.wait()
            app = cwd / "app.py"
            seen["first_app"] = app.read_text() if app.is_file() else None

    async def second(entered: asyncio.Event, left: asyncio.Event) -> None:
        await entered.wait()
        async with leerie._judge_checkout(st, staging, name) as cwd:
            seen["second"] = cwd
            seen["second_app"] = (cwd / "app.py").read_text()
        left.set()

    async def both() -> None:
        entered, left = asyncio.Event(), asyncio.Event()
        await asyncio.gather(first(entered, left), second(entered, left))

    asyncio.run(both())
    return seen


def test_a_concurrent_call_of_the_same_name_leaves_the_first_tree_whole(
        leerie, env):
    _repo, _state, st = env
    staging = _setup_run(leerie, st)
    seen = _overlapping(st, staging, "intent-resolver")
    # The first call's worker still reads the committed tree after the
    # second call's set-up and removal: on a shared path both were gone.
    assert seen["first_app"] == "x = 1\n"
    assert seen["second_app"] == "x = 1\n"
    assert seen["first"] != seen["second"]
    # Each is removed with its own call, registration and all.
    assert not seen["first"].exists() and not seen["second"].exists()
    listed = _git(leerie._run_repo_path(st.run_dir), "worktree", "list",
                  "--porcelain")
    assert "intent-resolver" not in listed


def test_the_path_names_the_call_under_the_runs_helper_worktrees(leerie,
                                                                  env):
    """Sequential calls of one name get distinct numbered paths, each a
    helper worktree of the run (`_helper_worktree_path`)."""
    _repo, _state, st = env
    staging = _setup_run(leerie, st)

    async def one() -> Path:
        async with leerie._judge_checkout(st, staging, "delivery-judge") as c:
            assert (c / "app.py").read_text() == "x = 1\n"
            return c

    a, b = asyncio.run(one()), asyncio.run(one())
    na = int(a.name.rsplit("-", 1)[1])
    assert a == leerie._helper_worktree_path(st, f"delivery-judge-{na}")
    assert b == leerie._helper_worktree_path(st, f"delivery-judge-{na + 1}")


def test_a_stopped_process_leftover_at_the_path_is_reclaimed(leerie, env,
                                                              monkeypatch):
    """The number restarts with the process, so it may meet what a stopped
    orchestrator left at the same path; the removal before the add takes
    that, and the checkout is made there."""
    _repo, _state, st = env
    staging = _setup_run(leerie, st)
    monkeypatch.setattr(leerie, "_JUDGE_CHECKOUT_SEQ", iter([1]))
    left = leerie._helper_worktree_path(st, "intent-resolver-1")
    left.mkdir(parents=True)
    (left / "stale.txt").write_text("from a stopped run\n")

    async def one() -> tuple[Path, list[str]]:
        async with leerie._judge_checkout(st, staging,
                                          "intent-resolver") as c:
            return c, sorted(p.name for p in c.iterdir())

    cwd, names = asyncio.run(one())
    assert cwd == left
    assert "stale.txt" not in names and "app.py" in names
