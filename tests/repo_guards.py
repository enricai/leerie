"""Which tests are repo-wide guards — read off what a test reads.

A repo-wide guard asserts one rule over a whole surface of this repository, so
any change can break it while no file named after the change notices. Whether a
test is one is a fact about its code, so it is read there: conftest puts every
test `is_repo_guard` finds in the `repo_guard` selection, and nothing has to be
remembered where the test is written (#617, #1237, #1257 and #1288 were each a
guard that a hand-kept list or marker had left out, red on main unseen).

A test is a guard when its code, with the fixtures and helpers it reaches:

- reads leerie.py's source, whole or one function's, or every name of its
  module, or reads DESIGN.md or IMPLEMENTATION.md — a single file that every
  change edits;
- scans the whole text of another file of the repository: its lines, every
  match of a pattern, its parse, the absence of a string. A test that cuts a
  block out of a script to run it tests that block;
- lists a directory of the repository;
- reads leerie's SCHEMAS other than one schema by its key.

No test is run: names are followed through assignments, calls, fixtures,
functions, objects and `tests.*` imports, carrying the paths, strings, file
texts, functions and objects an expression may hold. What the reading does not
follow holds nothing, so a tree a test builds under `tmp_path` is never a
surface. Nor is what it does not follow on purpose: a file another program
reads (`grep -rn` in a subprocess), a path relative to the working directory,
and a directory copied for the test to run the copy. A new way to reach a
surface is added here, with its shape in
tests/test_repo_guards_are_derived.py.
"""
from __future__ import annotations

import ast
import inspect
import os
import warnings
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from enum import Enum
from functools import lru_cache
from itertools import product
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
TESTS = REPO / "tests"
FIXTURES = TESTS / "fixtures"
CONFTEST = TESTS / "conftest.py"
LEERIE_PY = REPO / "orchestrator" / "leerie.py"
# Read in any way: one file that every change edits.
WHOLE_FILES = frozenset({LEERIE_PY, REPO / "docs" / "DESIGN.md",
                         REPO / "docs" / "IMPLEMENTATION.md"})

_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
_ASSIGNS = (ast.Assign, ast.AnnAssign, ast.AugAssign, ast.NamedExpr)
_LOOPS = (ast.For, ast.AsyncFor, ast.comprehension)
# What pytest runs before a test without a fixture's name.
_SETUPS = ("setup_module", "setUpModule", "setup_function", "setup_class",
           "setUpClass", "setup_method", "setUp")
_READS = frozenset({"read_text", "read_bytes", "open"})
_SOURCES = frozenset({"getsource", "getsourcelines"})
_SOURCE_PATHS = frozenset({"getsourcefile", "getfile"})
_SCANS = frozenset({"finditer", "findall", "count", "splitlines", "parse",
                    "compile", "StringIO", "BytesIO"})
_CUTS = frozenset({"search", "match", "fullmatch", "find"})
_NAMES = frozenset({"vars", "dir", "getmembers"})
_LISTS = frozenset({"glob", "rglob", "iterdir", "walk", "listdir", "scandir"})
_GIT_LISTS = frozenset({"ls-files", "ls-tree", "grep"})


class _Leerie(Enum):
    """The orchestrator's module, or anything of it."""
    MODULE = 1
    MEMBER = 2


@dataclass(frozen=True)
class _Text:
    """The whole text of a file of the repository."""
    path: Path


@dataclass(frozen=True)
class _Object:
    """A class of the tests, or the object made of it with `given`."""
    module: _Module
    cls: ast.ClassDef
    given: frozenset[tuple[str, _Values]] = frozenset()


@dataclass(frozen=True)
class _Function:
    """A function of the tests: the object it is a method of, the reading of
    the function it is defined in, and what `partial` gave it."""
    module: _Module
    node: ast.AST
    obj: _Object | None = None
    within: object = None
    args: tuple[_Values, ...] = ()
    kwargs: frozenset[tuple[str, _Values]] = frozenset()


# What an expression may hold: paths, strings, whole texts, objects. A path or
# string whose name is computed holds `*` there.
_Values = frozenset
_NOTHING: _Values = frozenset()
_MODULE: _Values = frozenset({_Leerie.MODULE})
_MEMBER: _Values = frozenset({_Leerie.MEMBER})


def _paths(values: _Values) -> list[Path]:
    return [v for v in values if isinstance(v, Path)]


def _functions(values: _Values) -> list[_Function]:
    return [v for v in values if isinstance(v, _Function)]


@lru_cache(maxsize=None)
def _depth(value: object) -> int:
    """How deep objects and functions are held in one another in `value`."""
    if isinstance(value, _Object):
        held = [v for _name, v in value.given]
    elif isinstance(value, _Function):
        held = [*value.args, *(v for _name, v in value.kwargs),
                *(v for _name, v in (value.within or (None, ()))[1])]
    else:
        return 0
    return 1 + max((_depth(v) for h in held for v in h), default=0)


def _shallow(values: _Values, depth: int) -> _Values:
    """`values` without what is held deeper than `depth`, so what is made of
    itself in a loop comes to an end."""
    return frozenset(v for v in values if _depth(v) <= depth)


def _pattern(path: Path) -> bool:
    return any(c in str(path) for c in "*?[")


