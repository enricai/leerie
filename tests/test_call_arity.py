"""Every call binds the parameters of the function it names, whichever file of
this repository defines that function.

The companion of `tests/test_no_undefined_names.py`, for the next class
`ast.parse` cannot see: a function's parameters change and a call of it keeps
the old ones. The call parses perfectly and raises `TypeError` only when its
line runs. #520 shipped one inside leerie.py (`--phase heal` called
`phase_judge(phase_run_dir, judge_out_dir, caps, st, models)` without
`efforts`, so the heal entry died on every run with no judge index yet), and
#1306 six across files: test helpers took a new parameter, and the files that
import them, which the change did not touch, were red on main.

The rule, applied to every call whose name is a function of the repository (a
name looked up in the scopes around the call, as Python does, or an attribute
of a module):

- every required positional parameter is bound, by position or by keyword;
- every required keyword-only parameter is bound by keyword;
- no more positional arguments than the function takes (absent `*args`);
- no keyword the function does not name (absent `**kwargs`), none given by
  keyword that is positional-only (absent `**kwargs`, which takes it), and
  none bound twice.

A name is one function's when its scope binds it exactly once, by a `def` or
by an import; a test's parameter called `leerie` is conftest's fixture, the
module itself. A name bound again in any way is left alone. A call that itself
spreads `*x` or `**x` binds an unknown set, so it is skipped, and the count of
skipped calls is reported by the scan; a call under `pytest.raises(TypeError)`
is one that must not bind.

Stdlib `ast` only, for the same reason as the undefined-name scan: pytest is
the sole dev dependency. No count of findings is written here; the scan
re-derives it.
"""

from __future__ import annotations

import ast
import contextlib
import functools
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

from tests.test_no_undefined_names import _python_files

REPO_ROOT = Path(__file__).resolve().parent.parent
LEERIE = REPO_ROOT / "orchestrator" / "leerie.py"


@dataclass(frozen=True)
class _Sig:
    posonly: tuple[str, ...]
    positional: tuple[str, ...]       # posonly + regular, in order
    n_required_pos: int               # leading positional params with no default
    kwonly_required: frozenset[str]
    kwonly: frozenset[str]
    varargs: bool
    varkw: bool


