"""A citation stands on the lines its quote starts on (DESIGN §8 *A citation
stands on the lines its quote starts on*, #957).

A delivery judge's citation into a run-written test file is evidence only
through the case its quote lies in (*A run-written case counts as evidence
only if it fails on the base*), and a read's lines (*Reads that split on
unchanged lines are a reading of the task, asked once*) are the whole lines
its quotes span. Both were found by taking the quote's "first line" from a
quote whose normal form has no line breaks left, so a multi-line quote
matched no single line and was read at the start of the span searched —
three lines above the cited start, or line 1 of the file.

Every test drives the real `_verify_delivery_cite` / `_cite_whole_lines` over
a real git repository; only the base measurement's product (`base_status`:
each case's status on the base, for the blob HEAD has) is given, as
`_run_written_case_base_status` records it.
"""
from __future__ import annotations

import sys as _sys0
from pathlib import Path as _P0
_sys0.path.insert(0, str(_P0(__file__).resolve().parent.parent / "orchestrator"))
import leerie  # noqa: E402
import types
from pathlib import Path

import pytest

from tests.conftest import run_git_cwd_first_stdout as _git

REL = "tests/test_ab.py"
# Case A fails on the base, case B passes there; each body is two lines.
SRC = ("from calc import add\n"            # 1
       "\n"                                # 2
       "def test_adds_two_numbers():\n"    # 3  case A
       "    got = add(2, 3)\n"             # 4
       "    assert got == 5\n"             # 5
       "\n"                                # 6
       "def test_zero_is_zero():\n"        # 7  case B
       "    got = add(0, 0)\n"             # 8
       "    assert got == 0\n")            # 9
QUOTE_A = "    got = add(2, 3)\n    assert got == 5"
QUOTE_B = "    got = add(0, 0)\n    assert got == 0"


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    (repo / "tests").mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@x")
    _git(repo, "config", "user.name", "t")
    (repo / REL).write_text(SRC)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "run")
    return repo


@pytest.fixture
def record(tree: Path) -> types.SimpleNamespace:
    return types.SimpleNamespace(own="", own_start=None, base_status={REL: {
        "blob": _git(tree, "rev-parse", f"HEAD:{REL}"),
        "cases": {f"{REL} :: test_adds_two_numbers": "fails",
                  f"{REL} :: test_zero_is_zero": "passes"}}})


def _cite(ls: int, le: int, quote: str) -> dict:
    return {"path": REL, "line_start": ls, "line_end": le, "quote": quote}


def test_a_quote_of_a_base_passing_case_cited_from_the_slack_verifies_nothing(
        tree, record):
    """Lines 8–9 of case B, cited 7–9: on origin/main the span searched
    starts at line 4, inside case A, and the citation verified (`ok`)."""
    assert leerie._verify_delivery_cite(_cite(7, 9, QUOTE_B), tree, record,
                                        {}) == "test_passes_on_base"


def test_the_same_quote_in_the_base_failing_case_is_evidence(tree, record):
    assert leerie._verify_delivery_cite(_cite(4, 5, QUOTE_A), tree, record,
                                        {}) == "ok"


def test_a_quote_of_the_failing_case_cited_one_line_early_is_evidence(
        tree, record):
    """Lines 4–5 of case A, cited 3–5 (the issue's 13–15 quoting 14–15): on
    origin/main it was read at line 0, above every case."""
    assert leerie._verify_delivery_cite(_cite(3, 5, QUOTE_A), tree, record,
                                        {}) == "ok"


def test_a_drifted_quote_is_read_where_it_stands(tree, record):
    """Cited at lines that do not hold it (`drift`), the quote is still read
    at its own lines, not at the file's first line: in the base-failing case
    it keeps its `drift`."""
    assert leerie._verify_delivery_cite(_cite(1, 1, QUOTE_B), tree, record,
                                        {}) == "test_passes_on_base"
    assert leerie._verify_delivery_cite(_cite(1, 1, QUOTE_A), tree, record,
                                        {}) == "drift"


def test_a_rewrapped_quote_stands_on_its_lines(tree, record):
    """Whitespace is not content: a quote the judge joined onto one line
    still stands on the two lines it spans."""
    joined = "got = add(0, 0) assert got == 0"
    assert leerie._verify_delivery_cite(_cite(8, 9, joined), tree, record,
                                        {}) == "test_passes_on_base"
    assert leerie._cite_whole_lines(_cite(8, 9, joined), tree, "", {}) == {
        "path": REL, "text": "    got = add(0, 0)\n    assert got == 0",
        "first": 8, "last": 9}


def test_a_reads_lines_are_the_whole_lines_its_quote_spans(tree):
    """On origin/main a multi-line quote's lines were taken from the span's
    start and then dropped (None), so a reading split went unrecorded."""
    for ls, le in ((8, 9), (7, 9), (1, 1)):
        assert leerie._cite_whole_lines(_cite(ls, le, QUOTE_B), tree, "",
                                        {}) == {
            "path": REL, "text": "    got = add(0, 0)\n    assert got == 0",
            "first": 8, "last": 9}
    part = "add(2, 3)\n    assert got"
    assert leerie._cite_whole_lines(_cite(4, 5, part), tree, "", {}) == {
        "path": REL, "text": "    got = add(2, 3)\n    assert got == 5",
        "first": 4, "last": 5}


def test_the_span_is_the_first_run_of_lines_holding_the_quote():
    lines = SRC.split("\n")
    norm = leerie._delivery_cite_norm
    assert leerie._quote_span(lines, norm(QUOTE_B), 3, 12) == (7, 9)
    assert leerie._quote_span(lines, norm(QUOTE_A), 0, 9) == (3, 5)
    # Not in the span searched: the whole file, never the span's start.
    assert leerie._quote_span(lines, norm(QUOTE_A), 6, 9) == (3, 5)
    # A one-line quote mid-line, and a repeated line's first occurrence.
    assert leerie._quote_span(lines, norm("assert got == 0"), 0, 9) == (8, 9)
    assert leerie._quote_span(lines, norm("got = add("), 0, 9) == (3, 4)
    # A quote found nowhere stands on no line.
    assert leerie._quote_span(lines, norm("assert got == 7"), 0, 9) is None