@lru_cache(maxsize=None)
def _under(base: Path, rest: str) -> Path | None:
    """`base` with `rest` written after it. Only what is there is built on, so
    a name assigned from itself in a loop comes to an end."""
    if _pattern(base):
        return base
    return Path(os.path.normpath(f"{base}{rest}")) if (
        os.path.exists(base)) else None


def _joined(bases: _Values, names: _Values) -> _Values:
    return frozenset(p for b in _paths(bases) for n in names
                     if isinstance(n, str)
                     and (p := _under(b, f"/{n}")) is not None)


def _written(parts: list[_Values]) -> _Values:
    """The paths a string made of `parts` names, the first holding a path."""
    rests = {"".join(r) for r in product(*(
        {v for v in part if isinstance(v, str)} or {"*"}
        for part in parts[1:]))} if _paths(parts[0]) else set()
    return frozenset(p for b in _paths(parts[0]) for r in rests
                     if (p := _under(b, r)) is not None)


def _listed(path: Path) -> Path:
    """The directory listing `path` lists: a pattern's, the one it is in."""
    while _pattern(path):
        path = path.parent
    return path


@lru_cache(maxsize=None)
def _in_repo(path: Path) -> bool:
    return (path == REPO or REPO in path.parents) and (
        path != FIXTURES and FIXTURES not in path.parents)


def _targets(node: ast.AST) -> list[ast.expr]:
    return node.targets if isinstance(node, ast.Assign) else [node.target]


def _dotted(e: ast.AST) -> str | None:
    """`x` or `x.attr` as the name its value is kept under."""
    if isinstance(e, ast.Attribute) and isinstance(e.value, ast.Name):
        return f"{e.value.id}.{e.attr}"
    return e.id if isinstance(e, ast.Name) else None


def _bound(target: ast.expr) -> Iterator[str]:
    """The names `target` binds."""
    for n in ast.walk(target):
        if isinstance(getattr(n, "ctx", None), ast.Store) and _dotted(n):
            yield _dotted(n)


def _binds(node: ast.AST) -> Iterator[tuple[list[str], ast.expr]]:
    """The names `node` itself binds, each time with what they then hold."""
    if isinstance(node, _ASSIGNS) and node.value is not None:
        yield [x for t in _targets(node) for x in _bound(t)], node.value
    elif isinstance(node, _LOOPS):
        yield list(_bound(node.target)), node.iter
    elif isinstance(node, ast.withitem) and node.optional_vars:
        yield list(_bound(node.optional_vars)), node.context_expr


def _puts(node: ast.AST) -> Iterator[tuple[str, ast.expr]]:
    """What the statement `node` puts into an object a name already holds:
    `x[k] = v`, `x.append(v)`."""
    if isinstance(node, _ASSIGNS) and node.value is not None:
        for t in _targets(node):
            if isinstance(t, ast.Subscript) and _dotted(t.value):
                yield _dotted(t.value), node.value
    elif (isinstance(node, ast.Expr) and isinstance(node.value, ast.Call)
          and isinstance(node.value.func, ast.Attribute)
          and _dotted(node.value.func.value)):
        for arg in node.value.args:
            yield _dotted(node.value.func.value), arg


def _bound_within(e: ast.expr) -> list[tuple[list[str], ast.expr]]:
    """What the comprehensions and `:=` of an expression bind."""
    return [b for n in ast.walk(e)
            if isinstance(n, (ast.comprehension, ast.NamedExpr))
            for b in _binds(n)]


def _statements(node: ast.AST) -> Iterator[ast.AST]:
    """What `node` holds down to its expressions, which are not entered."""
    for child in ast.iter_child_nodes(node):
        if not isinstance(child, ast.expr):
            yield child
            yield from _statements(child)


class _Module:
    """One file of tests/: what its names are bound to."""

    def __init__(self, path: Path) -> None:
        self.path = path
        with warnings.catch_warnings():
            # Other files' SyntaxWarnings are not this reading's.
            warnings.simplefilter("ignore")
            tree = ast.parse(path.read_bytes())
        # A function or class, an expression and the statement it stands in,
        # or the function that declares the name `global`.
        self.defs = _definitions(tree.body)
        self.imports: dict[str, tuple[Path, str | None]] = {}
        self.leerie: set[str] = set()
        self.functions: dict[int, ast.AST] = {}
        self.classes: dict[str, ast.ClassDef] = {}
        self._index(tree, "", None)
        for node in _statements(tree):
            if isinstance(node, ast.Import):
                self.leerie |= {a.asname or a.name for a in node.names
                                if a.name == "leerie" or a.asname
                                and a.name == "orchestrator.leerie"}
                self.imports |= {
                    a.asname: (at, None) for a in node.names
                    if a.asname and a.name.startswith("tests.")
                    and (at := REPO.joinpath(
                        *a.name.split(".")).with_suffix(".py")).is_file()}
            elif isinstance(node, ast.ImportFrom):
                self._import(node)
        # This reading is no test's code, and costs more to read than theirs.
        self.imports = {name: at for name, at in self.imports.items()
                        if at[0] != Path(__file__).resolve()}

    def _import(self, node: ast.ImportFrom) -> None:
        package = (node.module or "").split(".")
        if package == ["orchestrator"]:
            self.leerie |= {a.asname or a.name for a in node.names
                            if a.name == "leerie"}
        if package[0] != "tests":
            return
        at = REPO.joinpath(*package)
        for a in node.names:
            if at.with_suffix(".py").is_file():
                self.imports[a.asname or a.name] = (at.with_suffix(".py"),
                                                    a.name)
            elif (at / f"{a.name}.py").is_file():
                self.imports[a.asname or a.name] = (at / f"{a.name}.py", None)

    def _index(self, within: ast.AST, prefix: str,
               function: ast.AST | None) -> None:
        """Each function by the line its code object starts at, its first
        decorator's, and each class by its qualified name: one defined in a
        function is too, as a test may be made by a function."""
        for node in ast.iter_child_nodes(within):
            if isinstance(node, ast.expr):
                continue
            inner, owner = prefix, function
            if isinstance(node, _FUNCTIONS):
                first = min([node.lineno,
                             *(d.lineno for d in node.decorator_list)])
                self.functions[first] = node
                inner, owner = f"{prefix}{node.name}.<locals>.", node
            elif isinstance(node, ast.ClassDef):
                self.classes[prefix + node.name] = node
                inner = f"{prefix}{node.name}."
            elif isinstance(node, ast.Global):
                for name in node.names:
                    self.defs.setdefault(name, []).append(
                        _Global(function))
            self._index(node, inner, owner)


