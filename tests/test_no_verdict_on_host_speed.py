"""No test's verdict rests on how fast the host ran it (docs/TESTING.md *No
verdict rests on the host's speed*).

Three shapes say that one does, and all are refused over every test:

- An upper bound on a duration read off the real clock (`time.monotonic() -
  t0 < 5`). On a loaded host right behaviour takes longer. The one bound a
  test may put on real work is `HANG_SEC` (`tests/model_time.py`), past any
  load, which is red only when what it waits for never comes.
- A test's own wait for real work that gives up sooner than that
  (`p.wait(timeout=5)`, `asyncio.wait_for(work, 5)`, a poll until
  `time.monotonic() + 5` or of 50 rounds a tenth of a second apart), in the
  test or in a helper of its file it gives the length to. One that is meant
  to give up is left alone: its timeout is expected, caught or asserted.
- A real clock reading kept in a record beside what happened
  (`(time.monotonic(), "start", i)`): the order is then read off the clock,
  though threads stamp in the order the host runs them.

A duration is followed through the names it is given and through a helper
that returns it; a wait's length through a module's constant and a
parameter's default. What this does not see, and a reader must: an order
read off a list that stand-in work of real lengths filled (`await
asyncio.sleep(0.2)`, then an append), which belongs on the `model_time`
fixture, whose own contract the rest of this file holds; a fixed sleep
taken for an event (`time.sleep(1)`, then "it is ready"); a short budget
handed to leerie's own code over real work; and a duration judged outside
an `assert` comparison (`if took > 5: pytest.fail()`, `approx`).
"""
from __future__ import annotations

import ast
import asyncio
import functools
import sys
import textwrap
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from tests.model_time import HANG_SEC

TESTS = Path(__file__).resolve().parent

_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
# The waits of `subprocess.Popen`, `threading` and `asyncio` that give up.
_WAITS = frozenset({"wait", "communicate", "join", "wait_for"})
_RUNS = frozenset({"run", "call", "check_call", "check_output"})
_CLOCKS = frozenset({
    "time", "monotonic", "perf_counter",
    "time_ns", "monotonic_ns", "perf_counter_ns"})


def _is_reading(node: ast.AST | None) -> bool:
    """`time.monotonic()`, under any name a module is imported as `time`, or
    an event loop's own `loop.time()`."""
    if not (isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)):
        return False
    of = ast.unparse(node.func.value).split(".")[-1].strip("_")
    return (node.func.attr in _CLOCKS if of == "time"
            else node.func.attr == "time" and of.endswith(("loop", "loop()")))


def _any(node: ast.AST, holds: Callable[[ast.AST], bool]) -> bool:
    return any(holds(n) for n in ast.walk(node))


@functools.lru_cache(maxsize=256)
def _nodes(fn: ast.AST) -> tuple[ast.AST, ...]:
    """`ast.walk(fn)`, walked once for the several readings of a function."""
    return tuple(ast.walk(fn))


def _own(fn: ast.AST) -> Iterator[ast.AST]:
    """The nodes of `fn`, those of a function inside it left out."""
    for child in ast.iter_child_nodes(fn):
        if not isinstance(child, (*_FUNCTIONS, ast.Lambda)):
            yield child
            yield from _own(child)


