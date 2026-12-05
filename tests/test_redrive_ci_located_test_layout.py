"""A red merge check whose diagnostics are in a test the run added may be
closed by changing that test's layout, and only its layout (#700; DESIGN §8
*No re-drive round changes a test the run added*, §9 *The repository's own
merge checks run too*, step 5).

Before the fix a red gate's `ci_parity.final.unmet` entry carried no
diagnostics, and the run-added test rule rolled back every round that
touched the file, whatever its change: the rounds that sorted the test's
imports were rolled back, the rounds that left it were kept with the check
still red, and the same note went to every round until the budget ended.

The run-path tests drive the real `_run_ci_parity_final` (a real lint gate
over the run's test, run as a process) and the real `_run_delivery_redrive`
on a real git repository with a real pytest, through
`tests/test_comment_only_test_change.py`'s re-drive world. Stubbed:
`claude_p` (the round's edit), the held-out evaluation and the base-form
measurement, as that world stubs them. Synthetic text.
"""
from __future__ import annotations

import asyncio

import pytest

import tests.test_comment_only_test_change as tc
from tests.conftest import run_git_cwd_first_stdout as _git
from tests.test_comment_only_test_change import (
    _real_final, _redrive_world, _round_edit, _with_merge_checks,
    needs_parser)

ADDED = "tests/test_added.py"
RUN_ADDED = ("import sys\nimport os\n\nLIMIT = 1\nLIMIT = 2\n\n"
             "def test_added():\n    assert 1 + 1 == LIMIT\n\n"
             "def test_other():\n    assert 'a' * 2 == 'aa'\n")
# The imports sorted, the file laid out again: the same cases asserting the
# same things.
SORTED = ("import os\nimport sys\n\nLIMIT = 1\nLIMIT = 2\n\n\n"
          "def test_added():\n    assert 1+1 == LIMIT\n\n\n"
          "def test_other():\n    assert 'a'*2 == \"aa\"\n")
# Sorted, and an assertion weakened too.
SORTED_WEAKER = SORTED.replace("assert 1+1 == LIMIT", "assert 1+1 >= 0")
# Sorted, and two statements swapped: the same tokens in another order, which
# the layout form does not see, and which changes what `test_added` reports.
SORTED_SWAPPED = SORTED.replace("LIMIT = 1\nLIMIT = 2\n",
                                "LIMIT = 2\nLIMIT = 1\n")
DIAG = f"{ADDED}\tlint/organizeImports: sort these imports"
SORT = r'''
import pathlib, sys
p = pathlib.Path("tests/test_added.py")
lines = p.read_text().splitlines() if p.exists() else []
imps = [l for l in lines if l.startswith("import ")]
if imps != sorted(imps):
    print("tests/test_added.py:1:1 lint/organizeImports: sort these imports")
    sys.exit(1)
sys.exit(0)
'''


def _world(leerie, tmp_path, monkeypatch, edit: str):
    """The run's test has unsorted imports, so the `sort` gate is red when
    the re-drive starts, located in that file; every round sorts them, with
    `edit` as the file it leaves."""
    real = leerie._run_ci_parity_final
    w = _redrive_world(leerie, tmp_path, monkeypatch, run_added=RUN_ADDED)
    monkeypatch.setattr(tc, "LINT", SORT)
    _with_merge_checks(leerie, w, tmp_path, monkeypatch, ["sort"])
    _real_final(leerie, monkeypatch, real)
    start = asyncio.run(leerie._run_ci_parity_final(w.dir, w.st, w.caps))
    w.edits = [_round_edit(edit)] * 3
    return w, start


def _groups(w) -> list[dict]:
    return [g for r in w.st.data["delivery_redrive"]["rounds"]
            for g in r["groups"]]


def test_a_red_gate_carries_the_diagnostics_its_run_printed(
        leerie, tmp_path, monkeypatch):
    w, start = _world(leerie, tmp_path, monkeypatch, SORTED)
    assert [(u["id"], u["why"], u["diagnostics"]) for u in start] == [
        ("sort", "red", [DIAG])]


@needs_parser
def test_the_run_s_test_laid_out_for_the_red_check_is_kept_and_converges(
        leerie, tmp_path, monkeypatch):
    w, _start = _world(leerie, tmp_path, monkeypatch, SORTED)
    w.run()
    g = _groups(w)[0]
    assert not g.get("rolled_back"), g.get("added_test_breach")
    assert g["added_test_breach"] == []
    assert g["ci_layout_licensed"] == [ADDED]
    assert _git(w.staging, "show", f"HEAD:{ADDED}") == SORTED.rstrip("\n")
    assert "PINNED" in w.a_text("HEAD")
    fin = w.st.data["ci_parity"]["final"]
    assert fin["sha"] == _git(w.staging, "rev-parse", "HEAD")
    assert fin["unmet"] == []


