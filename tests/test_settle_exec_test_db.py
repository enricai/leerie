"""A verify command gets the database a test needs (DESIGN §9 *A verify
command gets the database a test needs*, #1131).

On a Prisma/PostgreSQL repository a subtask's `verify` argv ran a test
directory whose one integration file needs a real database. Every other run
of the repository's tests leerie makes is handed a throwaway one
(`_test_db_argv`); settle by execution's was not, so the file failed at its
first query on every run — on a tree whose base measurement passed it — and
a correct `nothing_to_change` claim was refuted, re-driven and settled
`unconverged`, with its dependents.

Driven on the real `_settle_by_execution` over a real git worktree with real
child processes (the `harness` of tests/test_settle_by_execution.py). Only
`_prisma_project` (the repository's shape) and `SANDBOX_DB_SCRIPT` (a
stand-in wrapper that exports the URL the real one composes, then execs its
command) are replaced: no PostgreSQL server is needed to show what the
command is handed.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path
from types import ModuleType

import pytest

from tests.conftest import _run
from tests.test_oom_naming import env  # noqa: F401  (pytest fixture)
from tests.test_settle_by_execution import _caps, harness  # noqa: F401

# Prints what it was handed; passes only with a postgres URL, as a test
# whose first query needs a database does.
NEEDS_DB = ("import os, sys; u = os.environ.get('DATABASE_URL', '');"
            " print('DB=' + (u or '<unset>'));"
            " sys.exit(0 if u.startswith('postgresql://') else 1)")
# The same, failing every run: so the B* reruns run too.
SHOWS_DB = ("import os, sys;"
            " print('DB=' + os.environ.get('DATABASE_URL', '<unset>'));"
            " sys.exit(1)")


def _fake_wrapper(tmp_path: Path, leerie: ModuleType) -> Path:
    """`sandbox-db.sh <pkg> <name> -- CMD` exporting the URL the real script
    composes for `<name>` as both URLs, then exec'ing CMD."""
    user = leerie._test_db_url("x").split("://", 1)[1].split("@", 1)[0]
    url = (f"postgresql://{user}@{leerie.TEST_DB_HOST}:"
           f"{leerie.TEST_DB_PORT}/$2")
    p = tmp_path / "fake-sandbox-db.sh"
    p.write_text("#!/usr/bin/env bash\n"
                 f'export DATABASE_URL="{url}" DIRECT_URL="{url}"\n'
                 'shift 3\nexec "$@"\n')
    return p


def _settle(h: dict, code: str) -> dict:
    sub = {"id": "t1", "verify": [{"criterion": "c",
                                   "argv": [sys.executable, "-c", code]}]}
    return _run(h["leerie"]._settle_by_execution(
        sub, str(h["worktree"]), h["st"], _caps(h), sid=h["sid"]))


def _postgres_repo(h: dict, tmp_path: Path,
                   monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    """Make the repository a Prisma/PostgreSQL one; returns the `(tree, key)`
    of each `_test_db_argv` call, which still composes the real prefix."""
    leerie = h["leerie"]
    monkeypatch.setattr(leerie, "_prisma_project",
                        lambda _root: {"provider": "postgresql", "dir": ""})
    monkeypatch.setattr(leerie, "SANDBOX_DB_SCRIPT",
                        _fake_wrapper(tmp_path, leerie))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("DIRECT_URL", raising=False)
    calls: list[tuple[str, str]] = []
    real = leerie._test_db_argv

    def spy(st: object, tree: str | Path, key: str, **kw: bool) -> list[str]:
        calls.append((str(tree), key))
        return real(st, tree, key, **kw)
    monkeypatch.setattr(leerie, "_test_db_argv", spy)
    return calls


def _expected_url(h: dict, tree: str, key: str) -> str:
    leerie = h["leerie"]
    return leerie._test_db_url(
        leerie._test_db_name(f"{h['st'].run_id}:{key}:{tree}"))


def test_a_verify_argv_that_needs_a_database_is_handed_one(
        harness, tmp_path, monkeypatch):  # noqa: F811
    # The #1131 shape. Before the fix: `fail`, rc 1 on 3 runs, `DB=<unset>`.
    calls = _postgres_repo(harness, tmp_path, monkeypatch)
    rec = _settle(harness, NEEDS_DB)
    cmd = rec["commands"][0]
    assert (rec["verdict"], cmd["rc"], cmd["attempts"]) == ("pass", 0, 1)
    sid = harness["sid"]
    assert [k for _t, k in calls] == [f"settle-exec-{sid}-1"]
    # The very database the wrapper composes for this run, not merely one.
    tree, key = calls[0]
    assert cmd["tail"].strip() == "DB=" + _expected_url(harness, tree, key)


def test_every_run_has_a_database_of_its_own(harness, tmp_path,
                                             monkeypatch):  # noqa: F811
    # A failing command is re-checked under B*: each rerun is a run of the
    # command, so it gets the database too, and a new one.
    calls = _postgres_repo(harness, tmp_path, monkeypatch)
    rec = _settle(harness, SHOWS_DB)
    cmd = rec["commands"][0]
    assert rec["verdict"] == "fail"
    assert cmd["attempts"] == 3
    log = (harness["leerie"]._logs_dir(harness["st"].run_dir)
           / f"settle-exec-{harness['sid']}.log").read_text()
    seen = re.findall(r"^DB=(\S+)$", log, re.M)
    sid = harness["sid"]
    assert [k for _t, k in calls] == [f"settle-exec-{sid}-{n}"
                                      for n in (1, 2, 3)]
    assert seen == [_expected_url(harness, t, k) for t, k in calls]
    assert len(set(seen)) == 3


def test_elsewhere_the_argv_runs_as_written(harness, tmp_path,
                                            monkeypatch):  # noqa: F811
    # The converse: no Prisma/PostgreSQL project, no wrapper and no URL.
    leerie = harness["leerie"]
    monkeypatch.setattr(leerie, "_prisma_project", lambda _root: None)
    monkeypatch.setattr(leerie, "SANDBOX_DB_SCRIPT",
                        _fake_wrapper(tmp_path, leerie))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    rec = _settle(harness, NEEDS_DB)
    cmd = rec["commands"][0]
    assert rec["verdict"] == "fail"
    assert cmd["tail"].strip() == "DB=<unset>"
