"""A file one process waits for is published whole, and read once it is there
(docs/TESTING.md *A file waited for is published whole*; #1432).

#1432: a child wrote its handshake with `Path(out).write_text(...)`, which
creates the file empty and then fills it; the test polled `out.exists() and
json.loads(out.read_text())`, and a poll between the two read `''` and
raised. Earlier the same shape was fixed one writer at a time (#454's
container pid file, a registry's port file) while readers elsewhere learned
to re-poll on an empty file, which only hides a torn write.

The rule: the writer renames the file into place (`tests/handshake.py`'s
`publish`, or a shell `mv`), and the reader waits for it to exist and reads
it through `published`. So no test waits for a path to exist and then reads
that path itself: its content comes through `published`, the one reader
that may.
"""
from __future__ import annotations

import ast
import os
import subprocess
import sys
import textwrap
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from tests.conftest import LOG_SH_SOURCE
from tests.handshake import published

TESTS = Path(__file__).resolve().parent
REPO = TESTS.parent
_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
_WAITERS = frozenset({"until", "auntil"})
_APPEARS = frozenset({"exists", "is_file"})
_READS = frozenset({"read_text", "read_bytes"})


def _method_calls(node: ast.AST, names: frozenset[str]) -> Iterator[ast.Call]:
    for c in ast.walk(node):
        if (isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute)
                and c.func.attr in names):
            yield c


def _waits(fn: ast.AST) -> Iterator[ast.AST]:
    """What a function waits on: a `while` loop, test and body, and the
    predicate an `until`/`auntil` polls."""
    for n in ast.walk(fn):
        if isinstance(n, ast.While):
            yield n
        elif (isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
              and n.func.id in _WAITERS and n.args):
            yield n.args[0]


def unpublished_reads(source: str) -> list[tuple[int, str]]:
    """`(line, path)` for each read of a path its function waits to appear."""
    found = []
    for fn in ast.walk(ast.parse(source)):
        if not isinstance(fn, _FUNCTIONS):
            continue
        waited = {ast.unparse(c.func.value) for w in _waits(fn)
                  for c in _method_calls(w, _APPEARS)}
        found += [(c.lineno, ast.unparse(c.func.value))
                  for c in _method_calls(fn, _READS)
                  if ast.unparse(c.func.value) in waited]
    return sorted(set(found))


def test_no_test_reads_a_file_it_waited_for_but_through_published():
    bad = [f"{f.name}:{line}: {path}"
           for f in sorted(TESTS.glob("*.py")) if f.name != "handshake.py"
           for line, path in unpublished_reads(f.read_text())]
    assert not bad, (
        "a file one process waits for is read through tests/handshake.py's "
        "`published`, its writer renaming it into place (`publish`):\n"
        + "\n".join(bad))


@pytest.mark.parametrize("body", [
    # #1432's own shape.
    "info = until(lambda: out.exists() and json.loads(out.read_text()))",
    # A wait, then a read.
    "while not out.exists():\n    time.sleep(0.1)\nn = int(out.read_text())",
    # A re-poll on an empty file.
    "while time.monotonic() < end:\n"
    "    if out.exists() and out.read_text().strip():\n"
    "        return int(out.read_text())",
    "until(lambda: (d / 'port').is_file())\nport = (d / 'port').read_bytes()",
])
def test_a_read_of_a_file_waited_for_is_found(body):
    src = "def f():\n" + textwrap.indent(body, "    ") + "\n"
    assert unpublished_reads(src)


@pytest.mark.parametrize("body", [
    "info = json.loads(published(out))",
    # A marker whose existence is the whole message.
    "until(lambda: out.exists())\nrelease.write_text('1')",
    # Another file than the one waited for.
    "until(lambda: marker.exists())\nn = int(log.read_text())",
    # A kernel file, read whole each time: nothing waits for it to appear.
    "until(lambda: 'Z' in Path('/proc/1/stat').read_text())",
])
def test_what_is_no_unpublished_read_is_left_alone(body):
    src = "def f():\n" + textwrap.indent(body, "    ") + "\n"
    assert unpublished_reads(src) == []


