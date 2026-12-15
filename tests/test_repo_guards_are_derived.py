"""A repo-wide guard is selected for what it reads, never for a mark someone
remembered (#1288; tests/repo_guards.py).

`test_source_strip.py`'s rule over every file of tests/ was red on main and
`pytest -m repo_guard` did not run it: it carried no marker. The selection is
now read off each test's code, so the first tests here give that reading one
test per way of reaching a surface, beside the test that differs only in what
makes it no guard; the last run pytest itself.
"""
from __future__ import annotations

import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from tests import repo_guards

REPO_ROOT = Path(__file__).resolve().parent.parent
LEERIE, LAUNCHER = "orchestrator/leerie.py", "leerie"


def _surfaces(path: Path) -> set[str]:
    """What the one test of `path` reads, on its file's Test class if it has
    one."""
    module = repo_guards._module(path)
    (line, node), = [(at, found) for at, found in module.functions.items()
                     if found.name.startswith("test")]
    classes = [name for name in module.classes if name.startswith("Test")]
    return repo_guards.surfaces(
        path, line, [a.arg for a in node.args.args if a.arg != "self"],
        (path, classes[0]) if classes else None)


HEADER = """\
import ast, glob, importlib.util, inspect, os, re, subprocess
from pathlib import Path
import pytest
from tests.conftest import REPO_ROOT
LEERIE_PY = REPO_ROOT / "orchestrator" / "leerie.py"
LAUNCHER = REPO_ROOT / "leerie"
"""

