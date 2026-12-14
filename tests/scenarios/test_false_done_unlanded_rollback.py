"""Failure mode 1, false done (see `test_false_done.py`),
`unlanded_rollback`: a re-drive round breaks a passing test, leerie decides to
take its commits back, and `git reset` cannot (a stale `index.lock`). The run
stops with the rollback recorded as not landed, and never ships those commits
as done (#825).

Its inverse is the same round where the reset lands.
"""
from __future__ import annotations

from pathlib import Path

from tests.conftest import run_git_cwd_first_stdout
from tests.scenarios import harness
from tests.scenarios.synthetic_repos import build_repo
from tests.scenarios.test_never_converging import _redrive, _script

pytestmark = harness.MARKS

_LABEL = "def label(n):\n    return f'{n} crates'\n"
_LABEL_TEST = ("from label import label\n\n\n"
               "def test_the_label():\n"
               "    assert label(2) == '2 crates'\n")


def _run(tmp_path, name: str) -> dict:
    (tmp_path / name).mkdir()
    repo = build_repo(tmp_path / name / "repo", "python")
    harness.commit_files(repo, {"label.py": _LABEL,
                                "tests/test_label.py": _LABEL_TEST})
    breaking = {repo.source_path: repo.fixed_source,
                "label.py": _LABEL.replace("crates", "boxes")}
    fix = {repo.source_path: repo.fixed_source}
    script = _script(repo, _redrive(repo, "fixed", breaking),
                     _redrive(repo, "fixed", fix))
    return {"repo": repo, "script": script}


def _lock_the_index(leerie, monkeypatch) -> None:
    """Leave a stale `index.lock` in the run branch's tree of the `locked`
    run just before leerie resets it."""
    real = leerie._restore_tree_error

    async def locked(tree, rev, *, where, branch):
        if "/locked/" in str(tree) and str(tree).endswith("/staging"):
            lock = Path(run_git_cwd_first_stdout(
                Path(tree), "rev-parse", "--git-path", "index.lock"))
            (lock if lock.is_absolute() else Path(tree) / lock).touch()
        return await real(tree, rev, where=where, branch=branch)

    monkeypatch.setattr(leerie, "_restore_tree_error", locked)


def test_a_rollback_that_does_not_land_is_not_done(
        leerie, monkeypatch, tmp_path):
    _lock_the_index(leerie, monkeypatch)
    records = harness.run_together(leerie, tmp_path, {
        name: _run(tmp_path, name) for name in ("locked", "free")})
    locked, free = records["locked"], records["free"]

    def landed(record):
        return [e["landed"] for e in record.rounds if e["event"] == "rollback"]

    assert locked.exit_code != 0
    assert locked.outcome != "done", locked.report["outcome_reasons"]
    assert landed(locked) == [False]
    assert landed(free) == [True]
    assert free.unanswered == []
    harness.assert_done("free", free)
