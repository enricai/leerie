"""Leerie's Python uses only what its supported floor provides (IMPLEMENTATION
§0 *Python runtime — provisioned inside the container*).

Leerie supports Python 3.10 and up, while the image and the hosts its changes
are written on run a newer one, so a module 3.10 lacks works wherever it is
tried and fails only on the floor: `import tomllib` (3.11) lost a whole test
file there and failed 19 tests of two more (#1274). Three tests had each
worked around it alone: a hand-written TOML reader, a version fork that could
skip and a fallback to an undeclared package; a `python3 -c` snippet used it.

Held here over every Python file of the repository: what it imports is in the
floor's standard library, `requirements.txt` or the repository; it parses as
the floor's grammar; and every standard-library name it reads exists on the
interpreter running the suite, executed or not. The last is the floor's own
answer on CI's 3.10 leg, the only place it can be had. Python embedded in a
shell script or a string is held to the floor's modules.
"""
from __future__ import annotations

import ast
import functools
import importlib
import importlib.metadata
import re
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import Iterator

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
FLOOR = (3, 10)

# `sys.stdlib_module_names` of Python 3.10, the same on every platform.
# `test_the_floor_list_is_the_floors_own` compares it on that interpreter.
FLOOR_STDLIB = frozenset("""
__future__ _abc _aix_support _ast _asyncio _bisect _blake2 _bootsubprocess
_bz2 _codecs _codecs_cn _codecs_hk _codecs_iso2022 _codecs_jp _codecs_kr
_codecs_tw _collections _collections_abc _compat_pickle _compression
_contextvars _crypt _csv _ctypes _curses _curses_panel _datetime _dbm
_decimal _elementtree _frozen_importlib _frozen_importlib_external
_functools _gdbm _hashlib _heapq _imp _io _json _locale _lsprof _lzma
_markupbase _md5 _msi _multibytecodec _multiprocessing _opcode _operator
_osx_support _overlapped _pickle _posixshmem _posixsubprocess _py_abc
_pydecimal _pyio _queue _random _scproxy _sha1 _sha256 _sha3 _sha512 _signal
_sitebuiltins _socket _sqlite3 _sre _ssl _stat _statistics _string _strptime
_struct _symtable _thread _threading_local _tkinter _tracemalloc _uuid
_warnings _weakref _weakrefset _winapi _zoneinfo abc aifc antigravity
argparse array ast asynchat asyncio asyncore atexit audioop base64 bdb
binascii binhex bisect builtins bz2 cProfile calendar cgi cgitb chunk cmath
cmd code codecs codeop collections colorsys compileall concurrent
configparser contextlib contextvars copy copyreg crypt csv ctypes curses
dataclasses datetime dbm decimal difflib dis distutils doctest email
encodings ensurepip enum errno faulthandler fcntl filecmp fileinput fnmatch
fractions ftplib functools gc genericpath getopt getpass gettext glob
graphlib grp gzip hashlib heapq hmac html http idlelib imaplib imghdr imp
importlib inspect io ipaddress itertools json keyword lib2to3 linecache
locale logging lzma mailbox mailcap marshal math mimetypes mmap modulefinder
msilib msvcrt multiprocessing netrc nis nntplib nt ntpath nturl2path numbers
opcode operator optparse os ossaudiodev pathlib pdb pickle pickletools pipes
pkgutil platform plistlib poplib posix posixpath pprint profile pstats pty
pwd py_compile pyclbr pydoc pydoc_data pyexpat queue quopri random re
readline reprlib resource rlcompleter runpy sched secrets select selectors
shelve shlex shutil signal site smtpd smtplib sndhdr socket socketserver
spwd sqlite3 sre_compile sre_constants sre_parse ssl stat statistics string
stringprep struct subprocess sunau symtable sys sysconfig syslog tabnanny
tarfile telnetlib tempfile termios textwrap this threading time timeit
tkinter token tokenize trace traceback tracemalloc tty turtle turtledemo
types typing unicodedata unittest urllib uu uuid venv warnings wave weakref
webbrowser winreg winsound wsgiref xdrlib xml xmlrpc zipapp zipfile
zipimport zlib zoneinfo
""".split())

# What the development setup installs beside `requirements.txt`
# (CONTRIBUTING.md), for the tests alone. `_pytest` is pytest's own.
DEV_MODULES = frozenset({"pytest", "_pytest", "jsonschema"})

