"""Every call in `orchestrator/leerie.py` to one of its own module-level
functions must bind that function's parameters exactly.

The companion of `tests/test_no_undefined_names.py`, for the next class
`ast.parse` cannot see: a call that leaves out a required argument parses
perfectly and raises `TypeError` only when its line runs. #520 shipped one —
`--phase heal` called `phase_judge(phase_run_dir, judge_out_dir, caps, st,
models)` without `efforts`, so the heal entry died on every run with no judge
index yet — while the `--phase judge` arm nine lines above passed it.

The rule, applied to every call by plain name that resolves to a module-level
`def` / `async def` of leerie.py (bound there exactly once and undecorated, so
the name means that function and its signature is the one written):

- every required positional parameter is bound, by position or by keyword;
- every required keyword-only parameter is bound by keyword;
- no more positional arguments than the function takes (absent `*args`);
- no keyword the function does not name (absent `**kwargs`), none given by
  keyword that is positional-only (absent `**kwargs`, which takes it), and
  none bound twice.

A call that itself spreads `*x` or `**x` binds an unknown set, so it is
skipped, and the count of skipped calls is reported by the scan. A name the
calling scope binds itself (a parameter, a local, a nested def) is a different
object, so `symtable` decides, as in the undefined-name scan, whether the name
the call reads is the module global.

Stdlib `ast` + `symtable` only, for the same reason as the undefined-name scan:
pytest is the sole dev dependency. No count of findings is written here; the
scan re-derives it.
"""

from __future__ import annotations

import ast
import functools
import symtable
from dataclasses import dataclass
from pathlib import Path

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


def _binding_errors(sig: _Sig, call: ast.Call) -> list[str]:
    """What binding `call`'s arguments to `sig` raises, as Python would.
    The caller has already excluded calls that spread `*x` / `**x`."""
    errors: list[str] = []
    n_pos = len(call.args)
    keywords = [k.arg for k in call.keywords]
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


def _module_functions(tree: ast.Module) -> dict[str, _Sig]:
    """The module-level functions a plain-name call can be resolved to: those
    whose name is bound at module scope by that one `def` alone, undecorated
    or under a signature-preserving decorator. A second binding (a
    redefinition, an assignment, an import, a def under `if`/`try`) or any
    other decorator means the name may not be the signature written.
    Every form of module-scope binding counts: assignment and `for`/`with`
    targets, `del`, imports, `except ... as`, `match` captures, a walrus in a
    module-level comprehension, and a `global` declaration assigned in any
    function."""
    bindings: dict[str, int] = {}
    defs: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = {}

    def bind(name: str) -> None:
        bindings[name] = bindings.get(name, 0) + 1

    # Module scope only: no descent into a function, class, lambda or
    # comprehension body, whose bindings are their own scope's.
    stack: list[ast.AST] = list(tree.body)
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            bind(node.name)
            if node in tree.body and all(
                    _preserves_signature(d) for d in node.decorator_list):
                defs[node.name] = node
            continue
        if isinstance(node, ast.ClassDef):
            bind(node.name)
            continue
        if isinstance(node, ast.Lambda):
            continue
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.DictComp,
                             ast.GeneratorExp)):
            # Its targets are its own scope's; a walrus inside binds here.
            for sub in _walk_outside_lambdas(node):
                if isinstance(sub, ast.NamedExpr):
                    bind(sub.target.id)
            continue
        if isinstance(node, ast.ExceptHandler) and node.name:
            bind(node.name)
        if isinstance(node, (ast.MatchAs, ast.MatchStar)) and node.name:
            bind(node.name)
        if isinstance(node, ast.MatchMapping) and node.rest:
            bind(node.rest)
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                bind((alias.asname or alias.name).split(".")[0])
            continue
        if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            bind(node.id)
        stack.extend(ast.iter_child_nodes(node))

    def global_rebinds(table: symtable.SymbolTable) -> None:
        for sym in table.get_symbols():
            if sym.is_declared_global() and sym.is_assigned():
                bind(sym.get_name())
        for child in table.get_children():
            global_rebinds(child)

    for child in symtable.symtable(ast.unparse(tree), "<module>",
                                   "exec").get_children():
        global_rebinds(child)
    return {n: _signature(d) for n, d in defs.items() if bindings.get(n) == 1}


