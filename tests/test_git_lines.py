"""A line number is git's (DESIGN §12 *A line number is git's*; #1471).

Leerie compares the line numbers it counts with numbers git, a parser, a
worker or a runner counted: a `git diff -U0` hunk, a located note's lines, a
parser's rows, a review's cited lines. Git counts lines at `\\n` alone. `str.splitlines` also cuts at a form
feed, a vertical tab, a lone carriage return, `\\x1c`-`\\x1e`, NEL and the
Unicode line and paragraph separators (`bytes.splitlines` at a lone `\\r`),
and a newline-translating read (`subprocess.run(text=True)`,
`Path.read_text`) turns a lone `\\r` into a line: each shifts every later
line one number from git's. `_git_lines` counts as git does, and every site
that numbers lines against such a number uses it on untranslated text,
read as bytes. A runner counts as its language does (V8 also at a lone
`\\r`, `\\u2028`, `\\u2029`): its line is any of `_runner_lines`.

Real git and the real functions; synthetic text.
"""
from __future__ import annotations

import hashlib
import re
import shutil
import subprocess
import sys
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


@pytest.mark.covers("check:a-line-number-is-git-s")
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


def test_a_runners_line_is_gits_line_in_the_unmet_evidence(leerie):
    """With no other line boundary before it, a runner's failing line 3 is
    the assertion on git's line 3."""
    got = leerie._unmet_case("a b\nprep()\nexpect(x).toBe(1)\n", "c", 3,
                             "boom")
    assert got["line"] == 3 and got["assertion"] == "expect(x).toBe(1)"


@pytest.mark.parametrize("sep", ["\x0c", "\r", "\u2028"])
def test_a_runners_line_a_boundary_makes_ambiguous_names_no_line(leerie,
                                                                  sep):
    """After a lone `\\r` (V8 and CPython count it), `\\u2028` (V8) or any
    other Unicode line boundary (no runner table is kept), the runner's
    line 3 can be git's line 2 or 3: it names no line, and the quote finds
    the assertion."""
    text = f"a{sep}b\nexpect(x).toBe(1)\nmore()\n"
    got = leerie._unmet_case(text, "c", 3, "boom", "expect(x).toBe(1)")
    assert got["line"] == 2 and got["assertion"] == "expect(x).toBe(1)"
    bare = leerie._unmet_case(text, "c", 3, "boom")
    assert "line" not in bare and "assertion" not in bare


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


# === a runner's line =======================================================

@pytest.mark.parametrize("text,n,want", [
    ("a\nb\nc\n", 3, [3]),
    ("a\r\nb\r\nc\r\n", 3, [3]),
    ("a\rb\nc\n", 3, [2, 3]),
    ("a\rb\rc\nd\n", 4, [2, 3, 4]),
    ("a b\nc\n", 3, [2, 3]),
    ("a\nb\rc\n", 2, [2]),
    ("a\n", 5, [2, 3, 4, 5]),
])
def test_a_runners_line_is_any_line_between_gits_and_unicodes(leerie, text,
                                                               n, want):
    """Line `n` as a runner counts it is git's line `n` when no other
    boundary precedes it, else any line from the one on which
    `splitlines`' `n`-th line starts to `n`."""
    assert leerie._runner_lines(text, n) == want


def test_v8_and_cpython_lines_are_among_the_candidates(leerie, tmp_path):
    """The real runners: a lone `\\r` on line 1 and an error raised on git's
    line 2 — node and python3 report line 3; git's 2 is a candidate of each
    file's own text."""
    runs = []
    if shutil.which("node"):
        js = tmp_path / "cr.js"
        js.write_bytes(b'const a = 1;\r// x\nthrow new Error("boom");\n')
        r = subprocess.run(["node", str(js)], capture_output=True, text=True)
        runs.append((js, re.search(r"cr\.js:(\d+)", r.stderr)))
    py = tmp_path / "cr.py"
    py.write_bytes(b"x = 1\r# c\nraise ValueError('boom')\n")
    r = subprocess.run([sys.executable, str(py)], capture_output=True,
                       text=True)
    runs.append((py, re.search(r"line (\d+)", r.stderr)))
    for path, m in runs:
        n = int(m.group(1))
        assert n == 3
        assert leerie._git_lines(path.read_bytes())[1].startswith(
            b"throw" if path.suffix == ".js" else b"raise")
        assert 2 in leerie._runner_lines(path.read_bytes().decode(), n)


