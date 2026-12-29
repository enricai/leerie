"""A line number is git's (DESIGN §12 *A line number is git's*; #1471).

Leerie compares the line numbers it counts with numbers git, a parser or a
runner counted: a `git diff -U0` hunk, a located note's lines, a parser's
rows. Git counts lines at `\\n` alone. `str.splitlines` also cuts at a form
feed, a vertical tab, a lone carriage return, `\\x1c`-`\\x1e`, NEL and the
Unicode line and paragraph separators (`bytes.splitlines` at a lone `\\r`),
and a newline-translating read (`subprocess.run(text=True)`,
`Path.read_text`) turns a lone `\\r` into a line: each shifts every later
line one number from git's. `_git_lines` counts as git does, and every site
that numbers lines against such a number uses it on untranslated text.

Real git and the real functions; synthetic text.
"""
from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from tests.conftest import init_git_repo, run_git_repo_first

SEPARATORS = ["\x0c", "\x0b", "\r", "\x1c", "\x1d", "\x1e", "\x85",
              " ", " "]


def _commit_bytes(repo: Path, rel: str, data: bytes, msg: str) -> str:
    (repo / rel).parent.mkdir(parents=True, exist_ok=True)
    (repo / rel).write_bytes(data)
    run_git_repo_first(repo, "add", rel)
    run_git_repo_first(repo, "commit", "-q", "-m", msg)
    return run_git_repo_first(repo, "rev-parse", "HEAD").stdout.strip()


@pytest.mark.parametrize("sep", SEPARATORS)
def test_only_a_newline_ends_a_line(leerie, sep):
    text = f"one\ntw{sep}o\nthree\n"
    assert leerie._git_lines(text) == ["one", f"tw{sep}o", "three"]
    if sep == "\r":
        assert leerie._git_lines(text.encode()) == [b"one", b"tw\ro",
                                                    b"three"]


def test_lines_as_git_ends_them(leerie):
    gl = leerie._git_lines
    assert gl("") == []
    assert gl("\n") == [""]
    assert gl("a") == ["a"]
    assert gl("a\nb") == ["a", "b"]
    assert gl("a\r\nb\r\n") == ["a", "b"]
    assert gl("a\r\r\n") == ["a\r"]
    assert gl("a\n\nb\n") == ["a", "", "b"]


@pytest.mark.parametrize("data", [b"", b"\n", b"a", b"a\nb", b"a\nb\n",
                                  b"a\r\nb\r\n", b"x\f\ry\n\n", b"\r\r\n"])
def test_keepends_keeps_every_byte(leerie, data):
    got = leerie._git_lines(data, keepends=True)
    assert b"".join(got) == data
    assert all(x.endswith(b"\n") for x in got[:-1])
    assert len(got) == data.count(b"\n") + (not data.endswith(b"\n")
                                            and data != b"")


@pytest.mark.parametrize("sep", ["\x0c", "\r", " "])
def test_a_located_unit_digests_gits_lines(leerie, tmp_path, sep):
    """A located note naming line 3 is the digest of git's line 3 — the
    line a later -U0 hunk names — not the line before it."""
    repo = init_git_repo(tmp_path / "r")
    lines = ["l1", f"l2{sep}x", "l3", "l4"]
    data = ("\n".join(lines) + "\n").encode()
    sha = _commit_bytes(repo, "f.txt", data, "f")
    note = {"kind": "unmet_item", "process": True,
            "locations": [{"path": "f.txt", "start_line": 3,
                           "end_line": 3}]}
    got = leerie._redrive_located_units(repo, sha, note)
    want = hashlib.sha256(b"l3\n").hexdigest()[:16]
    assert got == {f"f.txt:3-3:{want}": "f.txt"}
    note["locations"][0].update(start_line=5, end_line=5)
    assert leerie._redrive_located_units(repo, sha, note) == {}


def test_a_carried_line_keeps_gits_number_past_a_lone_cr(leerie, tmp_path):
    """A content line holding a lone `\\r` then a hunk header's text is one
    line of the diff, not a header: line 5 below the change is carried by
    the real hunk alone (one line added above it: line 6)."""
    repo = init_git_repo(tmp_path / "r")
    old = b"a\nb\nc\nd\ne\n"
    new = b"a\nfake\r@@ -1 +1,50 @@\nb\nc\nd\ne\n"
    base = _commit_bytes(repo, "f.txt", old, "old")
    rev = _commit_bytes(repo, "f.txt", new, "new")
    assert leerie._lines_carried(["-C", str(repo)], base, rev, "f.txt",
                                 5, 5) == (6, 6)


@pytest.mark.parametrize("sep", ["\x0c", "\r", " "])
def test_an_added_line_is_one_line(leerie, tmp_path, sep):
    repo = init_git_repo(tmp_path / "r")
    base = _commit_bytes(repo, "f.txt", b"a\n", "a")
    _commit_bytes(repo, "f.txt", f"a\nb{sep}c\n".encode(), "b")
    assert leerie._diff_added_lines(repo, [f"{base}..HEAD"]) == [
        ("f.txt", f"b{sep}c")]


def test_a_patch_hunk_is_not_cut_at_a_lone_cr(leerie):
    """A content line with a lone `\\r` then `@@ ` is inside its hunk: the
    patch is one header and one hunk, as `git apply` reads it."""
    patch = (b"diff --git a/f b/f\n--- a/f\n+++ b/f\n"
             b"@@ -1 +1,2 @@\n a\n+x\r@@ -9 +9 @@\n")
    got = leerie._settled_change_hunks(patch)
    assert got == [patch]


@pytest.mark.parametrize("sep", ["\x0c", " "])
def test_an_assertions_rows_are_gits_lines(leerie, sep):
    """A parser's rows count at `\\n` alone: the assertion on row 3 is the
    quoted line 3 of the source."""
    source = f"setup(){sep}more\nprep()\nexpect(total()).toBe(3)\n"
    got = leerie._falsifier_quoted_assertion_lines(
        source, "expect(total()).toBe(3)", [{"start": 3, "end": 3}])
    assert got == {3}


@pytest.mark.parametrize("sep", ["\x0c", "\r", " "])
def test_a_runners_line_is_gits_line_in_the_unmet_evidence(leerie, sep):
    """A runner's failing line 3 is the assertion on git's line 3."""
    lines = leerie._git_lines(f"a{sep}b\nprep()\nexpect(x).toBe(1)\n")
    got = leerie._unmet_case(lines, "c", 3, "boom")
    assert got["assertion"] == "expect(x).toBe(1)"


def test_a_blob_read_for_the_schema_gate_is_untranslated(leerie, tmp_path):
    """`_sg_required_fields` reads both sides' blobs as git holds them: a
    lone `\\r` is still a `\\r`, so `_sg_where_lines` and the diff's `+`
    counter number the same lines."""
    repo = init_git_repo(tmp_path / "r")
    base = _commit_bytes(repo, "s.ts", b"a\rb\n", "a")
    head = _commit_bytes(repo, "s.ts", b"a\rb\nc\n", "b")
    *_rest, base_src = leerie._sg_required_fields(repo, base, head, "s.ts",
                                                  {})
    assert base_src == "a\rb\n"
