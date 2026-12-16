"""A fan-out owns every task it starts (DESIGN §14, same name; #1298).

Every copy of "start several tasks, stop on the first failure, wait, read how
each ended" missed a different step. The delivery read's never read a failure
that came after the first, so asyncio printed `Task exception was never
retrieved` 84 times in one test file; a bare `asyncio.gather` raised the first
failure with its siblings still running; a cancelled caller cancelled a
sibling's teardown a second time, cutting it short; a wait cancelled while its
work failed raised the failure and lost the cancellation.

The helpers' behaviour, the real callers that had each defect, and a guard
over the module that no other place fans out.
"""
from __future__ import annotations

import ast
import asyncio
import gc
import inspect
import types

import pytest

from tests.test_delivery_judge_pack_share import (
    BIG, SMALL_1, SMALL_2, _gate, _judge, _state, _tree)
from tests.test_falsifier_lanes_prepared_at_once import (
    _drive, _stub_falsifier)


def _run(make, *, cancel_after=()) -> dict:
    """Run `make()` as a task, cancelling it after each of `cancel_after`
    seconds in turn. `result` or `error`; `left`: tasks still running the
    moment it returned; `reports`: what asyncio reported of any task once
    all are collected."""
    out: dict = {"reports": []}

    async def main():
        loop = asyncio.get_running_loop()
        loop.set_exception_handler(
            lambda _lp, ctx: out["reports"].append(ctx["message"]))
        task = asyncio.ensure_future(make())
        for sec in cancel_after:
            await asyncio.sleep(sec)
            task.cancel()
        try:
            out["result"] = await task
        except BaseException as e:  # noqa: BLE001 - the outcome under test
            out["error"] = e
        out["left"] = len(asyncio.all_tasks()) - 1
        del task
        await asyncio.sleep(0.3)
        gc.collect()
        await asyncio.sleep(0)
    asyncio.run(main())
    return out


def _part(ended: list, name: str, sec: float, *, fails=False, teardown=0.0):
    async def run():
        try:
            await asyncio.sleep(sec)
        except asyncio.CancelledError:
            await asyncio.sleep(teardown)
            ended.append(f"{name} torn down")
            raise
        ended.append(f"{name} ran")
        if fails:
            raise RuntimeError(name)
        return name
    return run()


# ---- the helpers ----------------------------------------------------------

def test_results_come_back_in_order(leerie):
    ended: list[str] = []
    got = _run(lambda: leerie._gather_or_cancel(
        _part(ended, "slow", 0.05), _part(ended, "fast", 0.01)))
    assert (got["result"], ended) == (["slow", "fast"],
                                      ["fast ran", "slow ran"])
    assert _run(leerie._gather_or_cancel)["result"] == []


def test_a_failure_ends_the_others_before_it_is_raised(leerie):
    ended: list[str] = []
    got = _run(lambda: leerie._gather_or_cancel(
        _part(ended, "a", 0.01, fails=True),
        _part(ended, "b", 9, teardown=0.05)))
    assert (repr(got["error"]), got["left"], got["reports"]) == (
        "RuntimeError('a')", 0, [])
    assert ended == ["a ran", "b torn down"]


def test_on_failure_lets_the_others_finish_and_reads_their_failures(leerie):
    """The delivery read's shape: later failures follow from the first."""
    ended: list[str] = []
    spent: list[list[str]] = []
    got = _run(lambda: leerie._gather_or_cancel(
        _part(ended, "a", 0.01, fails=True),
        _part(ended, "b", 0.05, fails=True),
        _part(ended, "c", 0.08, fails=True), _part(ended, "d", 0.1),
        on_failure=lambda: spent.append(list(ended))))
    assert (repr(got["error"]), got["left"], got["reports"]) == (
        "RuntimeError('a')", 0, [])
    assert ended == ["a ran", "b ran", "c ran", "d ran"]
    assert spent == [["a ran"]]


@pytest.mark.parametrize("on_failure", [None, lambda: None])
def test_a_cancelled_caller_lets_every_teardown_end(leerie, on_failure):
    """Teardowns of unlike length: the first to end must not have the
    others cancelled again, and neither must a second cancellation."""
    ended: list[str] = []
    got = _run(lambda: leerie._gather_or_cancel(
        _part(ended, "a", 9, teardown=0.15), _part(ended, "b", 9),
        on_failure=on_failure), cancel_after=(0.02, 0.05))
    assert isinstance(got["error"], asyncio.CancelledError)
    assert (got["left"], got["reports"]) == (0, [])
    assert ended == ["b torn down", "a torn down"]