GUARDS = {
    "lists a directory": ("""
        def test():
            for p in (REPO_ROOT / "prompts").glob("*.md"): p.name
        """, {"prompts"}),
    "lists in a module constant": ("""
        FILES = sorted((REPO_ROOT / "scripts").rglob("*.sh"))
        def test():
            assert FILES
        """, {"scripts"}),
    "lists in the parameters": ("""
        @pytest.mark.parametrize("p", (REPO_ROOT / "chain").glob("*.py"))
        def test(p):
            assert p
        """, {"chain"}),
    "lists the directories its parameters name": ("""
        @pytest.mark.parametrize("folder", ["prompts"])
        @pytest.mark.parametrize("suffix", ["*.md"])
        def test(suffix, folder):
            assert list((REPO_ROOT / folder).glob(suffix))
        """, {"prompts"}),
    "lists each of several directories": ("""
        def files():
            return [p for d in ("docs", "scripts/remote")
                    for p in (REPO_ROOT / d).iterdir()]
        def test():
            assert files()
        """, {"docs", "scripts/remote"}),
    "lists through a helper given the directory": ("""
        def offenders(root):
            return [p for p in root.rglob("*.py")]
        def test():
            assert not offenders(REPO_ROOT / "tests")
        """, {"tests"}),
    "lists with the os module": ("""
        ROOT = os.path.dirname(os.path.abspath(str(LAUNCHER)))
        def test():
            assert os.listdir(os.path.join(ROOT, "scripts"))
        """, {"scripts"}),
    "lists with the glob module": ("""
        def test():
            assert glob.glob(os.path.join(str(REPO_ROOT), "scripts", "*.sh"))
        """, {"scripts"}),
    "lists what a pattern of directories matches": ("""
        def test():
            assert glob.glob(str(REPO_ROOT / "chain" / "*" / "*.py"))
        """, {"chain"}),
    "lists a directory an f-string names": ("""
        def test():
            assert glob.glob(f"{REPO_ROOT}/scripts/*.sh")
        """, {"scripts"}),
    "lists a directory leerie names": ("""
        def test(leerie):
            assert list(leerie.PROMPTS.glob("*.md"))
        """, {"prompts"}),
    "lists the directories a comprehension made": ("""
        DIRS = [REPO_ROOT / d for d in ("docs", "scripts")]
        def test():
            assert [list(d.iterdir()) for d in DIRS]
        """, {"docs", "scripts"}),
    "lists into a module's list": ("""
        FILES = []
        for p in (REPO_ROOT / "prompts").iterdir(): FILES.append(p)
        def test():
            assert FILES
        """, {"prompts"}),
    "lists into a table": ("""
        TABLE = {}
        def test():
            for p in LAUNCHER.parent.glob("*"): TABLE[p.name] = p
        """, {"."}),
    "lists beneath a name assigned from itself": ("""
        def test():
            root = REPO_ROOT
            root = root / "docs"
            assert list(root.iterdir())
        """, {".", "docs"}),
    "lists through a helper by another name": ("""
        def files(root):
            return list(root.iterdir())
        def test():
            listing = files
            assert listing(REPO_ROOT / "prompts")
        """, {"prompts"}),
    "lists through a helper given part of its arguments": ("""
        import functools
        def files(root, name):
            return list((root / name).iterdir())
        in_repo = functools.partial(files, REPO_ROOT)
        def test():
            assert in_repo("prompts")
        """, {"prompts"}),
    "lists through a helper handed on": ("""
        def files(root):
            return list(root.iterdir())
        def test():
            assert list(map(files, [REPO_ROOT / "prompts"]))
        """, {"prompts"}),
    "lists through a function defined in the test": ("""
        def test():
            root = REPO_ROOT
            def files(name):
                return list((root / name).iterdir())
            assert files("prompts")
        """, {"prompts"}),
    "lists through an imported module": ("""
        import tests.conftest as shared
        def test():
            assert list((shared.REPO_ROOT / "prompts").iterdir())
        """, {"prompts"}),
    "lists through a fixture by the name it is given": ("""
        @pytest.fixture(name="folder")
        def _folder():
            return REPO_ROOT / "prompts"
        def test(folder):
            assert list(folder.iterdir())
        """, {"prompts"}),
    "lists through each parameter of a fixture": ("""
        @pytest.fixture(params=[REPO_ROOT / "prompts", REPO_ROOT / "scripts"])
        def folder(request):
            return request.param
        def test(folder):
            assert list(folder.iterdir())
        """, {"prompts", "scripts"}),
    "lists through a fixture asked for by name": ("""
        @pytest.fixture
        def folder():
            return REPO_ROOT / "prompts"
        def test(request):
            assert list(request.getfixturevalue("folder").iterdir())
        """, {"prompts"}),
    "lists in the module's mark": ("""
        pytestmark = [pytest.mark.parametrize("folder", [
            REPO_ROOT / "prompts"])]
        def test(folder):
            assert list(folder.iterdir())
        """, {"prompts"}),
    "lists with git": ("""
        def test():
            subprocess.run(["git", "ls-files", "*.py"], cwd=REPO_ROOT)
        """, {"git's listing of the repository"}),
    "lists in a fixture": ("""
        @pytest.fixture
        def prompts():
            return list((REPO_ROOT / "prompts").iterdir())
        def test(prompts):
            assert prompts
        """, {"prompts"}),
    "lists in a class": ("""
        class TestIt:
            ROOT = REPO_ROOT / "prompts"
            def files(self):
                return list(self.ROOT.iterdir())
            def test(self):
                assert self.files()
        """, {"prompts"}),
    "lists in a class's body": ("""
        class TestIt:
            ROOT = REPO_ROOT / "prompts"
            FILES = sorted(ROOT.iterdir())
            @pytest.mark.parametrize("p", FILES)
            def test(self, p):
                assert p
        """, {"prompts"}),
    "reads leerie.py's text": ("""
        def test():
            assert "def main(" in LEERIE_PY.read_text()
        """, {LEERIE}),
    "reads it by a name handed on": ("""
        def read(rel):
            with open(os.path.join(REPO_ROOT, rel)) as fh:
                return fh.read()
        def test():
            ast.parse(read("orchestrator/leerie.py"))
        """, {LEERIE}),
    "reads the module's source": ("""
        def test(leerie):
            inspect.getsource(leerie)
        """, {LEERIE}),
    "reads the module's own file": ("""
        def test(leerie):
            Path(inspect.getsourcefile(leerie)).read_text()
        """, {LEERIE}),
    "reads an imported module's source": ("""
        import orchestrator.leerie as L
        def test():
            inspect.getsource(L)
        """, {LEERIE}),
    "reads a loaded module's source": ("""
        spec = importlib.util.spec_from_file_location("leerie", LEERIE_PY)
        mod = importlib.util.module_from_spec(spec)
        def test():
            inspect.getsource(mod)
        """, {LEERIE}),
    "reads a module's source imported by name": ("""
        mod = importlib.import_module("orchestrator.leerie")
        def test():
            inspect.getsource(mod)
        """, {LEERIE}),
    "reads it by the parts of its name": ("""
        def text(*parts):
            return REPO_ROOT.joinpath(*parts).read_text()
        def test():
            assert text("orchestrator", "leerie.py")
        """, {LEERIE}),
    "reads it by parts a list holds": ("""
        def text(root, folder, name):
            return (root / folder / name).read_text()
        def test():
            assert text(REPO_ROOT, *["orchestrator", "leerie.py"])
        """, {LEERIE}),
    "reads several functions' source": ("""
        def test(leerie):
            for f in (leerie.main, leerie.State.save): inspect.getsource(f)
        """, {LEERIE}),
    "reads every name of the module": ("""
        def test(leerie):
            assert [n for n, v in vars(leerie).items() if callable(v)]
        """, {LEERIE}),
    "reads every function of the module": ("""
        def test(leerie):
            assert inspect.getmembers(leerie, inspect.isfunction)
        """, {LEERIE}),
    "reads it in a scanner's constructor": ("""
        class Flow:
            def __init__(self):
                self.tree = ast.parse(LEERIE_PY.read_text())
        def test():
            assert Flow().tree
        """, {LEERIE}),
    "reads it before each test": ("""
        class TestIt:
            def setup_method(self):
                self.src = LEERIE_PY.read_text()
            def test(self):
                assert self.src
        """, {LEERIE}),
    "reads it before the module's tests": ("""
        def setup_module():
            global SRC
            SRC = LEERIE_PY.read_text()
        def test():
            assert SRC
        """, {LEERIE}),
    "reads it in a module's statement": ("""
        with open(LEERIE_PY) as fh:
            SRC = fh.read()
        def test():
            assert SRC
        """, {LEERIE}),
    "reads it in a base class's method": ("""
        class Base:
            def src(self):
                return LEERIE_PY.read_text()
        class TestIt(Base):
            def test(self):
                assert self.src()
        """, {LEERIE}),
    "reads it in a method `super` names": ("""
        class Base:
            def src(self):
                return LEERIE_PY.read_text()
        class TestIt(Base):
            def text(self):
                return super().src()
            def test(self):
                assert self.text()
        """, {LEERIE}),
    "lists in what runs before the test": ("""
        def setup_module():
            assert list((REPO_ROOT / "prompts").iterdir())
        class TestIt:
            def setup_method(self):
                assert list((REPO_ROOT / "scripts").iterdir())
            def test(self):
                pass
        """, {"prompts", "scripts"}),
    "reads it by a name written together": ("""
        def test():
            assert open(str(REPO_ROOT) + "/orchestrator/leerie.py").read()
        """, {LEERIE}),
    "reads it by a name beside another's": ("""
        def test():
            here = LAUNCHER.with_name("orchestrator")
            assert (here / "leerie.py").read_text()
        """, {LEERIE}),
    "reads a spec document's part": ("""
        def test():
            text = (REPO_ROOT / "docs" / "IMPLEMENTATION.md").read_text()
            assert "main" in text[text.index("## 9"):]
        """, {"docs/IMPLEMENTATION.md"}),
    "scans a file's lines": ("""
        def test():
            for line in LAUNCHER.read_text().splitlines(): line
        """, {LAUNCHER}),
    "scans an open file": ("""
        def test():
            with open(LAUNCHER) as fh:
                for line in fh: line
        """, {LAUNCHER}),
    "scans for every match": ("""
        def test():
            assert len(re.findall("rm -rf", LAUNCHER.read_text())) == 2
        """, {LAUNCHER}),
    "scans for an absence": ("""
        def test():
            assert "eval" not in LAUNCHER.read_text()
        """, {LAUNCHER}),
    "scans for what is not in it": ("""
        def test():
            assert not "eval" in LAUNCHER.read_text()
        """, {LAUNCHER}),
    "scans for a presence that is false": ("""
        def test():
            assert ("eval" in LAUNCHER.read_text()) is False
        """, {LAUNCHER}),
    "scans for a place that is none": ("""
        def test():
            assert LAUNCHER.read_text().find("eval") == -1
        """, {LAUNCHER}),
    "scans for any of many": ("""
        def test():
            text = LAUNCHER.read_text()
            assert not any(word in text for word in ("eval", "rm -rf"))
        """, {LAUNCHER}),
    "scans for those that hold it": ("""
        def test():
            assert [p for p in (LAUNCHER,) if "eval" in p.read_text()] == []
        """, {LAUNCHER}),
    "scans for a pattern's absence": ("""
        def test():
            assert not re.search(r"\\beval\\b", LAUNCHER.read_text())
        """, {LAUNCHER}),
    "scans for a match that is none": ("""
        BAD = re.compile("eval")
        def test():
            assert BAD.search(LAUNCHER.read_text()) is None
        """, {LAUNCHER}),
    "scans what a statement before the test assigned": ("""
        TEXT = ""
        def setup_module():
            global TEXT
            TEXT = LAUNCHER.read_text()
        def test():
            assert "eval" not in TEXT
        """, {LAUNCHER}),
    "scans a text an object holds": ("""
        class Script:
            def __init__(self, path):
                self.lines = path.read_text()
        def test():
            for line in Script(LAUNCHER).lines.splitlines(): line
        """, {LAUNCHER}),
    "scans the file a dataclass was made with": ("""
        from dataclasses import dataclass
        @dataclass
        class Script:
            path: Path
        def test():
            assert Script(LAUNCHER).path.read_text().splitlines()
        """, {LAUNCHER}),
    "scans texts put into a table": ("""
        def test():
            texts = {}
            texts["launcher"] = LAUNCHER.read_text()
            for text in texts.values(): assert "eval" not in text
        """, {LAUNCHER}),
    "scans files whose names are computed": ("""
        def test(leerie):
            for w in leerie.WORKERS:
                assert "eval" not in (
                    REPO_ROOT / "prompts" / f"{w}.md").read_text()
        """, {"prompts/*.md"}),
    "reads every schema": ("""
        def test(leerie):
            for key, schema in leerie.SCHEMAS.items(): key
        """, {"SCHEMAS"}),
    "reads every schema's key": ("""
        def test(leerie):
            assert sorted(leerie.SCHEMAS)
        """, {"SCHEMAS"}),
}

