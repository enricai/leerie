"""A probe's case is read in any language (DESIGN §8 *A probe's case is read
in any language*, #1205).

Every gate that confirms a falsifier's probe reads the case's shape from its
syntax: where the case is, what it reaches, its assertions and its
statements. Until #1205 that shape came only from the TypeScript AST script,
which found a case only as a JS `it(`/`test(` call: a probe in any other
language was `case_not_found`, so no sample was ever confirmed and a false
done (mode 1) or a false no-work claim (mode 3) stood over a probe that fails.
`_case_shape_facts` reads it with one tree-sitter parse for the language the
path names, by node kinds every grammar shares, with no table of languages.

Covered here:
- the reader over thirteen frameworks: the case is found by the runner's name
  for it, and its assertion is the line the framework asserts on;
- the effects script over the real facts read: a `.js` probe holding JSX is a
  Node program (a clean TSX parse) whose read of the tree's source is seen,
  and a Python probe is none, with no effects;
- the real `_falsifier_gates` over real git, a real pytest run and the REAL
  facts read (`_probe_case_facts_placed`, its held-out sandbox, the effects
  script): a Python probe failing at its quoted assertion is confirmed, and
  one whose quoted line is a setup call is not. Only `claude_p` is never
  reached: `_falsifier_gates` is given the sample.
"""
from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest

from tests.conftest import HAS_TREESITTER
from tests.test_delivery_detection import (_checkout, _placed_facts, _repo,
                                           _st, _ts_dir)

needs_parser = pytest.mark.skipif(not HAS_TREESITTER,
                                  reason="tree-sitter unavailable")

# (path, source, the runner's full name of the case, the asserting line)
CASES = [
    ("tests/test_crates.py",
     "from crates import crates_needed\n\n\ndef test_probe():\n"
     "    n = crates_needed(7, 3)\n    assert n == 3\n", "test_probe", 6),
    ("tests/test_x.py",
     "import unittest\n\nclass T(unittest.TestCase):\n"
     "    def test_a(self):\n        x = f()\n        self.assertEqual(x, 1)\n",
     "tests.test_x.T.test_a", 6),
    ("tests/test_p.py",
     "import pytest\n\n@pytest.mark.parametrize('a', [1, 2])\n"
     "def test_p(a):\n    assert a > 1\n", "test_p[1]", 5),
    ("a_test.go",
     "package a\n\nimport (\n\t\"testing\"\n\t\"github.com/stretchr/testify/assert\"\n)\n\n"
     "func TestX(t *testing.T) {\n\tv := F()\n\tassert.Equal(t, 1, v)\n}\n",
     "TestX", 10),
    ("src/lib.rs",
     "#[test]\nfn adds() {\n    let v = f();\n    assert_eq!(v, 1);\n}\n",
     "tests::adds", 4),
    ("spec/a_spec.rb",
     "describe 'S' do\n  it 'does x' do\n    v = f\n    expect(v).to eq(1)\n"
     "  end\nend\n", "S does x", 4),
    ("src/test/java/ATest.java",
     "class ATest {\n  @Test\n  void adds() {\n    int v = f();\n"
     "    assertEquals(1, v);\n  }\n}\n", "ATest.adds", 5),
    ("test/x.test.js",
     "const test = require('node:test');\n"
     "const assert = require('node:assert');\n"
     "test('adds', () => {\n  assert.strictEqual(f(), 1);\n});\n", "adds", 4),
    ("tests/ATest.php",
     "<?php\nclass ATest extends TestCase {\n  public function testAdds() {\n"
     "    $this->assertSame(1, f());\n  }\n}\n", "ATest::testAdds", 4),
    ("T.cs", "class T {\n  [Fact]\n  public void Adds() {\n"
     "    Assert.Equal(1, F());\n  }\n}\n", "T.Adds", 4),
    ("T.kt", "class T {\n  @Test fun adds() {\n    assertEquals(1, f())\n"
     "  }\n}\n", "T.adds", 3),
    ("T.swift", "final class T: XCTestCase {\n  func testAdds() {\n"
     "    XCTAssertEqual(f(), 1)\n  }\n}\n", "T.testAdds", 3),
    ("test/t_test.exs", "defmodule T do\n  use ExUnit.Case\n"
     "  test \"adds\" do\n    assert f() == 1\n  end\nend\n", "test adds", 4),
]


@needs_parser
@pytest.mark.parametrize("path,src,case,line", CASES,
                         ids=[c[0] for c in CASES])
def test_the_case_and_its_assertion_are_read_in_any_language(
        leerie, path, src, case, line):
    facts = leerie._case_shape_facts(path, src, case)
    assert "error" not in facts, facts
    assert facts["asserts"] == [{"start": line, "end": line}]
    # The asserting line is in the case's reachable code, and the case's
    # statements carry it: the quoted-assertion and at-assertion gates read
    # both.
    assert src.splitlines()[line - 1].strip() in " ".join(facts["reach_src"])
    assert any(s["start"] <= line <= s["end"] for s in facts["steps"])


@needs_parser
def test_a_name_no_case_of_the_file_bears_is_not_found(leerie):
    facts = leerie._case_shape_facts(
        "tests/test_crates.py", CASES[0][1], "test_something_else")
    assert facts["error"] == "case_not_found"
    assert "test_probe" in facts["titles"]


