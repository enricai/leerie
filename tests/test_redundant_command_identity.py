"""The run report's redundant time counts what a command measures (DESIGN §14
*Every repository command leaves one record*, *Every run leaves one report*;
#816).

Measured on a finished run: 80 held-out discovery reruns (1,052 s) of the
same file on the same tree with the same placed content were invisible to
`redundant`, because each carried a report path leerie named after its label;
none declared `discovery_repeat`; and 41 first installs at 41 distinct paths,
which the design requires, were scored as re-runs nothing asked for.

Real git, the real spawner (`_run_streaming`) and recorder
(`_record_command`), the real held-out evaluation with real pytest, and the
real install recipe (`_ensure_worktree_deps`); the report is the real
`_derive_run_report` over the records they wrote."""
from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

import pytest

from tests.test_acceptance_discovery_kept import (
    COST, _always_passing, _evaluate)
from tests.test_acceptance_discovery_kept import reruns  # noqa: F401
from tests.test_acceptance_held_case_intermittent import (
    _base_for, _caps, _Counter, _repo, _set, _st)
from tests.test_run_repo import _git
from tests.test_view_moves import env  # noqa: F401

pytestmark = pytest.mark.real_planning_worktree


def _records(run_dir: Path) -> list[dict]:
    return [json.loads(line) for line in
            (run_dir / "commands.ndjson").read_text().splitlines()]


def _redundant(leerie, run_dir: Path) -> dict:
    return leerie._derive_run_report(run_dir)["commands"]["redundant"]


def test_leeries_own_report_path_is_no_part_of_the_same_command(
        leerie, env, monkeypatch):  # noqa: F811
    """Two runs of one command on one clean tree, each told to write its
    report to a location leerie named after a different label — as
    `_run_acceptance_file` and `_capture_failing_test_ids` do — are one
    command run twice; a run of another file is another command."""
    st, staging, _caps_, _count = env
    monkeypatch.setattr(leerie, "_COMMANDS_RECORD_RUN", st.run_dir)
    reports = leerie._measure_dir(st, staging) / "reports"

    async def run(*args: str) -> None:
        with leerie._command_purpose("failing_ids"):
            await leerie._run_streaming(
                [sys.executable, "-c", "pass", *args],
                grants=leerie._measurement_grants(st, staging),
                cwd=str(staging), verbosity="quiet")
    asyncio.run(run("a.test", f"--outputFile={reports}/gate-initial-1f"))
    asyncio.run(run("a.test", f"--outputFile={reports}/gate-discover1-1f"))
    asyncio.run(run("b.test", f"--outputFile={reports}/gate-initial-2c"))

    recs = _records(st.run_dir)
    assert [r["argv"][-1] for r in recs] == [
        f"--outputFile={reports}/gate-initial-1f",
        f"--outputFile={reports}/gate-discover1-1f",
        f"--outputFile={reports}/gate-initial-2c"]
    assert [r["identity"][-2:] for r in recs] == [
        ["a.test", "--outputFile=<leerie>"],
        ["a.test", "--outputFile=<leerie>"],
        ["b.test", "--outputFile=<leerie>"]]
    red = _redundant(leerie, st.run_dir)
    assert red["count"] == 1
    assert (red["asked"]["count"], red["unasked"]["count"]) == (0, 1)
    assert [(c["argv"], c["runs"], c["purposes"])
            for c in red["commands"]] == [
        ([sys.executable, "-c", "pass", "a.test", "--outputFile=<leerie>"],
         2, ["failing_ids"])]


def test_the_per_command_database_name_is_no_part_of_the_same_command(
        leerie, tmp_path):
    """The database leerie's wrapper starts for one command is named from
    its label (`_test_db_name`): two runs of one file under two labels are
    one command; the package directory and the command are kept."""
    run_dir = tmp_path / "runs" / "r"
    run_dir.mkdir(parents=True)

    def argv(label: str) -> list[str]:
        name = leerie._test_db_name(f"r:{label}:/t")
        return ["bash", str(leerie.SANDBOX_DB_SCRIPT), "/t/pkg", name, "--",
                "bash", str(leerie.REQUIRE_TEST_DB_SCRIPT),
                f"postgresql://u@h:5432/{name}", "--",
                "npx", "vitest", "run", "a.test.ts"]
    one = leerie._command_identity(argv("gate-initial:a"), run_dir)
    two = leerie._command_identity(argv("gate-discover1:a"), run_dir)
    assert argv("gate-initial:a") != argv("gate-discover1:a")
    assert one == two == [
        "bash", str(leerie.SANDBOX_DB_SCRIPT), "/t/pkg", "<leerie>", "--",
        "bash", str(leerie.REQUIRE_TEST_DB_SCRIPT),
        "postgresql://u@h:5432/<leerie>", "--",
        "npx", "vitest", "run", "a.test.ts"]