class _Durations:
    """Which expressions of one function are a duration on the real clock.
    `helpers` maps a helper's name to the positions of its result that are
    one (`None`: the result itself)."""

    def __init__(self, fn: ast.AST, helpers: dict[str, set[int | None]]):
        self.fn, self.readings, self.names = fn, set(), set()
        assigns = [(a.targets if isinstance(a, ast.Assign) else [a.target],
                    a.value) for a in _nodes(fn)
                   if isinstance(a, (ast.Assign, ast.AnnAssign))
                   and a.value is not None]
        for targets, value in assigns:
            for target in targets:
                pairs = (zip(target.elts, value.elts)
                         if isinstance(target, ast.Tuple)
                         and isinstance(value, ast.Tuple)
                         else [(target, value)])
                self.readings |= {t.id for t, v in pairs
                                  if isinstance(t, ast.Name)
                                  and _is_reading(v)}
        for targets, value in assigns:
            at = self._returned_by(value, helpers)
            for target in targets:
                if isinstance(target, ast.Name) and (
                        None in at or _any(value, self._is_difference)):
                    self.names.add(target.id)
                elif isinstance(target, ast.Tuple):
                    self.names |= {t.id for i, t in enumerate(target.elts)
                                   if i in at and isinstance(t, ast.Name)}

    @staticmethod
    def _returned_by(value: ast.AST, helpers: dict[str, set[int | None]]
                     ) -> set[int | None]:
        return {pos for c in ast.walk(value) if isinstance(c, ast.Call)
                and isinstance(c.func, ast.Name)
                for pos in helpers.get(c.func.id, ())}

    def _is_difference(self, node: ast.AST) -> bool:
        # Less a fixed length it is an instant still, not a duration.
        return (isinstance(node, ast.BinOp) and isinstance(node.op, ast.Sub)
                and _any(node, lambda n: _is_reading(n) or (
                    isinstance(n, ast.Name) and n.id in self.readings))
                and _any(node.right, lambda n: isinstance(
                    n, (ast.Name, ast.Attribute, ast.Call))))

    def in_(self, node: ast.AST) -> bool:
        return _any(node, lambda n: self._is_difference(n) or (
            isinstance(n, ast.Name) and n.id in self.names))

    def returned(self) -> set[int | None]:
        out: set[int | None] = set()
        for r in _own(self.fn):
            if isinstance(r, ast.Return) and isinstance(r.value, ast.Tuple):
                out |= {i for i, e in enumerate(r.value.elts) if self.in_(e)}
            elif isinstance(r, ast.Return) and r.value is not None \
                    and self.in_(r.value):
                out.add(None)
        return out


def _upper_bounds(test: ast.AST) -> Iterator[tuple[ast.expr, ast.expr]]:
    """Each (bounded, bound) an assertion states."""
    for c in ast.walk(test):
        if isinstance(c, ast.Compare):
            sides = [c.left, *c.comparators]
            for low, op, high in zip(sides, c.ops, sides[1:]):
                if isinstance(op, (ast.Lt, ast.LtE)):
                    yield low, high
                elif isinstance(op, (ast.Gt, ast.GtE)):
                    yield high, low


def _is_under_the_hang_bound(sec: object) -> bool:
    return isinstance(sec, (int, float)) and sec < HANG_SEC


def _is_hang_bound(node: ast.AST) -> bool:
    return isinstance(node, ast.Name) and node.id == "HANG_SEC"


def _given_up_after(call: ast.Call) -> ast.expr | None:
    """After how long `call`, a test's own wait for a process, a thread or a
    coroutine, gives up."""
    f = call.func
    if not isinstance(f, ast.Attribute):
        return None
    of = ast.unparse(f.value)
    for k in call.keywords:
        if k.arg == "timeout" and (
                f.attr in _WAITS or of == "subprocess" and f.attr in _RUNS):
            return k.value
    if of == "asyncio" and f.attr == "wait_for":
        return call.args[1] if len(call.args) > 1 else None
    if f.attr in _WAITS and len(call.args) == 1:
        return call.args[0]
    return None


def _fails(body: list[ast.stmt]) -> bool:
    return any(_any(stmt, lambda n: isinstance(n, ast.Raise) or (
        isinstance(n, ast.Call) and ast.unparse(n.func) == "pytest.fail"))
        for stmt in body)


def _waits_meant_to_give_up(fn: ast.AST) -> set[int]:
    """The calls in `fn` whose giving up is no failure: under `raises` or
    `suppress` of a timeout, in a `try` that catches one and goes on, or
    asserted (`assert not granted.wait(1)`)."""
    out: set[int] = set()
    for n in _nodes(fn):
        if isinstance(n, (ast.With, ast.AsyncWith)):
            meant = n.body if any("Timeout" in ast.unparse(i.context_expr)
                                  for i in n.items) else []
        elif isinstance(n, ast.Try):
            caught = [h for h in n.handlers if h.type is not None and any(
                name in ast.unparse(h.type)
                for name in ("Timeout", "BrokenBarrier"))]
            meant = n.body if caught and not any(
                _fails(h.body) for h in caught) else []
        elif isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.Not):
            meant = [n.operand]
        else:
            continue
        out |= {id(c) for part in meant for c in ast.walk(part)}
    return out


def _poll_deadlines(fn: ast.AST) -> Iterator[tuple[ast.expr, ast.expr]]:
    """Each (deadline, length) a `while` of `fn` polls until: a reading and a
    length, added where the loop reads them or where its name is set."""
    polled = {n.id for w in _nodes(fn) if isinstance(w, ast.While)
              for n in ast.walk(w) if isinstance(n, ast.Name)}
    for a in _nodes(fn):
        if (isinstance(a, ast.Assign) and isinstance(a.value, ast.BinOp)
                and isinstance(a.value.op, ast.Add)
                and _is_reading(a.value.left)
                and any(isinstance(t, ast.Name) and t.id in polled
                        for t in a.targets)):
            yield a.value, a.value.right