NO_GUARDS = {
    "lists a tree it built": """
        def test(tmp_path):
            (tmp_path / "scripts").mkdir()
            assert not list((tmp_path / "scripts").glob("*.sh"))
        """,
    "lists the tests' own fixture data": """
        def test():
            assert list((REPO_ROOT / "tests" / "fixtures").iterdir())
        """,
    "lists with git the repository it built": """
        def test(tmp_path):
            subprocess.run(["git", "ls-files"], cwd=tmp_path)
        """,
    "hands the same helper its own tree": """
        def offenders(root):
            return [p for p in root.rglob("*.py")]
        def test(tmp_path):
            assert not offenders(tmp_path)
        """,
    "runs a block of a script": """
        def test():
            text = LAUNCHER.read_text()
            block = text[text.index("f() {"):text.index("# end")]
            subprocess.run(["bash", "-c", block])
            assert "eval" not in block and block.splitlines()
        """,
    "runs a block a pattern finds": """
        def test():
            found = re.search("f.*?^}", LAUNCHER.read_text(), re.S | re.M)
            assert found is not None
            subprocess.run(["bash", "-c", found.group(0)])
            assert "eval" not in found.group(0)
        """,
    "reads one name of the module": """
        def test(leerie):
            assert vars(leerie)["main"] is leerie.main
        """,
    "gives an object of its own a tree it built": """
        class Files:
            def __init__(self, root):
                self.files = list(root.iterdir())
        def test(tmp_path):
            assert not Files(tmp_path).files
        """,
    "calls itself on what it makes": """
        class Node:
            def __init__(self, inner, name):
                self.inner, self.name = inner, name
        def wrapped(node, depth):
            return wrapped(Node(node, node.name + "x"), depth - 1) if (
                depth) else node
        def test():
            node = Node(None, "a")
            for _ in range(3): node = Node(node, f"{node.name}b")
            assert wrapped(node, 3).name
        """,
    "calls itself with each of many arguments": """
        def walk(a, b, c, d, e):
            return (
        """ + " or\n".join(
            " " * 16 + f"walk({', '.join(given)})"
            for at in range(5) for value in "1234"
            for given in [[*"abcde"[:at], f"'{value}'", *"abcde"[at + 1:]]]
        ) + """)
        def test():
            assert walk("", "", "", "", "")
        """,
    "reads a text for where a block starts": """
        def test():
            text = LAUNCHER.read_text()
            assert text.find("f() {") > 0
            subprocess.run(["bash", "-c", text[text.find("f() {"):]])
        """,
    "wraps a function in itself": """
        def twice(inner):
            def run(*args):
                return inner(*args) or inner(*args)
            return run
        def test():
            read = len
            for _ in range(3): read = twice(read)
            assert read("ab")
        """,
    "hands a helper part of its arguments again and again": """
        import functools
        def test():
            def read(*names): return names
            for name in ("a", "b"): read = functools.partial(read, name)
            assert read()
        """,
    "tests the reading itself": """
        from tests import repo_guards
        def test():
            assert repo_guards._module(LAUNCHER)
        """,
    "runs a script": """
        def test():
            subprocess.run([str(REPO_ROOT / "scripts" / "lib.sh")])
        """,
    "reads a line of one prompt": """
        def test():
            assert "Return" in (REPO_ROOT / "prompts" / "judge.md").read_text()
        """,
    "runs leerie on a file leerie names": """
        def test(leerie, tmp_path):
            assert leerie._log_path(tmp_path).read_text().splitlines()
        """,
    "reads one schema": """
        def test(leerie):
            assert leerie.SCHEMAS["judge"]["type"] == "object"
            assert "judge" in leerie.SCHEMAS
            assert leerie.SCHEMAS.get("judge")
        """,
    "reads another module's source": """
        import textwrap
        def test():
            inspect.getsource(textwrap)
        """,
}


