"""The run's state is the loop's (DESIGN §14 *Nothing waits on the event
loop's thread*; #1273).

A save reads the whole state key by key, on the loop. A delivery judge's
answers were kept by a function run off the loop, so a key was added to a
dict a sibling call's save was walking: "dictionary changed size during
iteration", in the middle of the read. The lock around the save protected
its file, never the state.

The rule is one, over the whole module, enforced here by reading its call
graph: off the loop the state is only read, a dict of it over a copy; what
changes it is `@_on_loop`. Paired with run-path tests that stop a save, and a
walk, in the middle and let the other thread go.
"""
from __future__ import annotations

import ast
import asyncio
import contextvars
import functools
import inspect
import json
import threading
import time
import types
from collections import defaultdict, deque
from pathlib import Path

import pytest

from tests.model_time import HANG_SEC
from tests.test_no_blocking_call_on_the_event_loop import _DEFS, _CallGraph

# ---- the reading ---------------------------------------------------------

# How many accesses from a value an object of the run's state lies: 0, it is
# one; NONE, nowhere in reach. ST is the `State` itself.
ST, NONE = -1, 9
CHANGES = {"append", "extend", "update", "setdefault", "pop", "clear",
           "insert", "remove", "add", "discard", "popitem", "sort", "reverse"}
COPIES = {"dict", "list", "sorted", "tuple", "set", "frozenset", "reversed",
          "iter", "filter"}
VIEWS = {"items", "values", "keys"}


def _up(d: int) -> int:
    return 1 if d == ST else min(NONE, d + 1)


def _down(d: int) -> int:
    return NONE if d in (NONE, ST) else max(0, d - 1)


def _copy(d: int) -> int:
    """A container of its own, over the same elements."""
    return NONE if d in (NONE, ST) else _up(_down(d))


def _low(ds) -> int:
    return min((d for d in ds if d != ST), default=NONE)


def _params(f: ast.AST) -> list[str]:
    return [a.arg for a in
            f.args.posonlyargs + f.args.args + f.args.kwonlyargs]


def _owned(f: ast.AST) -> bool:
    return any(isinstance(d, ast.Name) and d.id == "_on_loop"
               for d in f.decorator_list)