def _counted_polls(fn: ast.AST) -> Iterator[tuple[ast.For, float]]:
    """Each loop of `fn` that looks a fixed number of times, a fixed sleep
    apart, and leaves once it has seen what it waits for: (loop, the seconds
    it looks for)."""
    for loop in _nodes(fn):
        if not (isinstance(loop, (ast.For, ast.AsyncFor))
                and isinstance(loop.iter, ast.Call)
                and ast.unparse(loop.iter.func) == "range"
                and len(loop.iter.args) == 1
                and _any(loop, lambda n: isinstance(
                    n, (ast.Break, ast.Return)))):
            continue
        rounds = getattr(loop.iter.args[0], "value", None)
        naps = [getattr(c.args[0], "value", None) for c in ast.walk(loop)
                if isinstance(c, ast.Call) and c.args
                and isinstance(c.func, ast.Attribute)
                and c.func.attr == "sleep"]
        if naps and all(isinstance(n, (int, float))
                        for n in [rounds, *naps]):
            yield loop, rounds * sum(naps)


def _lengths_taken(fn: ast.AST) -> dict[str, int]:
    """The parameters of `fn` a wait in it gives up after, and the place of
    each in a call."""
    waits = [sec for c in _nodes(fn) if isinstance(c, ast.Call)
             for sec in [_given_up_after(c)]]
    waits += [sec for _until, sec in _poll_deadlines(fn)]
    names = {w.id for w in waits if isinstance(w, ast.Name)}
    return {a.arg: i for i, a in enumerate(
        [*fn.args.posonlyargs, *fn.args.args, *fn.args.kwonlyargs])
        if a.arg in names}


def host_speed_verdicts(source: str) -> list[tuple[int, str]]:
    """(line, text) of each verdict in `source` the host's speed decides."""
    tree = ast.parse(source)
    fns = [f for top in tree.body
           for f in (top.body if isinstance(top, ast.ClassDef) else [top])
           if isinstance(f, _FUNCTIONS)]
    functions = [f for f in ast.walk(tree) if isinstance(f, _FUNCTIONS)]
    helpers = {f.name: _Durations(f, {}).returned() for f in functions}
    waiters = {f.name: _lengths_taken(f) for f in functions}
    numbers = {t.id: a.value.value for a in tree.body
               if isinstance(a, ast.Assign)
               and isinstance(a.value, ast.Constant) for t in a.targets
               if isinstance(t, ast.Name)}

    def is_short(sec: ast.expr, fn: ast.AST) -> bool:
        if isinstance(sec, ast.Name):
            a = fn.args
            positional = a.posonlyargs + a.args
            given = [*zip(positional[len(positional) - len(a.defaults):],
                          a.defaults), *zip(a.kwonlyargs, a.kw_defaults)]
            known = {**numbers, **{arg.arg: getattr(d, "value", None)
                                   for arg, d in given}}
            return _is_under_the_hang_bound(known.get(sec.id))
        return _is_under_the_hang_bound(getattr(sec, "value", None))

    found = set()
    for f in fns:
        if any(a.arg == "model_time" for a in f.args.args):
            continue      # no second of these is the host's
        meant = _waits_meant_to_give_up(f)
        found |= {(until.lineno, f"polls until {ast.unparse(until)}")
                  for until, sec in _poll_deadlines(f) if is_short(sec, f)}
        found |= {(loop.lineno, f"looks for {sec:g} s, {loop.iter.args[0].value}"
                                f" times")
                  for loop, sec in _counted_polls(f)
                  if _is_under_the_hang_bound(sec)}
        durations = _Durations(f, helpers)
        # `a, t0 = 1, time.monotonic()` names two values, it keeps no record.
        named = {id(a.value) for a in _nodes(f) if isinstance(a, ast.Assign)
                 and isinstance(a.targets[0], ast.Tuple)}
        for node in _nodes(f):
            if isinstance(node, ast.Assert):
                # A duration against another measured on the same host is no
                # fixed number of seconds.
                found |= {(node.lineno, f"{ast.unparse(low)} bounded by "
                                        f"{ast.unparse(high)}")
                          for low, high in _upper_bounds(node.test)
                          if durations.in_(low) and not durations.in_(high)
                          and not _is_hang_bound(high)}
            elif isinstance(node, ast.Call) and id(node) not in meant:
                sec = _given_up_after(node)
                secs = [] if sec is None else [sec]
                if isinstance(node.func, ast.Name):
                    for name, place in waiters.get(node.func.id, {}).items():
                        secs += node.args[place:place + 1]
                        secs += [k.value for k in node.keywords
                                 if k.arg == name]
                found |= {(node.lineno, f"{ast.unparse(node.func)} gives up "
                                        f"after {ast.unparse(s)}")
                          for s in secs if is_short(s, f)}
            elif (isinstance(node, (ast.Tuple, ast.List, ast.Dict))
                    and id(node) not in named):
                kept = (node.values if isinstance(node, ast.Dict)
                        else node.elts)
                if (any(map(_is_reading, kept))
                        and not all(map(_is_reading, kept))):
                    found.add((node.lineno, f"{ast.unparse(node)} keeps a "
                                            f"clock reading in a record"))
    return sorted(found)