@dataclass(frozen=True)
class _Global:
    """A name its module's `function` assigns."""
    function: ast.AST


def _decorated(node: ast.AST, name: str) -> list[ast.expr]:
    """What the decorators of `node` are given as `name`."""
    return [k.value for d in node.decorator_list if isinstance(d, ast.Call)
            for k in d.keywords if k.arg == name]


def _fixture_names(node: ast.AST) -> list[str]:
    """The names `@pytest.fixture(name=...)` gives `node`."""
    return [v.value for v in _decorated(node, "name")
            if isinstance(v, ast.Constant) and isinstance(v.value, str)]


_Definition = ast.AST | tuple[ast.expr, ast.AST] | _Global


def _definitions(body: Iterable[ast.AST]) -> dict[str, list[_Definition]]:
    """What the statements of a module's or a class's `body` bind."""
    defs: dict[str, list[_Definition]] = {}
    todo = list(body)
    for node in todo:
        if isinstance(node, _FUNCTIONS + (ast.ClassDef,)):
            for name in (node.name, *_fixture_names(node)):
                defs.setdefault(name, []).append(node)
            continue
        for names, value in _binds(node):
            for name in names:
                defs.setdefault(name, []).append((value, node))
        for name, value in _puts(node):
            if name in defs:
                defs[name].append((value, node))
        todo += [c for c in ast.iter_child_nodes(node)
                 if not isinstance(c, ast.expr)]
    return defs


_module = lru_cache(maxsize=None)(_Module)


@lru_cache(maxsize=None)
def _members(cls: ast.ClassDef) -> dict[str, list[_Definition]]:
    return _definitions(cls.body)


@lru_cache(maxsize=None)
def _constant(name: str) -> _Values:
    """The path leerie's `name` holds. The module is imported, not read:
    parsing leerie.py takes longer than reading every test that names one."""
    from orchestrator import leerie
    value = getattr(leerie, name, None)
    return frozenset({value}) if isinstance(value, Path) else _NOTHING


def _defined(module: _Module, name: str
             ) -> tuple[_Module, list[_Definition]]:
    """What `name` is bound to in `module`, followed through `tests.*`
    imports, and the module that binds it."""
    while name not in module.defs and name in module.imports:
        path, imported = module.imports[name]
        if imported is None:
            return module, []
        module, name = _module(path), imported
    return module, module.defs.get(name, [])


def _lineage(module: _Module, cls: ast.ClassDef
             ) -> list[tuple[_Module, ast.ClassDef]]:
    """`cls` and the classes of the tests it is made from."""
    found = [(module, cls)]
    for at, c in found:
        for base in c.bases:
            if isinstance(base, ast.Name):
                owner, defs = _defined(at, base.id)
            elif (isinstance(base, ast.Attribute)
                  and isinstance(base.value, ast.Name)
                  and at.imports.get(base.value.id, (None, ""))[1] is None):
                owner, defs = _defined(
                    _module(at.imports[base.value.id][0]), base.attr)
            else:
                continue
            found += [(owner, d) for d in defs if isinstance(d, ast.ClassDef)
                      and (owner, d) not in found]
    return found


def _receiver(function: ast.AST) -> str | None:
    """The name a method of a class gives the object it is called on."""
    args = function.args.posonlyargs + function.args.args
    static = any(isinstance(d, ast.Name) and d.id == "staticmethod"
                 for d in function.decorator_list)
    return args[0].arg if args and not static else None


def _named(function: ast.AST) -> list[str]:
    """The names of every parameter of `function`."""
    a = function.args
    return [x.arg for x in (*a.posonlyargs, *a.args, *a.kwonlyargs, a.vararg,
                            a.kwarg) if x]


@dataclass
class _Code:
    """What evaluating a function takes, read off its AST once."""
    binds: list[tuple[list[str], ast.expr]] = field(default_factory=list)
    returns: list[ast.expr] = field(default_factory=list)
    nested: dict[str, ast.AST] = field(default_factory=dict)
    # Every outermost expression and the node it stands in.
    exprs: list[tuple[ast.expr, ast.AST]] = field(default_factory=list)


