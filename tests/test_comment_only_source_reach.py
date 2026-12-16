"""A change to a source file's comments alone, with nothing moved, reaches none
of its importers when the file's own tests agree (DESIGN §8, #948).

A final conformer's only change rewrote one doc comment of a hub almost every
test imports, and the closure re-ran all of them on a tree whose code was byte
for byte the one just measured green. A comment-only edit that moves no token
now carries its importers' results, once the tests importing the file
directly passed on both trees. A comment that moves a token, a measurement
that took no near stage, a direct test that did not agree, or a change to code
keeps the full reach.

Real git repositories and a real confined pytest, as in
`test_near_tests_first.py`, whose fixture shape this reuses: `test_hub_a`
and `test_hub_b` import `hub.py`; `test_far` imports it only through
`mid.py`.
"""
from __future__ import annotations

import asyncio
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(__file__))
from tests.conftest import HAS_TREESITTER  # noqa: E402
from tests.conftest import run_git_cwd_first_stdout as _git  # noqa: E402
from tests.test_one_measurement_per_change import (  # noqa: E402
    CMD, Run, _test_file)

needs_parser = pytest.mark.skipif(
    not HAS_TREESITTER, reason="no working tree-sitter parser on this host")

HUB_A, HUB_B = "tests/test_hub_a.py", "tests/test_hub_b.py"
FAR = "tests/test_far.py"
# The comment sits past the first two lines (an encoding declaration lives
# there), between two statements.
HUB = "import os\n\nH = 1\n# the garbld note\n# on two lines\nG = 2\n"
HUB_COMMENT_FIXED = ("import os\n\nH = 1\n# the garbled note, fixed\n"
                     "# on two lines\nG = 2\n")
HUB_COMMENT_GREW = ("import os\n\nH = 1\n# the garbled note\n# on two lines\n"
                    "# and a third\nG = 2\n")
HUB_CODE = "import os\n\nH = 1\n# the garbld note\n# on two lines\nG = 3\n"


@pytest.fixture
def run(leerie, tmp_path, monkeypatch) -> Run:
    r = Run(leerie, tmp_path, monkeypatch)
    r.commit(hub_DOT_py=HUB, mid_DOT_py="import hub\nM = hub.H\n",
             tests__test_far_DOT_py=_test_file("mid", "far", "mid.M < 3"))
    return r


def _head(run: Run) -> str:
    return _git(run.staging, "rev-parse", "HEAD")


def _tree(run: Run) -> str:
    return _git(run.staging, "rev-parse", "HEAD^{tree}")


def _near(run: Run, pre: str) -> dict:
    return asyncio.run(run.leerie._measure_axes(
        str(run.staging), {"tests": CMD}, run.st, run.caps,
        log_path=run.run_dir / "logs" / "m.log", verbosity="quiet",
        label_prefix="near", log_prefix="near", failing_ids_axes={"tests"},
        carry=True, near_of=pre))["tests"]


def _round(run: Run, hub: str) -> tuple[str, dict, dict]:
    """The whole tree measured, then a round committing `hub`, measured as a
    round is: its near stage, then the closure. `(tree measured first, the
    near stage's result, the closure's)`, with `run.runs` holding only what
    the round ran."""
    first = run.measure()
    assert first["passed"] is True and run.ran_whole()
    tree0 = _tree(run)
    pre = _head(run)
    run.runs.clear()
    run.commit(hub_DOT_py=hub)
    near = _near(run, pre)
    closure = _near(run, pre)
    return tree0, near, closure


def _named(cmd: str) -> set[str]:
    return {w for w in cmd.replace("'", " ").split()
            if w.startswith("tests/test_")}


# --- the issue's case, on the real path --------------------------------------

