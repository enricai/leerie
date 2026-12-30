"""`build_ec2_launcher_env` has exactly one implementation: tests/ec2_stub.py's.

tests/test_ec2_launcher_readonly_verbs.py and tests/test_ec2_launcher_stop.py
each used to redefine a near-identical `_env(tmp_path, aws_dir)` (builds the
minimal PATH/USER_REPO/LEERIE_REPO/HOME/LEERIE_STATE_HOST_DIR/
LEERIE_STATE_DIR/AWS_* env dict a `leerie` launcher subprocess needs against
the stubbed `aws` binary), differing only in extras: readonly_verbs.py
additionally created a `remote-work` dir and returned a 3-tuple; stop.py
accepted an optional pre-built `home` Path and returned a 2-tuple.
Consolidated into tests/ec2_stub.py's `build_ec2_launcher_env`, following the
same single-owner convention as `write_ec2_sidecar`
(tests/test_no_duplicate_ec2_sidecar_helper.py).

A copy is recognised by WHAT IT BUILDS, never by its name. This guard used to
match `def _env(` / `def build_ec2_launcher_env(`: a name says nothing about a
body, so it flagged an unrelated `_env` that sets up a regression-gate test
(tests/test_regression_start_gate.py) while three exact copies of the env
under other names — `_launcher_env`, `_seam_env`, and one inlined in a
fixture — passed it unseen. Now a copy is any function, under any name, whose
code names every key the owner's env sets; that key set is read from the
owner's own definition, so it follows the owner as it changes.

This is the same defect class, and the same guard shape, as
`tests/test_no_duplicate_ec2_sidecar_helper.py`,
`tests/test_no_duplicate_ec2_knob.py`, and
`tests/test_no_duplicate_launcher_splitters.py`: a hand-copied fixture
helper is body-blind by construction, so another file could silently
reintroduce a copy that drifts from the shared one without any test
noticing — unless something scans for it.
"""
from __future__ import annotations

import ast
import warnings
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
OWNER = TESTS_DIR / "ec2_stub.py"
OWNER_NAME = "build_ec2_launcher_env"

_FUNCS = (ast.FunctionDef, ast.AsyncFunctionDef)


def _parse(text: str) -> ast.Module:
    # A scanned test file's own invalid escape in a string literal is not
    # this guard's finding.
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SyntaxWarning)
        return ast.parse(text)


def _names_in(node: ast.AST) -> set[str]:
    """Every string the code under `node` names: string constants (dict
    keys, subscript keys) and keyword-argument names (`dict(KEY=...)`)."""
    out: set[str] = set()
    for n in ast.walk(node):
        if isinstance(n, ast.Constant) and isinstance(n.value, str):
            out.add(n.value)
        elif isinstance(n, ast.keyword) and n.arg:
            out.add(n.arg)
    return out


def _owner_def() -> ast.FunctionDef:
    defs = [n for n in ast.walk(_parse(OWNER.read_text()))
            if isinstance(n, _FUNCS) and n.name == OWNER_NAME]
    assert len(defs) == 1, (
        f"expected exactly one {OWNER_NAME} in tests/ec2_stub.py, found "
        f"{len(defs)} — the duplicate scan has no owner to compare against")
    return defs[0]


def _env_keys() -> frozenset[str]:
    """The keys of the env dict the owner builds."""
    keys = {
        k.value
        for d in ast.walk(_owner_def()) if isinstance(d, ast.Dict)
        for k in d.keys
        if isinstance(k, ast.Constant) and isinstance(k.value, str)
    }
    return frozenset(keys)


def _copies_in(tree: ast.Module, keys: frozenset[str],
               skip: ast.AST | None = None) -> list[str]:
    """The innermost functions in `tree` whose code names every key."""
    hits = []
    for f in ast.walk(tree):
        if not isinstance(f, _FUNCS) or f is skip or not keys <= _names_in(f):
            continue
        inner = any(g is not f and g is not skip and isinstance(g, _FUNCS)
                    and keys <= _names_in(g) for g in ast.walk(f))
        if not inner:
            hits.append(f.name)
    return hits


def _files_building_the_env(root: Path = TESTS_DIR) -> dict[str, list[str]]:
    keys = _env_keys()
    hits: dict[str, list[str]] = {}
    for path in sorted(root.rglob("*.py")):
        if path.name == Path(__file__).name:
            continue
        try:
            text = path.read_text(errors="replace")
        except OSError:
            continue
        tree = _parse(text)
        skip = None
        if path == OWNER:
            skip = next(n for n in ast.walk(tree)
                        if isinstance(n, _FUNCS) and n.name == OWNER_NAME)
        found = _copies_in(tree, keys, skip)
        if found:
            hits[path.name] = found
    return hits


def test_no_test_file_reimplements_the_helper() -> None:
    strays = _files_building_the_env()
    assert not strays, (
        f"{strays} build the EC2 launcher env themselves. Import "
        f"build_ec2_launcher_env from tests/ec2_stub.py instead of copying "
        f"it — a hand-copied fixture is body-blind by construction and can "
        f"silently drift from the shared version."
    )


def test_the_owner_actually_defines_it() -> None:
    """Anti-vacuity: a scan whose target no longer exists passes forever.

    If the helper is renamed or refactored away in tests/ec2_stub.py, or
    stops building its env as a dict, the test above would certify "no
    duplicates" against an empty key set (which every function covers) or
    none at all. Pin the real definition and the env it builds.
    """
    keys = _env_keys()
    assert {"PATH", "HOME", "LEERIE_STATE_DIR", "AWS_ACCESS_KEY_ID"} <= keys, (
        f"{OWNER_NAME}'s env keys read as {sorted(keys)} — the duplicate "
        f"scan's key set is stale, so its result above is meaningless")


_PLANTED_COPY = '''
def _make_env(tmp_path, aws_dir):
    state_dir = tmp_path / ".leerie" / "myrepo"
    env = dict(os.environ)
    env.update({{{entries}}})
    return env, state_dir
'''


def test_scan_detects_a_copy_under_any_name(tmp_path: Path) -> None:
    """Anti-vacuity: a reproduction under a name the old scan never matched
    is caught, so the scan reads the body, not the name."""
    keys = sorted(_env_keys())
    entries = ", ".join(f'"{k}": "x"' for k in keys)
    (tmp_path / "test_fake_ec2_env_copy.py").write_text(
        _PLANTED_COPY.format(entries=entries))
    assert _files_building_the_env(tmp_path) == {
        "test_fake_ec2_env_copy.py": ["_make_env"]}


def test_a_helper_named_env_that_builds_something_else_is_not_a_copy(
        tmp_path: Path) -> None:
    """The false positive this guard used to raise: a test's own `_env`
    helper that sets up something other than the launcher env."""
    (tmp_path / "test_fake_other_env.py").write_text(
        "def _env(leerie, tmp_path, monkeypatch, src):\n"
        "    repo = _setup(leerie, tmp_path, monkeypatch, src)\n"
        "    return repo, {'PATH': '/usr/bin', 'HOME': str(tmp_path)}\n")
    assert _files_building_the_env(tmp_path) == {}