def _walk_outside_lambdas(node: ast.AST):
    """`ast.walk`, not descending into a lambda (its walrus binds there)."""
    stack = [node]
    while stack:
        n = stack.pop()
        yield n
        stack.extend(c for c in ast.iter_child_nodes(n)
                     if not isinstance(c, ast.Lambda))


def _bound_names(target: ast.AST) -> set[str]:
    return {n.id for n in ast.walk(target)
            if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}


def _lambda_params(fn: ast.Lambda) -> set[str]:
    a = fn.args
    names = {p.arg for p in a.posonlyargs + a.args + a.kwonlyargs}
    names |= {p.arg for p in (a.vararg, a.kwarg) if p is not None}
    return names


def scan(source: str, filename: str) -> tuple[list[str], int]:
    """Return `(findings, skipped)`: one finding per call that would raise
    `TypeError` on binding, and the number of resolvable calls skipped because
    they spread `*x` / `**x`."""
    tree = ast.parse(source, filename)
    functions = _module_functions(tree)
    top = symtable.symtable(source, filename, "exec")

    # A def's/class's symbol table, keyed as symtable reports it.
    tables: dict[tuple[str, int], symtable.SymbolTable] = {}

    def index(table: symtable.SymbolTable) -> None:
        for child in table.get_children():
            tables.setdefault((child.get_name(), child.get_lineno()), child)
            index(child)

    index(top)

    findings: list[str] = []
    skipped = 0

    def reads_global(table: symtable.SymbolTable, name: str) -> bool:
        if table is top:
            return True
        try:
            return table.lookup(name).is_global()
        except KeyError:
            return True

    def visit(node: ast.AST, table: symtable.SymbolTable, scope: str,
              shadow: frozenset[str]) -> None:
        nonlocal skipped
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef,
                             ast.ClassDef)):
            # Decorators, defaults and bases evaluate in the enclosing scope.
            outer: list[ast.AST] = list(node.decorator_list)
            if isinstance(node, ast.ClassDef):
                outer += node.bases + [k.value for k in node.keywords]
            else:
                outer += node.args.defaults + [
                    d for d in node.args.kw_defaults if d is not None]
            for n in outer:
                visit(n, table, scope, shadow)
            inner = tables.get((node.name, node.lineno))
            if inner is None and node.decorator_list:
                inner = tables.get((node.name, node.decorator_list[0].lineno))
            assert inner is not None, (filename, node.name, node.lineno)
            inner_scope = f"{scope}.{node.name}" if scope else node.name
            for stmt in node.body:
                # The def's own symtable decides what it binds; the
                # comprehension/lambda shadows of an enclosing expression
                # never reach a statement body.
                visit(stmt, inner, inner_scope, frozenset())
            return
        if isinstance(node, ast.Lambda):
            for d in node.args.defaults + [
                    k for k in node.args.kw_defaults if k is not None]:
                visit(d, table, scope, shadow)
            visit(node.body, table, scope, shadow | _lambda_params(node))
            return
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.DictComp,
                             ast.GeneratorExp)):
            # The first iterable evaluates outside; every target binds inside.
            names = set(shadow)
            for i, gen in enumerate(node.generators):
                visit(gen.iter, table, scope,
                      shadow if i == 0 else frozenset(names))
                names |= _bound_names(gen.target)
                for cond in gen.ifs:
                    visit(cond, table, scope, frozenset(names))
            elts = ([node.key, node.value] if isinstance(node, ast.DictComp)
                    else [node.elt])
            for e in elts:
                visit(e, table, scope, frozenset(names))
            return
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id in functions
                and node.func.id not in shadow
                and reads_global(table, node.func.id)):
            if (any(isinstance(a, ast.Starred) for a in node.args)
                    or any(k.arg is None for k in node.keywords)):
                skipped += 1
            else:
                for err in _binding_errors(functions[node.func.id], node):
                    findings.append(
                        f"{filename}:{node.lineno}: in {scope or '<module>'}: "
                        f"{node.func.id}(): {err}")
        for child in ast.iter_child_nodes(node):
            visit(child, table, scope, shadow)

    visit(tree, top, "", frozenset())
    return findings, skipped