def test_a_published_file_is_never_read_torn(tmp_path):
    """A child publishes 8 MiB at a time, each the moment the parent asks for
    it, while the parent reads it through `published`: every read is the
    whole text. Written in place instead, most reads are torn (26 of 30
    measured): the parent finds the file while the child still fills it."""
    n, size = 30, 8 << 20
    child = subprocess.Popen([sys.executable, "-c", textwrap.dedent(f"""
        import os, sys
        sys.path.insert(0, {str(REPO)!r})
        from tests.handshake import publish
        for k in range({n}):
            go = os.path.join({str(tmp_path)!r}, f"go.{{k}}")
            while not os.path.exists(go):
                pass
            publish(os.path.join({str(tmp_path)!r}, f"out.{{k}}"),
                    str(k % 10) * {size})
        """)])
    try:
        torn = []
        for k in range(n):
            (tmp_path / f"go.{k}").touch()
            got = published(tmp_path / f"out.{k}")
            if got != str(k % 10) * size:
                torn.append((k, len(got)))
            (tmp_path / f"out.{k}").unlink()
        assert torn == []
        assert child.wait() == 0
    finally:
        child.kill()
        child.wait()


def test_leeries_run_end_record_appears_whole(leerie, tmp_path, monkeypatch):
    """The launcher polls for `orchestrator.exit_code` (DESIGN §6 *A
    launch's host-side work starts when its run has ended*): the record is
    renamed into place holding its whole line, never created empty at its
    name, and nothing of its making is left beside it."""
    record = tmp_path / "orchestrator.exit_code"
    seen = []
    real = os.replace

    def replace(src, dst):
        if Path(dst) == record:
            seen.append((record.exists(), Path(src).read_text()))
        return real(src, dst)
    monkeypatch.setattr(os, "replace", replace)
    leerie._record_run_end(tmp_path, 3)
    assert seen == [(False, "3\n")]
    assert record.read_text() == "3\n"
    assert os.listdir(tmp_path) == ["orchestrator.exit_code"]


# ── the launcher's files (#1588) ─────────────────────────────────────────────
# The launcher writes files other processes read by name: the state root's
# `.owner`, which every launch on the root compares, among them. Written in
# place, `.owner` was created empty and then filled, so a second launch on a
# fresh root could read it empty and refuse the root as another workspace's.
# Every such file goes through `_publish` (DESIGN §6 *A launch's host-side
# work starts when its run has ended*).

_IN_MODIFY, _IN_CLOSE_WRITE, _IN_MOVED_TO, _IN_CREATE = 0x2, 0x8, 0x80, 0x100


def _launcher_ownership(state_dir: Path, owner: str,
                        path_dirs: tuple | list = ()) -> subprocess.CompletedProcess:
    from tests.test_resolve_state_dir import _ownership_harness
    return subprocess.run(
        ["bash", "-c", _ownership_harness(), "--", owner, str(state_dir)],
        env={"PATH": ":".join([*map(str, path_dirs), "/usr/bin", "/bin"])},
        capture_output=True, text=True)


def _events_while(directory: Path, act: Callable[[], object]) -> list[tuple[str, int]]:
    """Every `(name, mask)` inotify reports in `directory` while `act` runs:
    the kernel's own record of what was done to each name, whatever the
    timing."""
    import ctypes
    import struct
    libc = ctypes.CDLL(None, use_errno=True)
    fd = libc.inotify_init1(os.O_NONBLOCK)
    assert fd >= 0, ctypes.get_errno()
    try:
        mask = _IN_CREATE | _IN_MODIFY | _IN_CLOSE_WRITE | _IN_MOVED_TO
        assert libc.inotify_add_watch(fd, os.fsencode(directory), mask) >= 0
        act()
        try:
            buf = os.read(fd, 1 << 16)
        except BlockingIOError:
            buf = b""
    finally:
        os.close(fd)
    events, i = [], 0
    while i < len(buf):
        _wd, m, _cookie, n = struct.unpack_from("iIII", buf, i)
        events.append((buf[i + 16:i + 16 + n].rstrip(b"\0").decode(), m))
        i += 16 + n
    return events


@pytest.mark.skipif(not sys.platform.startswith("linux"),
                    reason="inotify is Linux's")