@lru_cache(maxsize=None)
def _conftests(path: Path) -> list[Path]:
    """The conftest files whose fixtures a test of `path` is given, nearest
    first: its directory's up to tests/'s."""
    return [c for d in path.parents if TESTS in d.parents
            if (c := d / "conftest.py").is_file()] + [CONFTEST]


@lru_cache(maxsize=None)
def _code(function: ast.AST) -> _Code:
    code, puts = _Code(), []
    for node in (function, *_statements(function)):
        code.binds += _binds(node)
        puts += _puts(node)
        if isinstance(node, _FUNCTIONS) and node is not function:
            code.nested[node.name] = node
        elif isinstance(node, ast.Return) and node.value:
            code.returns.append(node.value)
        for child in ast.iter_child_nodes(node):
            if not isinstance(child, ast.expr):
                continue
            code.exprs.append((child, node))
            code.binds += _bound_within(child)
            code.returns += [n.value for n in ast.walk(child)
                             if isinstance(n, (ast.Yield, ast.YieldFrom))
                             and n.value]
    own = set(_named(function)).union(*(names for names, _ in code.binds))
    code.binds += [([name], value) for name, value in puts
                   if name in own or name.split(".")[0] in own]
    return code


@dataclass
class _Scope:
    """Where an expression is read: its module, the class whose body it
    stands in, its locals."""
    module: _Module
    body: _Object | None = None
    values: dict[str, _Values] = field(default_factory=dict)


