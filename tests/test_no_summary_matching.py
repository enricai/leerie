"""No reader infers meaning from an axis result's `summary` text.

`summary` is prose for display. A reader that tests it (`startswith`, `in`,
`==`, regex) couples behaviour to wording — the 'timed out after' matching this
guard exists to keep out; typed fields (`timed_out`, `measured`, a reason) carry
meaning. The set of offending sites is DERIVED by AST from the source, not
listed by hand.
"""
from __future__ import annotations

import ast
import inspect
import textwrap

import orchestrator.leerie as L
from tests.source_strip import code_only

_STR_METHODS = {"startswith", "endswith", "find", "index", "count", "lower",
                "upper", "casefold", "strip", "partition", "split"}
_RE_FUNCS = {"match", "search", "fullmatch", "findall", "finditer", "sub", "split"}
_MATCH_METHODS = {"startswith", "endswith", "find", "index", "count"}


def _is_summary_read(n: ast.AST) -> bool:
    """`x["summary"]`, `x.get("summary")`, `x.summary`."""
    if isinstance(n, ast.Subscript):
        k = n.slice
        return isinstance(k, ast.Constant) and k.value == "summary"
    if (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
            and n.func.attr == "get" and n.args
            and isinstance(n.args[0], ast.Constant)
            and n.args[0].value == "summary"):
        return True
    return isinstance(n, ast.Attribute) and n.attr == "summary"


def _reads_summary(expr: ast.AST, tainted: set[str]) -> bool:
    for n in ast.walk(expr):
        if _is_summary_read(n):
            return True
        if isinstance(n, ast.Name) and n.id in tainted:
            return True
    return False


def _is_trivial(n: ast.AST) -> bool:
    return isinstance(n, ast.Constant) and (n.value is None or n.value == "")


def scan(src: str) -> list[tuple[int, str]]:
    """(line, kind) for each place that tests a summary value."""
    tree = ast.parse(src)
    hits: list[tuple[int, str]] = []
    scopes = [n for n in ast.walk(tree)
              if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    seen: set[tuple[int, str]] = set()
    for scope in scopes:
        tainted: set[str] = set()
        # one-hop taint: `*summary*` names assigned from a summary read
        for n in ast.walk(scope):
            if isinstance(n, ast.Assign) and _reads_summary(n.value, set()):
                for t in n.targets:
                    # only a name that says what it holds: `res`/`out` are
                    # reused for unrelated values and would taint the scope
                    if isinstance(t, ast.Name) and "summary" in t.id:
                        tainted.add(t.id)
        for n in ast.walk(scope):
            if isinstance(n, ast.Compare):
                ops = n.ops
                parts = [n.left, *n.comparators]
                if any(isinstance(o, (ast.Eq, ast.NotEq, ast.In, ast.NotIn))
                       for o in ops):
                    for i, p in enumerate(parts):
                        if _reads_summary(p, tainted):
                            others = [q for j, q in enumerate(parts) if j != i]
                            if not all(_is_trivial(q) for q in others):
                                seen.add((n.lineno, "compare"))
            elif isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute):
                f = n.func
                if f.attr in _MATCH_METHODS and _reads_summary(f.value, tainted):
                    seen.add((n.lineno, f.attr))
                if (isinstance(f.value, ast.Name) and f.value.id == "re"
                        and f.attr in _RE_FUNCS
                        and any(_reads_summary(a, tainted) for a in n.args)):
                    seen.add((n.lineno, "re." + f.attr))
    hits = sorted(seen)
    return hits


def test_no_reader_matches_summary_text():
    src = code_only(inspect.getsource(L))
    hits = scan(src)
    assert not hits, (
        "summary is display-only; read a typed field instead. Sites: "
        + ", ".join(f"line {ln} ({k})" for ln, k in hits))


def test_scanner_flags_synthetic_offenders():
    snippets = [
        'def f(r):\n    return r["summary"].startswith("timed out after")\n',
        'def f(r):\n    return "timed out" in r.get("summary", "")\n',
        'def f(r):\n    summary_text = r["summary"]\n    return summary_text == "x"\n',
        'import re\ndef f(r):\n    return re.search("t", r["summary"])\n',
    ]
    for s in snippets:
        assert scan(s), s


def test_scanner_ignores_display_use():
    ok = ('def f(r, log):\n    log(f"x {r[\'summary\']}")\n'
          '    return r.get("summary") or "none", r["summary"] is None\n')
    assert scan(ok) == []