def test_no_verdict_rests_on_the_hosts_speed():
    hits = [f"{p.relative_to(TESTS.parent)}:{line}: {text}"
            for p in sorted(TESTS.rglob("*.py"))
            for line, text in host_speed_verdicts(p.read_text())]
    assert not hits, (
        "the host's load decides these (docs/TESTING.md *No verdict rests "
        "on the host's speed*): run a schedule on the `model_time` fixture, "
        "assert an order of real processes as an order, bound a hang and "
        "a wait for real work by HANG_SEC:\n" + "\n".join(hits))


@pytest.mark.parametrize("body, text", [
    ("t0 = time.monotonic()\nrun()\nassert time.monotonic() - t0 < 5",
     "time.monotonic() - t0 bounded by 5"),
    ("t0 = _time.time()\nrun()\ntook = _time.time() - t0\nassert 5 >= took",
     "took bounded by 5"),
    ("a, t0 = 1, time.monotonic()\nassert 1 < time.monotonic() - t0 < LONG",
     "time.monotonic() - t0 bounded by LONG"),
    ("rc, took = measured()\nassert took < 5", "took bounded by 5"),
    ("took = only()\nassert rc == 0 and took < 5", "took bounded by 5"),
    ("events.append((time.monotonic(), 'start', i))",
     "(time.monotonic(), 'start', i) keeps a clock reading in a record"),
    ("t0 = loop.time()\nassert asyncio.get_running_loop().time() - t0 < 5",
     "asyncio.get_running_loop().time() - t0 bounded by 5"),
    ("events.append({'at': time.time(), 'i': i})",
     "{'at': time.time(), 'i': i} keeps a clock reading in a record"),
    ("t0: float = time.monotonic()\ntook: float = time.monotonic() - t0\n"
     "assert took < 5", "took bounded by 5"),
    ("def inner():\n    t0 = time.monotonic()\n"
     "    return time.monotonic() - t0\ntook = inner()\nassert took < 5",
     "took bounded by 5"),
    ("p.wait(timeout=5)", "p.wait gives up after 5"),
    ("assert done.wait(5)", "done.wait gives up after 5"),
    ("thread.join(5)", "thread.join gives up after 5"),
    ("asyncio.run(asyncio.wait_for(main(), 5))",
     "asyncio.wait_for gives up after 5"),
    ("subprocess.run(argv, timeout=SHORT)",
     "subprocess.run gives up after SHORT"),
    ("p.communicate(timeout=sec)", "p.communicate gives up after sec"),
    ("end = time.monotonic() + 5\nwhile time.monotonic() < end:\n    poll()",
     "polls until time.monotonic() + 5"),
    ("for _ in range(50):\n    time.sleep(0.1)\n    if seen():\n"
     "        break", "looks for 5 s, 50 times"),
    ("waits_for(p, 5)", "waits_for gives up after 5"),
    ("waits_for(p, sec=5)", "waits_for gives up after 5"),
    ("try:\n    p.wait(5)\nexcept subprocess.TimeoutExpired:\n"
     "    pytest.fail('it hangs')", "p.wait gives up after 5"),
])
def test_a_verdict_of_the_hosts_speed_is_found(body, text):
    assert [t for _line, t in host_speed_verdicts(_module(body))] == [text]