_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)


def _repo_files() -> list[Path]:
    """The repository's files, a new one not yet added among them."""
    out = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others",
         "--exclude-standard"],
        cwd=REPO_ROOT, capture_output=True, text=True, check=True).stdout
    return sorted(p for n in set(out.split("\0")) - {""}
                  if (p := REPO_ROOT / n).is_file())


def _is_test(path: Path) -> bool:
    return path.relative_to(REPO_ROOT).parts[0] == "tests"


def _declared_modules() -> set[str]:
    """The modules of each `name==version` line of `requirements.txt`: the
    name itself, and every top-level module its installed distribution
    provides, read from its metadata — a distribution's name need not be
    its module's (`PyYAML` provides `yaml`)."""
    names = re.findall(r"^([A-Za-z0-9._-]+)==", (
        REPO_ROOT / "requirements.txt").read_text(), re.M)

    def norm(n: str) -> str:
        return re.sub(r"[-_.]+", "_", n).lower()
    declared = {norm(n) for n in names}
    return declared | {
        m for m, dists in importlib.metadata.packages_distributions().items()
        if any(norm(d) in declared for d in dists)}


def _repo_modules(paths: list[Path]) -> set[str]:
    """Every name an import can reach one of `paths` by."""
    return {p.stem for p in paths} | {p.parent.name for p in paths}


# --- the rules, each over one parsed file -----------------------------------

def _imports(nodes: Iterator[ast.AST]) -> Iterator[tuple[int, str]]:
    """(line, dotted module) of every absolute import in `nodes`."""
    for n in nodes:
        if isinstance(n, ast.Import):
            yield from ((n.lineno, a.name) for a in n.names)
        elif isinstance(n, ast.ImportFrom) and not n.level and n.module:
            yield n.lineno, n.module


def unprovided_imports(tree: ast.AST, provided: set[str],
                       ) -> list[tuple[int, str]]:
    return [(line, m) for line, m in _imports(ast.walk(tree))
            if m.split(".")[0] not in provided]


def _module(name: str) -> ModuleType | None:
    try:
        return importlib.import_module(name)
    except ImportError:
        return None


def _bound_in(fn: ast.AST) -> set[str]:
    """The names `fn` binds itself, which hide a module of that name."""
    a = fn.args
    names = {x.arg for x in (*a.posonlyargs, *a.args, *a.kwonlyargs,
                             *filter(None, (a.vararg, a.kwarg)))}
    stack = list(fn.body) if isinstance(fn.body, list) else [fn.body]
    while stack:
        n = stack.pop()
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef,
                          ast.ClassDef)):
            names.add(n.name)
            continue
        if isinstance(n, ast.Lambda):
            continue
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store):
            names.add(n.id)
        elif isinstance(n, ast.ExceptHandler) and n.name:
            names.add(n.name)
        stack += ast.iter_child_nodes(n)
    return names


def absent_names(node: ast.AST, modules: dict[str, ModuleType] | None = None,
                 ) -> Iterator[tuple[int, str]]:
    """(line, dotted name) of every standard-library name `node` imports or
    reads off an imported module that this interpreter does not have."""
    hidden = _bound_in(node) if isinstance(node, _FUNCTIONS) else set()
    scope = {k: v for k, v in (modules or {}).items() if k not in hidden}
    own, inner, stack = [], [], list(ast.iter_child_nodes(node))
    while stack:
        n = stack.pop()
        if isinstance(n, _FUNCTIONS):
            inner.append(n)
            continue
        own.append(n)
        stack += ast.iter_child_nodes(n)

    def stdlib(name: str) -> bool:
        return name.split(".")[0] in FLOOR_STDLIB

    for n in own:
        if isinstance(n, ast.Import):
            for a in filter(lambda a: stdlib(a.name), n.names):
                mod = _module(a.name)
                if mod is None:
                    yield n.lineno, a.name
                    continue
                root = a.name.split(".")[0]
                scope[a.asname or root] = mod if a.asname else _module(root)
        elif (isinstance(n, ast.ImportFrom) and not n.level
                and stdlib(n.module)):
            mod = _module(n.module)
            for a in n.names:
                dotted = f"{n.module}.{a.name}"
                found = getattr(mod, a.name, None) or _module(dotted)
                if isinstance(found, ModuleType):
                    scope[a.asname or a.name] = found
                elif a.name != "*" and not hasattr(mod, a.name):
                    yield n.lineno, dotted

    def module_at(n: ast.AST) -> ModuleType | None:
        if isinstance(n, ast.Name):
            return scope.get(n.id)
        if isinstance(n, ast.Attribute):
            found = getattr(module_at(n.value), n.attr, None)
            return found if isinstance(found, ModuleType) else None
        return None

    for n in own:
        if isinstance(n, ast.Attribute) and isinstance(n.ctx, ast.Load):
            mod = module_at(n.value)
            if mod is not None and not hasattr(mod, n.attr):
                yield n.lineno, f"{mod.__name__}.{n.attr}"
    for fn in inner:
        yield from absent_names(fn, scope)