@needs_parser
def test_a_comment_only_edit_carries_the_importers_its_own_tests_agree_on(run):
    tree0, near, closure = _round(run, HUB_COMMENT_FIXED)
    # The near stage ran the hub's own tests, and nothing else ran after it.
    assert len(run.runs) == 1, run.runs
    assert _named(run.runs[0]) == {HUB_A, HUB_B}
    assert near["passed"] is True and near["near_stage"]["files"] == 2
    # The closure: `test_far`, reached only through `mid.py`, is carried
    # from the tree measured whole; the hub's tests answer from this tree.
    assert closure["passed"] is True
    assert closure["carried"] == {
        "files": 5, "ran": 0, "from_trees": {tree0: 3, _tree(run): 2}}


# --- what keeps the full reach -----------------------------------------------

@needs_parser
def test_a_comment_that_moves_a_token_reaches_every_importer(run):
    _, _, closure = _round(run, HUB_COMMENT_GREW)
    assert len(run.runs) == 2, run.runs
    assert _named(run.runs[1]) == {FAR}
    assert closure["passed"] is True
    assert closure["carried"]["ran"] == 1


@needs_parser
def test_a_code_change_reaches_every_importer(run):
    _, _, closure = _round(run, HUB_CODE)
    assert len(run.runs) == 2, run.runs
    assert _named(run.runs[1]) == {FAR}
    assert closure["carried"]["ran"] == 1


@needs_parser
def test_a_direct_test_that_failed_on_the_measured_tree_agrees_on_nothing(
        run):
    """Agreement is a pass on both trees: a direct test that failed where the
    importers' results were measured and passes now says the two trees ran
    differently, whatever the cause."""
    assert run.measure()["passed"] is True
    tree0 = _tree(run)
    # A later run of hub_a alone on that tree failed: the passes of the clean
    # whole run stand beside it (a red whole run would give none, #1312).
    run.leerie._ledger_record(
        run.st, tree0, {"passed": False, "failing_ids": [f"{HUB_A} :: t"]},
        [{"id": f"{HUB_A} :: t", "file": HUB_A, "status": "failed"}],
        {"files": [HUB_A]}, run.st.data["test_ledger_reads"][tree0])
    assert run.ledger()[tree0][HUB_A] is False
    assert run.ledger()[tree0][FAR] is True
    pre = _head(run)
    run.runs.clear()
    run.commit(hub_DOT_py=HUB_COMMENT_FIXED)
    near = _near(run, pre)
    assert near["passed"] is True and _named(run.runs[0]) == {HUB_A, HUB_B}
    closure = _near(run, pre)
    assert len(run.runs) == 2, run.runs
    assert _named(run.runs[1]) == {FAR}
    assert closure["passed"] is True and closure["carried"]["ran"] == 1


@needs_parser
def test_a_measurement_with_no_near_stage_reaches_every_importer(run):
    run.measure()
    run.commit(hub_DOT_py=HUB_COMMENT_FIXED)
    run.runs.clear()
    res = run.measure()
    assert len(run.runs) == 1
    assert run.ran_files() == {HUB_A, HUB_B, FAR}
    assert res["carried"]["ran"] == 3


# --- `_change_reach` over the real graph -------------------------------------

@needs_parser
def test_reach_needs_every_direct_test_to_agree(leerie, run):
    head = _head(run)
    full, unknown = leerie._change_reach(run.staging, head, ["hub.py"])
    assert unknown == [] and full == {HUB_A, HUB_B, FAR}
    both, _ = leerie._change_reach(run.staging, head, ["hub.py"],
                                   comment_only={"hub.py"},
                                   agreed={HUB_A, HUB_B})
    assert both == set()
    one, _ = leerie._change_reach(run.staging, head, ["hub.py"],
                                  comment_only={"hub.py"}, agreed={HUB_A})
    assert one == {HUB_A, HUB_B, FAR}
    # Agreement says nothing about a change that is not to comments alone.
    code, _ = leerie._change_reach(run.staging, head, ["hub.py"],
                                   agreed={HUB_A, HUB_B})
    assert code == {HUB_A, HUB_B, FAR}


