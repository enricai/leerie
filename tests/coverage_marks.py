"""Which caps, schemas and DESIGN §12 checks the behaviour tests execute.

A behaviour test declares what it executes with
`@pytest.mark.covers("cap:<name>" | "schema:<name>" | "check:<key>")`.
This module reads those marks from the test files (`collect`) and derives
the entries that exist from the code and the design doc (`expected_entries`),
so a guard can compare the two sets in both directions (`coverage_gaps`,
`doc_drift`, `stale_exemptions`).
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


def _disables(mark: ast.expr) -> bool:
    """Whether `mark` stops a test from proving anything: an unconditional
    skip, or an xfail that gives no reason or never runs the test."""
    func = mark.func if isinstance(mark, ast.Call) else mark
    args = mark.args if isinstance(mark, ast.Call) else []
    keywords = ({k.arg: k.value for k in mark.keywords}
                if isinstance(mark, ast.Call) else {})

    def literal(node: ast.expr | None, default: object) -> object:
        if node is None:
            return default
        return node.value if isinstance(node, ast.Constant) else node

    if _is_mark(func, "skip"):
        return True
    if _is_mark(func, "skipif"):
        condition = literal(args[0] if args else keywords.get("condition"), None)
        return condition is True
    if _is_mark(func, "xfail"):
        return (not literal(keywords.get("reason"), "")
                or literal(keywords.get("run"), True) is False)
    return False


def _body_skips(stmt: ast.AST) -> bool:
    """A `pytest.skip(...)` statement directly in a test's or module's body."""
    return any(
        isinstance(line, ast.Expr) and isinstance(line.value, ast.Call)
        and isinstance(line.value.func, ast.Attribute)
        and line.value.func.attr == "skip"
        and isinstance(line.value.func.value, ast.Name)
        and line.value.func.value.id == "pytest"
        for line in getattr(stmt, "body", []))


class _FileCollector:
    def __init__(self, rel_path: str, found: dict[str, set[str]],
                 live: dict[str, set[str]],
                 aliases: dict[str, ast.expr]) -> None:
        # Module-level `name = <expr>`, so `@name` is judged as `<expr>`.
        self.aliases = aliases
        self.rel_path = rel_path
        self.found = found
        self.live = live
        self.read: set[ast.AST] = set()

    def _off(self, mark: ast.expr) -> bool:
        if isinstance(mark, ast.Name):
            mark = self.aliases.get(mark.id, mark)
        return _disables(mark)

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

    def _decorator_entries(
            self, decorator: ast.expr) -> list[tuple[str, bool]]:
        """(entry, whether its own `pytest.param` case is disabled)."""
        if not (isinstance(decorator, ast.Call)
                and _is_mark(decorator.func, "parametrize")):
            return [(entry, False) for entry in self._entries(decorator)]
        # Marks on individual cases: pytest.param(..., marks=...).
        argvalues = decorator.args[1:2] + [
            k.value for k in decorator.keywords if k.arg == "argvalues"]
        entries: list[tuple[str, bool]] = []
        for value in argvalues:
            for case in _elements(value):
                if not isinstance(case, ast.Call):
                    continue
                for keyword in case.keywords:
                    if keyword.arg == "marks":
                        marks = _elements(keyword.value)
                        off = any(self._off(mark) for mark in marks)
                        for mark in marks:
                            entries += [(e, off) for e in self._entries(mark)]
        return entries

    def walk(self, body: list[ast.stmt], prefix: str,
             inherited: list[str], own: list[str],
             disabled: bool = False) -> int:
        """Attribute the marks to the tests in `body`; return how many
        there are. `own` are the marks written on this class or module."""
        tests = 0
        for stmt in body:
            if (isinstance(stmt, ast.Assign)
                    and any(isinstance(t, ast.Name) and t.id == "pytestmark"
                            for t in stmt.targets)):
                for mark in _elements(stmt.value):
                    own = own + self._entries(mark)
                    disabled = disabled or self._off(mark)

        for stmt in body:
            if isinstance(stmt, ast.ClassDef):
                is_test = stmt.name.startswith("Test")
            elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                is_test = stmt.name.startswith("test_")
            else:
                continue
            if not is_test:
                continue  # a mark here stays unread and is reported
            marks: list[tuple[str, bool]] = []
            for decorator in stmt.decorator_list:
                marks += self._decorator_entries(decorator)
            off = (disabled or _body_skips(stmt)
                   or any(self._off(d) for d in stmt.decorator_list))
            node_id = f"{prefix}::{stmt.name}"
            if isinstance(stmt, ast.ClassDef):
                tests += self.walk(stmt.body, node_id, inherited + own,
                                   [entry for entry, _ in marks], off)
            else:
                tests += 1
                for entry, case_off in (
                        [(e, False) for e in inherited + own] + marks):
                    self.found.setdefault(entry, set()).add(node_id)
                    if not (off or case_off):
                        self.live.setdefault(entry, set()).add(node_id)
        if own and not tests:
            raise ValueError(
                f"{prefix}: covers mark {own} applies to no test written here")
        return tests


def collect(tests_dir: Path = TESTS_DIR,
            live_only: bool = False) -> dict[str, list[str]]:
    """entry -> sorted node ids of the tests marked as covering it.

    Reads `test_*.py` directly under `tests_dir`. A node id names the test
    function, without a parameter suffix, including for a mark on one
    `pytest.param` case. A `covers` mark written where this cannot attribute
    it to a test raises, so none is silently dropped.

    `live_only` leaves out tests that are skipped or xfail without a reason.
    """
    found: dict[str, set[str]] = {}
    live: dict[str, set[str]] = {}
    for path in sorted(tests_dir.glob("test_*.py")):
        source = path.read_text(encoding="utf-8")
        if "covers" not in source:
            continue
        tree = ast.parse(source, filename=str(path))
        aliases = {t.id: s.value for s in tree.body if isinstance(s, ast.Assign)
                   for t in s.targets if isinstance(t, ast.Name)}
        collector = _FileCollector(f"{tests_dir.name}/{path.name}", found, live,
                                   aliases)
        # A module-level `pytest.skip(...)` disables the whole file.
        collector.walk(tree.body, collector.rel_path, [], [],
                       _body_skips(tree))
        unread = sorted(node.lineno for node in ast.walk(tree)
                        if _is_mark(node, "covers")
                        and node not in collector.read)
        if unread:
            raise ValueError(
                f"{collector.rel_path}: covers mark on line(s) {unread} is not "
                "on a test function, test class, pytestmark or a pytest.param "
                "written inside parametrize")
    chosen = live if live_only else found
    return {entry: sorted(ids) for entry, ids in sorted(chosen.items())}


def coverage_gaps(prefix: str, expected: set[str], marked: set[str],
                  live: set[str]) -> tuple[list[str], list[str]]:
    """(entries with no live test, marks naming no entry) for one family.
    `prefix` is `cap:`, `schema:` or `check:`."""
    return (sorted(e for e in expected - live if e.startswith(prefix)),
            sorted(m for m in marked - expected if m.startswith(prefix)))


def doc_rows(testing_text: str) -> dict[str, list[str]]:
    """entry -> node ids, as the tables under `## Entry-to-test map` list
    them."""
    _, found, section = testing_text.partition("\n## Entry-to-test map\n")
    if not found:
        raise ValueError("no '## Entry-to-test map' heading")
    rows: dict[str, list[str]] = {}
    for line in section.split("\n## ")[0].splitlines():
        row = re.match(r"\| `((?:cap|schema|check):[^`]+)` \|(.*)\|$", line)
        if not row:
            continue
        entry, cell = row.groups()
        if entry in rows:
            raise ValueError(f"{entry} has two rows")
        rows[entry] = sorted(re.findall(r"`([^`]+)`", cell))
    return rows


def doc_drift(prefix: str, rows: dict[str, list[str]],
              collected: dict[str, list[str]]) -> list[str]:
    """The entries of one family whose documented tests are not the
    collected ones, a missing or extra row included."""
    return sorted(e for e in set(rows) | set(collected)
                  if e.startswith(prefix) and rows.get(e) != collected.get(e))


def stale_exemptions(design_text: str,
                     exemptions: dict[str, str] | None = None) -> list[str]:
    """Exemptions that name no §12 key or give no reason."""
    if exemptions is None:
        exemptions = CHECK_EXEMPTIONS
    keys = set(section12_keys(design_text))
    return sorted(k for k, why in exemptions.items()
                  if k not in keys or not why.strip())