class _StateFlow:
    """Every function of a module read statement by statement, each name's
    depth (above) followed through assignments, branches, calls, returns and
    closures to a fixed point. `changes` and `walks` are, per function, the
    live state it changes and the live views it walks; `off` the functions
    reached off the loop."""

    def __init__(self, src: str):
        tree = ast.parse(src)
        self.g = _CallGraph(tree)
        # `State`'s own methods: their `self` is the state.
        self.methods = {m.name: m for c in tree.body
                        if isinstance(c, ast.ClassDef) and c.name == "State"
                        for m in c.body if isinstance(m, ast.FunctionDef)}
        # Per function: its parameters' depth over every call, every name's
        # lowest depth (what a nested function may find), what it returns.
        self.given: dict = defaultdict(dict)
        self.names: dict = defaultdict(dict)
        self.ret: dict = {}
        # Parameters it returns as they are, and ones it makes state; names
        # of an outer function it makes state when called.
        self.same: dict = defaultdict(set)
        self.keeps: dict = defaultdict(set)
        self.takes: dict = defaultdict(set)
        self.callers: dict = defaultdict(set)
        self.inner: dict = defaultdict(list)
        for d in self.g.defs:
            if self.g.parent[d] is not None:
                self.inner[self.g.parent[d]].append(d)
        self.changes: dict = defaultdict(set)
        self.walks: dict = defaultdict(set)
        self.asked: dict = defaultdict(set)     # `State` methods it calls
        self.todo, self.queued = deque(self.g.defs), set(self.g.defs)
        while self.todo:
            self.f = self.todo.popleft()
            self.queued.discard(self.f)
            self._function()
        self.off, self.threads = self._reached()
        self.changing = {name for name, m in self.methods.items()
                         if name != "__init__" and self._reaches_change(m)}

    def _again(self, fs) -> None:
        for f in fs:
            if f not in self.queued:
                self.queued.add(f)
                self.todo.append(f)

    def _nested(self, f):
        for d in self.inner[f]:
            yield d
            yield from self._nested(d)

    def _function(self) -> None:
        f = self.f
        self.changes[f], self.walks[f], self.asked[f] = set(), set(), set()
        is_state = {"st", "self"} if f in self.methods.values() else {"st"}
        env = {p: ST if p in is_state else self.given[f].get(p, NONE)
               for p in _params(f)}
        env |= {x.arg: NONE for x in (f.args.vararg, f.args.kwarg) if x}
        for k, v in env.items():
            self._note(k, v)
        self._block(f.body, env)

    def _note(self, name: str, d: int) -> None:
        seen = self.names[self.f]
        if d < seen.setdefault(name, NONE):
            seen[name] = d
            self._again(self._nested(self.f))

    def _set(self, name: str, d: int, env: dict) -> None:
        if name != "st":
            env[name] = NONE if d == ST else d
            self._note(name, env[name])

    # -- statements

    def _block(self, body, env: dict) -> None:
        for n in body:
            self._stmt(n, env)

    @staticmethod
    def _join(env: dict, *envs: dict) -> None:
        for k in set().union(*envs):
            env[k] = min(e.get(k, NONE) for e in envs)

    def _stmt(self, n: ast.stmt, env: dict) -> None:
        if isinstance(n, _DEFS):
            for d in n.args.defaults + [x for x in n.args.kw_defaults if x]:
                self._of(d, env)
            env.pop(n.name, None)
        elif isinstance(n, ast.If):
            self._of(n.test, env)
            yes, no = dict(env), dict(env)
            self._block(n.body, yes)
            self._block(n.orelse, no)

            def ends(b) -> bool:
                return bool(b) and isinstance(b[-1], (
                    ast.Return, ast.Raise, ast.Continue, ast.Break))
            a, b = ends(n.body), ends(n.orelse)
            self._join(env, *([yes, no] if a == b else [no] if a else [yes]))
        elif isinstance(n, (ast.For, ast.AsyncFor, ast.While)):
            for _ in range(2):      # what the first turn stored, the next has
                turn = dict(env)
                if isinstance(n, ast.While):
                    self._of(n.test, turn)
                else:
                    self._walk(n.iter, turn)
                    self._bind(n.target, _down(self._of(n.iter, turn)), turn)
                self._block(n.body, turn)
                self._join(env, dict(env), turn)
            self._block(n.orelse, env)
        elif isinstance(n, ast.Try) or type(n).__name__ == "TryStar":
            before = dict(env)
            self._block(n.body, env)
            ends_ = [env]
            for h in n.handlers:
                e: dict = {}
                self._join(e, before, env)
                self._block(h.body, e)
                ends_.append(e)
            self._block(n.orelse, env)
            self._join(env, *[dict(e) for e in ends_])
            self._block(n.finalbody, env)
        elif isinstance(n, (ast.With, ast.AsyncWith)):
            for i in n.items:
                self._of(i.context_expr, env)
                if i.optional_vars is not None:
                    self._bind(i.optional_vars, NONE, env)
            self._block(n.body, env)
        elif isinstance(n, ast.Return):
            d = NONE if n.value is None else self._returned(n.value, env)
            if d < self.ret.get(self.f, NONE) and d != ST:
                self.ret[self.f] = d
                self._again(self.callers[self.f])
        elif isinstance(n, ast.Assign):
            self._assign(n, env)
        elif isinstance(n, ast.AnnAssign):
            if n.value is not None:
                self._store(n.target, self._of(n.value, env), n.value, n, env)
        elif isinstance(n, ast.AugAssign):
            v, was = self._of(n.value, env), self._of(n.target, env)
            if isinstance(n.target, ast.Subscript):
                self._store(n.target, v, n.value, n, env)
            elif (isinstance(n.target, ast.Name)
                  and isinstance(n.op, (ast.Add, ast.BitOr))):
                self._set(n.target.id, _low([was, v]), env)
        elif isinstance(n, ast.Delete):
            for t in n.targets:
                if isinstance(t, ast.Subscript) and not self._of(t.value, env):
                    self._changed(n)
        elif isinstance(n, ast.Match):
            self._of(n.subject, env)
            arms = [dict(env) for _ in n.cases]
            for c, arm in zip(n.cases, arms):
                self._block(c.body, arm)
            self._join(env, dict(env), *arms)
        else:
            for c in ast.iter_child_nodes(n):
                if isinstance(c, ast.expr):
                    self._of(c, env)

    def _returned(self, v: ast.expr, env: dict) -> int:
        """A parameter returned as it is is the caller's own argument."""
        if isinstance(v, ast.IfExp):
            self._of(v.test, env)
            return min(self._returned(v.body, env),
                       self._returned(v.orelse, env))
        if (isinstance(v, ast.Name) and v.id in _params(self.f)
                and v.id != "st"):
            if v.id not in self.same[self.f]:
                self.same[self.f].add(v.id)
                self._again(self.callers[self.f])
            return NONE
        return _low([self._of(v, env)])

    def _assign(self, n: ast.Assign, env: dict) -> None:
        ts, v = n.targets, n.value
        if (len(ts) == 1 and isinstance(ts[0], ast.Tuple)
                and isinstance(v, ast.Tuple)
                and len(ts[0].elts) == len(v.elts)):
            ds = [self._of(x, env) for x in v.elts]
            for t, d, x in zip(ts[0].elts, ds, v.elts):
                self._store(t, d, x, n, env)
            return
        d = self._of(v, env)
        for t in ts:
            self._store(t, d, v, n, env)
        # `a = state[k] = {}`: `a` is in the state too.
        if any(isinstance(t, ast.Subscript) and not self._of(t.value, env)
               for t in ts):
            for t in ts:
                self._made_state(t, env)

    def _store(self, t: ast.expr, d: int, v: ast.expr | None, n: ast.stmt,
               env: dict) -> None:
        if isinstance(t, ast.Subscript):
            self._of(t.slice, env)
            if self._of(t.value, env) == 0:
                self._changed(n)
                self._made_state(v, env)
            else:
                self._holds(t, d, env)
        elif isinstance(t, ast.Attribute):
            if t.attr == "data" and self._of(t.value, env) == ST:
                self._changed(n)
        elif isinstance(t, (ast.Tuple, ast.List)):
            for x in t.elts:
                self._store(x, _down(d), None, n, env)
        else:
            self._bind(t, d, env)

    def _bind(self, t: ast.expr, d: int, env: dict) -> None:
        if isinstance(t, ast.Name):
            self._set(t.id, d, env)
        elif isinstance(t, (ast.Tuple, ast.List)):
            for x in t.elts:
                self._bind(x, _down(d), env)
        elif isinstance(t, ast.Starred):
            self._bind(t.value, d, env)

    def _holds(self, t: ast.expr, d: int, env: dict) -> None:
        """`d` stored at access path `t`: its root name now holds it, that
        many accesses deep."""
        if d in (NONE, ST):
            return
        while True:
            if isinstance(t, ast.Subscript):
                t, d = t.value, _up(d)
            elif (isinstance(t, ast.Call) and isinstance(t.func, ast.Attribute)
                  and t.func.attr in ("get", "setdefault")):
                t, d = t.func.value, _up(d)
            else:
                break
        if isinstance(t, ast.Name) and env.get(t.id, ST) > d:
            self._set(t.id, d, env)

    def _made_state(self, v: ast.expr | None, env: dict) -> None:
        """`v` was stored into the state: what it names is state from here."""
        if isinstance(v, ast.Dict):
            for x in v.values:
                self._made_state(x, env)
        elif isinstance(v, (ast.List, ast.Tuple)):
            for x in v.elts:
                self._made_state(x, env)
        elif isinstance(v, ast.Name) and v.id != "st":
            self._name_made_state(v.id, env)

    def _name_made_state(self, name: str, env: dict) -> None:
        mine, where = ((self.keeps, _params(self.f)) if name in env
                       else (self.takes, self._outer_names()))
        if name in env:
            self._set(name, 0, env)
        if name in where and name not in mine[self.f]:
            mine[self.f].add(name)
            self._again(self.callers[self.f])

    def _outer_names(self) -> set[str]:
        out, p = set(), self.g.parent[self.f]
        while p is not None:
            out |= set(self.names[p])
            p = self.g.parent[p]
        return out

    def _changed(self, n: ast.AST) -> None:
        self.changes[self.f].add((n.lineno, ast.unparse(n)[:90]))

    def _walk(self, it: ast.expr, env: dict) -> None:
        if (isinstance(it, ast.Call) and isinstance(it.func, ast.Attribute)
                and it.func.attr in VIEWS and not it.args
                and self._of(it.func.value, env) == 0):
            self.walks[self.f].add((it.lineno, ast.unparse(it)[:90]))

    # -- expressions

    def _of(self, e: ast.expr, env: dict) -> int:
        def of(x: ast.expr) -> int:
            return self._of(x, env)
        if isinstance(e, ast.Name):
            if e.id in env:
                return env[e.id]
            p = self.g.parent[self.f]
            while p is not None:
                if e.id in self.names[p]:
                    return self.names[p][e.id]
                p = self.g.parent[p]
            return ST if e.id == "st" else NONE
        if isinstance(e, ast.Attribute):
            return (0 if of(e.value) == ST and e.attr in ("data", "repos")
                    else NONE)
        if isinstance(e, ast.Subscript):
            d = of(e.value)
            of(e.slice)
            return _copy(d) if isinstance(e.slice, ast.Slice) else _down(d)
        if isinstance(e, ast.Call):
            return self._call(e, env)
        if isinstance(e, ast.BoolOp):
            return _low([of(v) for v in e.values])
        if isinstance(e, ast.IfExp):
            of(e.test)
            return _low([of(e.body), of(e.orelse)])
        if isinstance(e, (ast.Await, ast.Starred)):
            return of(e.value)
        if isinstance(e, ast.NamedExpr):
            d = of(e.value)
            self._bind(e.target, d, env)
            return d
        if isinstance(e, (ast.List, ast.Tuple, ast.Set)):
            return _up(_low([_down(of(v)) if isinstance(v, ast.Starred)
                             else of(v) for v in e.elts]))
        if isinstance(e, ast.Dict):
            for k in e.keys:
                if k is not None:
                    of(k)
            return _up(_low([_down(of(v)) if k is None else of(v)
                             for k, v in zip(e.keys, e.values)]))
        if isinstance(e, (ast.ListComp, ast.SetComp, ast.GeneratorExp,
                          ast.DictComp)):
            inner = dict(env)
            for c in e.generators:
                self._walk(c.iter, inner)
                self._bind(c.target, _down(self._of(c.iter, inner)), inner)
                for i in c.ifs:
                    self._of(i, inner)
            if isinstance(e, ast.DictComp):
                self._of(e.key, inner)
                return _up(self._of(e.value, inner))
            return _up(self._of(e.elt, inner))
        if isinstance(e, ast.BinOp):
            d = _low([of(e.left), of(e.right)])
            return _copy(d) if isinstance(e.op, (ast.Add, ast.BitOr)) else NONE
        if isinstance(e, ast.Lambda):
            self._of(e.body, {**env, **{p: NONE for p in _params(e)}})
            return NONE
        for c in ast.iter_child_nodes(e):
            if isinstance(c, ast.expr):
                of(c)
        return NONE

    def _call(self, e: ast.Call, env: dict) -> int:
        args = [self._of(a, env) for a in e.args]
        low = _low(args + [self._of(k.value, env) for k in e.keywords])
        f = e.func
        # A nested function called, or handed on to be, makes state of the
        # names it stores there.
        for x in [f, *e.args, *(k.value for k in e.keywords)]:
            if isinstance(x, ast.Name):
                d = self.g.resolve(x.id, self.f)
                if d is not None:
                    self.callers[d].add(self.f)
                    for name in self.takes[d]:
                        if name in env or name in self._outer_names():
                            self._name_made_state(name, env)
        if isinstance(f, ast.Attribute):
            return self._method(e, f, args, low, env)
        if not isinstance(f, ast.Name):
            return NONE
        if f.id == "_off_loop" and e.args:
            d = (self.g.resolve(e.args[0].id, self.f)
                 if isinstance(e.args[0], ast.Name) else None)
            return NONE if d is None else self._to(d, e.args[1:], e, env)
        if f.id in ("next", "max", "min"):
            return _low([_down(args[0]), *args[1:]]) if args else NONE
        if f.id in ("enumerate", "zip"):
            return NONE if low == NONE else _up(_copy(low))
        if f.id in COPIES:
            return _copy(low)
        d = self.g.resolve(f.id, self.f)
        return NONE if d is None else self._to(d, e.args, e, env)

    def _method(self, e: ast.Call, f: ast.Attribute, args: list[int],
                low: int, env: dict) -> int:
        d = self._of(f.value, env)
        if d == ST:
            self.asked[self.f].add((e.lineno, ast.unparse(e)[:90], f.attr))
            return 0 if f.attr == "repo_entry" else NONE
        if d == 0 and f.attr in CHANGES:
            self._changed(e)
            for a in e.args:
                self._made_state(a, env)
        elif f.attr in ("append", "add", "insert"):
            self._holds(f.value, _up(low), env)
        elif f.attr in ("extend", "update"):
            self._holds(f.value, _copy(low) if args else _up(low), env)
        elif f.attr == "setdefault" and len(args) > 1:
            self._holds(f.value, _up(args[1]), env)
        if f.attr in ("get", "setdefault", "pop"):
            return _low([_down(d), *args[1:]])
        if f.attr == "items":
            return NONE if d == NONE else _up(_copy(d))
        return _copy(d) if f.attr in ("values", "copy") else NONE

    def _to(self, d: ast.AST, args: list, e: ast.Call, env: dict) -> int:
        """`d` called with `args` and `e`'s keywords: its parameters take
        their depth; what it returns is the call's."""
        ps, got = _params(d), NONE
        self.callers[d].add(self.f)
        named = [(k.arg, k.value) for k in e.keywords if k.arg in ps]
        for p, a in [*zip(ps, args), *named]:
            if isinstance(a, ast.Starred):
                break
            x = self._of(a, env)
            if p in self.same[d]:
                got = _low([got, x])
            if p in self.keeps[d]:
                self._made_state(a, env)
            if x != ST and x < self.given[d].get(p, NONE):
                self.given[d][p] = x
                self._again([d])
        return _low([got, self.ret.get(d, NONE)])

    # -- what runs off the loop

    def _reached(self) -> tuple[dict, dict]:
        """Each synchronous function reached off the loop without passing an
        `@_on_loop` one, by the one it was reached from; and the same from a
        bare `threading.Thread` alone, `@_on_loop` ones included."""
        off: dict = {}
        threads: dict = {}
        handed: set = set()     # (function, parameter) it hands off the loop

        def names(x: ast.AST):
            """The names a callable argument may run: itself, or what a
            lambda or a `partial` holds."""
            if (isinstance(x, (ast.Name, ast.Lambda)) or isinstance(x, ast.Call)
                    and ast.unparse(x.func).endswith("partial")):
                yield from (m.id for m in ast.walk(x)
                            if isinstance(m, ast.Name))

        def named(x: ast.AST, at: ast.AST):
            for m in ast.walk(x):
                if isinstance(m, ast.Name):
                    d = self.g.resolve(m.id, at)
                    if isinstance(d, ast.FunctionDef):
                        yield d

        def param(name: str, at: ast.AST | None):
            """The function whose parameter `name` is at `at`, or None."""
            while at is not None and name not in self.g.scope[at]:
                if name in _params(at):
                    return at
                at = self.g.parent[at]
            return None

        def hand(x: ast.AST, f: ast.AST, *into: dict) -> bool:
            """Callable `x`, named in `f`, runs off the loop: the functions
            it names, and what `f`'s callers give for its parameters."""
            grew = False
            for name in names(x):
                p = param(name, f)
                d = None if p is not None else self.g.resolve(name, f)
                if p is not None and (p, name) not in handed:
                    handed.add((p, name))
                    grew = True
                for seen in into if isinstance(d, ast.FunctionDef) else ():
                    grew |= d not in seen
                    seen.setdefault(d, f)
            return grew

        def close(seen: dict, through_owned: bool) -> None:
            todo = deque(seen)
            while todo:
                f = todo.popleft()
                if _owned(f):
                    if not through_owned:
                        del seen[f]
                    continue
                for n in ast.walk(f):
                    if isinstance(n, ast.Call):
                        for x in [n.func, *n.args,
                                  *(k.value for k in n.keywords)]:
                            if isinstance(x, ast.Name):
                                for d in named(x, f):
                                    if d not in seen:
                                        seen[d] = f
                                        todo.append(d)

        calls = [(f, n) for f in self.g.defs for n in self._own_calls(f)]
        for f, n in calls:
            name = (n.func.attr if isinstance(n.func, ast.Attribute)
                    else getattr(n.func, "id", None))
            if name in ("_off_loop", "run_in_executor", "Thread"):
                for x in [*n.args, *(k.value for k in n.keywords)]:
                    hand(x, f, off, *([threads] if name == "Thread" else []))
        grew = True
        while grew:     # a parameter handed off the loop is its callers' to give
            grew = False
            for f, n in calls:
                fn, args = n.func, n.args
                if getattr(fn, "id", None) == "_off_loop" and args:
                    fn, args = args[0], args[1:]
                d = (self.g.resolve(fn.id, f) if isinstance(fn, ast.Name)
                     else None)
                if d is not None:
                    for p, x in [*zip(_params(d), args),
                                 *((k.arg, k.value) for k in n.keywords)]:
                        if (d, p) in handed:
                            grew |= hand(x, f, off)
        close(off, False)
        close(threads, True)
        return off, threads

    @staticmethod
    def _own_calls(f: ast.AST):
        """The calls in `f`'s own body and its lambdas, not its nested
        functions'."""
        todo = list(ast.iter_child_nodes(f))
        while todo:
            n = todo.pop()
            if isinstance(n, ast.Call):
                yield n
            if not isinstance(n, _DEFS):
                todo.extend(ast.iter_child_nodes(n))

    def _reaches_change(self, f: ast.AST) -> bool:
        seen, todo = {f}, [f]
        while todo:
            f = todo.pop()
            if self.changes[f]:
                return True
            for d in self.g.defs:
                if d not in seen and f in self.callers[d]:
                    seen.add(d)
                    todo.append(d)
        return False

    def _via(self, f: ast.AST) -> str:
        chain = []
        while f is not None and len(chain) < 6:
            chain.append(f.name)
            f = self.off.get(f)
        return " <- ".join(chain)

    def violations(self) -> list[str]:
        out = []
        anywhere = {m for m in self.changing if not _owned(self.methods[m])}
        for f in self.off:
            out += [f"{ln}: {self._via(f)} changes the run's state off the "
                    f"loop: {what}" for ln, what, m in self.asked[f]
                    if m in anywhere]
            out += [f"{ln}: {self._via(f)} changes the run's state off the "
                    f"loop: {what}" for ln, what in self.changes[f]]
            out += [f"{ln}: {self._via(f)} walks a live view of the run's "
                    f"state off the loop: {what}"
                    for ln, what in self.walks[f]]
        out += [f"{f.lineno}: {f.name} is `@_on_loop`, reached from a bare "
                "thread, which has no loop" for f in self.threads if _owned(f)]
        return sorted(out, key=lambda v: int(v.split(":")[0]))