@needs_parser
def test_a_sibling_cases_locals_are_not_reached(leerie):
    """Reach follows names only to definitions visible from the case: a
    local of another case bearing a name the case uses is not its code."""
    src = ("def helper():\n    return 1\n\n\n"
           "def test_a():\n    assert helper() == 1\n\n\n"
           "def test_b():\n    helper = 2\n    assert helper == 2\n")
    facts = leerie._case_shape_facts("tests/test_h.py", src, "test_a")
    assert facts["asserts"] == [{"start": 6, "end": 6}]
    assert [r.splitlines()[0] for r in facts["reach_src"]] == [
        "def test_a():", "def helper():"]


# === the Node-API effects are read wherever Node runs the file ============

JSX_IN_JS = ("import { readFileSync } from 'fs';\n"
             "it('renders', () => {\n"
             "  render(<App />);\n"
             "  expect(readFileSync('src/App.js', 'utf8')).toContain('x');\n"
             "});\n")


@needs_parser
def test_a_js_probe_holding_jsx_keeps_its_node_effects(leerie, tmp_path):
    """A `.js` test with JSX is no TypeScript but a clean TSX parse: still a
    Node program, so its read of the tree's source is seen and the coupling
    check reads it (R1). Taken for no program, its effects were empty."""
    ts = _ts_dir()
    if ts is None:
        pytest.skip("node or the typescript package unavailable")
    tree = tmp_path / "tree"
    (tree / "node_modules").mkdir(parents=True)
    os.symlink(ts, tree / "node_modules" / "typescript")
    src = tmp_path / "src.test.js"
    src.write_text(JSX_IN_JS)
    facts = _placed_facts(leerie, tmp_path, tree, src, "src/App.test.js",
                          "renders")
    assert "error" not in facts, facts
    assert facts.get("node_program") is not False, facts
    assert [r["lits"] for r in facts["reads"]] == [["src/App.js"]]
    assert facts["asserts"] == [{"start": 4, "end": 4}]


@needs_parser
def test_a_python_probe_has_no_node_effects(leerie, tmp_path):
    ts = _ts_dir()
    if ts is None:
        pytest.skip("node or the typescript package unavailable")
    tree = tmp_path / "tree"
    (tree / "node_modules").mkdir(parents=True)
    os.symlink(ts, tree / "node_modules" / "typescript")
    src = tmp_path / "src_test.py"
    src.write_text(CASES[0][1])
    facts = _placed_facts(leerie, tmp_path, tree, src,
                          "tests/test_crates.py", "test_probe")
    assert facts["node_program"] is False
    assert facts["reads"] == [] and facts["imports"] == []
    assert facts["asserts"] == [{"start": 6, "end": 6}]


# === the real gates, a real pytest run, the real facts read ===============

PY_REL = "falsify_probe/test_add_probe.py"
PY_ITEM = "add(2, 3) returns 5, the sum of its arguments"
PY_PROBE = ("from calc import add\n\n\n"
            "def test_add_returns_the_sum():\n"
            "    add(1, 1)\n"
            "    assert add(2, 3) == 5\n")


def _gates(leerie, tmp_path, monkeypatch, quote: str, src: str) -> dict:
    ts = _ts_dir()
    if ts is None:
        pytest.skip("node or the typescript package unavailable")
    # The effects script loads `typescript` as the image's bundled copy.
    monkeypatch.setattr(leerie, "BUNDLED_TYPESCRIPT", Path(ts))
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    lane = _checkout(leerie, st, "falsifier-lane0", head, writer="falsifier")
    confirm = _checkout(leerie, st, "falsifier-confirm", head, writer=None)
    p = lane / PY_REL
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(src)
    res = {"verdict": "unmet_demonstrated", "probe_path": PY_REL,
           "case_name": "test_add_returns_the_sum", "assertion_quote": quote,
           "item_span_quote": "add(2, 3) returns 5", "entry_point": "add",
           "reason": "add subtracts"}
    return asyncio.run(leerie._falsifier_gates(
        st, dict(leerie.DEFAULT_CAPS), res=res, lane=lane,
        confirm_tree=confirm, sha=head, item_text=PY_ITEM,
        acc_paths=set(), label="t"))


@needs_parser
def test_a_python_probe_failing_at_its_assertion_is_confirmed(
        leerie, tmp_path, monkeypatch):
    """Before #1205 the facts read answered `case_not_found` for this probe,
    so `assertion_in_case` failed and the demonstration was discarded."""
    out = _gates(leerie, tmp_path, monkeypatch, "assert add(2, 3) == 5",
                 PY_PROBE)
    g = out["gates"]
    assert g.get("fails_under_bstar") is True, out
    assert g["facts_read"] is True, out
    assert g["assertion_in_case"] is True, g
    assert g["not_coupled"] is True, out.get("coupling")
    assert g["at_assertion"] is True, g
    assert out["confirmed"] is True, out


@needs_parser
def test_a_python_probe_quoting_its_setup_call_is_not_confirmed(
        leerie, tmp_path, monkeypatch):
    """The same probe whose setup call throws, quoted as its assertion: read
    from the real facts, the quote names no assertion."""
    out = _gates(leerie, tmp_path, monkeypatch, "add(None, 3)",
                 PY_PROBE.replace("add(1, 1)", "add(None, 3)"))
    g = out["gates"]
    assert g["fails_under_bstar"] is True and g["facts_read"] is True, out
    assert g["assertion_in_case"] is False
    assert g["at_assertion"] is False
    assert out["confirmed"] is False
