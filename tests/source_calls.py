"""Where source calls a function — read off its code, never its spelling.

A coroutine calls blocking work only through `_off_loop(f, *args)`
(CLAUDE.md *Nothing waits on the event loop's thread*), so moving a call off
the loop changes its spelling, not what it calls: `f(st, x)` and
`await _off_loop(f, st, x)` are one call of `f` with `(st, x)` here. A test
that finds a call by its text — `src.index("f(st, x)")`, a regex, a count of
the name — goes red on that move and guards nothing (#1241, #1267). A test that
pins a call site reads it through these helpers, which
`tests/test_calls_are_found_by_what_they_call.py` holds every test to:

- `call_sites`, `first_call`, `is_call_of`, `callers`, `assigned_to`,
  `raises`, `has_code` and `if_testing` read source that parses, off its AST;
- `call_offsets`, `call_at` read any slice of source and answer in offsets
  of its text, for a test of where a call sits among other text.
"""
from __future__ import annotations

import ast
import copy
import inspect
import re
import textwrap
from dataclasses import dataclass, field
from functools import lru_cache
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
    value as an expression. `node` is the call expression, a dispatcher's
    included, `stmt` the statement it is in, `prev`
    and `next` the statements before and after it in the same block (None
    at its ends)."""
    at: tuple[int, int]
    args: tuple[str, ...] = field(compare=False)
    kwargs: tuple[tuple[str, str], ...] = field(compare=False)
    keywords: tuple[ast.keyword, ...] = field(compare=False, repr=False)
    node: ast.Call = field(compare=False, repr=False)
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
            keywords=tuple(node.keywords), node=node,
            stmt=stmt, prev=prev, next=nxt))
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


# What opens a comment, a string (its prefix, its quote) or ends a run of
# code inside an f-string's replacement field.
_TOKEN = re.compile(
    r"#[^\n]*|(?<!\w)([A-Za-z]{0,2})('''|\"\"\"|'|\")|[()\[\]{}!:]")


@lru_cache(maxsize=32)
def code_only(text: str) -> str:
    """`text` with its comments and the text of its strings blanked, every
    offset and line kept. An f-string's replacement fields are code and
    stay: `f"{g(x)} run(s)"` calls `g` and nothing named `run`. Any slice of
    source that starts outside a string reads as it does in the whole."""
    out = list(text)

    def blank(start: int, end: int) -> None:
        for i in range(start, min(end, len(text))):
            if text[i] != "\n":
                out[i] = " "

    def code(i: int, in_field: bool) -> int:
        """Past the code from `i`: to the end, or to what ends the
        replacement field it is in (its `}`, `!r` or `:spec`)."""
        depth = 0
        while m := _TOKEN.search(text, i):
            i, token = m.end(), m[0]
            if token[0] == "#":
                blank(m.start(), i)
            elif m[2]:
                blank(m.start(), i)
                i = string(i, m[2], "f" in m[1].lower())
            elif token in "([{":
                depth += 1
            elif depth and token in ")]}":
                depth -= 1
            elif in_field and not depth and (
                    token in "}:" or token == "!" and text[i:i + 1] != "="):
                return m.start()
        return len(text)

    def string(i: int, quote: str, f: bool, in_spec: bool = False) -> int:
        """Past the string opened by `quote` whose text starts at `i`, or,
        `in_spec`, to the `}` that ends a format spec."""
        while i < len(text):
            if in_spec and text[i] == "}":
                return i
            if not in_spec and text.startswith(quote, i):
                blank(i, i + len(quote))
                return i + len(quote)
            if f and text[i] == "{" and (in_spec or text[i + 1:i + 2] != "{"):
                i = code(i + 1, True)
                if text[i:i + 1] == "!":
                    i += 2
                if text[i:i + 1] == ":":
                    i = string(i + 1, quote, True, in_spec=True)
                i += 1
                continue
            # A backslash keeps its next character from ending the string;
            # a doubled brace is one character of an f-string's text.
            width = 2 if text[i] == "\\" and not (
                f and text[i + 1:i + 2] in ("{", "}")) or (
                f and text[i:i + 2] == "{{") else 1
            blank(i, i + width)
            i += width
        return i

    code(0, False)
    return "".join(out)


def _matches(call: str, args: tuple[str, ...], kwargs: dict[str, str]
             ) -> bool:
    """Whether the call expression `call` passes `args` first and `kwargs`
    among its keywords, each as unparsed source."""
    node = ast.parse(f"({call})", mode="eval").body
    if isinstance(node, ast.Await):
        node = node.value
    given = {k.arg: ast.unparse(k.value) for k in node.keywords}
    return (tuple(ast.unparse(a) for a in _target(node)[1][:len(args)])
            == args
            and all(given.get(k) == v for k, v in kwargs.items()))


def call_offsets(text: str, name: str, *args: str, start: int = 0,
                 **kwargs: str) -> list[int]:
    """Where `text`, any slice of source, calls `name` (dotted to pin its
    receiver: `asyncio.run`) from `start` on: the
    offset each call expression starts at, its `await` included, in order
    (of a method whose receiver is more than dotted names, its own name).
    `args` and `kwargs` as `first_call`'s. A comment, a string's text, a `def`
    and a `class` are no call; a call the slice cuts short has no arguments to
    match."""
    code = code_only(text)
    name = re.escape(name)
    direct = rf"(?:\w+(?:\(\))?\.)*{name}(?=\s*\()"
    through = (rf"(?:{'|'.join(sorted(DISPATCHERS))})\(\s*(?:\w+\.)*"
               rf"{name}(?=\s*[,)])")
    out = []
    for m in re.finditer(
            rf"(?<!def )(?<!class )(?<![\w.])(?:await\s+)?"
            rf"(?:{through}|{direct})"
            rf"|(?<=\.){name}(?=\s*\()", code):
        if m.start() < start:
            continue
        if args or kwargs:
            depth, end = 0, code.index("(", m.start())
            while end < len(code):
                depth += (code[end] in "([{") - (code[end] in ")]}")
                end += 1
                if not depth:
                    break
            if depth or not _matches(text[m.start():end], args, kwargs):
                continue
        out.append(m.start())
    return out


def call_at(text: str, name: str, *args: str, start: int = 0,
            **kwargs: str) -> int:
    """`call_offsets`' first, failing with the call's name when there is
    none."""
    found = call_offsets(text, name, *args, start=start, **kwargs)
    assert found, (
        f"no call of {name}({', '.join(args)}"
        + "".join(f", {k}={v}" for k, v in kwargs.items()) + ")"
        + (f" from offset {start}" if start else ""))
    return found[0]


class _Bare(ast.NodeTransformer):
    """The code without how a call is reached: a dispatcher unwrapped, an
    `await` dropped."""

    def visit_Await(self, node: ast.Await) -> ast.AST:
        return self.visit(node.value)

    def visit_Call(self, node: ast.Call) -> ast.AST:
        self.generic_visit(node)
        if _name(node.func) in DISPATCHERS and node.args:
            return ast.Call(node.args[0], node.args[1:], node.keywords)
        return node


def _bare(node: ast.AST) -> str:
    return ast.dump(_Bare().visit(copy.deepcopy(node))).replace(
        "ctx=Store()", "ctx=Load()")


def has_code(where: Any, code: str) -> bool:
    """Whether `where` holds the statement or expression `code`, however it
    is laid out and however its calls are reached; a dict display matches
    one that holds its entries. For a test of more than one call: what a
    condition tests, what a key is given."""
    want, = ast.parse(code).body
    if isinstance(want, ast.Expr):
        want = want.value
    if isinstance(want, ast.Await):
        want = want.value
    tree = source_tree(where)
    if isinstance(want, ast.Dict):
        entries = {(_bare(k), _bare(v)) for k, v in zip(want.keys,
                                                        want.values)}
        return any(entries <= {(_bare(k), _bare(v))
                               for k, v in zip(n.keys, n.values) if k}
                   for n in ast.walk(tree) if isinstance(n, ast.Dict))
    return any(_bare(n) == _bare(want) for n in ast.walk(tree)
               if type(n) is type(want))


def raises(where: Any, name: str) -> bool:
    """Whether `where` raises what a call of `name` makes."""
    return any(isinstance(c.stmt, ast.Raise) and c.stmt.exc is c.node
               for c in call_sites(where, name))


def assigned_to(where: Any, name: str, *args: str) -> set[str]:
    """The targets, unparsed, that the result of a call of `name` with the
    leading arguments `args` is assigned to."""
    return {ast.unparse(t) for c in call_sites(where, name)
            if c.args[:len(args)] == args and isinstance(c.stmt, ast.Assign)
            and _bare(c.stmt.value) == _bare(c.node)
            for t in c.stmt.targets}


def if_testing(where: Any, code: str) -> ast.If:
    """The first `if` in `where` whose condition is the expression `code`;
    fails naming it when there is none."""
    want = _bare(ast.parse(code, mode="eval").body)
    for n in ast.walk(source_tree(where)):
        if isinstance(n, ast.If) and _bare(n.test) == want:
            return n
    raise AssertionError(f"no `if {code}:`")