# ---- the module ----------------------------------------------------------

@functools.cache
def _flow(leerie) -> _StateFlow:
    return _StateFlow(Path(inspect.getsourcefile(leerie)).read_text())


def test_off_the_loop_the_state_is_only_read(leerie):
    """On the commit before this rule, 34 functions reached off the loop
    changed the run's state there."""
    flow = _flow(leerie)
    assert flow.violations() == []
    # The reading reaches what it is about: the judge's kept answers are
    # state, found through a local dict stored there and a closure.
    keep = [f for f in flow.g.defs if f.name == "keep"
            and flow.g.parent[f].name == "_keep"]
    assert len(keep) == 1 and flow.changes[keep[0]]


def test_every_state_method_that_changes_it_does_on_the_loop(leerie):
    """`load` is the one that replaces it, before anything runs."""
    flow = _flow(leerie)
    assert flow.changing >= {"save", "repos", "repo_entry", "repo_set",
                             "bump_workers", "add_telemetry", "load"}
    assert {m for m in flow.changing
            if not _owned(flow.methods[m])} == {"load"}


_C = "async def c(st):\n"


@pytest.mark.parametrize("src,bad", [
    # Changed directly; through an alias, an element, a helper, a lambda.
    ("def w(st):\n  st.data['a'] = 1\n" + _C + "  await _off_loop(w, st)\n",
     [2]),
    ("def w(st):\n  r = st.data.get('a') or {}\n  for x in r['l']:\n"
     "    x['k'] = 1\n" + _C + "  await _off_loop(w, st)\n", [4]),
    ("def a(st):\n  b(st)\ndef b(st):\n  st.data.pop('x')\n"
     + _C + "  await _off_loop(a, st)\n", [4]),
    ("def b(st):\n  del st.data['x']\n"
     + _C + "  await _off_loop(lambda: b(st))\n", [2]),
    # #1273: a fresh dict stored in the state, then grown by a closure.
    (_C + "  a = st.data.setdefault('a', {})\n  async def s():\n"
     "    m = {}\n    a['x'] = m\n    def keep(v):\n      m['k'] = v\n"
     "    await _off_loop(keep, 1)\n  await s()\n", [7]),
    # Stored there by another closure, or by a callee.
    (_C + "  rec = {}\n  def sv():\n    st.data['r'] = rec\n  def w():\n"
     "    rec['k'] = 1\n  sv()\n  await _off_loop(w)\n", [6]),
    ("def put(st, r):\n  st.data['r'] = r\ndef w(r):\n  r['k'] = 1\n"
     + _C + "  rec = {}\n  put(st, rec)\n  await _off_loop(w, rec)\n", [4]),
    # A chained assignment names it too.
    (_C + "  r = st.data['r'] = {}\n  def w():\n    r['k'] = 1\n"
     "  await _off_loop(w)\n", [4]),
    # A walk of a live view; of a copy, none.
    ("def w(st):\n  return [k for k, v in st.data['a'].items()]\n"
     + _C + "  await _off_loop(w, st)\n", [2]),
    ("def w(st):\n  return [k for k, v in list(st.data['a'].items())]\n"
     + _C + "  await _off_loop(w, st)\n", []),
    # A copy is the thread's own, whatever it holds; what it holds is not.
    ("def w(st):\n  r = dict(st.data['a'])\n  r['k'] = 1\n  out = {}\n"
     "  out.setdefault('a', []).append(st.data['b'])\n  r['l']['m'] = 1\n"
     + _C + "  await _off_loop(w, st)\n", [6]),
    ("def w(st):\n  r = copy.deepcopy(st.data['a'])\n  r['l']['m'] = 1\n"
     + _C + "  await _off_loop(w, st)\n", []),
    # Its own until the step that stores it.
    ("def w(st):\n  out = []\n  out.append(1)\n  @_on_loop\n  def put():\n"
     "    st.data['o'] = out\n  put()\n"
     + _C + "  await _off_loop(w, st)\n", []),
    ("def w(st):\n  out = []\n  @_on_loop\n  def put():\n"
     "    st.data['o'] = out\n  put()\n  out.append(1)\n"
     + _C + "  await _off_loop(w, st)\n", [7]),
    # A helper's result is its argument, not another caller's.
    ("def same(n):\n  return n\ndef w(st):\n  same(st.data['a'])\n"
     "  n = same({})\n  n['k'] = 1\n" + _C + "  await _off_loop(w, st)\n",
     []),
    # A `State` method that changes it wherever it is called, and one that
    # goes back to the loop.
    ("class State:\n  def m(self):\n    self.data['a'] = 1\n"
     "  @_on_loop\n  def o(self):\n    self.data['a'] = 1\n"
     "def w(st):\n  st.m()\n  st.o()\n" + _C
     + "  await _off_loop(w, st)\n", [8]),
    # A callable its caller gives: by position, by keyword, in a lambda,
    # through a second function's parameter, from a closure of the first.
    ("async def loop(check):\n  await _off_loop(check, 1)\n" + _C
     + "  def w(r):\n    st.data['a'] = r\n  await loop(w)\n", [5]),
    ("async def loop(*, check=None):\n  await _off_loop(lambda: check(1))\n"
     + _C + "  def w(r):\n    st.data['a'] = r\n"
     "  await loop(check=lambda r: w(r))\n", [5]),
    ("async def low(n, fn):\n  async def turn():\n"
     "    await _off_loop(fn)\n  await turn()\n"
     "async def loop(check):\n  await low(1, check)\n" + _C
     + "  def w():\n    st.data['a'] = 1\n  await loop(w)\n", [9]),
    # Given to one that runs it on the loop.
    ("async def loop(check, other):\n  check()\n  await _off_loop(other)\n"
     + _C + "  def w():\n    st.data['a'] = 1\n  def r():\n    pass\n"
     "  await loop(w, r)\n", []),
    # On the loop; handed back to it; and a thread with no loop.
    ("def w(st):\n  st.data['a'] = 1\n" + _C + "  w(st)\n", []),
    ("@_on_loop\ndef p(st):\n  st.data['a'] = 1\ndef w(st):\n  p(st)\n"
     + _C + "  await _off_loop(w, st)\n", []),
    ("@_on_loop\ndef p(st):\n  st.data['a'] = 1\ndef w(st):\n  p(st)\n"
     + _C + "  threading.Thread(target=w, args=(st,)).start()\n", [2]),
])
def test_the_reading_names_each_change_off_the_loop(src, bad):
    assert [int(v.split(":")[0])
            for v in _StateFlow(src).violations()] == bad


