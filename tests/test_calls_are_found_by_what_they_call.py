"""No test finds a call of leerie's, or a shell's trap, by how it is spelled.

A test that searches leerie's source for `f(st, x)` holds the spelling, not
the call: moving the call off the event loop (`_off_loop(f, st, x)`) or
re-wrapping it turns a right tree red, and a search that expects nothing
stays green whatever the code calls. Each time, only the tests that were red
were mended (#617, #1036, #1187, #1240, #1241), and the rest waited for the
next change (#1267). So the rule is held over every test: a call in leerie's
source is found by what it calls (`tests/source_calls.py`), or, better, run.
A call is one of a function or class leerie defines, or of a function of a
module it imports (`shutil.rmtree`).

What the launcher and its scripts do when they end is held the same way: a
search of a shell script for its `trap` line holds which words the handler
has, so a step moved into a function turned a right launcher red (#1297),
and a handler whose words stay may do nothing. The exits are run
(`tests/test_every_launch_exit.py`), or bash is asked for the traps it holds
(`trap -p`, `tests/test_teardown_trap_registration.py`).

A search is a membership test, a `str` search method or a regular expression.
What it searches is followed back to leerie's source, and what it searches
for to the strings it is built from, through the names, parameters, fixtures,
helpers, loops and attributes in between.
"""
from __future__ import annotations

import ast
import re
from collections import defaultdict
from collections.abc import Callable, Iterator
from functools import lru_cache
from pathlib import Path

import pytest

from tests.source_calls import _name, code_only

TESTS = Path(__file__).resolve().parent
LEERIE_PY = TESTS.parent / "orchestrator" / "leerie.py"

_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
_SCOPES = (*_FUNCTIONS, ast.Lambda)
_TEXT_SEARCHES = frozenset({
    "index", "find", "rindex", "rfind", "count", "split", "rsplit",
    "partition", "rpartition", "replace", "startswith", "endswith"})
_PATTERN_SEARCHES = frozenset({
    "search", "match", "fullmatch", "findall", "finditer", "split", "sub"})
# What a string is built through: a needle is followed through these only,
# so the value a helper computes is never read as the text it was given.
_BUILDS_TEXT = frozenset({
    "compile", "format", "join", "dedent", "strip", "lstrip", "rstrip",
    "escape", "list", "tuple", "sorted", "enumerate", "zip", "items",
    "values", "keys"})
_READS_SOURCE = frozenset({
    "getsource", "getsourcelines", "getfile", "getsourcefile"})
# The code under test, and processes: what a call of these returns is an
# outcome, not the source its arguments came from.
_RUNS = frozenset({"leerie", "orch", "subprocess", "asyncio", "exec", "eval"})


@lru_cache(maxsize=1)
def _leerie_names() -> tuple[frozenset[str], frozenset[str], frozenset[str],
                             frozenset[str], str]:
    """leerie's module-level functions and classes, its methods, every
    function it defines, the modules it imports, and its code with the
    layout taken out."""
    source = LEERIE_PY.read_text()
    tree = ast.parse(source)
    return (
        frozenset(n.name for n in tree.body
                  if isinstance(n, (*_FUNCTIONS, ast.ClassDef))),
        frozenset(f.name for c in tree.body if isinstance(c, ast.ClassDef)
                  for f in c.body if isinstance(f, _FUNCTIONS)),
        frozenset(n.name for n in ast.walk(tree)
                  if isinstance(n, _FUNCTIONS)),
        frozenset(a.asname or a.name for n in ast.walk(tree)
                  if isinstance(n, ast.Import) for a in n.names),
        re.sub(r"\s+", "", code_only(source)))


# A call in a string or in a pattern (`f\(`, `f\s*\(`); a `def` or a
# `class` is none.
_CALL = re.compile(
    r"(?<!def )(?<!class )(?:(?<![\w.])(\w+))?(\\?\.)?(?<!\w)(\w+)"
    r"(?:\\s\*)?\\?\(")


