"""The repo-map's empty-graph warning (DESIGN §5½ (P6), §12): a repository
with source files whose map comes back empty because the parser cannot
extract symbols warns once per process, naming the probe's failure; a
parser that works on the probe means the repository simply has no symbols,
and nothing is said.

Driven through the real caller, `_build_repo_map`, on a real directory;
only `_parse_repo_file` (the tree-sitter boundary) is replaced.
"""
from __future__ import annotations

from pathlib import Path

import pytest

BROKEN = "module 'tree_sitter_language_pack' has no attribute 'process'"


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    r = tmp_path / "repo"
    r.mkdir()
    (r / "a.py").write_text("x = 1\n")
    (r / "b.py").write_text("y = 2\n")
    return r


def _parser(monkeypatch, leerie, probe_works: bool) -> None:
    """Every repository file yields nothing; the probe's file yields its
    symbol when the parser works, else raises as a broken install does."""
    def parse(root: Path, path: Path):
        if path.name == "_probe.py":
            if probe_works:
                return ["_probe_sym"], []
            raise AttributeError(BROKEN)
        return [], []
    monkeypatch.setattr(leerie, "_parse_repo_file", parse)
    monkeypatch.setattr(leerie, "_repo_map_empty_warned", False)


def _warnings(capsys) -> list[str]:
    cap = capsys.readouterr()
    return [ln for ln in (cap.out + cap.err).splitlines()
            if "repo-map is empty" in ln]


def test_a_parser_that_cannot_extract_warns_once_with_its_failure(
        leerie, repo, tmp_path, monkeypatch, capsys):
    _parser(monkeypatch, leerie, probe_works=False)
    capsys.readouterr()
    for _ in range(2):
        m = leerie._build_repo_map(repo, tmp_path / "lr")
        assert m["files"] == {}
    [w] = _warnings(capsys)
    assert "despite 2 source file(s)" in w
    assert w.endswith(f"Probe failure: AttributeError: {BROKEN}")


def test_a_working_parser_on_a_symbol_less_repo_says_nothing(
        leerie, repo, tmp_path, monkeypatch, capsys):
    _parser(monkeypatch, leerie, probe_works=True)
    capsys.readouterr()
    leerie._build_repo_map(repo, tmp_path / "lr")
    assert _warnings(capsys) == []
    # Saying nothing spent nothing: a parser that breaks later in the same
    # process still warns (the flag is not reset here).
    def broken(root: Path, path: Path):
        if path.name == "_probe.py":
            raise AttributeError(BROKEN)
        return [], []
    monkeypatch.setattr(leerie, "_parse_repo_file", broken)
    leerie._build_repo_map(repo, tmp_path / "lr2")
    assert len(_warnings(capsys)) == 1