@pytest.mark.parametrize("layout", ["empty", "runs"])
def test_the_state_roots_owner_is_never_written_at_its_name(
        tmp_path: Path, layout: str) -> None:
    """The real `_validate_state_ownership` claims a root (an empty one, and
    one from before `.owner` with `runs/`): `.owner` appears at its name
    once, holding the whole owner, and is never written there afterwards —
    every write lands on the temp beside it. Written in place (origin/main)
    `.owner` is created, then modified and closed after writing."""
    root = tmp_path / "root"
    root.mkdir()
    if layout == "runs":
        (root / "runs").mkdir()
    owner = "/work/one"
    done = []
    events = _events_while(
        root, lambda: done.append(_launcher_ownership(root, owner)))
    assert done[0].returncode == 0, done[0].stderr
    assert [m for name, m in events if name == ".owner"] == [_IN_CREATE]
    assert (root / ".owner").read_text() == owner + "\n"
    assert sorted(p.name for p in root.iterdir()) == sorted(
        [".owner"] + (["runs"] if layout == "runs" else []))


def _claim_window(bindir: Path, first_owner: str) -> None:
    """An `ln` that, before linking, lets another launch's claim land at the
    name: the deterministic interleaving of two launches on one fresh root,
    the other one first. Real programs by absolute path, none from PATH."""
    import shutil
    bindir.mkdir()
    ln = shutil.which("ln", path="/usr/bin:/bin")
    mv = shutil.which("mv", path="/usr/bin:/bin")
    shim = bindir / "ln"
    shim.write_text(
        "#!/bin/bash\n"
        'dst="${@: -1}"\n'
        f"printf '%s\\n' {first_owner!r} > \"$dst.first\"\n"
        f'{mv} -f "$dst.first" "$dst"\n'
        f'exec {ln} "$@"\n')
    shim.chmod(0o755)


def test_a_claim_another_launch_made_first_is_kept_and_compared(tmp_path):
    """Workspace B claims a fresh root while workspace A's claim lands first:
    B does not replace A's `.owner`, and refuses the root as A's. On
    origin/main B wrote its own over A's and went on, two workspaces in one
    state root."""
    root = tmp_path / "root"
    _claim_window(tmp_path / "bin", "/work/a")
    r = _launcher_ownership(root, "/work/b", [tmp_path / "bin"])
    assert r.returncode == 1, r.stderr
    assert "state-dir collision" in r.stderr
    assert "owner on file: /work/a" in r.stderr
    assert (root / ".owner").read_text() == "/work/a\n"
    assert [p.name for p in root.iterdir()] == [".owner"]


def test_a_claim_its_own_workspace_made_first_passes(tmp_path):
    """The same interleaving with one workspace on both sides: the launch
    whose link is refused reads the whole owner — its own — and goes on.
    (#1588's false collision was this shape, reading `.owner` empty.)"""
    root = tmp_path / "root"
    _claim_window(tmp_path / "bin", "/work/a")
    r = _launcher_ownership(root, "/work/a", [tmp_path / "bin"])
    assert r.returncode == 0, r.stderr
    assert (root / ".owner").read_text() == "/work/a\n"


def _publish_sh(script: str, cwd: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", "-c", "set -euo pipefail\n" + LOG_SH_SOURCE + script],
        cwd=cwd, env={"PATH": "/usr/bin:/bin"}, capture_output=True, text=True)


def test_publish_renames_whole_with_the_umasks_mode(tmp_path):
    r = _publish_sh("umask 022; printf 'one\\n' | _publish f\n"
                    "printf 'two\\n' | _publish f\n"
                    "(umask 077; printf 'k\\n' | _publish key)\n", tmp_path)
    assert r.returncode == 0, r.stderr
    assert (tmp_path / "f").read_text() == "two\n"
    assert (tmp_path / "f").stat().st_mode & 0o777 == 0o644
    assert (tmp_path / "key").stat().st_mode & 0o777 == 0o600
    assert sorted(p.name for p in tmp_path.iterdir()) == ["f", "key"]


def test_publish_claim_keeps_the_first_and_says_so(tmp_path):
    r = _publish_sh("printf 'first\\n' | _publish f claim; echo \"a=$?\"\n"
                    "rc=0; printf 'second\\n' | _publish f claim || rc=$?\n"
                    "echo \"b=$rc\"\n", tmp_path)
    assert r.returncode == 0, r.stderr
    assert r.stdout.split() == ["a=0", "b=1"]
    assert (tmp_path / "f").read_text() == "first\n"
    assert [p.name for p in tmp_path.iterdir()] == ["f"]