def _spells_a_call(text: str) -> bool:
    """Whether `text` spells a call of a function or class leerie defines:
    one of its module's, a method after a dot, or, for a function nested in
    another, whose name a test's own fixtures share (`add(2, 3)`), one
    leerie's code holds as `text` spells it. Or a call of a function of a
    module leerie imports (`shutil.rmtree(`): those go through a dispatcher
    as its own do."""
    functions, methods, every, modules, code = _leerie_names()
    for receiver, dot, name in _CALL.findall(text):
        if name in (methods if dot else functions) or (
                dot and receiver in modules):
            return True
        if name in every:
            bare = code_only(text)
            if f"{name}(" in bare and re.sub(r"\s+", "", bare) in code:
                return True
    return False


class _Flow:
    """Where the values of one test module come from."""

    def __init__(self, tree: ast.Module) -> None:
        self.tree = tree
        self.parent = {child: node for node in ast.walk(tree)
                       for child in ast.iter_child_nodes(node)}
        # (scope, name) -> what is bound to it; a parameter binds itself.
        self.bound: dict[tuple[ast.AST, str], list[ast.AST]] = defaultdict(
            list)
        self.attrs: dict[str, list[ast.AST]] = defaultdict(list)
        self.functions: dict[str, list[ast.AST]] = defaultdict(list)
        self.calls: dict[str | None, list[ast.Call]] = defaultdict(list)
        self._params: dict[tuple[ast.AST, str], list[ast.AST]] = {}
        nodes = list(ast.walk(tree))
        for node in nodes:
            self._bind(node)
        for node in nodes:  # what is put in a list is what the list holds
            if (isinstance(node, ast.Call) and node.args
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr in ("append", "extend", "add",
                                           "insert")
                    and isinstance(node.func.value, ast.Name)):
                held = node.func.value
                self.bound[self._scope_of(held), held.id].append(
                    node.args[-1])

    def _scope(self, node: ast.AST) -> ast.AST:
        node = self.parent.get(node)
        while node is not None and not isinstance(node, _SCOPES):
            node = self.parent.get(node)
        return node or self.tree

    def _scope_of(self, name: ast.Name) -> ast.AST:
        scope = self._scope(name)
        while scope is not self.tree and (scope, name.id) not in self.bound:
            scope = self._scope(scope)
        return scope

    def _bind(self, node: ast.AST) -> None:
        if isinstance(node, _FUNCTIONS):
            self.functions[node.name].append(node)
        if isinstance(node, _SCOPES):
            a = node.args
            for arg in (*a.posonlyargs, *a.args, *a.kwonlyargs):
                self.bound[node, arg.arg].append(arg)
        if isinstance(node, ast.Call):
            self.calls[_name(node.func)].append(node)
        if isinstance(node, ast.ClassDef):
            for stmt in node.body:
                if isinstance(stmt, ast.Assign):
                    for target in stmt.targets:
                        self.attrs[_name(target) or ""].append(stmt.value)
        pairs: list[tuple[ast.AST, ast.AST]] = []
        if isinstance(node, ast.Assign):
            pairs = [(t, node.value) for t in node.targets]
        elif isinstance(node, (ast.AnnAssign, ast.AugAssign, ast.NamedExpr)):
            pairs = [(node.target, node.value)] if node.value else []
        elif isinstance(node, (ast.For, ast.comprehension)):
            pairs = [(node.target, node.iter)]
        elif isinstance(node, ast.withitem) and node.optional_vars:
            pairs = [(node.optional_vars, node.context_expr)]
        for target, value in pairs:
            parts = [(target, value)]
            if isinstance(target, (ast.Tuple, ast.List)):
                same = (isinstance(value, (ast.Tuple, ast.List))
                        and len(value.elts) == len(target.elts))
                parts = [(t, value.elts[i] if same else value)
                         for i, t in enumerate(target.elts)]
            for t, v in parts:
                if isinstance(t, ast.Name):
                    self.bound[self._scope(node), t.id].append(v)
                elif isinstance(t, ast.Attribute) and _name(t.value) in (
                        "self", "cls"):
                    self.attrs[t.attr].append(v)

    def _given(self, function: ast.AST, param: str) -> list[ast.AST]:
        """What `function`'s parameter takes: its callers' arguments, a
        `parametrize`'s values, a fixture."""
        key = (function, param)
        if key not in self._params:
            self._params[key] = list(self._find_given(function, param))
        return self._params[key]

    def _find_given(self, function: ast.AST, param: str
                    ) -> Iterator[ast.AST]:
        if isinstance(function, ast.Lambda):
            return
        for mark in function.decorator_list:
            if not (isinstance(mark, ast.Call) and len(mark.args) > 1
                    and _name(mark.func) == "parametrize"):
                continue
            names = ast.unparse(mark.args[0]).strip("()[]'\"").replace(
                "'", "").replace('"', "")
            names = [n.strip() for n in names.split(",") if n.strip()]
            if param not in names:
                continue
            rows = mark.args[1]
            if not isinstance(rows, (ast.List, ast.Tuple)):
                yield rows
                continue
            for row in rows.elts:
                whole = len(names) == 1 or not isinstance(row, ast.Tuple)
                yield row if whole else row.elts[names.index(param)]
        a = function.args
        order = [arg.arg for arg in (*a.posonlyargs, *a.args)]
        for call in self.calls[function.name]:
            at = order.index(param) if param in order else len(call.args)
            if order[:1] in (["self"], ["cls"]) and isinstance(
                    call.func, ast.Attribute):
                at -= 1
            if 0 <= at < len(call.args):
                yield call.args[at]
            yield from (k.value for k in call.keywords if k.arg == param)
        for fixture in self.functions.get(param, ()):
            if any("fixture" in ast.unparse(d)
                   for d in fixture.decorator_list):
                yield fixture

    def holds(self, value: ast.AST, answer: Callable[[ast.AST], bool | None],
              *, building: bool = False) -> bool:
        """Whether `answer` is true of anything `value` is made from. It is
        asked of each expression on the way and stops the search there with
        True or False; None goes on. A call passes on what it is given,
        unless it runs something or, `building`, does not build text."""
        todo, seen = [value], set()
        while todo:
            node = todo.pop()
            if id(node) in seen:
                continue
            seen.add(id(node))
            found = answer(node)
            if found:
                return True
            if found is False or isinstance(node, ast.Compare):
                continue
            if isinstance(node, _FUNCTIONS):
                todo += [r.value for r in ast.walk(node)
                         if isinstance(r, (ast.Return, ast.Yield)) and r.value
                         and self._scope(r) is node]
            elif isinstance(node, ast.arg):
                todo += self._given(self.parent[self.parent[node]], node.arg)
            elif isinstance(node, ast.Name):
                todo += self.bound.get((self._scope_of(node), node.id), ())
            elif isinstance(node, ast.Attribute):
                if _name(node.value) in ("self", "cls"):
                    todo += self.attrs[node.attr]
                elif not building:
                    todo.append(node.value)
            elif isinstance(node, ast.Subscript):
                todo.append(node.value)
            elif isinstance(node, ast.IfExp):
                todo += [node.body, node.orelse]
            elif isinstance(node, ast.Call):
                name = _name(node.func)
                if name in self.functions:
                    todo += self.functions[name]
                elif not self._runs(node) and (
                        not building or name in _BUILDS_TEXT):
                    todo += [*node.args, *(k.value for k in node.keywords)]
                    if isinstance(node.func, ast.Attribute):
                        todo.append(node.func.value)
            else:
                todo += [c for c in ast.iter_child_nodes(node)
                         if isinstance(c, (ast.expr, ast.comprehension))]
        return False

    @staticmethod
    def _runs(call: ast.Call) -> bool:
        root = call.func
        while isinstance(root, ast.Attribute):
            root = root.value
        return _name(root) in _RUNS


