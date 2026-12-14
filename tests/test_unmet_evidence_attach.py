"""What one `unmet_evidence` entry carries of its file (`_unmet_attach`,
DESIGN §8 *A probe is re-run through the channel that confirmed it*): the
repository's own command for the file through the channel that confirmed
it, and an excerpt of the source windowed to the first failing case (#1195).

Executed on the real function: no stub, the scoped test template read from
the repository's own `.leerie/config.toml`.
"""
from __future__ import annotations

from pathlib import Path

import pytest

REL = "tests/test_widget.py"


def _st(leerie, tmp_path: Path):
    root = tmp_path / "repo"
    (root / ".leerie").mkdir(parents=True)
    (root / ".leerie" / "config.toml").write_text('test = "pytest -q"\n')
    return leerie.State(tmp_path / "s", "r", repo_root=root)


def _entry(*lines: int) -> dict:
    return {"file": REL, "cases": [{"case": f"c{n}", "line": n}
                                   for n in lines]}


SUITE = {"template": "npx runner test {test_files} --reporter=line",
         "check_id": "e2e"}


@pytest.mark.parametrize("suite,want", [
    # The run's own scoped test command over the file.
    (None, "pytest -q " + REL),
    # A probe confirmed through the browser suite: that suite's command.
    (SUITE, "npx runner test " + REL + " --reporter=line"),
])
def test_the_entry_names_the_command_of_its_channel(leerie, tmp_path,
                                                     suite, want):
    st = _st(leerie, tmp_path)
    dst = st.run_dir / "unmet"
    e = _entry(2)
    leerie._unmet_attach(st, e, dst, "a\nassert 1 == 2\n", suite)
    assert e["cmd"] == want


def test_no_channel_gives_no_command(leerie, tmp_path):
    """`suite=False`: the run has no channel the probe was confirmed
    through, so no command is shown — and the excerpt still is."""
    st = _st(leerie, tmp_path)
    e = _entry(2)
    leerie._unmet_attach(st, e, st.run_dir / "unmet", "a\nb\n", False)
    assert "cmd" not in e
    assert e["excerpt"] == ["a", "b"]


def _windows(leerie):
    """(total lines, failing lines, expected first excerpt line), derived
    from the excerpt bound `_UNMET_SOURCE_LINES` itself."""
    n = leerie._UNMET_SOURCE_LINES
    long_ = 5 * n
    return [
        # A file within the bound is shown whole, from line 1.
        (n, [n], 1),
        # A long file: the window starts a third of the bound above the
        # first failing case...
        (long_, [2 * n], 2 * n - n // 3),
        (long_, [3 * n, 2 * n + 7], 2 * n + 7 - n // 3),
        # ...never before line 1...
        (long_, [3], 1),
        # ...and never past the last full window.
        (long_, [long_], long_ - n + 1),
        # No case with a line in the file: from line 1.
        (long_, [], 1),
    ]


def test_the_excerpt_windows_to_the_first_failing_case(leerie, tmp_path):
    st = _st(leerie, tmp_path)
    n = leerie._UNMET_SOURCE_LINES
    for total, marks, start in _windows(leerie):
        text = "\n".join(f"line {k}" for k in range(1, total + 1))
        e = _entry(*marks)
        leerie._unmet_attach(st, e, st.run_dir / "unmet", text, False)
        assert (total, marks, e["excerpt_start"]) == (total, marks, start)
        assert e["excerpt"] == [f"line {k}" for k in
                                range(start, min(total, start + n - 1) + 1)]
        assert e["lines_total"] == total
        # The first failing line is inside what the PR shows.
        if marks:
            assert f"line {min(marks)}" in e["excerpt"]