def _signature(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> _Sig:
    a = fn.args
    posonly = tuple(p.arg for p in a.posonlyargs)
    positional = posonly + tuple(p.arg for p in a.args)
    kwonly = tuple(p.arg for p in a.kwonlyargs)
    return _Sig(
        posonly=posonly,
        positional=positional,
        n_required_pos=len(positional) - len(a.defaults),
        kwonly_required=frozenset(
            n for n, d in zip(kwonly, a.kw_defaults) if d is None),
        kwonly=frozenset(kwonly),
        varargs=a.vararg is not None,
        varkw=a.kwarg is not None,
    )


def _binding_errors(sig: _Sig, n_pos: int, keywords: tuple[str, ...]
                    ) -> list[str]:
    """What binding `n_pos` positional arguments and `keywords` to `sig`
    raises, as Python would. The caller has already excluded calls that
    spread `*x` / `**x`."""
    errors: list[str] = []
    if n_pos > len(sig.positional) and not sig.varargs:
        errors.append(
            f"{n_pos} positional argument(s) given, takes {len(sig.positional)}")
    bound_by_pos = set(sig.positional[:n_pos])
    for kw in keywords:
        if kw in sig.posonly and not sig.varkw:
            # With `**kwargs` the keyword lands there instead, and the
            # positional-only parameter must still be bound by position.
            errors.append(f"positional-only {kw!r} passed by keyword")
        elif kw in sig.posonly:
            pass
        elif kw in bound_by_pos:
            errors.append(f"multiple values for {kw!r}")
        elif kw not in sig.positional and kw not in sig.kwonly and not sig.varkw:
            errors.append(f"unexpected keyword {kw!r}")
    dupes = {k for k in keywords if keywords.count(k) > 1}
    errors += [f"keyword {k!r} repeated" for k in sorted(dupes)]
    given = bound_by_pos | (set(keywords) - set(sig.posonly))
    missing = [p for p in sig.positional[:sig.n_required_pos]
               if p not in given]
    missing += sorted(sig.kwonly_required - set(keywords))
    if missing:
        errors.append("missing required " + ", ".join(repr(m) for m in missing))
    return errors


# Stdlib decorators that return a callable binding the same parameters as
# the function they wrap (a context-manager factory, a memoising cache), so a
# call through the decorated name is checked against the written signature.
# Any other decorator may change what the name accepts, so it is not resolved.
_SIGNATURE_PRESERVING_DECORATORS = frozenset({
    "contextlib.contextmanager", "contextlib.asynccontextmanager",
    "functools.lru_cache", "functools.cache",
})


def _preserves_signature(decorator: ast.expr) -> bool:
    target = decorator.func if isinstance(decorator, ast.Call) else decorator
    return ast.unparse(target) in _SIGNATURE_PRESERVING_DECORATORS


@dataclass(frozen=True)
class _Imported:
    """A name that stands for a module, or with `name` for what a module
    binds that name to."""
    module: str
    name: str | None = None


# What each name of a scope stands for; None when that cannot be told.
_Scope = dict[str, "_Sig | _Imported | None"]


@dataclass(frozen=True)
class _Call:
    """A call by a plain or dotted name, and the scopes its name is looked up
    in, the module's first."""
    line: int
    named: tuple[str, ...]
    n_pos: int
    keywords: tuple[str, ...]
    spreads: bool
    within: str
    scopes: tuple[_Scope, ...]


_DEFS = (ast.FunctionDef, ast.AsyncFunctionDef)
_COMPREHENSIONS = (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)
_OWN_SCOPE = (*_DEFS, ast.ClassDef, ast.Lambda, *_COMPREHENSIONS)


def _evaluated_outside(node: ast.AST) -> list[ast.AST]:
    """What the enclosing scope evaluates of a node with a scope of its own:
    decorators, defaults, bases, a comprehension's first iterable."""
    if isinstance(node, _COMPREHENSIONS):
        return [node.generators[0].iter]
    if isinstance(node, ast.ClassDef):
        return [*node.decorator_list, *node.bases,
                *(k.value for k in node.keywords)]
    defaults = [*node.args.defaults,
                *(d for d in node.args.kw_defaults if d is not None)]
    return defaults + ([] if isinstance(node, ast.Lambda)
                       else node.decorator_list)


def _evaluated_inside(node: ast.AST) -> list[ast.AST]:
    if isinstance(node, ast.Lambda):
        return [node.body]
    if not isinstance(node, _COMPREHENSIONS):
        return node.body
    first, *rest = node.generators
    results = ([node.key, node.value] if isinstance(node, ast.DictComp)
               else [node.elt])
    return [*results, first.target, *first.ifs, *rest]


def _own_nodes(body: list[ast.AST]) -> list[ast.AST]:
    """Every node one scope evaluates; a node with a scope of its own is
    there, what it evaluates itself is not."""
    out, stack = [], list(body)
    while stack:
        node = stack.pop()
        out.append(node)
        stack.extend(_evaluated_outside(node) if isinstance(node, _OWN_SCOPE)
                     else ast.iter_child_nodes(node))
    return out


def _walk_outside_lambdas(node: ast.AST) -> Iterator[ast.AST]:
    """`ast.walk`, not descending into a lambda (its walrus binds there)."""
    stack = [node]
    while stack:
        n = stack.pop()
        yield n
        stack.extend(c for c in ast.iter_child_nodes(n)
                     if not isinstance(c, ast.Lambda))


def _params(node: ast.AST) -> list[str]:
    a = getattr(node, "args", None)
    return [] if a is None else [
        p.arg for p in (*a.posonlyargs, *a.args, *a.kwonlyargs, a.vararg,
                        a.kwarg) if p is not None]


def _dotted(func: ast.expr) -> tuple[str, ...] | None:
    if isinstance(func, ast.Name):
        return (func.id,)
    of = _dotted(func.value) if isinstance(func, ast.Attribute) else None
    return None if of is None else (*of, func.attr)


def _meant_to_fail(nodes: list[ast.AST]) -> set[int]:
    """The nodes under a `pytest.raises` of a `TypeError`."""
    return {id(n) for w in nodes if isinstance(w, (ast.With, ast.AsyncWith))
            and any("raises(" in (asked := ast.unparse(i.context_expr))
                    and "TypeError" in asked for i in w.items)
            for stmt in w.body for n in ast.walk(stmt)}


class _Program:
    """The scopes and the calls of a set of modules, given as (dotted name,
    file name, source). What the rule does not read of a module is dropped as
    soon as it is read: the trees of the whole repository are never held at
    once."""

    def __init__(self, modules: Iterable[tuple[str, str, str]]) -> None:
        self.files: dict[str, str] = {}
        self.scopes: dict[str, _Scope] = {}
        self.calls: dict[str, list[_Call]] = {}
        for module in modules:
            self.read(*module)

    def read(self, module: str, filename: str, source: str) -> None:
        self.files[module] = filename
        self.scopes[module] = {}
        self.calls[module] = []
        self._read_scope(module, ast.parse(source, filename).body, [],
                         (self.scopes[module],), "")

    def _read_scope(self, module: str, body: list[ast.AST], params: list[str],
                    scopes: tuple[_Scope, ...], within: str,
                    is_class: bool = False) -> None:
        """Read one scope, the last of `scopes`, and those inside it."""
        nodes = _own_nodes(body)
        self._bind(module, nodes, params, scopes)
        refused = _meant_to_fail(nodes)
        for node in nodes:
            if isinstance(node, ast.Call):
                named = _dotted(node.func)
                if named is not None and id(node) not in refused:
                    self.calls[module].append(_Call(
                        node.lineno, named, len(node.args),
                        tuple(k.arg for k in node.keywords if k.arg),
                        any(isinstance(a, ast.Starred) for a in node.args)
                        or any(k.arg is None for k in node.keywords),
                        within, scopes))
            elif isinstance(node, _OWN_SCOPE):
                # The scopes inside a class do not see its names.
                around = scopes[:-1] if is_class else scopes
                name = getattr(node, "name", None)
                self._read_scope(
                    module, _evaluated_inside(node), _params(node),
                    (*around, {}), ".".join(filter(None, (within, name))),
                    isinstance(node, ast.ClassDef))

    @staticmethod
    def _bind(module: str, nodes: list[ast.AST], params: list[str],
              scopes: tuple[_Scope, ...]) -> None:
        """Every form of binding counts, and a name the scope binds twice
        stands for nothing that can be told."""
        bound: dict[str, list] = {}

        def bind(name: str, to: object = None) -> None:
            bound.setdefault(name, []).append(to)

        for name in params:
            # conftest's `leerie` fixture is the module itself.
            bind(name, _Imported("orchestrator.leerie")
                 if name == "leerie" and module.startswith("tests.") else None)
        outer: dict[str, list[_Scope]] = {}
        for node in nodes:
            if isinstance(node, ast.Name):
                if not isinstance(node.ctx, ast.Load):
                    bind(node.id)
            elif isinstance(node, _DEFS):
                bind(node.name, _signature(node) if all(
                    map(_preserves_signature, node.decorator_list)) else None)
            elif isinstance(node, ast.ClassDef):
                bind(node.name)
            elif isinstance(node, _COMPREHENSIONS):
                # Its targets are its own scope's; a walrus inside binds here.
                for n in _walk_outside_lambdas(node):
                    if isinstance(n, ast.NamedExpr):
                        bind(n.target.id)
            elif isinstance(node, ast.Import):
                for a in node.names:
                    top = a.name.split(".")[0]
                    bind(a.asname or top,
                         _Imported(a.name if a.asname else top))
            elif isinstance(node, ast.ImportFrom):
                package = module.split(".")[:-node.level] if node.level else []
                of = ".".join([*package, *filter(None, [node.module])])
                for a in node.names:
                    bind(a.asname or a.name, _Imported(of, a.name))
            elif isinstance(node, (ast.ExceptHandler, ast.MatchAs,
                                   ast.MatchStar)):
                if node.name:
                    bind(node.name)
            elif isinstance(node, ast.MatchMapping):
                if node.rest:
                    bind(node.rest)
            elif isinstance(node, ast.Global):
                outer |= {n: [scopes[0]] for n in node.names}
            elif isinstance(node, ast.Nonlocal):
                outer |= {n: [s for s in scopes[1:-1] if n in s]
                          for n in node.names}
        for name, to in bound.items():
            if name not in outer:
                scopes[-1][name] = to[0] if len(to) == 1 else None
            # Bound by another scope's code: what it stands for, nobody knows.
            for scope in outer.get(name, ()):
                scope[name] = None

    def _stands_for(self, named: tuple[str, ...], scopes: Iterable[_Scope],
                    seen: frozenset = frozenset()) -> _Sig | None:
        """The signature of the function `named` names where `scopes` are
        looked up, innermost last; None when it names none of the program's."""
        scope = next((s for s in reversed(tuple(scopes)) if named[0] in s), {})
        found = scope.get(named[0])
        if isinstance(found, _Sig):
            return found if len(named) == 1 else None
        if found is None or found in seen:
            return None
        seen |= {found}
        path = (*filter(None, [found.name]), *named[1:])
        # Tests put `orchestrator/` and `tests/` on their path, and import
        # `leerie` and each other by the file's own name.
        for module in (found.module, f"orchestrator.{found.module}",
                       f"tests.{found.module}"):
            # `import a.b` and `from a import b` name the module a.b.
            for n in range(len(path) - 1, -1, -1):
                at = ".".join((module, *path[:n]))
                if at in self.scopes:
                    return self._stands_for(path[n:], [self.scopes[at]], seen)
        return None

    def findings(self, *modules: str) -> tuple[list[str], int]:
        """`(findings, skipped)` over the calls of `modules`, all of them when
        none is named: one finding per call that would raise `TypeError` on
        binding, and the number of resolvable calls skipped because they
        spread `*x` / `**x`."""
        findings, skipped = [], 0
        for module in modules or sorted(self.calls):
            for call in sorted(self.calls[module], key=lambda c: c.line):
                sig = self._stands_for(call.named, call.scopes)
                if sig is None:
                    continue
                if call.spreads:
                    skipped += 1
                    continue
                findings += [
                    f"{self.files[module]}:{call.line}: in "
                    f"{call.within or '<module>'}: {'.'.join(call.named)}(): "
                    f"{err}" for err in _binding_errors(
                        sig, call.n_pos, call.keywords)]
        return findings, skipped


def _as_module(path: Path) -> tuple[str, str, str]:
    rel = path.relative_to(REPO_ROOT)
    return (".".join(rel.with_suffix("").parts), str(rel),
            path.read_text(encoding="utf-8"))


@functools.lru_cache(maxsize=1)
def _repository() -> _Program:
    return _Program(map(_as_module, _python_files()))


@contextlib.contextmanager
def _rewritten(path: Path, source: str) -> Iterator[_Program]:
    """The repository with `path`'s source replaced by `source`."""
    program = _repository()
    module, filename, _ = _as_module(path)
    real = program.scopes[module], program.calls[module]
    try:
        program.read(module, filename, source)
        yield program
    finally:
        program.scopes[module], program.calls[module] = real


def test_every_call_binds_its_function_parameters():
    findings, skipped = _repository().findings()
    # Reported on every run (`pytest -s`, or `-rP`), and in a failure.
    note = f"call-arity scan: {skipped} call(s) spreading *x/**x skipped"
    print(note)
    assert not findings, (
        "call(s) that raise TypeError when the line runs (ast.parse and the "
        "undefined-name scan cannot see this):\n  " + "\n  ".join(findings)
        + f"\n({note})")


def test_the_scan_checks_calls_at_all():
    """Anti-vacuity: the scan resolves most of leerie.py's functions, and
    calls of every form the repository names a function in, so 'clean' is a
    real result."""
    program = _repository()
    functions = {n for n, to in program.scopes["orchestrator.leerie"].items()
                 if isinstance(to, _Sig)}
    assert len(functions) > 1000, len(functions)
    assert "phase_judge" in functions
    # A signature-preserving decorator keeps the function checked.
    assert "_held_out_section" in functions and "_landlock" in functions
    resolved = Counter(
        (module.split(".")[0], len(call.named))
        for module, calls in program.calls.items() for call in calls
        if program._stands_for(call.named, call.scopes) is not None)
    assert resolved["orchestrator", 1] > 10_000, resolved
    # A test's own helper or an imported one, and `leerie.f(...)`.
    assert resolved["tests", 1] > 10_000, resolved
    assert resolved["tests", 2] > 10_000, resolved


def _drop_last_arg(source: str, call: ast.Call) -> str:
    """Mutate the real module: remove `call`'s final positional argument."""
    offsets = [0]
    for ln in source.splitlines(keepends=True):
        offsets.append(offsets[-1] + len(ln))
    prev, last = call.args[-2], call.args[-1]
    cut_from = offsets[prev.end_lineno - 1] + prev.end_col_offset
    cut_to = offsets[last.end_lineno - 1] + last.end_col_offset
    return source[:cut_from] + source[cut_to:]


def _plain_positional_calls(tree: ast.Module,
                            callee: str | None) -> list[ast.Call]:
    """Calls by plain name (to `callee`, or to any name when None) with two
    or more positional arguments, no keywords and no spread, in source order."""
    return sorted(
        (n for n in ast.walk(tree)
         if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
         and callee in (None, n.func.id) and len(n.args) >= 2
         and not n.keywords
         and not any(isinstance(x, ast.Starred) for x in n.args)),
        key=lambda n: (n.lineno, n.col_offset))


def test_the_scan_fires_on_the_520_shape():
    """Mutation on the real module: drop `efforts` from the heal arm's
    `phase_judge` call (#520's exact defect) and the scan names that call
    and only it."""
    source = LEERIE.read_text(encoding="utf-8")
    heal_arm = source.index("else:  # heal\n")
    calls = [c for c in _plain_positional_calls(ast.parse(source), "phase_judge")
             if len(source[:heal_arm].splitlines()) < c.lineno]
    with _rewritten(LEERIE, _drop_last_arg(source, calls[0])) as program:
        findings, _ = program.findings("orchestrator.leerie")
    assert findings == [f"orchestrator/leerie.py:{calls[0].lineno}: in main: "
                        "phase_judge(): missing required 'efforts'"], findings


def test_the_scan_fires_on_a_dropped_argument_elsewhere():
    """A second, unrelated callee, so the guard is a rule over every call and
    not a pin on the #520 line: the function leerie.py calls most often with
    only its required positionals, two or more of them, loses its last
    argument at its first such call."""
    source = LEERIE.read_text(encoding="utf-8")
    functions = _repository().scopes["orchestrator.leerie"]
    exact: dict[str, list[ast.Call]] = {}
    for c in _plain_positional_calls(ast.parse(source), None):
        sig = functions.get(c.func.id)
        if (isinstance(sig, _Sig) and c.func.id != "phase_judge"
                and len(c.args) == sig.n_required_pos):
            exact.setdefault(c.func.id, []).append(c)
    callee = max(exact, key=lambda k: (len(exact[k]), k))
    call = exact[callee][0]
    with _rewritten(LEERIE, _drop_last_arg(source, call)) as program:
        findings, _ = program.findings("orchestrator.leerie")
    assert len(findings) == 1, findings
    assert findings[0].startswith(
        f"orchestrator/leerie.py:{call.lineno}: "), findings
    assert f"{callee}(): missing required" in findings[0], findings


def test_the_scan_fires_in_every_file_that_kept_the_old_call():
    """The #1306 shape on the real files: a helper takes one more required
    parameter, its own file is right and so is every other file's `def`; the
    calls the files importing it make are what the scan names, an import
    under another name included."""
    helper = REPO_ROOT / "tests" / "test_refused_login_waits_for_relay.py"
    old = "def _drive(leerie, "
    source = helper.read_text(encoding="utf-8")
    assert source.count(old) == 1
    with _rewritten(helper, source.replace(old, old + "added, ")) as program:
        found = program.findings()[0]
    files = {f.split(":")[0] for f in found}
    assert files == {"tests/test_refused_login_waits_for_relay.py",
                     "tests/test_startup_refusal.py",
                     "tests/test_gateway_account_refusal.py"}, found
    assert any("_drive_with_relay(): missing required 'on_spawn'" in f
               for f in found), found


def _scan(sources: dict[str, str]) -> tuple[list[str], int]:
    return _Program((name, f"{name}.py", source)
                    for name, source in sources.items()).findings()


def _findings(src: str) -> list[str]:
    return _scan({"x": src})[0]


def test_binding_rules():
    sig_src = (
        "def f(a, b, c=1, *, d, e=2):\n    pass\n\n\n"
        "def g(a, /, b):\n    pass\n\n\n"
        "def h(*args, **kw):\n    pass\n\n\n"
        "def k(a, /, **kw):\n    pass\n\n\n")
    ok = [
        "f(1, 2, d=3)", "f(1, b=2, d=3)", "f(a=1, b=2, c=3, d=4, e=5)",
        "g(1, 2)", "g(1, b=2)", "h()", "h(1, 2, x=3)",
        # a positional-only name given by keyword goes into **kw
        "k(1, a=2)",
    ]
    bad = {
        "f(1, d=3)": "missing required 'b'",
        "f(1, 2)": "missing required 'd'",
        "f(1, 2, 3, 4, d=5)": "4 positional argument(s) given, takes 3",
        "f(1, 2, d=3, z=4)": "unexpected keyword 'z'",
        "f(1, 2, a=1, d=3)": "multiple values for 'a'",
        "g(a=1, b=2)": "positional-only 'a' passed by keyword",
        "k(a=1)": "missing required 'a'",
    }
    for call in ok:
        assert _findings(sig_src + call + "\n") == [], call
    for call, msg in bad.items():
        found = _findings(sig_src + call + "\n")
        assert any(msg in f for f in found), (call, found)
    # The oracle: Python itself agrees on every case, so the rules above are
    # the interpreter's, not a reading of them.
    ns: dict = {}
    exec(sig_src, ns)
    for call in ok + list(bad):
        try:
            eval(call, ns)
            raised = False
        except TypeError:
            raised = True
        assert raised == (call in bad), call


def test_spread_calls_are_skipped_and_counted():
    src = "def f(a, b):\n    pass\n\n\nf(*x)\nf(1, **y)\nf(1)\n"
    findings, skipped = _scan({"x": src})
    assert skipped == 2
    assert len(findings) == 1 and "missing required 'b'" in findings[0]


def test_names_that_are_not_the_module_function_are_not_resolved():
    cases = [
        # parameter shadows it
        "def f(a, b):\n    pass\n\n\ndef g(f):\n    f(1)\n",
        # local assignment shadows it
        "def f(a, b):\n    pass\n\n\ndef g():\n    f = print\n    f(1)\n",
        # closure over an enclosing local
        "def f(a, b):\n    pass\n\n\ndef g():\n    f = print\n"
        "    def k():\n        f(1)\n",
        # rebound at module scope
        "def f(a, b):\n    pass\n\n\nf = print\nf(1)\n",
        # decorated by a wrapper that may change what the name accepts
        "def deco(fn):\n    return fn\n\n\n@deco\ndef f(a, b):\n    pass\n\n\nf(1)\n",
        # comprehension target shadows it
        "def f(a, b):\n    pass\n\n\ndef g(fs):\n    return [f(1) for f in fs]\n",
        # lambda parameter shadows it
        "def f(a, b):\n    pass\n\n\ng = lambda f: f(1)\n",
        # rebound by `except ... as` at module scope
        "def f(a, b):\n    pass\n\n\ntry:\n    pass\nexcept OSError as f:\n"
        "    pass\nf(1)\n",
        # rebound by a `match` capture
        "def f(a, b):\n    pass\n\n\nmatch 1:\n    case f:\n        pass\n"
        "f(1)\n",
        # rebound by a `match` mapping rest
        "def f(a, b):\n    pass\n\n\nmatch {}:\n    case {**f}:\n"
        "        pass\nf(1)\n",
        # rebound by a walrus in a module-level comprehension
        "def f(a, b):\n    pass\n\n\n[(f := print) for _ in ()]\nf(1)\n",
        # rebound by `global` in a function
        "def f(a, b):\n    pass\n\n\ndef g():\n    global f\n    f = print\n"
        "\n\nf(1)\n",
        # bound under `if` as well as by the def
        "import sys\n\n\ndef f(a, b):\n    pass\n\n\nif sys.argv:\n"
        "    f = print\nf(1)\n",
        # defined twice
        "def f(a, b):\n    pass\n\n\ndef f(a):\n    pass\n\n\nf(1)\n",
        # rebound by `nonlocal` in a nested function
        "def g():\n    def f(a, b):\n        pass\n    def k():\n"
        "        nonlocal f\n        f = print\n    k()\n    f(1)\n",
        # an attribute of an object that is no module of the repository
        "def f(a, b):\n    pass\n\n\nx.f(1)\n",
        # a class's own name, read from inside its method
        "def f(a):\n    pass\n\n\nclass C:\n    def f(self, a, b):\n"
        "        pass\n    def m(self):\n        f(1)\n",
    ]
    for src in cases:
        assert _findings(src) == [], src


def test_a_signature_preserving_decorator_is_still_checked():
    for deco in ("functools.lru_cache", "functools.lru_cache(maxsize=1)",
                 "contextlib.contextmanager"):
        src = (f"import contextlib\nimport functools\n\n\n@{deco}\n"
               "def f(a, b):\n    yield\n\n\nf(1)\n")
        found = _findings(src)
        assert len(found) == 1 and "missing required 'b'" in found[0], deco


def test_calls_in_nested_scopes_are_checked():
    src = ("def f(a, b):\n    pass\n\n\n"
           "class C:\n    def m(self):\n        return lambda: [f(1) for _ in ()]\n")
    found = _findings(src)
    assert len(found) == 1 and "in C.m" in found[0], found


_LIB = "def f(a, b):\n    pass\n"


def test_a_call_is_held_to_the_function_of_another_file():
    """Every form a function of another file is named in."""
    for call in (
            "from pkg.lib import f\nf(1)\n",
            "from pkg.lib import f as g\ng(1)\n",
            "from pkg import lib\nlib.f(1)\n",
            "import pkg.lib as lib\nlib.f(1)\n",
            "import pkg.lib\npkg.lib.f(1)\n",
            "from .lib import f\nf(1)\n",
            "from . import lib\nlib.f(1)\n",
            # imported where it is used, and through a file that imports it
            "def g():\n    from pkg.lib import f\n    return f(1)\n",
            "from pkg.again import f\nf(1)\n"):
        found, _ = _scan({"pkg.lib": _LIB, "pkg.use": call,
                          "pkg.again": "from pkg.lib import f\n"})
        assert len(found) == 1, (call, found)
        assert found[0].startswith("pkg.use.py:"), found
        assert found[0].endswith("missing required 'b'"), found


def test_a_file_on_the_tests_path_is_named_without_its_directory():
    for use in ("from test_lib import f\nf(1)\n",
                "import test_lib\ntest_lib.f(1)\n",
                "from leerie import f\nf(1)\n"):
        found, _ = _scan({"tests.test_lib": _LIB, "orchestrator.leerie": _LIB,
                          "tests.test_use": use})
        assert len(found) == 1, (use, found)
        assert found[0].startswith("tests.test_use.py:"), found
        assert found[0].endswith("missing required 'b'"), found


def test_another_files_function_is_resolved_only_where_the_name_is_its():
    for use in (
            # bound again after the import, in this file or in the function's
            "from pkg.lib import f\nf = print\nf(1)\n",
            "from pkg.lib import f\n\n\ndef g(f):\n    f(1)\n",
            "from pkg.bound_twice import f\nf(1)\n",
            # a name that file does not bind, a file that is not there
            "from pkg.lib import g\ng(1)\n",
            "from elsewhere import f\nf(1)\n",
            # two files that import the name from each other
            "from pkg.use import f\nf(1)\n"):
        assert _scan({"pkg.lib": _LIB, "pkg.use": use,
                      "pkg.bound_twice": _LIB + "\n\nf = print\n"}
                     )[0] == [], use


def test_the_leerie_fixture_is_leeries_module():
    leerie = {"orchestrator.leerie": _LIB}
    for use in ("def test(leerie):\n    leerie.f(1)\n",
                "def test(leerie):\n    def g():\n        leerie.f(1)\n",
                "import leerie\nleerie.f(1)\n"):
        found, _ = _scan({**leerie, "tests.test_x": use})
        assert len(found) == 1 and "leerie.f(): missing" in found[0], use
    # Bound again, it is whatever the test made of it.
    rebound = "def test(leerie):\n    leerie = object()\n    leerie.f(1)\n"
    assert _scan({**leerie, "tests.test_x": rebound})[0] == []


def test_a_call_that_must_not_bind_is_left_alone():
    src = ("import pytest\n\n\ndef f(a, b):\n    pass\n\n\n"
           "with pytest.raises({}):\n    f(1)\n")
    assert _findings(src.format("TypeError, match='b'")) == []
    assert len(_findings(src.format("ValueError"))) == 1