# ---- the way back --------------------------------------------------------

def test_a_change_runs_on_the_loop_while_the_thread_waits(leerie):
    """Its arguments, result and context are the thread's; its thread, the
    loop's."""
    var: contextvars.ContextVar[str] = contextvars.ContextVar("v", default="")

    @leerie._on_loop
    def change(a: int, *, b: int) -> tuple:
        return a + b, var.get(), threading.current_thread()

    def work() -> tuple:
        var.set("the thread's")
        return *change(1, b=2), threading.current_thread()

    async def main() -> tuple:
        return await leerie._off_loop(work)
    total, seen, ran_on, worked_on = asyncio.run(main())
    assert (total, seen) == (3, "the thread's")
    assert ran_on is threading.current_thread() is not worked_on
    # With no work off a loop, it is the plain call.
    assert change(1, b=1)[0] == 2


@pytest.mark.parametrize("error", [ValueError("v"), SystemExit(3)])
def test_what_a_change_raises_is_its_callers(leerie, error):
    """`die()`'s `SystemExit` and a full disk's `DiskLowSpace` reach the
    coroutine through the thread, and leave the loop running."""
    @leerie._on_loop
    def change() -> None:
        raise error

    async def main() -> str:
        with pytest.raises(type(error)) as got:
            await leerie._off_loop(lambda: change())
        assert got.value is error
        await asyncio.sleep(0)
        return "running"
    assert asyncio.run(main()) == "running"


