"""A forbidden suite's replacement runs the tests of what changed, never
every importer of a changed file (DESIGN §9 *A command the task forbids*,
#591).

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

from tests.conftest import HAS_TREESITTER, measure_run_dir, measure_state_root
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
        run_dir=measure_run_dir(root, beside=True),
        state_root=measure_state_root(root, beside=True))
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
    assert "ran only the 3 test file(s) referencing what the changes " \
        "define" in entry["detail"]
    assert entry["detail"].endswith(
        "Not run: tests/test_perimeter.py, tests/test_report.py")


def test_a_helper_no_test_references_runs_none_of_its_callers_tests(
        leerie, tmp_path):
    """`_fmt` is named by no test. Its caller `report` is, but a caller's
    tests are not the helper's: following callers is how one private helper
    reached 358 test files of this repository. Only the guard runs."""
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
    assert leerie._changed_definition_names(root, head, new,
                                            "core.py") == {"_fmt"}
    got = leerie._name_coupled_tests(root, head, new, ["core.py"])
    assert got == {GUARD: ["core.py"]}


def test_a_changed_binding_runs_the_tests_naming_it(
        leerie, tmp_path, monkeypatch):
    ran, rec, _st = _measure(leerie, tmp_path, monkeypatch, {
        "core.py": CORE.replace("LIMIT = 10", "LIMIT = 11")})
    (cmd,) = ran
    assert _files(cmd) == {"tests/test_limit.py", GUARD}
    assert rec["scoped_replacement"]["coupled"] == {
        GUARD: ["core.py"], "tests/test_limit.py": ["LIMIT"]}


def test_a_name_nothing_references_couples_no_test(leerie, tmp_path):
    """A binding no test references couples no test: falling back to the
    file's importers would be the forbidden suite again (#592's rule did,
    and selected every importer)."""
    root, base = _repo(tmp_path, {"core.py": CORE + "UNUSED = 1\n"})
    leerie._SOURCE_GRAPHS.clear()
    head = _git(root, "rev-parse", "HEAD")
    got = leerie._name_coupled_tests(root, base, head, ["core.py"])
    assert got == {GUARD: ["core.py"]}


def test_a_selection_holding_every_test_file_is_never_run(
        leerie, tmp_path, monkeypatch):
    """Every test references a changed function: the tests of the change
    are the suite, which the task forbids."""
    core = (CORE.replace("return w * h", "return h * w")
            .replace("return 2 * (w + h)", "return 2 * (h + w)")
            .replace('return f"{area(w, h)}', 'return f"{area(h, w)}'))
    ran, rec, st = _measure(leerie, tmp_path, monkeypatch, {"core.py": core})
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
    # A method's body names its outermost unit, the class a test references.
    assert leerie._line_names(units, [12]) == {"Box"}
    # A blank line names nothing.
    assert leerie._line_names(units, [3]) == set()


def test_a_file_no_parser_reads_has_unknown_names(leerie):
    """No language detected: None, so its file couples as before."""
    assert leerie._code_units("notes.unknownext", "x = 1\n") is None


def test_a_nested_function_import_and_continuation_line_name_their_unit(
        leerie):
    """A nested function's change is its top-level function's; an import
    names nothing the file defines; a continuation line of a top-level
    statement names the statement's binding, never its own first word."""
    src = ("import os\n"
           "\n"
           "\n"
           "def outer():\n"
           "    def run():\n"
           "        return 1\n"
           "    return run()\n"
           "\n"
           "\n"
           "TABLE = {\n"
           "    'k': len('x'),\n"
           "}\n")
    units = leerie._code_units("m.py", src)
    assert leerie._line_names(units, [6]) == {"outer"}
    assert leerie._line_names(units, [1]) == set()
    assert leerie._line_names(units, [11]) == {"TABLE"}