@functools.lru_cache(maxsize=1)
def _scan_leerie() -> tuple[tuple[str, ...], int]:
    findings, skipped = scan(LEERIE.read_text(encoding="utf-8"), "leerie.py")
    return tuple(findings), skipped


def test_every_call_binds_its_function_parameters():
    findings, skipped = _scan_leerie()
    # Reported on every run (`pytest -s`, or `-rP`), and in a failure.
    note = f"call-arity scan: {skipped} call(s) spreading *x/**x skipped"
    print(note)
    assert not findings, (
        "call(s) that raise TypeError when the line runs (ast.parse and the "
        "undefined-name scan cannot see this):\n  " + "\n  ".join(findings)
        + f"\n({note})")


def test_the_scan_checks_calls_at_all():
    """Anti-vacuity: the resolver finds most of leerie.py's functions and the
    scan reaches calls inside nested scopes, so 'clean' is a real result."""
    source = LEERIE.read_text(encoding="utf-8")
    functions = _module_functions(ast.parse(source))
    assert len(functions) > 1000, len(functions)
    assert "phase_judge" in functions
    # A signature-preserving decorator keeps the function checked.
    assert "_held_out_section" in functions and "_landlock" in functions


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
    and only it; the unmutated module is clean."""
    source = LEERIE.read_text(encoding="utf-8")
    heal_arm = source.index("else:  # heal\n")
    calls = [c for c in _plain_positional_calls(ast.parse(source), "phase_judge")
             if len(source[:heal_arm].splitlines()) < c.lineno]
    mutated = _drop_last_arg(source, calls[0])
    findings, _ = scan(mutated, "leerie.py")
    assert findings == [f"leerie.py:{calls[0].lineno}: in main: "
                        "phase_judge(): missing required 'efforts'"], findings
    assert _scan_leerie()[0] == ()


def test_the_scan_fires_on_a_dropped_argument_elsewhere():
    """A second, unrelated callee, so the guard is a rule over every call and
    not a pin on the #520 line: the function leerie.py calls most often with
    only its required positionals, two or more of them, loses its last
    argument at its first such call."""
    source = LEERIE.read_text(encoding="utf-8")
    tree = ast.parse(source)
    functions = _module_functions(tree)
    exact: dict[str, list[ast.Call]] = {}
    for c in _plain_positional_calls(tree, None):
        sig = functions.get(c.func.id)
        if (sig is not None and c.func.id != "phase_judge"
                and len(c.args) == sig.n_required_pos):
            exact.setdefault(c.func.id, []).append(c)
    callee = max(exact, key=lambda k: (len(exact[k]), k))
    call = exact[callee][0]
    findings, _ = scan(_drop_last_arg(source, call), "leerie.py")
    assert len(findings) == 1, findings
    assert findings[0].startswith(f"leerie.py:{call.lineno}: "), findings
    assert f"{callee}(): missing required" in findings[0], findings


def _findings(src: str) -> list[str]:
    return scan(src, "x.py")[0]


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
    findings, skipped = scan(src, "x.py")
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
        # attribute call, not a plain name
        "def f(a, b):\n    pass\n\n\nx.f(1)\n",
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