@pytest.mark.parametrize("on_failure", [None, lambda: None])
def test_a_cancellation_while_a_failure_is_cleaned_up_is_raised(
        leerie, on_failure):
    ended: list[str] = []
    got = _run(lambda: leerie._gather_or_cancel(
        _part(ended, "a", 0.01, fails=True),
        _part(ended, "b", 9, teardown=0.1),
        on_failure=on_failure), cancel_after=(0.05,))
    assert isinstance(got["error"], asyncio.CancelledError)
    assert ended == ["a ran", "b torn down"]
    assert (got["left"], got["reports"]) == (0, [])


def test_owned_tasks_end_with_their_block_however_it_is_left(leerie):
    ended: list[str] = []

    async def block(leave):
        async with leerie._owned_tasks() as start:
            start(_part(ended, "late", 9, teardown=0.05))
            start(_part(ended, "failed", 0, fails=True))
            await asyncio.sleep(0.02)
            if leave == "raise":
                raise ValueError("left")
            return "left"
    for leave in ("return", "raise"):
        ended.clear()
        got = _run(lambda: block(leave))
        assert (got.get("result"), repr(got.get("error"))) == (
            ("left", "None") if leave == "return"
            else (None, "ValueError('left')"))
        assert (got["left"], got["reports"]) == (0, [])
        assert ended == ["failed ran", "late torn down"]


def test_a_cancelled_wait_keeps_its_cancellation_when_the_work_fails(leerie):
    """Raised the work's failure instead: a stopped caller handled it and
    carried on."""
    ended: list[str] = []
    got = _run(lambda: leerie._finish_despite_cancel(
        _part(ended, "w", 0.05, fails=True)), cancel_after=(0.01,))
    assert isinstance(got["error"], asyncio.CancelledError)
    assert (ended, got["left"], got["reports"]) == (["w ran"], 0, [])


# ---- the callers ----------------------------------------------------------

def test_a_refused_delivery_read_leaves_no_failure_unread(
        leerie, tmp_path, monkeypatch, caplog):
    """#1298's step: the hunk item's chunks, asked side by side, are refused
    one after another once the read's bound is spent."""
    tree, base = _tree(tmp_path, 3000)
    items = [BIG, SMALL_1, SMALL_2]
    st = _state(leerie, tmp_path, base, items)
    sids: list[str] = []
    monkeypatch.setattr(leerie, "claude_p", _judge(tree, sids))
    caps = {**leerie.DEFAULT_CAPS, "max_total_workers": 150,
            "delivery_set_members": 10_000}
    got = _gate(leerie, st, tree, items, caps)
    assert isinstance(got, leerie.DeliveryJudgeBudgetExceeded)
    assert (got.refused, got.calls) == ([0], 60)
    # The refusal's traceback holds the read's tasks, and asyncio reports an
    # unread failure only once its task is collected.
    del got
    gc.collect()
    assert [r.getMessage() for r in caplog.records
            if r.name == "asyncio"
            and "never retrieved" in r.getMessage()] == []


def test_a_falsifier_lane_that_raises_leaves_nothing_of_the_pool(
        leerie, tmp_path, monkeypatch, model_time, caplog):
    """A lane stops the run before any lane is ready: the other lane is
    torn down, and the wait for a ready lane ends with the pool."""
    sec = {"falsifier-confirm": 0.01, "falsifier-lane0": 0.05,
           "falsifier-lane1": 9}
    st, caps, events = _stub_falsifier(leerie, tmp_path, monkeypatch,
                                       model_time, lanes=2, install_sec=sec)
    stubbed, left = leerie._ensure_worktree_deps, []

    async def deps(tree, st_, caps_, **kw):
        ok = await stubbed(tree, st_, caps_, **kw)
        if kw["label_prefix"] == "falsifier-lane0":
            raise leerie.DiskLowSpace("the disk is full")
        return ok
    monkeypatch.setattr(leerie, "_ensure_worktree_deps", deps)
    real = leerie._falsify_items

    async def watched(*a, **kw):
        before = asyncio.all_tasks()
        try:
            return await real(*a, **kw)
        finally:
            left.extend(t.get_coro().__qualname__
                        for t in asyncio.all_tasks() - before)
    monkeypatch.setattr(leerie, "_falsify_items", watched)
    with pytest.raises(leerie.DiskLowSpace):
        _drive(leerie, st, caps, 2)
    gc.collect()
    assert left == []
    assert not [e for e in events if e[1] == "sample"]
    assert [r.getMessage() for r in caplog.records
            if r.name == "asyncio"] == []


