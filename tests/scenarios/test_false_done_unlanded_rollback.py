"""Failure mode 1, false done (see `test_false_done.py`),
`unlanded_rollback`: a re-drive round breaks a passing test, leerie decides to
take its commits back, and `git reset` cannot (an `index.lock` another git
process holds for the length of the reset). The run stops with the rollback
recorded as not landed, and never ships those commits as done (#825).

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
    # The round was handed its item on a reading, so the case it broke is
    # never given back to it (#1336): it is rolled back; the next one fixes
    # the item.
    script = _script(repo, _redrive(repo, "fixed", breaking),
                     _redrive(repo, "fixed", fix))
    return {"repo": repo, "script": script}


def _lock_the_index(leerie, monkeypatch) -> None:
    """Hold an `index.lock` in the run branch's tree of the `locked` run for
    the length of leerie's reset of it, as another git process would: the
    reset fails, and git works again after it, so whatever happens next is
    leerie's decision about a reset that did not land."""
    real = leerie._restore_tree_error

    async def locked(tree, rev, *, where, branch):
        if not ("/locked/" in str(tree) and str(tree).endswith("/staging")):
            return await real(tree, rev, where=where, branch=branch)
        lock = Path(run_git_cwd_first_stdout(
            Path(tree), "rev-parse", "--git-path", "index.lock"))
        lock = lock if lock.is_absolute() else Path(tree) / lock
        lock.touch()
        try:
            return await real(tree, rev, where=where, branch=branch)
        finally:
            lock.unlink()

    monkeypatch.setattr(leerie, "_restore_tree_error", locked)


def test_a_rollback_that_does_not_land_is_not_done(
        leerie, monkeypatch, tmp_path):
    _lock_the_index(leerie, monkeypatch)
    records = harness.run_together(leerie, tmp_path, {
        name: _run(tmp_path, name) for name in ("locked", "free")})
    locked, free = records["locked"], records["free"]

    def landed(record):
        return [e["landed"] for e in record.rounds if e["event"] == "rollback"]

    # The run stops at the reset: nothing after it judges, or decides an
    # outcome for, a tree that still holds the commits leerie took away.
    assert locked.exit_code != 0
    assert locked.outcome is None, locked.report["outcome_reasons"]
    assert locked.rounds[-1]["event"] == "rollback"
    assert landed(locked) == [False]
    assert landed(free) == [True]
    assert free.unanswered == []
    harness.assert_done("free", free)
