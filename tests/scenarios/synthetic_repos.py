"""Small, deterministic git repositories for the scenario tests.

`build_repo` writes one invented project (a crate counter) in Python or in
JavaScript (`node:test`), committed on `main`, with its test commands declared
in `.leerie/config.toml`. The defect variant rounds a crate count down, so the
project's own test fails; the fixed variant rounds it up.

`with_manifest=True` adds a dependency manifest and lockfile naming one local,
vendored package, so an install runs with no network:

- JavaScript: `package.json` + `package-lock.json`, which leerie's lockfile
  table installs with `npm ci`.
- Python: `requirements.txt` + `requirements.lock`, which the table leaves to
  the `provision` worker; a scripted worker answers with `install_argv`.
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import zipfile
from dataclasses import dataclass
from pathlib import Path

from tests.conftest import init_git_repo, run_git_cwd_first_stdout

LANGUAGES = ("python", "javascript")


@dataclass(frozen=True)
class SyntheticRepo:
    """One built repository. `source_path` is the file that holds the defect;
    a scripted worker writes `fixed_source` there to deliver the task."""

    path: Path
    language: str
    base: str
    source_path: str
    defect_source: str
    fixed_source: str
    test_path: str
    install_argv: tuple[str, ...] | None


@dataclass(frozen=True)
class _Project:
    source_path: str
    defect_source: str
    fixed_source: str
    test_path: str
    test_source: str
    test_command: str
    scoped_command: str
    ignored: str
    extra: dict[str, str]


_PY_SOURCE = '''\
def crates_needed(items, per_crate):
    """How many crates hold `items` things at `per_crate` each."""
    return {expr}
'''

_JS_SOURCE = '''\
// How many crates hold `items` things at `perCrate` each.
function cratesNeeded(items, perCrate) {{
  return {expr};
}}

module.exports = {{ cratesNeeded }};
'''

_PROJECTS = {
    "python": _Project(
        source_path="crates.py",
        defect_source=_PY_SOURCE.format(expr="items // per_crate"),
        fixed_source=_PY_SOURCE.format(expr="-(-items // per_crate)"),
        test_path="tests/test_crates.py",
        test_source=(
            "from crates import crates_needed\n\n\n"
            "def test_a_partly_filled_crate_is_counted():\n"
            "    assert crates_needed(7, 3) == 3\n"),
        test_command="python3 -m pytest -q -p no:cacheprovider",
        scoped_command="python3 -m pytest -q -p no:cacheprovider {test_files}",
        ignored="__pycache__/\n.deps/\n",
        extra={
            "conftest.py": (
                "import pathlib\nimport sys\n\n"
                "sys.path.insert(0, str(pathlib.Path(__file__).parent))\n"),
            "pytest.ini": "[pytest]\ntestpaths = tests\n",
        },
    ),
    "javascript": _Project(
        source_path="src/crates.js",
        defect_source=_JS_SOURCE.format(expr="Math.floor(items / perCrate)"),
        fixed_source=_JS_SOURCE.format(expr="Math.ceil(items / perCrate)"),
        test_path="test/crates.test.js",
        test_source=(
            "const test = require('node:test');\n"
            "const assert = require('node:assert');\n"
            "const { cratesNeeded } = require('../src/crates.js');\n\n"
            "test('a partly filled crate is counted', () => {\n"
            "  assert.strictEqual(cratesNeeded(7, 3), 3);\n"
            "});\n"),
        test_command="node --test",
        scoped_command="node --test {test_files}",
        ignored="node_modules/\n",
        extra={},
    ),
}


def _json(data: dict) -> str:
    return json.dumps(data, indent=2) + "\n"


def _node_manifest() -> dict[str, str]:
    root = {"name": "crate-counter", "version": "1.0.0",
            "dependencies": {"tinylabel": "file:vendor/tinylabel"}}
    lock = {
        "name": "crate-counter", "version": "1.0.0", "lockfileVersion": 3,
        "requires": True,
        "packages": {
            "": root,
            "node_modules/tinylabel": {"resolved": "vendor/tinylabel",
                                       "link": True},
            "vendor/tinylabel": {"version": "1.0.0"},
        },
    }
    return {
        "package.json": _json(root),
        "package-lock.json": _json(lock),
        # So a bare `npm ci` never reaches for a registry.
        ".npmrc": "offline=true\naudit=false\nfund=false\n"
                  "update-notifier=false\n",
        "vendor/tinylabel/package.json": _json(
            {"name": "tinylabel", "version": "1.0.0"}),
        "vendor/tinylabel/index.js": "module.exports = 'crate';\n",
    }


_WHEEL_PATH = "vendor/tinylabel-1.0.0-py3-none-any.whl"


def _wheel() -> bytes:
    """A minimal wheel, byte-identical on every build (fixed timestamps)."""
    info = "tinylabel-1.0.0.dist-info"
    files = {
        "tinylabel.py": "LABEL = 'crate'\n",
        f"{info}/METADATA":
            "Metadata-Version: 2.1\nName: tinylabel\nVersion: 1.0.0\n",
        f"{info}/WHEEL":
            "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
    }
    record = []
    for name, text in files.items():
        digest = base64.urlsafe_b64encode(
            hashlib.sha256(text.encode()).digest()).rstrip(b"=").decode()
        record.append(f"{name},sha256={digest},{len(text.encode())}\n")
    files[f"{info}/RECORD"] = "".join(record) + f"{info}/RECORD,,\n"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, text in files.items():
            zf.writestr(zipfile.ZipInfo(name, (2020, 1, 1, 0, 0, 0)), text)
    return buf.getvalue()


def _python_manifest() -> dict[str, str | bytes]:
    wheel = _wheel()
    digest = hashlib.sha256(wheel).hexdigest()
    return {
        "requirements.txt": f"--no-index\n./{_WHEEL_PATH}\n",
        "requirements.lock":
            f"--no-index\n./{_WHEEL_PATH} --hash=sha256:{digest}\n",
        _WHEEL_PATH: wheel,
    }


_PY_INSTALL = ("python3", "-m", "pip", "install", "--break-system-packages",
               "--require-hashes", "--upgrade", "--target", ".deps",
               "-r", "requirements.lock")


def build_repo(dest: Path, language: str, *, fixed: bool = False,
               with_manifest: bool = False) -> SyntheticRepo:
    """Build the `language` project at `dest` (which must not exist yet)."""
    project = _PROJECTS[language]
    if dest.exists():
        raise FileExistsError(dest)
    files: dict[str, str | bytes] = {
        project.source_path:
            project.fixed_source if fixed else project.defect_source,
        project.test_path: project.test_source,
        ".gitignore": project.ignored,
        ".leerie/config.toml": (
            f'test = "{project.test_command}"\n'
            f'test_scoped = "{project.scoped_command}"\n'),
        **project.extra,
    }
    install_argv = None
    if with_manifest:
        if language == "python":
            files.update(_python_manifest())
            install_argv = _PY_INSTALL
        else:
            files.update(_node_manifest())
            install_argv = ("npm", "ci")

    init_git_repo(dest)
    for rel, content in files.items():
        path = dest / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(
            content if isinstance(content, bytes) else content.encode())
    # -f: a user's global excludes must not decide what the fixture holds.
    run_git_cwd_first_stdout(dest, "add", "-f", "--", *files)
    run_git_cwd_first_stdout(dest, "commit", "-q", "-m", "crate counter")
    return SyntheticRepo(
        path=dest, language=language,
        base=run_git_cwd_first_stdout(dest, "rev-parse", "HEAD"),
        source_path=project.source_path,
        defect_source=project.defect_source,
        fixed_source=project.fixed_source,
        test_path=project.test_path,
        install_argv=install_argv)
