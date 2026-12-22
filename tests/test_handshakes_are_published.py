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
from collections.abc import Iterator
from pathlib import Path

import pytest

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