@needs_parser
@pytest.mark.parametrize("edit", [SORTED_WEAKER, SORTED_SWAPPED],
                         ids=["assertion-changed", "outcome-changed"])
def test_a_change_beyond_layout_or_its_runner_s_agreement_is_a_breach(
        leerie, tmp_path, monkeypatch, edit):
    w, _start = _world(leerie, tmp_path, monkeypatch, edit)
    start_sha = _git(w.staging, "rev-parse", "HEAD")
    w.run()
    g = _groups(w)[0]
    assert g["added_test_breach"] == [f"{ADDED} (a test this run added)"]
    assert g.get("rolled_back")
    assert "ci_layout_licensed" not in g
    assert _git(w.staging, "show", f"HEAD:{ADDED}") == RUN_ADDED.rstrip("\n")
    assert _git(w.staging, "rev-parse", "HEAD") == start_sha


# --- the layout form, by value -----------------------------------------------

TS = (b"import { b, a } from './x';\nimport z from 'z'\n"
      b"it('t', () => { expect(a).toBe(1) })\n")


@needs_parser
@pytest.mark.parametrize("path,before,after,same", [
    ("x.test.ts", TS,
     b'import z from "z";\nimport { a, b } from "./x";\n\n'
     b'it("t", () => {\n  expect(a).toBe(1);\n});\n', True),
    ("x.test.ts", TS, TS.replace(b"toBe(1)", b"toBe(2)"), False),
    ("x.test.ts", TS, TS.replace(b"toBe(1)", b"not.toBe(1)"), False),
    ("x.test.ts", TS, TS + b"// a note\n", False),
    ("x.test.ts", TS, TS.replace(b"it('t'", b"it.skip('t'"), False),
    ("test_x.py", b"import sys\nimport os\n\ndef test_a():\n    assert x == 1\n",
     b"import os\nimport sys\n\n\ndef test_a():\n    assert x==1\n", True),
    ("test_x.py", b"def test_a():\n    assert (1,) != 1\n",
     b"def test_a():\n    assert (1) != 1\n", False),
    ("test_x.py", b"def test_a():\n    assert x == 1\n",
     b"def test_a():\n    assert x != 1\n", False),
    ("test_x.py", b"def test_a():\n    assert x == 'aa'\n",
     b'def test_a():\n    assert x == "aa"\n', True),
    ("test_x.py", b"def test_a():\n    assert x.split(',')\n",
     b"def test_a():\n    assert x.split(';')\n", False),
    ("test_x.py", b"def test_a():\n    assert x == \"'\"\n",
     b"def test_a():\n    assert x == '\"'\n", False),
    ("test_x.py", b"def test_a():\n    assert x == 1\n", None, False),
])
def test_layout_only_change_by_value(leerie, path, before, after, same):
    assert leerie._layout_only_change(path, before, after) is same


def test_without_a_grammar_nothing_is_layout_only(leerie):
    assert leerie._layout_only_change("notes.unknownext", b"a b",
                                      b"b  a") is False


@needs_parser
def test_only_files_a_handed_check_names_are_licensed(leerie, tmp_path):
    """`_redrive_ci_test_licence` reads the notes: the same layout change
    is licensed when a handed check's diagnostics name the file (under its
    cwd), and not when no handed check does."""
    repo = tmp_path / "r"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "t@t")
    _git(repo, "config", "user.name", "t")
    (repo / "pkg" / "tests").mkdir(parents=True)
    f = repo / "pkg" / "tests" / "test_added.py"
    f.write_text(RUN_ADDED)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "a")
    pre = _git(repo, "rev-parse", "HEAD")
    f.write_text(SORTED)
    _git(repo, "commit", "-qam", "b")
    post = _git(repo, "rev-parse", "HEAD")
    note = {"kind": "ci_check", "cwd": "pkg",
            "diagnostics": ["tests/test_added.py\tsort these imports"]}
    assert leerie._redrive_ci_test_licence(repo, pre, post, [note]) == [
        "pkg/tests/test_added.py"]
    assert leerie._redrive_ci_test_licence(
        repo, pre, post, [{**note, "cwd": "."}]) == []
    assert leerie._redrive_ci_test_licence(
        repo, pre, post, [{**note, "kind": "unmet_item"}]) == []