def test_a_word_in_a_string_or_comment_is_not_a_reference(leerie, tmp_path):
    """A test stubbing `area` by its name in a string, or mentioning it in
    a comment, does not run `area`: it is not a reference."""
    root = tmp_path / "repo"
    extra = {"tests/test_stub.py": "import core\n\n"
                                   "# area is stubbed here\n"
                                   "def test_s(monkeypatch):\n"
                                   "    monkeypatch.setattr(core, 'area', "
                                   "lambda w, h: 0)\n"
                                   "    assert core.perimeter(1, 1) == 4\n"}
    for rel, text in {"core.py": CORE, **TESTS, **extra}.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)
    _git(root, "init", "-q", "-b", "main")
    _git(root, "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A")
    _git(root, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm",
         "base")
    base = _git(root, "rev-parse", "HEAD")
    (root / "core.py").write_text(CORE.replace("return w * h",
                                               "return h * w"))
    _git(root, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qam",
         "change")
    leerie._SOURCE_GRAPHS.clear()
    head = _git(root, "rev-parse", "HEAD")
    got = leerie._name_coupled_tests(root, base, head, ["core.py"])
    assert got == {"tests/test_area.py": ["area"], GUARD: ["core.py"],
                   "tests/test_limit.py": ["area"]}


def test_a_changed_file_is_read_by_its_path_or_its_listing_never_a_word(
        leerie, tmp_path):
    """`bin/area` (a launcher named like the function two tests reference)
    and `scripts/run.sh` change. Those tests hold the word `area`, and one
    more names the `scripts` directory only as the start of a path to
    another script. Only the tests naming a changed file by its path, or by
    a file name that is no word of code, are its readers, and the test
    listing `scripts` whole (`os.listdir('scripts')`) reads every script
    there, the changed one included (#670)."""
    root = tmp_path / "repo"
    use = "import core\n\n"
    extra = {"bin/area": "#!/bin/sh\necho area\n",
             "scripts/run.sh": "#!/bin/sh\necho run\n",
             "scripts/other.sh": "#!/bin/sh\n",
             "tests/test_launcher.py":
                 use + "def test_launch():\n"
                 "    assert core.LIMIT\n"
                 "    open('bin/area').read()\n",
             "tests/test_run_script.py":
                 use + "def test_rs():\n"
                 "    assert core.LIMIT\n"
                 "    open('scripts/' + 'run.sh').read()\n",
             "tests/test_other_script.py":
                 use + "def test_o():\n"
                 "    assert core.LIMIT\n"
                 "    open('scripts/other.sh').read()\n",
             "tests/test_each_script.py":
                 "import os\n" + use + "def test_e():\n"
                 "    assert core.LIMIT\n"
                 "    for n in os.listdir('scripts'):\n"
                 "        open(os.path.join('scripts', n)).read()\n"}
    for rel, text in {"core.py": CORE, **TESTS, **extra}.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)
    _git(root, "init", "-q", "-b", "main")
    _git(root, "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A")
    _git(root, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm",
         "base")
    base = _git(root, "rev-parse", "HEAD")
    (root / "bin/area").write_text("#!/bin/sh\necho area 2\n")
    (root / "scripts/run.sh").write_text("#!/bin/sh\necho run 2\n")
    _git(root, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qam",
         "change")
    leerie._SOURCE_GRAPHS.clear()
    head = _git(root, "rev-parse", "HEAD")
    got = leerie._name_coupled_tests(root, base, head,
                                     ["bin/area", "scripts/run.sh"])
    # The guard imports nothing of the product: whatever it names, every
    # change couples it (#605). `test_each_script` lists `scripts` (#670);
    # `test_other_script` names only another file there.
    assert got == {"tests/test_launcher.py": ["bin/area"],
                   "tests/test_run_script.py": ["scripts/run.sh"],
                   "tests/test_each_script.py": ["scripts/run.sh"],
                   GUARD: ["bin/area", "scripts/run.sh"]}
    assert leerie._path_needles("bin/area") == ["bin/area"]
    assert leerie._path_needles("area") == []
    assert leerie._path_needles("scripts/run.sh") == ["scripts/run.sh",
                                                      "run.sh"]