class _Reading:
    """Every function is read once per set of argument values, for all
    tests: what it reads itself (`surfaces`) and what it goes on to read
    (`reaches`) are kept, so a helper shared by many tests is read once."""

    def __init__(self) -> None:
        self.memo: dict[object, _Values] = {}
        self.surfaces: dict[object, set[str]] = {}
        self.reaches: dict[object, set[object]] = {}
        self.stack: list[object] = []
        # What the names each call binds hold, `self.x` among them.
        self.locals: dict[object, dict[str, _Values]] = {}

    # --- what is read, and by whom ---

    def _enter(self, key: object) -> bool:
        """Whether `key` is still to be read; its caller reaches it."""
        if self.stack:
            self.reaches[self.stack[-1]].add(key)
        if key in self.memo:
            return False
        self.memo[key] = _NOTHING
        self.surfaces[key], self.reaches[key] = set(), set()
        self.stack.append(key)
        return True

    def _leave(self, key: object, values: _Values) -> _Values:
        self.stack.pop()
        self.memo[key] = values
        return values

    def _surface(self, what: object) -> None:
        self.surfaces[self.stack[-1]].add(
            str(what.relative_to(REPO)) if isinstance(what, Path)
            else str(what))

    def test(self, module: _Module, node: ast.AST, obj: _Object | None,
             fixtures: Iterable[str]) -> set[str]:
        """The surfaces the test `node`, of the class `obj` or of none,
        reads."""
        key = ("test", node, obj)
        if self._enter(key):
            given = {f: self._fixture(module, obj, f) for f in fixtures}
            marks = [(_Scope(module, obj), d) for d in node.decorator_list]
            marks += self._pytestmark(_Scope(module), module.defs)
            for at, cls in _lineage(obj.module, obj.cls) if obj else []:
                marks += [(_Scope(at), d) for d in cls.decorator_list]
                marks += self._pytestmark(_Scope(at, obj), _members(cls))
            for scope, mark in marks:
                given |= self._parameters(scope, mark)
            for name in _SETUPS:
                self._name(_Scope(module), name)
                if obj:
                    self._member(obj, name)
            if obj and _receiver(node):
                given[_receiver(node)] = frozenset({obj})
            self._call(_Scope(module), node, given, obj)
            self._leave(key, _NOTHING)
        seen, todo, found = {key}, [key], set()
        while todo:
            at = todo.pop()
            found |= self.surfaces[at]
            todo += self.reaches[at] - seen
            seen |= self.reaches[at]
        return found

    # --- names ---

    @staticmethod
    def _pytestmark(scope: _Scope, defs: dict[str, list[_Definition]]
                    ) -> list[tuple[_Scope, ast.expr]]:
        """The marks a module's or a class's `pytestmark` puts on a test."""
        return [(scope, mark) for value, _node in defs.get("pytestmark", [])
                for mark in getattr(value, "elts", [value])]

    def _fixture(self, module: _Module, obj: _Object | None, name: str
                 ) -> _Values:
        for own, defs in (
                *((None, _members(cls).get(name, []))
                  for _at, cls in (_lineage(obj.module, obj.cls)
                                   if obj else [])),
                _defined(module, name),
                *(_defined(_module(c), name)
                  for c in _conftests(module.path))):
            found = [d for d in defs if isinstance(d, _FUNCTIONS)]
            if found:
                if own is None:
                    return self._member(obj, name)
                return self._call(_Scope(own), found[-1], self._injected(
                    own, None, found[-1], name))
        return _NOTHING

    def _injected(self, module: _Module, obj: _Object | None, f: ast.AST,
                  name: str) -> dict[str, _Values]:
        """What pytest gives the fixture `f`, asked for as `name`: the
        fixtures it names, and each of its `params` as `request.param`."""
        scope = _Scope(module, obj)
        return {a.arg: self._fixture(module, obj, a.arg) for a in f.args.args
                if a.arg not in (name, _receiver(f) if obj else None,
                                 "request")} | {
            "request.param": self._value(scope, params)
            for params in _decorated(f, "params")}

    def _parameters(self, scope: _Scope, mark: ast.expr
                    ) -> dict[str, _Values]:
        """The arguments `@pytest.mark.parametrize` gives, each any of the
        values it lists."""
        self._value(scope, mark)
        if not (isinstance(mark, ast.Call) and len(mark.args) > 1
                and isinstance(mark.func, ast.Attribute)
                and mark.func.attr == "parametrize"):
            return {}
        values = self._value(scope, mark.args[1])
        return {name.strip(): values for c in ast.walk(mark.args[0])
                if isinstance(c, ast.Constant) and isinstance(c.value, str)
                for name in c.value.split(",")}

    def _name(self, scope: _Scope, name: str) -> _Values:
        if name in scope.values:
            return scope.values[name]
        if name == "__file__":
            return frozenset({scope.module.path})
        if scope.body and any(
                name in _members(cls) for _at, cls in _lineage(
                    scope.body.module, scope.body.cls)):
            return self._member(scope.body, name)
        if name in scope.module.leerie:
            return _MODULE
        module, defs = _defined(scope.module, name)
        key = (module.path, name)
        if not defs or not self._enter(key):
            return self.memo.get(key, _NOTHING)
        return self._leave(key, _NOTHING.union(*(
            self._definition(_Scope(module), name, d) for d in defs)))

    def _definition(self, scope: _Scope, name: str, d: _Definition
                    ) -> _Values:
        if isinstance(d, tuple):
            return self._value(scope, *d)
        if isinstance(d, ast.ClassDef):
            return self._made(_Object(scope.module, d))
        if isinstance(d, _Global):
            self._call(scope, d.function, {})
            return self.locals[d.function, frozenset()].get(name, _NOTHING)
        self._call(scope, d, {})               # handed on, not called here
        return frozenset({_Function(scope.module, d)})

    def _member(self, obj: _Object, name: str) -> _Values:
        """`obj.<name>`: what its classes' bodies bind, a method's result, what
        a method assigns, or the field it was made with."""
        key = (obj, name)
        if not self._enter(key):
            return self.memo[key]
        values = dict(obj.given).get(name, _NOTHING)
        for module, cls in _lineage(obj.module, obj.cls):
            for d in _members(cls).get(name, []):
                values |= (self._method(module, obj, d)[0]
                           | {_Function(module, d, obj)}
                           if isinstance(d, _FUNCTIONS) else
                           self._definition(_Scope(module, obj), name, d))
            for f in cls.body:
                if isinstance(f, _FUNCTIONS) and any(
                        f"{_receiver(f)}.{name}" in names
                        for names, _ in _code(f).binds):
                    values |= self._method(module, obj, f)[1].get(
                        f"{_receiver(f)}.{name}", _NOTHING)
        return self._leave(key, values)

    def _method(self, module: _Module, obj: _Object, f: ast.AST
                ) -> tuple[_Values, dict[str, _Values]]:
        """What `f` returns on `obj` and what its names hold: `__init__` given
        what the object was made with, a fixture its fixtures."""
        given = (dict(obj.given) if f.name == "__init__" else
                 self._injected(module, obj, f, f.name)
                 if f.decorator_list else {})
        if _receiver(f):
            given |= {_receiver(f): frozenset({obj})}
        key = self._key(f, given, obj)
        return self._call(_Scope(module), f, given, obj), self.locals[key]

    def _made(self, obj: _Object) -> _Values:
        """An object as it is handed on: any of its methods may be called."""
        key = (obj,)
        if self._enter(key):
            for module, cls in _lineage(obj.module, obj.cls):
                for f in cls.body:
                    if isinstance(f, _FUNCTIONS):
                        self._method(module, obj, f)
            self._leave(key, _NOTHING)
        return frozenset({obj})

    # --- functions ---

    def _key(self, function: ast.AST, given: dict[str, _Values],
             obj: _Object | None) -> tuple[ast.AST, frozenset]:
        """The reading of `function` a call with `given` is. One made while it
        is being read is read for the files it goes on to: every string and
        object made on the way would be another reading."""
        again = any(key[0] is function for key in self.stack)
        given = {n: held if held == {obj} else _shallow(
            frozenset(v for v in held if not isinstance(v, str)) if again
            else held, 0 if again else 2) for n, held in given.items()}
        return function, frozenset(given.items())

    def _call(self, scope: _Scope, function: ast.AST,
              given: dict[str, _Values], obj: _Object | None = None,
              within: object = None) -> _Values:
        """What `function` returns, called with `given` on `obj`; one defined
        in the function read as `within` sees its locals."""
        outer = self.locals[within] if within else {}
        key = self._key(function, outer | given, obj)
        if not self._enter(key):
            return self.memo[key]
        code, args = _code(function), function.args
        own = _Scope(scope.module, None, dict(outer))
        self.locals[key] = own.values
        positional = args.posonlyargs + args.args
        defaults = [*zip(positional[len(positional) - len(args.defaults):],
                         args.defaults),
                    *zip(args.kwonlyargs, args.kw_defaults)]
        own.values |= dict.fromkeys(_named(function), _NOTHING) | {
            name: frozenset({_Function(scope.module, f, None, key)})
            for name, f in code.nested.items()}
        for a, default in defaults:
            if default is not None:
                own.values[a.arg] = self._value(scope, default)
        own.values |= dict(key[1])
        self._settle(own, code.binds)
        for expr, parent in code.exprs:
            self._read(own, expr, parent)
        return self._leave(key, _NOTHING.union(
            *(self._read(own, r) for r in code.returns)))

    def _settle(self, scope: _Scope, binds: list[tuple[list[str], ast.expr]]
                ) -> None:
        """Give the names `binds` binds all they may hold."""
        for names, _ in binds:
            for name in names:
                scope.values.setdefault(name, _NOTHING)
        changed = True
        while changed:
            changed = False
            for names, value in binds:
                got = self._read(scope, value)
                for name in names:
                    if not got <= scope.values[name]:
                        scope.values[name] |= got
                        changed = True

    def _callees(self, scope: _Scope, func: ast.expr, on: _Values
                 ) -> tuple[list[_Function], _Values]:
        """The functions of the tests `func` names, and what else it holds."""
        if isinstance(func, ast.Name):
            if func.id in scope.values:
                held = scope.values[func.id]
                return _functions(held), held
            at, name = scope, func.id
        elif isinstance(func, ast.Attribute):
            imported = (_imported(scope, func.value.id)
                        if isinstance(func.value, ast.Name) else None)
            if not imported:
                methods = [_Function(at, d, obj) for obj in on
                           if isinstance(obj, _Object)
                           for at, cls in _lineage(obj.module, obj.cls)
                           for d in _members(cls).get(func.attr, [])
                           if isinstance(d, _FUNCTIONS)]
                held = (_NOTHING if methods else
                        self._attribute(scope, func, None, on))
                return methods or _functions(held), held
            at, name = _Scope(imported), func.attr
        else:
            held = self._read(scope, func)
            return _functions(held), held
        module, defs = _defined(at.module, name)
        found = [_Function(module, d) for d in defs
                 if isinstance(d, _FUNCTIONS)][-1:]
        held = _NOTHING if found else self._name(at, name)
        return found or _functions(held), held

    def _run(self, f: _Function, args: list[_Values],
             kwargs: dict[str | None, _Values], rest: _Values) -> _Values:
        """What `f` returns, called with these after what `partial` gave it;
        `rest` is what `*` and `**` hand on."""
        return self._call(_Scope(f.module), f.node, _arguments(
            f.node, f.obj, [*f.args, *args], dict(f.kwargs) | kwargs, rest),
            f.obj, f.within)

    # --- expressions ---

    def _value(self, scope: _Scope, e: ast.expr, parent: ast.AST | None = None
               ) -> _Values:
        """`_read` outside a function, whose names `_call` settles."""
        own = _Scope(scope.module, scope.body, dict(scope.values))
        self._settle(own, _bound_within(e))
        return self._read(own, e, parent)

    def _read(self, scope: _Scope, e: ast.expr, parent: ast.AST | None = None
              ) -> _Values:
        """What `e` may hold, noting each surface reading it takes."""
        if isinstance(parent, _LOOPS) and e is parent.iter:
            values = self._read(scope, e)
            self._scan(values)
            return values
        if isinstance(e, ast.Constant):
            return (frozenset({e.value}) if isinstance(e.value, str)
                    and len(e.value) < 100 else _NOTHING)
        if isinstance(e, ast.Name):
            return self._name(scope, e.id)
        if isinstance(e, ast.Attribute):
            return self._attribute(scope, e, parent)
        if isinstance(e, ast.Call):
            return self._called(scope, e, parent)
        if isinstance(e, ast.BinOp) and isinstance(e.op, ast.Div):
            return _joined(self._read(scope, e.left, e),
                           self._read(scope, e.right, e))
        if isinstance(e, ast.Subscript):
            values = self._read(scope, e.value, e)
            self._read(scope, e.slice, e)
            if isinstance(e.slice, ast.Slice):
                return frozenset(v for v in values
                                 if not isinstance(v, _Text))
            if (isinstance(e.value, ast.Attribute)
                    and e.value.attr == "parents"
                    and isinstance(e.slice, ast.Constant)):
                return frozenset(p.parents[e.slice.value]
                                 for p in _paths(values)
                                 if e.slice.value < len(p.parents))
            return values
        if isinstance(e, ast.BinOp) and isinstance(e.op, ast.Add):
            parts = _added(e)
            values = [self._read(scope, p, e) for p in parts]
            held = _NOTHING.union(*values)
            if any(isinstance(p, (ast.Constant, ast.JoinedStr))
                   for p in parts):               # a string, so not a path's
                held -= frozenset(_paths(held))
            return held | _written(values)
        values = [self._read(scope, c, p) for c, p in _operands(e)]
        if isinstance(e, ast.JoinedStr):
            return _written(values) | frozenset({"".join(
                p.value if isinstance(p, ast.Constant) else "*"
                for p in e.values)}) if values else _NOTHING
        if isinstance(e, ast.Compare):
            if isinstance(e.ops[-1], ast.NotIn) or isinstance(
                    e.ops[-1], ast.In) and _absent(parent):
                self._scan(values[-1])
            return _NOTHING
        return _NOTHING.union(*values)

    def _attribute(self, scope: _Scope, e: ast.Attribute,
                   parent: ast.AST | None, values: _Values | None = None
                   ) -> _Values:
        """What `e` holds, read off `values`, what it is an attribute of."""
        held = _NOTHING
        if isinstance(e.value, ast.Name):
            imported = _imported(scope, e.value.id)
            if imported:
                return self._name(_Scope(imported), e.attr)
            held = scope.values.get(f"{e.value.id}.{e.attr}", _NOTHING)
        if values is None:
            values = self._read(scope, e.value, e)
        held = held.union(*(self._member(v, e.attr) for v in values
                            if isinstance(v, _Object)))
        if e.attr == "parent":
            return frozenset(p.parent for p in _paths(values))
        if e.attr == "parents":
            return values
        if _Leerie.MODULE in values:
            if e.attr == "__file__":
                return frozenset({LEERIE_PY})
            if e.attr == "SCHEMAS" and not _one_entry(e, parent):
                self._surface("SCHEMAS")
            if e.attr == "__dict__" and not _one_entry(e, parent):
                self._surface(LEERIE_PY)
            held |= _constant(e.attr)
        return held | (_MEMBER if values & (_MODULE | _MEMBER) else _NOTHING)

    def _called(self, scope: _Scope, e: ast.Call, parent: ast.AST | None
                ) -> _Values:
        attr = getattr(e.func, "attr", getattr(e.func, "id", None))
        on = (self._read(scope, e.func.value, e.func)
              if isinstance(e.func, ast.Attribute) else _NOTHING)
        args = [self._read(scope, a, e) for a in e.args]
        kwargs = {k.arg: self._read(scope, k.value, e) for k in e.keywords}
        stars = [isinstance(a, ast.Starred) for a in e.args]
        given = _NOTHING.union(*args, *kwargs.values())
        first = args[0] if args else _NOTHING
        if attr in _READS:
            return self._file(on | first)
        if attr in _SOURCES:
            if first & (_MODULE | _MEMBER):
                self._surface(LEERIE_PY)
            return _NOTHING
        if (attr in _NAMES and _Leerie.MODULE in first
                and not _one_entry(e, parent)):
            self._surface(LEERIE_PY)
            return _NOTHING
        if attr in _LISTS:
            for p in map(_listed, _paths(on | given)):
                if _in_repo(p) and p.is_dir():
                    self._surface(p)
        if given & _GIT_LISTS and REPO in given | on:
            self._surface("git's listing of the repository")
        if (attr in _SCANS or attr == "split" and "\n" in first
                or attr in _CUTS and _absent(parent)):
            self._scan(on | given)
        if attr in _SOURCE_PATHS:
            return (frozenset({LEERIE_PY}) if _Leerie.MODULE in given
                    else _NOTHING)
        if attr == "module_from_spec":
            return _MODULE if LEERIE_PY in given else _NOTHING
        if attr == "import_module" and given & {"leerie",
                                                "orchestrator.leerie"}:
            return _MODULE
        if attr == "getfixturevalue":
            obj = next((v for v in scope.values.get("self", ())
                        if isinstance(v, _Object)), None)
            return _NOTHING.union(*(
                self._fixture(scope.module, obj, n) for n in first
                if isinstance(n, str)))
        if attr == "partial" and (fs := [
                f for f in _functions(first) if not (f.args or f.kwargs)]):
            return frozenset(_Function(
                f.module, f.node, f.obj, f.within,
                tuple(_shallow(a, 1) for a in args[1:]),
                frozenset((k, _shallow(v, 1)) for k, v in kwargs.items()
                          if k)) for f in fs)
        if attr == "dirname":
            return frozenset(p.parent for p in _paths(given))
        if attr == "super":
            return frozenset(v for n, held in scope.values.items()
                             if n in ("self", "cls") for v in held)
        if attr == "with_name":
            return _joined(frozenset(p.parent for p in _paths(on)), first)
        if attr in ("join", "joinpath"):
            parts = args if attr == "joinpath" else args[1:]
            base = on if attr == "joinpath" else first
            for names, star in zip(parts, stars[len(args) - len(parts):]):
                longer = _joined(base, names)
                while star and not longer <= base:
                    base |= longer
                    longer = _joined(base, names)
                base = base if star else longer
            return base
        callees, called = self._callees(scope, e.func, on)
        plain = stars.index(True) if True in stars else len(args)
        rest = _NOTHING.union(*args[plain:], kwargs.pop(None, _NOTHING))
        args = args[:plain]
        if callees:
            return _NOTHING.union(*(self._run(f, args, kwargs, rest)
                                    for f in callees))
        made = [v for v in called if isinstance(v, _Object)]
        if made:
            return _NOTHING.union(*(self._made(_Object(
                o.module, o.cls, _fields(o, args, kwargs, rest)))
                for o in made))
        # What is not followed may call a function it is handed with whatever
        # else it is handed: `map(f, files)`.
        others = frozenset(v for v in given if not isinstance(v, _Function))
        ran = [self._run(f, [], {}, others) for f in _functions(given)]
        return frozenset(
            v for v in given | on if not isinstance(v, _Leerie)
            and not (attr in _CUTS and isinstance(v, _Text))).union(
            given & _MODULE, *ran)

    # --- surfaces ---

    def _file(self, paths: _Values) -> _Values:
        read = [p for p in _paths(paths) if _in_repo(p) and (
            os.path.isfile(p) or _pattern(p) and _listed(p).is_dir())]
        for p in read:
            for whole in WHOLE_FILES:
                if whole == p or _pattern(p) and whole.match(str(p)):
                    self._surface(whole)
        return frozenset(_Text(p) for p in read)

    def _scan(self, values: _Values) -> None:
        for v in values:
            if isinstance(v, _Text):
                self._surface(v.path)