@pytest.mark.covers("cap:acceptance_intermittent_repeats")
def test_held_out_discovery_repeats_are_asked_for(leerie, tmp_path, reruns,
                                                  monkeypatch):  # noqa: F811
    """The real evaluation of a held-out set whose held case passes: every
    discovery rerun records `discovery_repeat`, and every rerun of the file
    on the evaluated tree with the same placed content is in the report as
    asked for, none as unasked."""
    repo, _own = _repo(tmp_path)
    # Python's bytecode cache, which the evaluation's own runs leave in the
    # tree, is the repository's ignored output, as a real repository's is:
    # otherwise every run after the first reads a dirty tree.
    (repo / ".gitignore").write_text("__pycache__/\n")
    _git(repo, "add", ".gitignore")
    _git(repo, "commit", "-qm", "ignore bytecode")
    st = _st(leerie, tmp_path, repo, _git(repo, "rev-parse", "HEAD"))
    s_, _cid = _set(leerie, st, repo, _Counter(st.run_dir, "runs"),
                    _base_for("P"))
    _always_passing(s_)
    monkeypatch.setattr(leerie, "_COMMANDS_RECORD_RUN", st.run_dir)
    caps = _caps(leerie, confirm_budget_sec=10 * COST,
                 acceptance_intermittent_repeats=3)
    res = _evaluate(leerie, st, repo, s_, caps, "gate")
    assert res["discovery"]["repeats_run"] == 3
    assert len(reruns) == 3

    held = [r for r in _records(st.run_dir) if r["purpose"] == "held_out"]
    discover = [r for r in held if "-discover" in (r["label"] or "")]
    assert len(discover) == 3
    assert [r["rerun_reasons"] for r in discover] == [["discovery_repeat"]] * 3
    red = _redundant(leerie, st.run_dir)
    group = [c for c in red["commands"] if c["purposes"] == ["held_out"]]
    assert len(group) == 1 and group[0]["runs"] == 4
    assert red["unasked"]["count"] == 0
    assert red["asked"]["count"] == red["count"] == 3


def test_a_first_install_at_each_path_is_asked_for_and_a_remade_tree_is_not(
        leerie, env, monkeypatch):  # noqa: F811
    """Two trees of one commit at two paths each install on their own, as
    the design requires: both records say `new_path`, and the report counts
    the second as asked for. A tree made again at a path already installed,
    on the same commit, installs again with no reason: one unasked."""
    st, staging, caps, _count = env
    monkeypatch.setattr(leerie, "_COMMANDS_RECORD_RUN", st.run_dir)
    st.data["provision"]["recipe"] = [
        {"kind": "install", "command": [sys.executable, "-c", "pass"],
         "working_dir": "."}]
    head = _git(staging, "rev-parse", "HEAD")
    trees = []
    for name in ("one", "two"):
        wt = st.run_dir / "trees" / name
        _git(staging, "worktree", "add", "-q", "--detach", str(wt), head)
        trees.append(wt)

    def deps(wt: Path) -> bool:
        return asyncio.run(leerie._ensure_worktree_deps(
            str(wt), st, caps, log_path=st.run_dir / "deps.log",
            verbosity="quiet"))
    try:
        assert deps(trees[0]) and deps(trees[1])
        leerie._forget_installs(trees[1])
        assert deps(trees[1])
    finally:
        for wt in trees:
            leerie._forget_installs(wt)
            leerie._INSTALL_PATHS.discard(os.path.realpath(wt))

    recs = [r for r in _records(st.run_dir) if r["purpose"] == "install"]
    assert [(r["cwd"], r["rerun_reasons"]) for r in recs] == [
        (str(trees[0]), ["new_path"]), (str(trees[1]), ["new_path"]),
        (str(trees[1]), [])]
    assert len({r["tree"] for r in recs}) == 1
    red = _redundant(leerie, st.run_dir)
    assert red["count"] == 2
    assert (red["asked"]["count"], red["unasked"]["count"]) == (1, 1)
