"""A forbidden suite's replacement runs the tests nearest each change by
name, never every importer of a changed file (DESIGN §9 *A command the task
forbids*, #591).

The repository here has one module, `core.py`, that EVERY test file
imports: import coupling covers the whole suite, so a replacement over the
coupled tests is the forbidden suite under another spelling. These run the
real `_measure_axes`, `_scoped_test_replacement` and `_name_coupled_tests`
over a real git repository; only the command itself (`_measure_blt`) and
the install are stubbed, to record what would run.
"""
from __future__ import annotations

import asyncio
import types

import pytest

from tests.conftest import HAS_TREESITTER, measure_run_dir
from tests.conftest import run_git_out as _git

pytestmark = pytest.mark.skipif(
    not HAS_TREESITTER, reason="no working tree-sitter parser on this host")

CMD = "python3 -m pytest tests -n 4 --timeout=600"
SCOPED = "python3 -m pytest {test_files} -q -n 4 --timeout=600"
SUITE = [{"command": CMD, "scope": "whole_suite", "test_roots": ["tests"]}]

CORE = '''import os


def area(w, h):
    return w * h


def perimeter(w, h):
    return 2 * (w + h)


def report(w, h):
    return f"{area(w, h)} {perimeter(w, h)}"


LIMIT = 10
'''

TESTS = {
    "tests/test_area.py": "from core import area\n\n"
                          "def test_area():\n    assert area(2, 3) == 6\n",
    "tests/test_perimeter.py": "from core import perimeter\n\n"
                               "def test_p():\n"
                               "    assert perimeter(2, 3) == 10\n",
    "tests/test_report.py": "import core\n\n"
                            "def test_r():\n"
                            "    assert core.report(2, 3) == '6 10'\n",
    "tests/test_limit.py": "from core import LIMIT, area\n\n"
                           "def test_l():\n"
                           "    assert area(LIMIT, 1) == 10\n",
    # Imports nothing and names no definition: it reads the file, so no
    # name can narrow it, and it runs on every change to core.py.
    "tests/test_guard.py": "def test_g():\n"
                           "    assert 'TODO' not in open('core.py').read()\n",
}
GUARD = "tests/test_guard.py"


def _repo(tmp_path, change: dict[str, str]):
    root = tmp_path / "repo"
    files = {".leerie/config.toml": f'test = "{CMD}"\n'
                                    f'test_scoped = "{SCOPED}"\n',
             "core.py": CORE, **TESTS}
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)
    _git(root, "init", "-q", "-b", "main")
    _git(root, "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A")
    _git(root, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm",
         "base")
    base = _git(root, "rev-parse", "HEAD")
    for rel, text in change.items():
        (root / rel).write_text(text)
    _git(root, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qam",
         "change")
    return root, base


def _measure(leerie, tmp_path, monkeypatch, change: dict[str, str]):
    root, base = _repo(tmp_path, change)
    leerie._SOURCE_GRAPHS.clear()
    ran: list[str] = []

    async def fake_measure_blt(axis, cmd, tree, **kw):
        ran.append(cmd)
        return {"ran": True, "measured": True, "passed": True,
                "summary": "", "command": cmd}

    async def no_deps(*a, **k):
        return True

    monkeypatch.setattr(leerie, "_measure_blt", fake_measure_blt)
    monkeypatch.setattr(leerie, "_ensure_worktree_deps", no_deps)
    st = types.SimpleNamespace(
        data={"verbosity": "quiet",
              "conformance": {"_baseline": {"sha": base}},
              "process_constraints": {"entries": SUITE}},
        save=lambda: None, run_id="r1", repo_root=root,
        run_dir=measure_run_dir(root, beside=True))
    res = asyncio.run(leerie._measure_axes(
        str(root), {"tests": CMD}, st, dict(leerie.DEFAULT_CAPS),
        log_path=tmp_path / "l.log", verbosity="quiet", memo=False))
    return ran, res["tests"], st


def _files(cmd: str) -> set[str]:
    return {w for w in cmd.split() if w.startswith("tests/")}


def test_coupling_selects_the_whole_suite(leerie, tmp_path):
    """The premise: file coupling (imports, and the guard's text) selects
    every test file — the replacement on origin/main ran all of them."""
    root, base = _repo(tmp_path, {"core.py": CORE.replace(
        "return w * h", "return h * w")})
    leerie._SOURCE_GRAPHS.clear()
    head = _git(root, "rev-parse", "HEAD")
    assert set(leerie._coupled_test_files(root, head, ["core.py"])) == set(
        TESTS)


