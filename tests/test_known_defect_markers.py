"""A known defect's marker stands only while the defect's issue is open
(docs/TESTING.md *A known defect is a strict xfail that names its open
issue*, #1263).

The issue's state is read from history, since no test reaches the network: a
commit on this branch that closes the issue (`Fixes #N`, GitHub's closing
keywords) is there before the pull request merges.
"""
from __future__ import annotations

import ast
import re
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from tests.conftest import init_git_repo, run_git_at

_TESTS_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _TESTS_DIR.parent

_ISSUE = re.compile(r"#(\d+)\b")
_CLOSES = re.compile(
    r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?):? #(\d+)\b", re.IGNORECASE)


def _markers(source: str) -> list[tuple[int, list[int] | None]]:
    """Every xfail written in `source`, as (line, the issues it names); None
    for one that is not `xfail(strict=True, raises=..., reason="... #N ...")`.
    A bare `xfail`, a condition, `run=False` and the `pytest.xfail()` call
    all leave a marker that a fixed defect does not turn red."""
    tree = ast.parse(source)
    calls = {node.func: node for node in ast.walk(tree)
             if isinstance(node, ast.Call)}
    found: list[tuple[int, list[int] | None]] = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Attribute) and node.attr == "xfail"
                or isinstance(node, ast.Name) and node.id == "xfail"):
            continue
        call = calls.get(node)
        given = {k.arg: k.value for k in call.keywords} if call else {}
        strict, reason = (
            value.value if isinstance(value, ast.Constant) else None
            for value in (given.get("strict"), given.get("reason")))
        issues = ([int(n) for n in _ISSUE.findall(reason)]
                  if isinstance(reason, str) else [])
        well_formed = (call is not None and not call.args and strict is True
                       and set(given) == {"strict", "raises", "reason"}
                       and issues)
        found.append((node.lineno, issues if well_formed else None))
    return sorted(found, key=lambda marker: marker[0])


def _closed_by(repo: Path) -> dict[int, str]:
    """issue -> the first commit `HEAD` contains whose message closes it."""
    assert run_git_at(repo, "rev-parse",
                      "--is-shallow-repository") == "false", (
        "a shallow clone lacks the commits that close issues")
    closed: dict[int, str] = {}
    for commit in run_git_at(repo, "log", "--reverse",
                             "--format=%h%x00%B%x01", "HEAD").split("\x01"):
        sha, _, message = commit.strip().partition("\0")
        for issue in _CLOSES.findall(message):
            closed.setdefault(int(issue), sha)
    return closed