_EMBEDDED_IMPORT = re.compile(
    r"""(?:^|[;'"])[ \t]*(?:import[ \t]+([\w., \t]+)|"""
    r"""from[ \t]+([\w.]+)[ \t]+import\b)""", re.M)


def embedded_imports(text: str, modules: frozenset[str],
                     ) -> list[tuple[int, str]]:
    """(line, module) of every import statement in `text` that names one of
    `modules`, wherever the statement stands: a heredoc, a `-c` argument, a
    string. Text holds other languages' imports too, so it is searched for
    the modules the floor lacks, never held to a list of known ones."""
    return [(text.count("\n", 0, m.start()) + 1, words[0])
            for m in _EMBEDDED_IMPORT.finditer(text)
            for part in (m[1] or m[2]).split(",")
            if (words := part.split()) and words[0].split(".")[0] in modules]


# --- the repository ---------------------------------------------------------

@functools.lru_cache(maxsize=1)
def _findings() -> dict[str, list[str]]:
    """Each rule's findings over the repository, one parse per file."""
    files = _repo_files()
    python = [p for p in files if p.suffix == ".py"]
    product = [p for p in python if not _is_test(p)]
    assert REPO_ROOT / "orchestrator" / "leerie.py" in product
    assert Path(__file__).resolve() in python
    shipped = FLOOR_STDLIB | _declared_modules() | _repo_modules(product)
    tested = shipped | DEV_MODULES | _repo_modules(python)
    found: dict[str, list[str]] = {"import": [], "grammar": [], "name": []}
    for p in python:
        where = p.relative_to(REPO_ROOT)
        try:
            tree = ast.parse(p.read_bytes(), str(where),
                             feature_version=FLOOR)
        except SyntaxError as e:
            found["grammar"].append(f"{where}:{e.lineno}: {e.msg}")
            continue
        found["import"] += [
            f"{where}:{line}: {m}" for line, m in unprovided_imports(
                tree, tested if _is_test(p) else shipped)]
        found["name"] += [f"{where}:{line}: {n}"
                          for line, n in absent_names(tree)]
    return found


def test_every_import_is_provided_on_the_floor() -> None:
    assert _findings()["import"] == [], (
        "not in Python 3.10's standard library, requirements.txt or the "
        "repository: use what the floor has, or declare the dependency "
        "(IMPLEMENTATION §0); a fork on the version is not a fix")


def test_every_file_parses_on_the_floor() -> None:
    assert _findings()["grammar"] == []


@pytest.mark.skipif(not sys.platform.startswith("linux"),
                    reason="leerie's Python reads names only Linux has")
def test_every_stdlib_name_exists_on_this_interpreter() -> None:
    assert _findings()["name"] == []


def test_no_embedded_python_imports_a_module_newer_than_the_floor() -> None:
    newer = frozenset(sys.stdlib_module_names) - FLOOR_STDLIB
    found = []
    for p in _repo_files():
        if p.suffix == ".md":
            continue  # prose, and it names the modules the rule forbids
        text = p.read_bytes().decode("utf-8", "replace")
        found += [f"{p.relative_to(REPO_ROOT)}:{line}: {m}"
                  for line, m in embedded_imports(text, newer)]
    assert found == []


# --- the floor itself -------------------------------------------------------

@pytest.mark.skipif(sys.version_info[:2] != FLOOR,
                    reason="only the floor's interpreter knows its modules")