def test_a_coroutine_a_thread_runs_hands_back_to_the_runs_loop(leerie):
    """`_command_facts_sync` runs a loop of its own in the thread: what
    changes the state there, or off that loop again, is still the run's."""
    @leerie._on_loop
    def change() -> threading.Thread:
        return threading.current_thread()

    async def nested() -> tuple:
        return change(), await leerie._off_loop(lambda: change())

    async def main() -> tuple:
        return await leerie._off_loop(lambda: asyncio.run(nested()))
    assert asyncio.run(main()) == (threading.current_thread(),) * 2


def test_a_cancelled_caller_still_lands_its_threads_change(leerie):
    started, go = threading.Event(), threading.Event()
    state: dict = {}

    @leerie._on_loop
    def change() -> None:
        state["k"] = threading.current_thread()

    def work() -> None:
        started.set()
        assert go.wait(HANG_SEC)
        change()

    async def main() -> None:
        task = asyncio.ensure_future(leerie._off_loop(work))
        assert await leerie._off_loop(started.wait, 10)
        task.cancel()
        await asyncio.sleep(0)
        go.set()
        with pytest.raises(asyncio.CancelledError):
            await task
    asyncio.run(main())
    assert state == {"k": threading.current_thread()}


# ---- the run path --------------------------------------------------------