def _is_leeries_source(node: ast.AST) -> bool | None:
    if isinstance(node, ast.Call) and _name(node.func) in _READS_SOURCE:
        return True
    if isinstance(node, ast.Attribute) and node.attr == "__file__":
        return _name(node.value) in ("leerie", "orch")
    if isinstance(node, ast.Attribute) and node.attr == "parent":
        return False  # a directory: the file is named after it
    if isinstance(node, ast.Constant):
        return isinstance(node.value, str) and node.value.endswith(
            "leerie.py")
    return None


def _spelling(node: ast.AST) -> bool | None:
    if isinstance(node, ast.Constant):
        return isinstance(node.value, str) and _spells_a_call(node.value)
    return None


# A shell's trap in a string or a pattern: the command and its argument, the
# word alone, a quoted handler and its signal, or the EXIT only a trap names.
_TRAP = re.compile(
    r"""(?:^|\\b|[\s;&|({])trap(?:\\b|\\s|\s+(?:['"$_-]|$)|$)"""
    r"""|['"]\s(?:EXIT|INT|TERM|HUP)\b|^\W*EXIT\W*$""")


def _is_a_shell_script(node: ast.AST) -> bool | None:
    if isinstance(node, ast.Attribute) and node.attr == "parent":
        return False  # a directory, as above
    if isinstance(node, ast.Constant):
        return isinstance(node.value, str) and (
            node.value == "leerie" or node.value.endswith((".sh", "/leerie")))
    return None