@needs_parser
def test_reach_keeps_a_test_that_reads_the_file_as_text(leerie, run):
    run.commit(tests__test_reads_hub_DOT_py=(
        "import os\n\n"
        "def test_reads():\n"
        "    root = os.path.dirname(os.path.dirname(__file__))\n"
        "    assert open(os.path.join(root, 'hub.py')).read()\n"))
    got, unknown = leerie._change_reach(
        run.staging, _head(run), ["hub.py"], comment_only={"hub.py"},
        agreed={HUB_A, HUB_B})
    assert unknown == []
    assert got == {"tests/test_reads_hub.py"}


@needs_parser
def test_the_direct_tests_are_the_files_own_importers(leerie, run):
    got, _ = leerie._change_reach(run.staging, _head(run), ["mid.py"],
                                  comment_only={"mid.py"},
                                  agreed={HUB_A, HUB_B, FAR})
    # `test_far` imports `mid.py` directly and agreed: nothing else reaches.
    assert got == set()
    none, _ = leerie._change_reach(run.staging, _head(run), ["mid.py"],
                                   comment_only={"mid.py"}, agreed=set())
    assert none == {FAR}


# --- `_comment_only_in_place` ------------------------------------------------

PRE_TS = b"import x from './x';\nconst y = 1;\n"


@needs_parser
@pytest.mark.parametrize("path,before,after,want", [
    # The issue's shape: a doc comment rewritten on the lines it had.
    ("hub.ts", PRE_TS + b"/**\n * garbled thnig\n * more\n */\n"
     b"export function f(x: number) { return x + 1; }\n",
     PRE_TS + b"/**\n * the thing\n * more words\n */\n"
     b"export function f(x: number) { return x + 1; }\n", True),
    # A comment at the end of a line moves nothing after it.
    ("hub.ts", PRE_TS + b"export const f = 1; // a\nexport const g = 2;\n",
     PRE_TS + b"export const f = 1; // abcdef\nexport const g = 2;\n", True),
    # Text after the last token moves nothing.
    ("hub.py", b"import os\nY = 1\nH = 1\n", b"import os\nY = 1\nH = 1\n# t\n",
     True),
    # A comment that grows a line moves every token after it.
    ("hub.ts", PRE_TS + b"/** a */\nexport const f = 1;\n",
     PRE_TS + b"/**\n * a\n */\nexport const f = 1;\n", False),
    # A wider inline comment moves the token after it along its line.
    ("hub.ts", PRE_TS + b"export const f = /* a */ 1;\n",
     PRE_TS + b"export const f = /* abc */ 1;\n", False),
    # A docstring is a string: code.
    ("hub.py", b'import os\nY = 1\ndef f():\n    """doc"""\n    return 1\n',
     b'import os\nY = 1\ndef f():\n    """dox"""\n    return 1\n', False),
    ("hub.ts", PRE_TS + b"export const f = 1;\n",
     PRE_TS + b"export const f = 2;\n", False),
    # Within the first two lines: an encoding or interpreter declaration.
    ("hub.py", b"# a\nH = 1\n", b"# b\nH = 1\n", False),
    # No grammar: nothing is known.
    ("hub.unknownext", b"a\n#x\nb\n", b"a\n#y\nb\n", False),
])
def test_comment_only_in_place(leerie, path, before, after, want):
    assert leerie._comment_only_in_place(path, before, after) is want


def test_gap_place_counts_breaks_and_the_tail(leerie):
    assert (leerie._gap_place(b"\n# ab\n  ")
            == leerie._gap_place(b"\n# abcdef\n  "))
    assert leerie._gap_place(b" /* a */ ") != leerie._gap_place(b" /* ab */ ")
    assert leerie._gap_place(b"\r\n")[1] == 0
    # Order counts: `\r\n` is one line, `\n\r` two, with the same bytes.
    assert leerie._gap_place(b"\r\n") == ((b"\r\n",), 0)
    assert leerie._gap_place(b"\n\r") == ((b"\n", b"\r"), 0)


@needs_parser
def test_a_comment_whose_breaks_change_order_moves_the_next_token(leerie):
    before = b"import os\nY = 1\nH = 1 # a\r\nG = 2\n"
    after = b"import os\nY = 1\nH = 1 # a\n\rG = 2\n"
    assert leerie._comment_only_in_place("hub.py", before, after) is False