def _imported(scope: _Scope, name: str) -> _Module | None:
    """The module of the tests `name` is, where it is read."""
    path, imported = scope.module.imports.get(name, (None, ""))
    return (_module(path) if imported is None and name not in scope.values
            else None)


def _arguments(function: ast.AST, obj: _Object | None, args: list[_Values],
               kwargs: dict[str | None, _Values], rest: _Values
               ) -> dict[str, _Values]:
    """What each parameter of `function` is given, called on `obj`; one not
    given its own may be given any of `rest`."""
    a = function.args
    names = [x.arg for x in a.posonlyargs + a.args]
    if obj and _receiver(function):
        args = [frozenset({obj}), *args]
    given = dict.fromkeys(_named(function), rest) if rest else {}
    for var, more in ((a.vararg, args[len(names):]),
                      (a.kwarg, [v for k, v in kwargs.items()
                                 if k not in _named(function)])):
        if var and more:
            given[var.arg] = rest.union(*more)
    return given | dict(zip(names, args)) | {
        k: v for k, v in kwargs.items() if k in _named(function)}


def _fields(obj: _Object, args: list[_Values],
            kwargs: dict[str | None, _Values], rest: _Values
            ) -> frozenset[tuple[str, _Values]]:
    """What an object of `obj`'s class is made with: its `__init__`'s
    parameters, or the fields it declares."""
    lineage = _lineage(obj.module, obj.cls)
    inits = [f for _at, cls in lineage
             for f in _members(cls).get("__init__", [])
             if isinstance(f, _FUNCTIONS)]
    if inits:
        given = _arguments(inits[0], None, [_NOTHING, *args], kwargs, rest)
        given.pop(_receiver(inits[0]), None)
    else:
        names = [n.target.id for _at, cls in reversed(lineage)
                 for n in cls.body if isinstance(n, ast.AnnAssign)
                 and isinstance(n.target, ast.Name)]
        given = (dict.fromkeys(names, rest) if rest else {}) | dict(
            zip(names, args)) | {k: v for k, v in kwargs.items()
                                 if k in names}
    return frozenset((k, _shallow(held, 1)) for k, held in given.items())