@pytest.mark.parametrize("body", [
    "t0 = time.monotonic()\nrun()\nassert time.monotonic() - t0 < HANG_SEC",
    # What is waited out is a lower bound: no load makes it red.
    "t0 = time.monotonic()\nrun()\nassert time.monotonic() - t0 >= 5",
    "t0 = time.monotonic()\nrun()\nwhole = time.monotonic() - t0\n"
    "part = time.monotonic() - t0\nassert part <= whole",
    "t0 = model_time.now\nrun()\nassert model_time.now - t0 <= 5",
    "t0, n = time.monotonic(), 0",
    "now = time.time()\nassert now - 86400 < stamp < now",
    "rc, took = measured()\nassert rc < 5",
    "p.wait(timeout=HANG_SEC)",
    "p.wait(timeout=240)",
    "end = time.monotonic() + HANG_SEC\nwhile time.monotonic() < end:\n"
    "    poll()",
    # Meant to give up.
    "with pytest.raises(subprocess.TimeoutExpired):\n    p.wait(5)",
    "assert not granted.wait(1)",
    "try:\n    p.wait(5)\nexcept subprocess.TimeoutExpired:\n    p.kill()",
    "assert not waits_for(p, 5)",
    # A length from the caller, who is judged where it is given.
    "p.wait(timeout=given)",
    "waits_for(p, HANG_SEC)",
    "for _ in range(600):\n    time.sleep(0.1)\n    if seen():\n        break",
    # Nothing is looked for: five pauses, however long they take.
    "for _ in range(5):\n    time.sleep(0.1)",
])
def test_what_no_load_turns_red_is_left_alone(body):
    assert host_speed_verdicts(_module(body)) == []


def test_a_wait_on_the_model_clock_is_no_wait_of_the_hosts():
    wait = "asyncio.run(asyncio.wait_for(main(), 5))"
    assert len(host_speed_verdicts(_module(wait))) == 1
    assert host_speed_verdicts(
        _module(wait).replace("def test_it(", "def test_it(model_time, ")
    ) == []


def _module(body: str) -> str:
    return textwrap.dedent("""\
        SHORT = 20
        def measured():
            t0 = time.monotonic()
            rc = run()
            return rc, time.monotonic() - t0
        def waits_for(p, sec):
            return p.wait(timeout=sec)
        def only():
            t0 = time.monotonic()
            return time.monotonic() - t0
        def test_it(given=None, sec=10):
        """) + textwrap.indent(body, "    ")


# ---- the `model_time` fixture -------------------------------------------


def test_sleeps_last_exactly_their_length_and_no_real_time(model_time):
    """An hour of stand-in work, done at once: each sleeper wakes at its own
    instant, and the module's clock reads the same one."""
    t0 = model_time.now
    woke = []

    async def sleeper(sec: int) -> None:
        await asyncio.sleep(sec)
        woke.append((sec, model_time.now - t0, time.monotonic() - t0))

    async def main() -> None:
        await asyncio.gather(*(sleeper(s) for s in (3600, 1, 60)))
    asyncio.run(main())
    assert woke == [(1, 1, 1), (60, 60, 60), (3600, 3600, 3600)]


def test_the_codes_own_threads_take_no_time(model_time):
    """A timer due while a thread works waits for it: the thread's work is
    at the instant it was asked for, however long the host takes over it."""
    t0, order = model_time.now, []

    async def thread() -> None:
        await asyncio.to_thread(time.sleep, 0.2)
        order.append(("thread", model_time.now - t0))

    async def timer() -> None:
        await asyncio.sleep(0.01)
        order.append(("timer", model_time.now - t0))

    async def main() -> None:
        await asyncio.gather(timer(), thread())
    asyncio.run(main())
    assert [k for k, _at in order] == ["thread", "timer"]
    assert order[0][1] == 0
    assert order[1][1] == pytest.approx(0.01)


def test_a_real_child_takes_no_time(model_time):
    t0, order = model_time.now, []

    async def child() -> None:
        p = await asyncio.create_subprocess_exec(
            sys.executable, "-c", "import time; time.sleep(0.2); print('x')",
            stdout=asyncio.subprocess.PIPE)
        out, _ = await p.communicate()
        order.append(("child", out, p.returncode, model_time.now - t0))

    async def timer() -> None:
        await asyncio.sleep(1)
        order.append(("timer", model_time.now - t0))

    async def main() -> None:
        await asyncio.gather(timer(), child())
    asyncio.run(main())
    assert order == [("child", b"x\n", 0, 0), ("timer", 1)]


def test_a_model_timeout_over_a_model_wait_comes_at_its_length(model_time):
    t0 = model_time.now

    async def main() -> None:
        await asyncio.wait_for(asyncio.sleep(10), 4)
    with pytest.raises(asyncio.TimeoutError):
        asyncio.run(main())
    assert model_time.now - t0 == 4