def test_a_changed_function_runs_only_the_tests_naming_it(
        leerie, tmp_path, monkeypatch):
    ran, rec, st = _measure(leerie, tmp_path, monkeypatch, {
        "core.py": CORE.replace("return w * h", "return h * w")})
    (cmd,) = ran
    assert _files(cmd) == {"tests/test_area.py", "tests/test_limit.py",
                           GUARD}
    # The repo's own CI form, from its scoped template: parallel and bounded.
    assert cmd == ("python3 -m pytest tests/test_area.py tests/test_guard.py "
                   "tests/test_limit.py -q -n 4 --timeout=600")
    rep = rec["scoped_replacement"]
    assert rep["coupled"] == {"tests/test_area.py": ["area"],
                              GUARD: ["core.py"],
                              "tests/test_limit.py": ["area"]}
    assert rep["not_run"] == 2
    # The narrowing is listed, never silent.
    (entry,) = st.data["needs_human_verification"]
    assert entry["source"] == "regression_check"
    assert entry["detail"].startswith("Run by hand or in CI the 2 test "
                                      "file(s)")
    assert entry["detail"].endswith(
        "Not run: tests/test_perimeter.py, tests/test_report.py")


def test_a_name_no_test_holds_runs_the_tests_naming_its_nearest_caller(
        leerie, tmp_path):
    """`perimeter` is named by its own test; a change to it does not run
    `report`'s. A change to a helper no test names reaches the tests of
    the caller that names it: the first ring any test names."""
    core = CORE.replace("def report(w, h):",
                        "def _fmt(a, b):\n    return f'{a} {b}'\n\n\n"
                        "def report(w, h):").replace(
        'return f"{area(w, h)} {perimeter(w, h)}"',
        "return _fmt(area(w, h), perimeter(w, h))")
    root, _base = _repo(tmp_path, {"core.py": core})
    head = _git(root, "rev-parse", "HEAD")
    (root / "core.py").write_text(core.replace("f'{a} {b}'", "f'{a} {b}' "))
    _git(root, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qam",
         "change helper")
    new = _git(root, "rev-parse", "HEAD")
    leerie._SOURCE_GRAPHS.clear()
    got = leerie._name_coupled_tests(root, head, new, ["core.py"])
    assert got == {"tests/test_report.py": ["_fmt"], GUARD: ["core.py"]}


def test_a_changed_binding_runs_the_tests_naming_it(
        leerie, tmp_path, monkeypatch):
    ran, rec, _st = _measure(leerie, tmp_path, monkeypatch, {
        "core.py": CORE.replace("LIMIT = 10", "LIMIT = 11")})
    (cmd,) = ran
    assert _files(cmd) == {"tests/test_limit.py", GUARD}
    assert rec["scoped_replacement"]["coupled"] == {
        GUARD: ["core.py"], "tests/test_limit.py": ["LIMIT"]}


def test_a_name_nothing_reaches_falls_back_to_the_importers(
        leerie, tmp_path):
    """A binding no test and no definition names is reached some way no
    name shows: every test coupled to the file stays coupled, as before."""
    root, base = _repo(tmp_path, {"core.py": CORE + "UNUSED = 1\n"})
    leerie._SOURCE_GRAPHS.clear()
    head = _git(root, "rev-parse", "HEAD")
    got = leerie._name_coupled_tests(root, base, head, ["core.py"])
    assert got == {t: ["core.py"] for t in TESTS}


def test_a_selection_holding_every_test_file_is_never_run(
        leerie, tmp_path, monkeypatch):
    ran, rec, st = _measure(leerie, tmp_path, monkeypatch, {
        "core.py": CORE + "UNUSED = 1\n"})
    assert ran == []
    assert rec["ran"] is False and rec["measured"] is False
    assert rec["skip_kind"] == "forbidden_whole_suite_selection"
    (entry,) = st.data["needs_human_verification"]
    assert entry["source"] == "regression_check"
    assert "all 5 test files" in entry["detail"]


def test_a_comment_names_nothing(leerie, tmp_path):
    """Only the guard, which reads the file's text, is still coupled."""
    root, base = _repo(tmp_path, {"core.py": CORE.replace(
        "LIMIT = 10", "# the cap\nLIMIT = 10")})
    leerie._SOURCE_GRAPHS.clear()
    head = _git(root, "rev-parse", "HEAD")
    assert leerie._name_coupled_tests(root, base, head, ["core.py"]) == {
        GUARD: ["core.py"]}


def test_a_method_and_a_decorated_function_are_named(leerie, tmp_path):
    src = ("def deco(f):\n    return f\n\n\n"
           "@deco\ndef wrapped():\n    return 1\n\n\n"
           "class Box:\n    def size(self):\n        return 2\n")
    units = leerie._code_units("m.py", src)
    # The decorator line sits outside the def's span: its statement's def.
    assert leerie._line_names(units, [5]) == {"wrapped"}
    # A method's body names the method and its class.
    assert leerie._line_names(units, [12]) == {"Box", "size"}
    # A blank line names nothing.
    assert leerie._line_names(units, [3]) == set()


def test_a_file_no_parser_reads_has_unknown_names(leerie):
    """No language detected: None, so its file couples as before."""
    assert leerie._code_units("notes.unknownext", "x = 1\n") is None