def _trap_spelling(node: ast.AST) -> bool | None:
    if isinstance(node, ast.Constant):
        return isinstance(node.value, str) and bool(_TRAP.search(node.value))
    return None


def _searches(node: ast.AST) -> Iterator[tuple[ast.AST, ast.AST]]:
    """Each (what is searched for, what is searched) of `node`."""
    if isinstance(node, ast.Compare):
        left = node.left
        for op, right in zip(node.ops, node.comparators):
            if isinstance(op, (ast.In, ast.NotIn)):
                yield left, right
            left = right
    elif (isinstance(node, ast.Call) and node.args
          and isinstance(node.func, ast.Attribute)):
        on, method = node.func.value, node.func.attr
        if _name(on) == "re" and method in _PATTERN_SEARCHES:
            yield from ((node.args[0], a) for a in node.args[1:])
        else:
            if method in _TEXT_SEARCHES:
                yield node.args[0], on
            if method in _PATTERN_SEARCHES:
                yield on, node.args[0]


def _with_imported_helpers(source: str) -> ast.Module:
    """`source` with the module level of each `tests.` module it imports
    from, so a helper's value is followed into the helper."""
    tree = ast.parse(source)
    for node in list(ast.walk(tree)):
        if isinstance(node, ast.ImportFrom) and (
                node.module or "").startswith("tests."):
            path = TESTS.parent / (node.module.replace(".", "/") + ".py")
            if path.is_file():
                tree.body += [n for n in ast.parse(path.read_text()).body
                              if isinstance(n, (ast.Assign, *_FUNCTIONS))]
    return tree


def _spelled(source: str, spelling: Callable[[ast.AST], bool | None],
             searched: Callable[[ast.AST], bool | None]) -> list[int]:
    """The lines of `source`, a test module, that search what `searched`
    knows for what `spelling` does."""
    own = ast.parse(source)
    if not any(spelling(n) for n in ast.walk(own)):
        return []
    n_own = len(own.body)
    tree = _with_imported_helpers(source)
    flow = _Flow(tree)
    return sorted({
        node.lineno for stmt in tree.body[:n_own] for node in ast.walk(stmt)
        for needle, text in _searches(node)
        if flow.holds(needle, spelling, building=True)
        and flow.holds(text, searched)})


def _spelled_calls(source: str) -> list[int]:
    """The lines that search leerie's source for a call by its spelling."""
    return _spelled(source, _spelling, _is_leeries_source)


