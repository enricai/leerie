"""#686: a re-drive worker's database is prepared against an installed tree,
and its self-check never reads a call without that database as a failed run
(DESIGN §6 *No database server leerie starts is ever unconfined*; §8 *A
held-out set never enters a tree a worker commits from*, step 4).

Root cause: `scripts/sandbox-db.sh` pushes the schema with the tree's own
installed CLI, once, before the worker it wraps. The re-drive implementer
was spawned through it on staging, which leerie never installed (its
measurements install the committed view), so its session had no database;
its self-check then ran the repository's test command without one and
reported FAILED before any test ran.

Driven on the real paths: the whole `_run_delivery_redrive` (workers and
the evaluation stubbed, as `World` does) and the real `leerie-selfcheck`
command over a real pytest runner. Only `_prisma_project` is stubbed, to
make the repository a Prisma/PostgreSQL one.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(__file__))
from test_delivery_redrive import World  # noqa: E402
from test_redrive_selfcheck_out_of_tree import _fixture  # noqa: E402

LABEL = "delivery-redrive-r1-g0"


def _postgres(leerie, monkeypatch):
    monkeypatch.setattr(leerie, "_prisma_project",
                        lambda _root: {"provider": "postgresql", "dir": ""})


def test_staging_is_installed_before_the_worker_given_a_database(
        leerie, tmp_path, monkeypatch):
    w = World(leerie, tmp_path)
    w.install(monkeypatch)
    _postgres(leerie, monkeypatch)
    events: list[tuple] = []
    real_deps = leerie._ensure_worktree_deps

    async def deps(tree, *a, **k):
        events.append(("install", os.path.realpath(tree)))
        return await real_deps(tree, *a, **k)
    monkeypatch.setattr(leerie, "_ensure_worktree_deps", deps)
    worker = leerie.claude_p
    seen_cfg: list[dict] = []

    async def spawn(**kw):
        events.append(("spawn", kw["sid"], kw.get("db")))
        cfg = w.st.run_dir / "selfcheck" / kw["sid"] / "config.json"
        if cfg.is_file():
            seen_cfg.append(json.loads(cfg.read_text()))
        return await worker(**kw)
    monkeypatch.setattr(leerie, "claude_p", spawn)
    w.edits = [lambda w: w.write("export const a = 1; // FIXED\n")]
    w.run()

    staging = os.path.realpath(w.staging)
    spawns = [i for i, e in enumerate(events) if e[0] == "spawn"]
    assert [events[i] for i in spawns] == [("spawn", LABEL, True)], events
    # Staging was installed, and before the worker that is given a database.
    installs = [i for i, e in enumerate(events) if e == ("install", staging)]
    assert installs and installs[0] < spawns[0], events
    # The self-check knows the very database the worker's wrapper composes.
    target = leerie._test_db_target(w.st, str(w.staging), LABEL)
    assert target is not None
    assert seen_cfg and seen_cfg[0]["database_url"] == target[2]
    assert target[2].startswith("postgresql://")
    assert leerie._test_db_argv(w.st, str(w.staging), LABEL)[3] == target[1]


def _call(cmd: str, cwd: Path, **db: str) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items()
           if k not in ("GIT_DIR", "GIT_WORK_TREE", "DATABASE_URL",
                        "DIRECT_URL")}
    env.update(db)
    return subprocess.run([cmd], cwd=cwd, capture_output=True, text=True,
                          env=env, timeout=300)


def test_a_self_check_without_its_database_is_unmeasured_not_failed(
        leerie, tmp_path, monkeypatch):
    repo, st, sets = _fixture(tmp_path)
    st.run_id = "run-r"
    _postgres(leerie, monkeypatch)
    sc = leerie._selfcheck_prepare(st, dict(leerie.DEFAULT_CAPS), repo, sets,
                                   LABEL)
    url = leerie._test_db_target(st, str(repo), LABEL)[2]
    files = ["gen/test_gen.py", "tests/test_add.py", "tests/test_repo.py"]

    # No database at all: nothing runs, no verdict.
    r = _call(sc["command"], repo)
    assert r.returncode == 2, r.stdout
    assert "SELF-CHECK UNMEASURED" in r.stdout and "no database" in r.stdout
    assert "SELF-CHECK FAILED" not in r.stdout
    assert "SELF-CHECK: " not in r.stdout          # the runner never started
    # Another database than the one prepared for this worker: the same.
    other = url.replace("_test", "_tesx")
    r = _call(sc["command"], repo, DATABASE_URL=other, DIRECT_URL=other)
    assert r.returncode == 2 and "no database" in r.stdout, r.stdout
    r = _call(sc["command"], repo, DATABASE_URL=url, DIRECT_URL=other)
    assert r.returncode == 2 and "no database" in r.stdout, r.stdout
    # Its own database: the sets run, and the unfixed defect fails.
    r = _call(sc["command"], repo, DATABASE_URL=url, DIRECT_URL=url)
    assert r.returncode == 1, r.stdout
    assert "1 failed" in r.stdout and "SELF-CHECK FAILED" in r.stdout
    assert "UNMEASURED" not in r.stdout

    calls = leerie._selfcheck_calls(sc)
    assert [c["rc"] for c in calls] == [2, 2, 2, 1]
    for c in calls[:3]:
        assert c["unmeasured"] == {f: "no_database" for f in files}
    assert "unmeasured" not in calls[3]
    leerie._selfcheck_cleanup(sc)


def test_outside_a_database_repository_the_self_check_runs_as_before(
        leerie, tmp_path):
    repo, st, sets = _fixture(tmp_path)
    st.run_id = "run-r"
    sc = leerie._selfcheck_prepare(st, dict(leerie.DEFAULT_CAPS), repo, sets,
                                   LABEL)
    cfg = json.loads((Path(sc["dir"]) / "config.json").read_text())
    assert cfg["database_url"] is None
    r = _call(sc["command"], repo)
    assert r.returncode == 1 and "1 failed" in r.stdout, r.stdout
    leerie._selfcheck_cleanup(sc)