def _added(e: ast.expr) -> list[ast.expr]:
    """The operands of `a + b + c`."""
    return ([*_added(e.left), *_added(e.right)]
            if isinstance(e, ast.BinOp) and isinstance(e.op, ast.Add) else [e])


def _operands(e: ast.expr) -> Iterator[tuple[ast.expr, ast.AST]]:
    """The expressions `e` is made of, each with the node it stands in."""
    for c in ast.iter_child_nodes(e):
        if isinstance(c, ast.expr):
            yield c, e
        elif isinstance(c, ast.comprehension):
            yield c.iter, c
            yield from ((i, c) for i in c.ifs)


def _absent(parent: ast.AST | None) -> bool:
    """Whether what stands in `parent` is asked not to be there: `not e`,
    `e is None`, `e == -1`, or each of many is asked for: `any(e for ...)`,
    `[x for ... if e]`."""
    if isinstance(parent, ast.Compare):
        return (isinstance(parent.ops[0], (ast.Is, ast.Eq))
                and ast.unparse(parent.comparators[0]) in (
                    "None", "False", "-1"))
    return (isinstance(parent, (ast.GeneratorExp, ast.ListComp, ast.SetComp,
                                ast.comprehension))
            or isinstance(parent, ast.UnaryOp)
            and isinstance(parent.op, ast.Not))