def test_a_save_never_meets_a_half_kept_answer(leerie, tmp_path,
                                               monkeypatch):
    """#1273 on the real read: a save is stopped in the middle of a judge
    sample's kept answers, and a thread about to keep the next one is let
    go. Kept in the thread, the save died with "dictionary changed size
    during iteration"; kept on the loop, it ends first and every answer is
    kept, in memory and on disk."""
    from tests import test_delivery_entry_answers_carried as judged
    tree, base = judged._tree(tmp_path)
    st = judged._state(leerie, tmp_path, base, [judged.ITEM])
    monkeypatch.setattr(leerie, "claude_p", judged.Judge(tree))
    # 3.14 encodes an indented document in one C call no thread interrupts;
    # every earlier version, the image's included, encodes it in Python.
    monkeypatch.setattr(json.encoder, "c_make_encoder", None)
    loop_thread = threading.current_thread()
    first: list[int] = []               # the thread that came first leads
    held: list[threading.Event] = []    # a thread each, about to keep
    stopped: list[str] = []
    entry_keys: set[str] = set()

    real_key, real_basis = leerie._delivery_entry_key, \
        leerie._delivery_entry_basis
    encode = json.encoder.encode_basestring_ascii

    def key(e):
        k = real_key(e)
        entry_keys.add(k)
        return k

    def one_is_kept() -> bool:
        # Before that no save has a kept answer to be stopped at.
        answers = st.data.get("delivery_entry_answers", {})
        return any(kept for rec in list(answers.values())
                   for kept in list(rec["samples"].values()))

    def basis(*a, **k):
        got = real_basis(*a, **k)
        if threading.current_thread() is loop_thread or len(stopped) >= 3:
            return got
        # The first thread goes free until an answer is kept: what it keeps
        # is what a save is stopped at. Any other is held from the start,
        # since all of them may come here before the first has kept any.
        first.append(threading.get_ident())
        if first[0] != threading.get_ident() or one_is_kept():
            mid_save = threading.Event()
            held.append(mid_save)
            assert mid_save.wait(HANG_SEC), "no save met a kept answer"
        return got

    def encoded(s):
        if (s in entry_keys and held
                and threading.current_thread() is loop_thread):
            stopped.append(s)
            while held:
                held.pop().set()
            time.sleep(0.3)     # the thread's chance to keep its answer
        return encode(s)
    monkeypatch.setattr(leerie, "_delivery_entry_key", key)
    monkeypatch.setattr(leerie, "_delivery_entry_basis", basis)
    monkeypatch.setattr(json.encoder, "encode_basestring_ascii", encoded)

    async def main():
        done = asyncio.Event()

        async def sibling() -> None:
            # What each admitted call of a sibling pack does.
            while not done.is_set():
                st.save()
                await asyncio.sleep(0.001)
        t = asyncio.ensure_future(sibling())
        try:
            return await leerie._delivery_judge_unmet(
                "t", st.data["required_items"], tree, st,
                dict(leerie.DEFAULT_CAPS), judged.MODELS, judged.EFFORTS,
                "pre")
        finally:
            done.set()
            await t
    assert asyncio.run(main()) == ([], 1, None)
    assert stopped, "no save was stopped in the middle of the kept answers"
    kept = st.data["delivery_entry_answers"]["0"]["samples"]["0"]
    assert len(kept) == judged.N
    assert json.loads(st.path.read_text())["delivery_entry_answers"] == \
        st.data["delivery_entry_answers"]