def _spelled_traps(source: str) -> list[int]:
    """The lines that search a shell script for a trap by its spelling."""
    return _spelled(source, _trap_spelling, _is_a_shell_script)


def _in_every_test(rule: Callable[[str], list[int]]) -> list[str]:
    return [f"{path.relative_to(TESTS.parent)}:{line}"
            for path in sorted(TESTS.rglob("*.py"))
            for line in rule(path.read_text())]


@pytest.mark.repo_guard
def test_no_test_finds_a_call_by_its_spelling() -> None:
    found = _in_every_test(_spelled_calls)
    assert not found, (
        "these tests search leerie's source for a call by its spelling, "
        "which a designed change respells (`f(a)` -> `_off_loop(f, a)`). "
        "Run the behaviour, or find the call by what it calls: "
        "tests/source_calls.py (docs/TESTING.md *A test pins behaviour*):\n"
        + "\n".join(found))


@pytest.mark.repo_guard
def test_no_test_finds_a_trap_by_its_spelling() -> None:
    found = _in_every_test(_spelled_traps)
    assert not found, (
        "these tests search a shell script for its `trap` line, whose words "
        "a designed change moves into a function. Run the exit "
        "(tests/test_every_launch_exit.py), or ask bash which traps it holds "
        "(`trap -p`; docs/TESTING.md *A test pins behaviour*):\n"
        + "\n".join(found))


# --- the rule sees each shape of search, and only leerie's source ----------

_HEAD = """\
import ast, inspect, re, subprocess
from pathlib import Path
import leerie, pytest
PY = Path("repo") / "orchestrator" / "leerie.py"
"""

_SPELLED = {
    "membership": """
def t():
    src = inspect.getsource(leerie.preflight)
    assert "phase_plan(" in src""",
    "absence": """
def t():
    assert "phase_plan(" not in inspect.getsource(leerie.preflight)""",
    "a slice": """
def t():
    src = PY.read_text()[10:]
    src.index("await phase_plan(")""",
    "a helper": """
def h():
    return PY.read_text()
def t():
    h().count("phase_plan(task")""",
    "a fixture": """
@pytest.fixture
def src():
    return PY.read_text()
def t(src):
    assert "phase_plan(" in src""",
    "a loop": """
def t():
    src = inspect.getsource(leerie)
    for needle in ("a", "phase_plan("):
        assert needle in src""",
    "a parametrized needle": """
@pytest.mark.parametrize("fn, needle", [("main", "phase_plan(")])
def t(fn, needle):
    assert needle in PY.read_text()""",
    "a pattern": r"""
def t():
    re.search(r"await phase_plan\(", inspect.getsource(leerie))""",
    "a compiled pattern": r"""
R = re.compile(r"phase_plan\(")
def t():
    R.search(inspect.getsource(leerie))""",
    "an unparsed tree": """
def t():
    body = ast.unparse(ast.parse(PY.read_text()))
    assert "phase_plan(" in body""",
    "a method": """
def t():
    assert "st.save()" in inspect.getsource(leerie.main)""",
    "the module's file": """
def t():
    src = Path(leerie.__file__).read_text()
    src.find("phase_plan(")""",
    "an attribute": """
class T:
    SRC = inspect.getsource(leerie.main)
    def t(self):
        assert "phase_plan(" in self.SRC""",
    "a line of it": """
def t():
    assert any("phase_plan(" in ln for ln in PY.read_text().splitlines())""",
    "a list of it": """
def t():
    out = []
    for ln in PY.read_text().splitlines():
        out.append(ln)
    assert "phase_plan(" in "".join(out)""",
    "a class": """
def t():
    assert "st = State(root" in inspect.getsource(leerie.main)""",
    "an imported module's function": """
def t():
    assert "shutil.rmtree(" not in inspect.getsource(leerie.main)""",
    "a pattern of one": r"""
def t():
    re.findall(r"asyncio\.create_subprocess_exec\((.*?)\)",
               inspect.getsource(leerie))""",
    "the dispatcher's own spelling": """
def t():
    assert "_off_loop(phase_plan, 1" in inspect.getsource(leerie)""",
}

