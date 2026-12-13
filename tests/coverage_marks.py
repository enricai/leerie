"""Which caps, schemas and DESIGN §12 checks the behaviour tests execute.

A behaviour test declares what it executes with
`@pytest.mark.covers("cap:<name>" | "schema:<name>" | "check:<key>")`.
This module reads those marks from the test files (`collect`) and derives
the entries that exist from the code and the design doc (`expected_entries`),
so a guard can compare the two sets in both directions.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path
from types import ModuleType

TESTS_DIR = Path(__file__).resolve().parent
DESIGN_MD = TESTS_DIR.parent / "docs" / "DESIGN.md"

# §12 keys that name no enforcement check, each with why.
CHECK_EXEMPTIONS: dict[str, str] = {
    "instruction-adherence-is-code-enforced":
        "container heading; its bullets are the checks and have their own keys",
    "opus-judgment-sonnet-workhorse-historical-now-sonnet-for-both":
        "records a model-tier choice; no check enforces it",
}

_BULLET_SLUG_WORDS = 10
_LAYER_LEAD_IN = re.compile(r"\*\*(L\d+ — [^*]+)\*\*")


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def section12_keys(design_text: str) -> list[str]:
    """Every §12 key, in document order, cut by markdown delimiters only:
    top-level `- ` bullets (slug of their leading words), `###`/`####`
    headings, and the `**L<n> — ...**` layer lead-ins."""
    lines = design_text.splitlines()
    start = next((i for i, line in enumerate(lines)
                  if line.startswith("## 12.")), None)
    if start is None:
        raise ValueError("no '## 12.' heading in the design text")

    keys: list[str] = []
    bullet: list[str] = []
    in_fence = False

    def end_bullet() -> None:
        if bullet:
            words = " ".join(bullet).replace("*", "").replace("`", "").split()
            keys.append(_slug(" ".join(words[:_BULLET_SLUG_WORDS])))
            bullet.clear()

    for number, line in enumerate(lines[start + 1:], start + 1):
        if line.lstrip().startswith("```"):
            end_bullet()
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        if line.startswith("## "):
            break
        if bullet and line.startswith("  ") and line.strip():
            bullet.append(line.strip())
            continue
        end_bullet()
        # A lead-in may wrap, so match against the line and the two after it.
        layer = line.startswith("**L") and _LAYER_LEAD_IN.match(
            " ".join(part.strip() for part in lines[number:number + 3]))
        if line.startswith("- "):
            bullet.append(line[2:])
        elif line.startswith(("### ", "#### ")):
            keys.append(_slug(line.lstrip("#")))
        elif layer:
            keys.append(_slug(layer.group(1)))
    end_bullet()

    duplicates = sorted({k for k in keys if keys.count(k) > 1})
    if duplicates:
        raise ValueError(f"§12 keys are not unique: {duplicates}")
    return keys


def check_keys(design_text: str) -> list[str]:
    """The §12 keys that need a behaviour test."""
    return [k for k in section12_keys(design_text) if k not in CHECK_EXEMPTIONS]


def expected_entries(leerie: ModuleType,
                     design_text: str | None = None) -> set[str]:
    """Every entry a behaviour test must cover, in `covers` mark spelling."""
    if design_text is None:
        design_text = DESIGN_MD.read_text(encoding="utf-8")
    return ({f"cap:{name}" for name in leerie.DEFAULT_CAPS}
            | {f"schema:{name}" for name in leerie.SCHEMAS}
            | {f"check:{key}" for key in check_keys(design_text)})


def _is_mark(node: ast.AST, name: str) -> bool:
    """`<...>.mark.<name>`, however `pytest` or `mark` was imported."""
    if not (isinstance(node, ast.Attribute) and node.attr == name):
        return False
    owner = node.value
    return ((isinstance(owner, ast.Attribute) and owner.attr == "mark")
            or (isinstance(owner, ast.Name) and owner.id == "mark"))


def _elements(node: ast.expr) -> list[ast.expr]:
    return list(node.elts) if isinstance(node, (ast.List, ast.Tuple)) else [node]


class _FileCollector:
    def __init__(self, rel_path: str, found: dict[str, set[str]]) -> None:
        self.rel_path = rel_path
        self.found = found
        self.read: set[ast.AST] = set()

    def _entries(self, expr: ast.expr) -> list[str]:
        """The entries `expr` names, if it is a `covers(...)` mark."""
        if not (isinstance(expr, ast.Call) and _is_mark(expr.func, "covers")):
            return []
        values = [a.value for a in expr.args
                  if isinstance(a, ast.Constant) and isinstance(a.value, str)]
        if not values or len(values) != len(expr.args) or expr.keywords:
            raise ValueError(
                f"{self.rel_path}:{expr.lineno}: covers() takes one or more "
                "string literals")
        self.read.add(expr.func)
        return values

    def _decorator_entries(self, decorator: ast.expr) -> list[str]:
        if not (isinstance(decorator, ast.Call)
                and _is_mark(decorator.func, "parametrize")):
            return self._entries(decorator)
        # Marks on individual cases: pytest.param(..., marks=...).
        argvalues = decorator.args[1:2] + [
            k.value for k in decorator.keywords if k.arg == "argvalues"]
        entries: list[str] = []
        for value in argvalues:
            for case in _elements(value):
                if not isinstance(case, ast.Call):
                    continue
                for keyword in case.keywords:
                    if keyword.arg == "marks":
                        for mark in _elements(keyword.value):
                            entries += self._entries(mark)
        return entries

    def walk(self, body: list[ast.stmt], prefix: str,
             inherited: list[str], own: list[str]) -> int:
        """Attribute the marks to the tests in `body`; return how many
        there are. `own` are the marks written on this class or module."""
        tests = 0
        for stmt in body:
            if (isinstance(stmt, ast.Assign)
                    and any(isinstance(t, ast.Name) and t.id == "pytestmark"
                            for t in stmt.targets)):
                for mark in _elements(stmt.value):
                    own = own + self._entries(mark)

        for stmt in body:
            if isinstance(stmt, ast.ClassDef):
                is_test = stmt.name.startswith("Test")
            elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                is_test = stmt.name.startswith("test_")
            else:
                continue
            if not is_test:
                continue  # a mark here stays unread and is reported
            marks: list[str] = []
            for decorator in stmt.decorator_list:
                marks += self._decorator_entries(decorator)
            node_id = f"{prefix}::{stmt.name}"
            if isinstance(stmt, ast.ClassDef):
                tests += self.walk(stmt.body, node_id, inherited + own, marks)
            else:
                tests += 1
                for entry in inherited + own + marks:
                    self.found.setdefault(entry, set()).add(node_id)
        if own and not tests:
            raise ValueError(
                f"{prefix}: covers mark {own} applies to no test written here")
        return tests


def collect(tests_dir: Path = TESTS_DIR) -> dict[str, list[str]]:
    """entry -> sorted node ids of the tests marked as covering it.

    Reads `test_*.py` directly under `tests_dir`. A node id names the test
    function, without a parameter suffix, including for a mark on one
    `pytest.param` case. A `covers` mark written where this cannot attribute
    it to a test raises, so none is silently dropped.
    """
    found: dict[str, set[str]] = {}
    for path in sorted(tests_dir.glob("test_*.py")):
        source = path.read_text(encoding="utf-8")
        if "covers" not in source:
            continue
        tree = ast.parse(source, filename=str(path))
        collector = _FileCollector(f"{tests_dir.name}/{path.name}", found)
        collector.walk(tree.body, collector.rel_path, [], [])
        unread = sorted(node.lineno for node in ast.walk(tree)
                        if _is_mark(node, "covers")
                        and node not in collector.read)
        if unread:
            raise ValueError(
                f"{collector.rel_path}: covers mark on line(s) {unread} is not "
                "on a test function, test class, pytestmark or a pytest.param "
                "written inside parametrize")
    return {entry: sorted(ids) for entry, ids in sorted(found.items())}