def test_a_stopped_baseline_wait_ends_every_baseline(leerie, tmp_path):
    """The caller is stopped while it waits for the baselines' teardown: it
    returned with one still tearing down and both outcomes unread."""
    st = types.SimpleNamespace(run_dir=tmp_path)
    ended: list[str] = []

    async def stop():
        for alias, part in (
                ("a", _part(ended, "a", 9, teardown=0.1)),
                ("b", _part(ended, "b", 0, fails=True))):
            leerie._CI_PARITY_BASELINE_TASKS[(str(tmp_path), alias)] = (
                asyncio.ensure_future(part))
        await asyncio.sleep(0.01)
        await leerie._cancel_ci_parity_baseline(st)
    got = _run(stop, cancel_after=(0.05,))
    assert isinstance(got["error"], asyncio.CancelledError)
    assert (ended, got["left"], got["reports"]) == (
        ["b ran", "a torn down"], 0, [])
    assert leerie._ci_parity_baseline_keys(st) == []


def test_a_draw_that_stops_the_run_stops_the_other_draws(
        leerie, tmp_path, monkeypatch):
    """The worker budget refuses the third of three concurrent draws: the
    two already running are ended with it. They ran on, spending the workers
    the run had just refused."""
    st = _state(leerie, tmp_path, "0" * 40, [])
    calls: list[str] = []

    async def claude_p(**kw):
        return await _part(calls, kw["sid"], 0.1, teardown=0.02)
    monkeypatch.setattr(leerie, "claude_p", claude_p)
    got = _run(lambda: leerie._observability_record(
        st, {**leerie.DEFAULT_CAPS, "max_total_workers": 2}, {}, {},
        tree=tmp_path, sha="0" * 40, user="u", payload=[]))
    assert isinstance(got["error"], leerie.WorkerBudgetExhausted)
    assert got["left"] == 0
    assert calls == ["observability_judge-s0 torn down",
                     "observability_judge-s1 torn down"]


# ---- nothing else fans out ------------------------------------------------

_LOOPS = (ast.For, ast.AsyncFor, ast.While, ast.ListComp, ast.SetComp,
          ast.DictComp, ast.GeneratorExp)
_STARTS = {"ensure_future", "create_task"}


def _fan_outs(source: str) -> list[tuple[str, str]]:
    """(enclosing function, what) for every way to start or await a group of
    tasks. A task made in a nested function is that function's."""
    found: list[tuple[str, str]] = []

    def walk(node: ast.AST, where: str, looped: bool) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            where, looped = node.name, False
        elif isinstance(node, _LOOPS):
            looped = True
        name = (node.attr if isinstance(node, ast.Attribute)
                else node.id if isinstance(node, ast.Name) else "")
        if isinstance(node, ast.Attribute) and name in (
                "gather", "as_completed", "TaskGroup"):
            found.append((where, name))
        if (isinstance(node, ast.Attribute) and name == "wait"
                and isinstance(node.value, ast.Name)
                and node.value.id == "asyncio"):
            # `proc.wait` and `event.wait` wait for one thing.
            found.append((where, name))
        if isinstance(node, ast.ImportFrom) and node.module == "asyncio":
            found.append((where, "from asyncio import"))
        if looped and name in _STARTS:
            found.append((where, f"{name} in a loop"))
        elif name in _STARTS and id(node) not in called:
            found.append((where, f"{name} handed on"))
        for child in ast.iter_child_nodes(node):
            walk(child, where, looped)
    tree = ast.parse(source)
    called = {id(n.func) for n in ast.walk(tree) if isinstance(n, ast.Call)}
    walk(tree, "<module>", False)
    return found


def test_only_the_helpers_fan_out(leerie):
    """The falsifier pool's wait is for the first lane to be ready, over
    tasks its `_owned_tasks` block started."""
    assert sorted(_fan_outs(inspect.getsource(leerie))) == [
        ("_end_tasks", "gather"), ("_falsify_items_holding", "wait"),
        ("_finish_despite_cancel", "wait"), ("_gather_or_cancel", "wait"),
        ("_gather_or_cancel", "wait")]


@pytest.mark.parametrize("body, what", [
    ("await asyncio.gather(a(), b())", "gather"),
    ("g = asyncio.gather\n    await g(a())", "gather"),
    ("ts = [asyncio.ensure_future(c) for c in cs]",
     "ensure_future in a loop"),
    ("for c in cs:\n        ts.append(loop.create_task(c))",
     "create_task in a loop"),
    ("ts = list(map(asyncio.ensure_future, cs))",
     "ensure_future handed on"),
    ("async with asyncio.TaskGroup() as tg:\n        pass", "TaskGroup"),
    ("for f in asyncio.as_completed(cs):\n        await f", "as_completed"),
    ("ts = {asyncio.create_task(a()), asyncio.create_task(b())}\n"
     "    await asyncio.wait(ts)", "wait"),
    ("from asyncio import gather\n    await gather(a(), b())",
     "from asyncio import"),
    ("t = asyncio.create_task(one())\n    await proc.wait()", None),
])
def test_what_the_guard_reads(body, what):
    got = _fan_outs(f"async def f():\n    {body}\n")
    assert got == ([("f", what)] if what else [])
