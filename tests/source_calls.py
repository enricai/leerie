"""Where source calls a function — read off its AST, never its text.

A coroutine calls blocking work only through `_off_loop(f, *args)`
(CLAUDE.md *Nothing waits on the event loop's thread*), so moving a call off
the loop changes its spelling, not what it calls: `f(st, x)` and
`await _off_loop(f, st, x)` are one call of `f` with `(st, x)` here. A test
that finds a call by its text — `src.index("f(st, x)")`, a regex, a count of
the name — goes red on that move and guards nothing (#1241). A test that
pins a call site reads it through these helpers.
"""
from __future__ import annotations

import ast
import inspect
import textwrap
from dataclasses import dataclass, field
from typing import Any

# The dispatchers a call is made through: the called function is their first
# argument, its own arguments follow.
DISPATCHERS = frozenset({"_off_loop"})


def _name(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def source_tree(where: Any) -> ast.AST:
    """`where`'s AST: an AST as it is, source text, or a function, class or
    module (its source, dedented)."""
    if isinstance(where, ast.AST):
        return where
    src = where if isinstance(where, str) else inspect.getsource(where)
    return ast.parse(textwrap.dedent(src))


@dataclass(frozen=True, order=True)
class Call:
    """One call of a function: `at` is its (line, column) in the source it
    was found in, `args`/`kwargs` the called function's own arguments,
    unparsed, and `keywords` their nodes, for a test that reads a keyword's
    value as an expression. `stmt` is the statement the call is in, `prev`
    and `next` the statements before and after it in the same block (None
    at its ends)."""
    at: tuple[int, int]
    args: tuple[str, ...] = field(compare=False)
    kwargs: tuple[tuple[str, str], ...] = field(compare=False)
    keywords: tuple[ast.keyword, ...] = field(compare=False, repr=False)
    stmt: ast.stmt | None = field(compare=False, repr=False)
    prev: ast.stmt | None = field(compare=False, repr=False)
    next: ast.stmt | None = field(compare=False, repr=False)


def _target(node: ast.Call) -> tuple[str | None, list[ast.expr]]:
    """The function `node` calls and that function's own positional
    arguments, a dispatcher's first argument unwrapped."""
    args, called = list(node.args), _name(node.func)
    if called in DISPATCHERS and args:
        return _name(args[0]), args[1:]
    return called, args


def _parents(tree: ast.AST) -> dict[ast.AST, ast.AST]:
    return {child: node for node in ast.walk(tree)
            for child in ast.iter_child_nodes(node)}


def _block_position(node: ast.AST, parents: dict
                    ) -> tuple[ast.stmt | None, ast.stmt | None,
                               ast.stmt | None]:
    """The statement holding `node`, and the ones before and after it in
    its block."""
    while node in parents and not isinstance(node, ast.stmt):
        node = parents[node]
    if not isinstance(node, ast.stmt):
        return None, None, None
    parent = parents.get(node)
    for attr in ("body", "orelse", "finalbody", "handlers"):
        block = getattr(parent, attr, None)
        if isinstance(block, list) and node in block:
            i = block.index(node)
            return (node, block[i - 1] if i else None,
                    block[i + 1] if i + 1 < len(block) else None)
    return node, None, None


def call_sites(where: Any, name: str) -> list[Call]:
    """Every call of `name` in `where`, in source order — a direct call and
    one made through a dispatcher (`_off_loop(name, ...)`) alike."""
    tree = source_tree(where)
    parents = _parents(tree)
    out: list[Call] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        called, args = _target(node)
        if called != name:
            continue
        stmt, prev, nxt = _block_position(node, parents)
        out.append(Call(
            at=(node.lineno, node.col_offset),
            args=tuple(ast.unparse(a) for a in args),
            kwargs=tuple((k.arg or "**", ast.unparse(k.value))
                         for k in node.keywords),
            keywords=tuple(node.keywords), stmt=stmt, prev=prev, next=nxt))
    return sorted(out)


def first_call(where: Any, name: str, *args: str, after: Call | None = None,
               **kwargs: str) -> Call:
    """The first call of `name` in `where` (after `after`, when given) whose
    leading arguments are `args` and whose keywords include `kwargs`, each
    as unparsed source; fails naming the call when there is none."""
    for c in call_sites(where, name):
        if after is not None and c.at <= after.at:
            continue
        if c.args[:len(args)] == args and all(
                (k, v) in c.kwargs for k, v in kwargs.items()):
            return c
    raise AssertionError(
        f"no call of {name}({', '.join(args)}"
        + "".join(f", {k}={v}" for k, v in kwargs.items()) + ")"
        + (f" after line {after.at[0]}" if after else ""))


def is_call_of(stmt: ast.stmt | None, name: str) -> bool:
    """Whether `stmt` is a statement that calls `name` (directly, through a
    dispatcher, awaited or assigned)."""
    return stmt is not None and bool(call_sites(stmt, name))


def callers(where: Any, name: str, *, outermost: bool = False) -> set[str]:
    """The functions whose bodies call `name`, by `call_sites`' rule: every
    enclosing function, or with `outermost` only the module-level one
    (`<module>` for a call outside any function)."""
    tree = source_tree(where)
    out: set[str] = set()

    def walk(node: ast.AST, owners: tuple[str, ...]) -> None:
        for child in ast.iter_child_nodes(node):
            own = owners
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                own = owners + (child.name,)
            if isinstance(child, ast.Call) and _target(child)[0] == name:
                if not own:
                    out.add("<module>")
                elif outermost:
                    out.add(own[0])
                else:
                    out.update(own)
            walk(child, own)

    walk(tree, ())
    return out