def _stale(tests_dir: Path, closed: dict[int, str]) -> list[str]:
    """What is wrong with each xfail beneath `tests_dir`."""
    problems = []
    for path in sorted(tests_dir.rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        if "xfail" not in source:
            continue
        for line, issues in _markers(source):
            where = f"{path.relative_to(tests_dir)}:{line}"
            if issues is None:
                problems.append(
                    f"{where}: write xfail(strict=True, raises=<the defect's "
                    "failure>, reason='... #<its open issue> ...')")
                continue
            problems += [
                f"{where}: {closed[n]} closes #{n}; lift the marker"
                for n in issues if n in closed]
    return problems


@pytest.mark.repo_guard
def test_every_xfail_waits_on_an_open_issue():
    closed = _closed_by(_REPO_ROOT)
    assert closed, "read no closed issue; the guard would pass on nothing"
    assert _stale(_TESTS_DIR, closed) == []


@pytest.mark.parametrize("marker, issues", [
    ("@pytest.mark.xfail(strict=True, raises=KeyError, reason='a (#7)')", [7]),
    ("@pytest.mark.xfail(strict=True, raises=KeyError,\n"
     "                   reason='#7 '\n"
     "                          'and #8')", [7, 8]),
    ("@pytest.mark.xfail", None),
    ("@pytest.mark.xfail()", None),
    ("@pytest.mark.xfail(raises=KeyError, reason='#7')", None),
    ("@pytest.mark.xfail(strict=False, raises=KeyError, reason='#7')", None),
    ("@pytest.mark.xfail(strict=True, reason='#7')", None),
    ("@pytest.mark.xfail(strict=True, raises=KeyError)", None),
    ("@pytest.mark.xfail(strict=True, raises=KeyError, reason='later')", None),
    ("@pytest.mark.xfail(strict=True, raises=KeyError, reason=WHY)", None),
    ("@pytest.mark.xfail(strict=True, raises=KeyError, reason='#7',\n"
     "                   run=False)", None),
    ("@pytest.mark.xfail(True, strict=True, raises=KeyError, reason='#7')",
     None),
    ("@pytest.mark.parametrize('v', [pytest.param(\n"
     "    1, marks=pytest.mark.xfail)])", None),
])
def test_a_marker_is_read_by_its_one_form(marker, issues):
    source = f"import pytest\n{marker}\ndef test_a(v=1):\n    pass\n"
    assert [named for _, named in _markers(source)] == [issues]


@pytest.mark.parametrize("statement", [
    "import pytest\ndef test_a():\n    pytest.xfail('#7')\n",
    "from pytest import xfail\ndef test_a():\n    xfail('#7')\n",
])
def test_an_xfail_raised_in_a_body_is_refused(statement):
    assert [named for _, named in _markers(statement)] == [None]


def test_a_marker_is_stale_once_a_commit_closes_its_issue(tmp_path):
    """Before the fix's commit the marker stands; with it, and from then on,
    it does not. A commit that only mentions an issue closes nothing."""
    repo = init_git_repo(tmp_path / "repo")
    tests_dir = repo / "tests"
    (tests_dir / "scenarios").mkdir(parents=True)
    (tests_dir / "scenarios" / "test_a.py").write_text(textwrap.dedent("""\
        import pytest

        @pytest.mark.xfail(strict=True, raises=KeyError, reason="a (#70)")
        def test_a():
            pass
        """))

    def commit(message: str) -> list[str]:
        run_git_at(repo, "commit", "-q", "--allow-empty", "-m", message)
        return _stale(tests_dir, _closed_by(repo))

    assert commit("pin #70, as #7 was\n\nFixes #7") == []
    [problem] = commit("the rule (Fixes #70) (#71)")
    sha = run_git_at(repo, "rev-parse", "--short", "HEAD")
    assert problem == (
        f"scenarios/test_a.py:3: {sha} closes #70; lift the marker")
    # A later commit that quotes the fix is not the one named.
    assert commit("undo part of 'Fixes #70'") == [problem]


def test_the_guard_selection_runs_every_marked_test(tmp_path):
    """`-m repo_guard` runs a marked test wherever it is, so the change that
    fixes its defect meets the red marker whatever its commit says."""
    (tmp_path / "test_synthetic.py").write_text(textwrap.dedent("""\
        import pytest

        def known(issue):
            return pytest.mark.xfail(strict=True, raises=KeyError,
                                     reason=f"#{issue}")

        @known(1)
        def test_fixed():
            pass

        @known(2)
        def test_open():
            raise KeyError

        @pytest.mark.parametrize("v", [1, pytest.param(2, marks=known(3))])
        def test_case(v):
            pass

        def test_unmarked():
            pass
        """))
    run = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
         "-p", "tests.conftest", "-c", str(_REPO_ROOT / "pytest.ini"),
         "--rootdir", str(tmp_path), "--basetemp", str(tmp_path / "bt"),
         "-m", "repo_guard", str(tmp_path / "test_synthetic.py")],
        cwd=_REPO_ROOT, capture_output=True, text=True)
    lines = run.stdout.splitlines()
    assert [line.split(" - ")[0].split("::")[-1] for line in lines
            if line.startswith("FAILED")] == ["test_fixed", "test_case[2]"], (
        run.stdout + run.stderr)
    assert "2 failed, 2 deselected, 1 xfailed" in lines[-1], run.stdout
