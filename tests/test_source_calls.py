"""`tests/source_calls.py` finds a call by what it calls.

Every test that pins where leerie calls something rests on these helpers
(`tests/test_calls_are_found_by_what_they_call.py`), so each reading is held
here: a dispatched call is the call, prose is none, and a slice of source
reads as it does in the whole.
"""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

from tests.source_calls import (
    assigned_to, call_at, call_offsets, has_code, if_testing, raises)
from tests.source_strip import without_text

LEERIE_PY = Path(__file__).resolve().parent.parent / "orchestrator/leerie.py"


@pytest.mark.parametrize("call", [
    "f(st, x)", "await f(st, x)", "_off_loop(f, st, x)",
    "await _off_loop(f, st, x)", "await _off_loop(\n    f,\n    st, x)",
    "mod.f(st, x)", "f(st,\n  x)"])
def test_a_call_is_found_however_it_is_reached(call: str) -> None:
    src = f"a = 1\nb = {call}\n"
    assert call_offsets(src, "f") == [src.index(call)]
    assert call_offsets(src, "f", "st", "x") == [src.index(call)]
    assert call_offsets(src, "f", "x") == []


@pytest.mark.parametrize("text", [
    "# f(x)", "'f(x)'", '"""\nf(x)\n"""', "def f(x): pass",
    "async def f(x): pass", "class f(B): pass", "g(f)", "ff(x)",
    'f"{n} f(s)"', "_off_loop(g, f)",
    r"'it\'s f(x)'"])
def test_what_is_no_call_is_not_found(text: str) -> None:
    assert call_offsets(text, "f") == []


@pytest.mark.parametrize("text, at", [
    ('log(f"{f(x)} f(s)")', 7), ("log(f\"{d['k']:>{f(1)}} f(s)\")", 16),
    ('log(f"{{f(1)}} {a!r:>9} {f(2)}")', 25), ('p(f"""\n{f(x)}""")', 8)])
def test_a_replacement_field_is_code_and_the_rest_is_text(
        text: str, at: int) -> None:
    assert call_offsets(text, "f") == [at]


def test_a_receiver_and_a_keyword_are_pinned_when_given() -> None:
    src = "run(1)\nasyncio.run(main(), debug=True)\n"
    assert len(call_offsets(src, "run")) == 2
    assert call_offsets(src, "asyncio.run") == [7]
    assert call_offsets(src, "run", debug="True") == [7]
    assert call_offsets(src, "run", debug="False") == []


def test_calls_are_searched_from_an_offset_and_missing_ones_named() -> None:
    src = "f(1); g(); f(2)"
    assert call_at(src, "f", start=1) == 11
    with pytest.raises(AssertionError, match=r"no call of f\(3\)"):
        call_at(src, "f", "3")


def test_a_call_cut_short_has_no_arguments_to_match() -> None:
    assert call_offsets("f(a, b", "f") == [0]
    assert call_offsets("f(a, b", "f", "a") == []


def test_code_is_matched_whatever_its_layout_and_dispatch() -> None:
    src = ("async def g():\n    x['k'] = (\n        await _off_loop(f, 1))\n"
           "    if a and await _off_loop(h, x):\n        return {'a': f(1),"
           " 'b': 2}\n")
    assert has_code(src, "x['k'] = f(1)")
    assert not has_code(src, "x['j'] = f(1)")
    assert has_code(src, "{'a': f(1)}")
    assert not has_code(src, "{'b': f(1)}")
    assert assigned_to(src, "f", "1") == {"x['k']"}
    assert assigned_to(src, "h") == set()
    assert isinstance(if_testing(src, "a and h(x)").body[0], ast.Return)
    with pytest.raises(AssertionError, match="no `if h"):
        if_testing(src, "h(x)")


def test_a_raise_is_of_the_call_it_raises() -> None:
    assert raises("raise E(f(1)) from None", "E")
    assert not raises("raise E(f(1))", "f")
    assert not raises("x = E(1)", "E")


def test_leeries_own_source_reads_the_same_text_and_tree() -> None:
    """Over the real module, where a lexer's mistake would hide: the calls
    the text holds are the calls the tree holds, at the same offsets, and a
    function's source alone reads as it does in the whole."""
    src = LEERIE_PY.read_text()
    tree = ast.parse(src)
    lines, starts = src.splitlines(keepends=True), [0]
    for line in lines:
        starts.append(starts[-1] + len(line))
    awaited = {n.value: n for n in ast.walk(tree) if isinstance(n, ast.Await)}

    def offset(node: ast.expr) -> int:
        before = lines[node.lineno - 1].encode()[:node.col_offset]
        return starts[node.lineno - 1] + len(before.decode())

    held: dict[str, set[int]] = {
        "phase_plan": set(), "log": set(), "_decide_outcome": set(),
        "_warn_site_token_leaks": set()}
    for n in ast.walk(tree):
        if isinstance(n, ast.Call):
            called = n.func
            if getattr(called, "id", None) == "_off_loop":
                called = n.args[0]
            if getattr(called, "id", None) in held:
                held[called.id].add(offset(awaited.get(n, n)))
    for name, offsets in held.items():
        assert offsets and call_offsets(src, name) == sorted(offsets), name
    whole = without_text(src)
    for fn in tree.body:
        if isinstance(fn, ast.FunctionDef) and fn.lineno % 20 == 0:
            a, b = starts[fn.lineno - 1], starts[fn.end_lineno]
            assert without_text(src[a:b]) == whole[a:b], fn.name