def test_the_floor_list_is_the_floors_own() -> None:
    assert FLOOR_STDLIB == sys.stdlib_module_names


def test_the_suite_runs_on_the_floor() -> None:
    """CI's oldest Python is the floor the spec states: the name rule's
    answer for the floor is that leg's."""
    ci = (REPO_ROOT / ".github" / "workflows" / "test.yml").read_text()
    line = re.search(r"^\s*python-version: (.*)$", ci, re.M)[1]
    lists = [re.findall(r"\d+\.\d+", arm)
             for arm in re.findall(r"\[([^\]]*)\]", line)]
    floor = lambda vs: min(tuple(map(int, v.split("."))) for v in vs)
    # Every list the matrix can take holds the floor: a pull request's single
    # leg and main's whole set both answer the name rule for it.
    assert lists and all(floor(vs) == FLOOR for vs in lists)
    spec = (REPO_ROOT / "docs" / "IMPLEMENTATION.md").read_text()
    assert f"Leerie requires Python {FLOOR[0]}.{FLOOR[1]}+." in spec


# --- each rule finds what it is for -----------------------------------------

# Spelled in two halves, so the embedded rule does not read this file's own
# samples as imports.
_TOML = "toml" + "lib"


@pytest.mark.parametrize("source", [
    f"import {_TOML}\n",
    f"def f():\n    import json, {_TOML} as t\n",
    f"from {_TOML} import loads\n",
    f"try:\n    import {_TOML}\nexcept ImportError:\n    pass\n",
])
def test_a_module_the_floor_lacks_is_found(source: str) -> None:
    provided = set(FLOOR_STDLIB) | _declared_modules()
    assert [m for _, m in unprovided_imports(ast.parse(source), provided)
            ] == [_TOML]


def test_an_undeclared_package_is_found_and_a_declared_one_is_not() -> None:
    tree = ast.parse("import numpy\nimport tomli\nimport tree_sitter\n"
                     "import yaml\n")
    assert unprovided_imports(tree, set(FLOOR_STDLIB) | _declared_modules()
                              ) == [(1, "numpy")]


@pytest.mark.parametrize("source", [
    "try:\n    pass\nexcept* OSError:\n    pass\n",
    "type X = int\n",
    "def f[T](x: T) -> T:\n    return x\n",
])
def test_grammar_newer_than_the_floor_is_refused(source: str) -> None:
    with pytest.raises(SyntaxError):
        ast.parse(source, feature_version=FLOOR)


@pytest.mark.parametrize("source, name", [
    ("import os\ndef f():\n    return os.not_there()\n", "os.not_there"),
    ("import os.path as p\np.not_there\n", "posixpath.not_there"),
    ("import os\nos.path.not_there\n", "posixpath.not_there"),
    ("from os import path\npath.not_there\n", "posixpath.not_there"),
    ("from json import not_there\n", "json.not_there"),
    ("import json.not_there\n", "json.not_there"),
])
def test_a_name_the_interpreter_lacks_is_found(source: str, name: str,
                                               ) -> None:
    assert [n for _, n in absent_names(ast.parse(source))] == [name]


@pytest.mark.parametrize("source", [
    "import glob\ndef f(glob):\n    return glob.strip()\n",
    "import site\ndef f(xs):\n    for site in xs:\n        site.get()\n",
    "import os\nos.environ.get('X')\nos.sep = '/'\n",
    "from concurrent import futures\nfutures.ThreadPoolExecutor\n",
    "from . import not_there\n",
])
def test_a_name_that_is_there_or_not_a_modules_is_not_reported(
        source: str) -> None:
    assert list(absent_names(ast.parse(source))) == []


@pytest.mark.parametrize("text, line", [
    (f"python3 -I - <<'PY'\nimport sys, {_TOML}\nPY\n", 2),
    (f"python3 -c 'import {_TOML}; print(1)'\n", 1),
    (f'python3 -c "import sys; from {_TOML} import loads"\n', 1),
])
def test_an_embedded_import_is_found(text: str, line: int) -> None:
    assert embedded_imports(text, frozenset({_TOML})) == [(line, _TOML)]


def test_prose_and_other_imports_are_not_embedded_imports() -> None:
    text = (f"# free of a {_TOML} import\nimport json\n"
            f"from json import {_TOML}\n")
    assert embedded_imports(text, frozenset({_TOML})) == []