_NOT_SPELLED = {
    "a process's output": """
def t():
    out = subprocess.run(["x"], text=True).stdout
    assert "phase_plan(" in out""",
    "leerie's output": """
def t(capsys):
    leerie.main()
    assert "phase_plan(" in capsys.readouterr().err""",
    "a prompt": """
def t():
    assert "phase_plan(" in leerie._load_prompt("x")""",
    "a def": """
def t():
    inspect.getsource(leerie).index("def phase_plan(")""",
    "a class definition": """
def t():
    inspect.getsource(leerie).index("class HeldOutSandbox(")""",
    "a statement that calls nothing": """
def t():
    assert "if not skip_smoke" in inspect.getsource(leerie)""",
    "a value's own method": """
def t():
    assert 'os.environ.get("X")' in inspect.getsource(leerie)
    assert "reaper_task.cancel()" in inspect.getsource(leerie)""",
    "another file": """
def t():
    doc = Path(leerie.__file__).parent.parent / "docs" / "DESIGN.md"
    assert "phase_plan(" in doc.read_text()""",
    "a fixture's function of a nested name": """
def t():
    assert "add(2, 3)" in inspect.getsource(leerie)""",
    "the finder": """
def t():
    call_at(inspect.getsource(leerie), "phase_plan")""",
}


@pytest.mark.parametrize("shape", _SPELLED)
def test_a_spelled_call_is_found(shape: str) -> None:
    assert _spelled_calls(_HEAD + _SPELLED[shape]), shape


@pytest.mark.parametrize("shape", _NOT_SPELLED)
def test_nothing_else_is_taken_for_one(shape: str) -> None:
    assert _spelled_calls(_HEAD + _NOT_SPELLED[shape]) == [], shape


_SHELL_HEAD = """\
import re, subprocess
from pathlib import Path
REPO = Path("repo")
LAUNCHER = REPO / "leerie"
LIB = REPO / "scripts" / "remote" / "lib.sh"
"""

_SPELLED_TRAPS = {
    "its arms": """
def t():
    assert "_end; exit 130' INT" in LAUNCHER.read_text()""",
    "the line it is on": """
def t():
    lines = LAUNCHER.read_text().splitlines()
    ln = [l for l in lines if l.strip().startswith("trap '")][0]""",
    "a line by its signal": """
def t():
    lines = LAUNCHER.read_text().splitlines()
    ln = [l for l in lines if "_end" in l and "EXIT" in l][0]""",
    "a built line": """
def t():
    for fn in ("a", "b"):
        assert f"trap '{fn} exit' EXIT" in LIB.read_text()""",
    "a pattern": r"""
def t():
    body = re.search("x", LIB.read_text()).group(0)
    assert not re.search(r"\btrap\b.*\bEXIT\b", body)""",
}

_NOT_SPELLED_TRAPS = {
    "the traps bash holds": """
def t():
    r = subprocess.run(["bash", "-c", f". {LIB}; trap -p"], text=True)
    assert r.stdout.startswith("trap -- ")""",
    "a script that sets one": """
def t():
    subprocess.run(["bash", "-c", "trap 'x' EXIT; " + LIB.read_text()])""",
    "prose": """
def t():
    assert "the trap that a run sets" in LAUNCHER.read_text()""",
    "another file": """
def t():
    assert "trap '" in (REPO / "docs" / "DESIGN.md").read_text()""",
}


@pytest.mark.parametrize("shape", _SPELLED_TRAPS)
def test_a_spelled_trap_is_found(shape: str) -> None:
    assert _spelled_traps(_SHELL_HEAD + _SPELLED_TRAPS[shape]), shape


@pytest.mark.parametrize("shape", _NOT_SPELLED_TRAPS)
def test_no_other_search_is_taken_for_one(shape: str) -> None:
    assert _spelled_traps(_SHELL_HEAD + _NOT_SPELLED_TRAPS[shape]) == [], shape