def _one_entry(e: ast.expr, parent: ast.AST | None) -> bool:
    """Whether the table `e` is read at one key: `T[k]`, `T.get(k)`,
    `"k" in T`."""
    return (isinstance(parent, ast.Subscript) and parent.value is e
            or isinstance(parent, ast.Attribute) and parent.attr == "get"
            or isinstance(parent, ast.Compare)
            and isinstance(parent.left, ast.Constant))


_reading = _Reading()


def surfaces(path: Path, line: int, fixtures: Iterable[str],
             cls: tuple[Path, str] | None = None) -> set[str]:
    """The whole surfaces the test whose code starts at `line` of `path`
    reads, given the fixtures pytest hands it and the class it is run on: its
    file and its qualified name."""
    module, obj = _module(path.resolve()), None
    if cls:
        owner = _module(cls[0].resolve())
        obj = _Object(owner, owner.classes[cls[1]])
    return _reading.test(module, module.functions[line], obj, fixtures)


def is_repo_guard(item: pytest.Function) -> bool:
    """Whether the collected test `item` is a repo-wide guard."""
    code = inspect.unwrap(item.function).__code__
    return bool(surfaces(
        Path(code.co_filename), code.co_firstlineno, item.fixturenames,
        item.cls and (Path(inspect.getfile(item.cls)),
                      item.cls.__qualname__)))