def test_a_walk_off_the_loop_survives_the_loops_change(leerie, monkeypatch):
    """The other direction, on the real `_ratchet_watch`: the loop adds an
    item to the watched set while a thread reads it."""
    sample = {"case_id": "c"}
    st = types.SimpleNamespace(data={"delivery_ratchet": {"watch": {
        str(i): [{"sample": sample, "sha": "s"}] for i in range(3)}}})
    watch = st.data["delivery_ratchet"]["watch"]

    async def main() -> dict:
        loop = asyncio.get_running_loop()

        def probe(_row) -> dict:
            grown = threading.Event()

            def grow() -> None:
                watch[str(len(watch))] = []
                grown.set()
            loop.call_soon_threadsafe(grow)
            assert grown.wait(HANG_SEC)
            return sample
        monkeypatch.setattr(leerie, "_redrive_flip_probe", probe)
        return await leerie._off_loop(leerie._ratchet_watch, st)
    assert sorted(asyncio.run(main())) == [0, 1, 2]
    assert len(watch) == 6


def test_a_plans_repair_in_a_check_is_made_on_the_loop(leerie, tmp_path,
                                                       monkeypatch):
    """The real adherence gate: its check runs off the loop, given to
    `_run_checked_loop` as a parameter, and repairs a plan the state holds."""
    from tests import test_phase_adherence_gate as gate
    appended: list[tuple[list, threading.Thread]] = []

    class Subtasks(list):
        def append(self, s):
            appended.append((s["runs_commands"], threading.current_thread()))
            super().append(s)
    st = gate._minimal_state(leerie, tmp_path)
    plan = gate._plan("bug-fixing", gate._subtask("bugfix-001"))
    plan["subtasks"] = Subtasks(plan["subtasks"])
    st.data.update(prescribed_procedure=gate._prescribed(["make check"]),
                   plans_held=[plan])
    checked_on: list[threading.Thread] = []
    real = leerie.check_prescribed_command_coverage

    def coverage(*a):
        checked_on.append(threading.current_thread())
        return real(*a)

    async def judge(**_k):
        return {"user_prescribed_a_procedure": True,
                "instruction_adherence": 9, "violations": [],
                "rationale": "follows it"}
    monkeypatch.setattr(leerie, "check_prescribed_command_coverage", coverage)
    monkeypatch.setattr(leerie, "claude_p", judge)
    plans = asyncio.run(leerie.phase_adherence_gate(
        [plan], "t", st, gate._caps(leerie), gate.MODELS, gate.EFFORTS))
    assert appended == [(["make check"], threading.current_thread())]
    assert [s["runs_commands"] for s in plans[0]["subtasks"]] == [
        [], ["make check"]]
    # The repair read its floor on the loop, then the check read it in a thread.
    assert checked_on[0] is threading.current_thread() is not checked_on[1]