@pytest.mark.covers("check:a-line-number-is-git-s")
def test_a_runners_line_past_a_lone_cr_is_at_the_assertion(leerie):
    """The at-assertion gate takes the runner's line as any line it can be:
    the runner's line 4 after a lone `\\r` is the quoted assertion on git's
    line 3; a setup line it cannot be is still not at the assertion."""
    source = ('import x from "y";\r// c\n'
              'it("t", () => {\n  expect(v).toBe(2);\n});\n')
    asserts = [{"start": 3, "end": 3}]
    q = "expect(v).toBe(2);"
    assert leerie._falsifier_quoted_assertion_lines(source, q, asserts) == {3}
    at = leerie._falsifier_failed_at_assertion
    assert at(["Error\n    at /w/p.test.ts:4:3"], "p.test.ts", source, q,
              asserts=asserts)
    assert not at(["Error\n    at /w/p.test.ts:6:1"], "p.test.ts", source, q,
                  asserts=asserts)


@pytest.mark.parametrize("sep", ["\r", " "])
def test_a_pinned_line_a_runner_cannot_place_asks_nothing(leerie, tmp_path,
                                                          monkeypatch, sep):
    """A broken pinned case's failing line names a line only when the
    runner's count cannot place it elsewhere: line 3 after a lone `\\r` or
    `\\u2028` is "no failing line"; line 3 with none before it is the line
    the judge is asked about."""
    import asyncio
    from tests.test_delivery_detection import _repo, _st
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    asked = []

    async def judge(**kw):
        asked.append(kw["user_prompt"])
        raise leerie.WorkerError("stub")
    monkeypatch.setattr(leerie, "claude_p", judge)

    def verdict(text):
        return asyncio.run(leerie._task_contradiction_verdict(
            st, dict(leerie.DEFAULT_CAPS), {}, {},
            {"id": "t.test.ts :: c", "file": "t.test.ts", "message": "x",
             "line": 3}, base=head, head=head, pinned_text=text))
    amb = verdict(f"a{sep}b\nexpect(add(2, 3)).toBe(5);\nx\n")
    assert (amb.get("unjudged"), "status" in amb) == ("no_failing_line",
                                                      False)
    assert asked == []
    one = verdict("a b\nc\nexpect(add(2, 3)).toBe(5);\n")
    assert one["line"] == 3
    assert one["line_text"] == "expect(add(2, 3)).toBe(5);"
    assert len(asked) == 1


# === readers that number lines read bytes ==================================

@pytest.mark.covers("check:a-line-number-is-git-s")
def test_a_review_quote_is_carried_past_a_lone_cr(leerie, tmp_path,
                                                  monkeypatch):
    """`_review_lines_carried` numbers a finding's file at a commit
    (`_blob_at`) against `_lines_carried`'s git hunks: with a lone `\\r` on
    line 1, the quote on git's line 8 at the new commit is line 7 at the
    old one, where it is."""
    work = init_git_repo(tmp_path / "w")
    rows = ["a\r b"] + [f"line{i}" for i in range(2, 11)]
    old = _commit_bytes(work, "f.py", ("\n".join(rows) + "\n").encode(), "o")
    new = _commit_bytes(work, "f.py",
                        ("\n".join(["top"] + rows) + "\n").encode(), "n")
    monkeypatch.setattr(leerie, "_run_repo", lambda st: work)
    f = {"path": "f.py", "quote": "line7", "line_start": 8, "line_end": 8}
    assert leerie._blob_at(None, old, "f.py").startswith("a\r b\n")
    assert leerie._review_lines_carried(None, f, old, new) == (7, 7)
    assert leerie._tree_blob(work, old, "f.py").startswith("a\r b\n")


# === a probe's facts are git's lines (the real facts read) =================

def _ts_tree(tmp_path: Path) -> Path:
    import os
    from tests.test_delivery_detection import _ts_dir
    tree = tmp_path / "tree"
    (tree / "node_modules").mkdir(parents=True)
    os.symlink(_ts_dir(), tree / "node_modules" / "typescript")
    return tree