def _written(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "test_synthetic.py"
    path.write_text(HEADER + textwrap.dedent(body))
    return path


@pytest.mark.parametrize("shape", GUARDS)
def test_a_test_that_reads_a_surface_is_a_guard(tmp_path, shape):
    body, surfaces = GUARDS[shape]
    assert _surfaces(_written(tmp_path, body)) == surfaces


@pytest.mark.parametrize("shape", NO_GUARDS)
def test_a_test_that_reads_none_is_no_guard(tmp_path, shape):
    assert _surfaces(_written(tmp_path, NO_GUARDS[shape])) == set()


def test_a_fixture_of_the_nearest_conftest_is_read(tmp_path, monkeypatch):
    """A test of a directory beneath tests/ is given that directory's
    fixtures before tests/conftest.py's."""
    monkeypatch.setattr(repo_guards, "TESTS", tmp_path)
    near = tmp_path / "scenarios"
    near.mkdir()
    (near / "conftest.py").write_text(HEADER + textwrap.dedent("""
        @pytest.fixture
        def world():
            return list((REPO_ROOT / "prompts").iterdir())
        """))
    assert _surfaces(_written(near, """
        def test(world):
            assert world
        """)) == {"prompts"}


def test_a_checkout_reached_through_a_link_reads_the_same(tmp_path):
    """pytest hands on the path it was given, the surfaces are the
    checkout's own."""
    (tmp_path / "link").symlink_to(REPO_ROOT)
    name = "test_no_test_file_defines_its_own_stripper"
    path = REPO_ROOT / "tests" / "test_source_strip.py"
    line, = [at for at, node in
             repo_guards._module(path).functions.items() if node.name == name]
    linked = tmp_path / "link" / "tests" / "test_source_strip.py"
    assert "tests" in repo_guards.surfaces(linked, line, [])


def test_an_inherited_test_is_read_on_the_class_it_runs_on(tmp_path):
    """One test body is a guard on the class whose files it is given, and
    none on the other."""
    path = _written(tmp_path, """
        class Rules:
            def test(self):
                assert list(self.ROOT.iterdir())
        class TestRepo(Rules):
            ROOT = REPO_ROOT / "prompts"
        class TestOther(Rules):
            ROOT = REPO_ROOT / "tests" / "fixtures"
        """)
    line, = repo_guards._module(path).functions
    assert repo_guards.surfaces(path, line, [], (path, "TestRepo")) == {
        "prompts"}
    assert repo_guards.surfaces(path, line, [], (path, "TestOther")) == set()


def test_a_test_a_function_makes_is_read(tmp_path):
    path = tmp_path / "test_made.py"
    path.write_text(HEADER + textwrap.dedent("""
        def made():
            def test():
                assert LEERIE_PY.read_text()
            return test
        test_it = made()
        """))
    assert _surfaces(path) == {LEERIE}


def _selected(tmp_path: Path, *args: str) -> str:
    run = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
         "--basetemp", str(tmp_path / "bt"), "--collect-only",
         "-m", "repo_guard", *args],
        cwd=REPO_ROOT, capture_output=True, text=True)
    assert run.returncode == 0, run.stdout + run.stderr
    return run.stdout


def test_the_unmarked_guard_that_was_red_unseen_is_selected(tmp_path):
    """The step that failed (#1288), over the real files: the guard nothing
    had marked runs, and so does one that carried a mark before."""
    out = _selected(tmp_path, "tests/test_source_strip.py",
                    "tests/test_no_dead_functions.py")
    for guard in (
            "test_source_strip.py::test_no_test_file_defines_its_own_stripper",
            "test_no_dead_functions.py::"
            "test_no_private_module_level_function_is_unreferenced"):
        assert guard in out, out
    assert "test_a_hash_inside_a_string_is_not_a_comment" not in out