def _needs_ts():
    from tests.test_delivery_detection import _ts_dir
    return pytest.mark.skipif(_ts_dir() is None,
                              reason="node or the typescript package "
                              "unavailable")


PROBE = ('import { it, expect } from "vitest";{sep}// note\n'
         'it("adds", () => {\n'
         '  const v = 1 + 1;\n'
         '  expect(v).toBe(2);\n'
         '});\n')


def _placed(leerie, tmp_path: Path, text: str, case: str,
            rel: str = "probe/p.test.ts") -> dict:
    from tests.test_delivery_detection import _placed_facts
    src = tmp_path / "src.test.ts"
    src.write_bytes(text.encode())
    return _placed_facts(leerie, tmp_path, _ts_tree(tmp_path), src, rel,
                         case)


@pytest.mark.covers("check:a-line-number-is-git-s")
@_needs_ts()
@pytest.mark.parametrize("sep", ["\r", " "])
def test_a_probes_facts_are_gits_lines(leerie, tmp_path, sep):
    """The falsifier's facts read (`_probe_case_facts_placed`, its sandboxed
    effects script) of a probe with a lone `\\r` or `\\u2028` on line 1: the
    case is git's lines 2-5, its assertion git's line 4 — the line
    `_falsifier_quoted_assertion_lines` numbers, so the quote is an
    assertion (`assertion_in_case`, `at_assertion`)."""
    text = PROBE.replace("{sep}", sep)
    facts = _placed(leerie, tmp_path, text, "adds")
    assert "error" not in facts, facts
    assert (facts["start"], facts["end"]) == (2, 5)
    assert facts["asserts"] == [{"start": 4, "end": 4}]
    assert leerie._git_lines(text)[3].strip() == "expect(v).toBe(2);"
    assert leerie._falsifier_quoted_assertion_lines(
        text, "expect(v).toBe(2);", facts["asserts"]) == {4}


@_needs_ts()
def test_a_rerun_probe_past_a_lone_cr_fails_at_its_assertion(leerie,
                                                             tmp_path):
    """`_rerun_probe_verdict` reads the saved probe as bytes: the runner's
    line 5 (V8 counts the lone `\\r`) is git's assertion line 4 — `fail`;
    its line 2 (git's 1 or 2: the import or the case's opening), which no
    count makes the assertion or a statement it reads, is `broken`."""
    import asyncio
    from tests.test_delivery_detection import _repo, _st
    text = PROBE.replace("{sep}", "\r")
    src = tmp_path / "saved" / "p.test.ts"
    src.parent.mkdir()
    src.write_bytes(text.encode())
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    tree = _ts_tree(tmp_path)
    q = "expect(v).toBe(2);"

    def verdict(line):
        return asyncio.run(leerie._rerun_probe_verdict(
            st, tree, str(src), "probe/p.test.ts", q,
            {"probe/p.test.ts :: adds":
             [f"AssertionError\n    at /w/probe/p.test.ts:{line}:13"]}))
    assert verdict(5) == "fail"
    assert verdict(2) == "broken"


@_needs_ts()
def test_a_contradiction_quote_past_a_lone_cr_is_an_assertion(leerie,
                                                              tmp_path):
    """`_contradiction_check` with the real facts of a pinned and an
    independent case, each with a lone `\\r` before it: each side's
    assertion quote names a line in its case's assertions — verified."""
    pinned = PROBE.replace("{sep}", "\r")
    indep = ('import { it, expect } from "vitest";\r\r// two\n'
             'it("sums", () => {\n'
             '  expect(1 + 2).toBe(3);\n'
             '});\n')
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    fa = _placed(leerie, tmp_path / "a", pinned, "adds")
    fb = _placed(leerie, tmp_path / "b", indep, "sums")
    assert "error" not in fa and "error" not in fb, (fa, fb)
    res = {"evidence": [
        {"test": "pinned", "quote": "expect(v).toBe(2);"},
        {"test": "independent", "quote": "expect(1 + 2).toBe(3);"}]}
    fails, first = leerie._contradiction_check(
        res, {"pinned": pinned, "independent": indep}, {},
        {"pinned": fa["asserts"], "independent": fb["asserts"]})
    assert fails == []
    assert first == {"pinned": "expect(v).toBe(2);",
                     "independent": "expect(1 + 2).toBe(3);"}
