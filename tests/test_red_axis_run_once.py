"""A red tests axis is run once per tree, for every runner leerie reads
(DESIGN §9 *Which failures are new*; #1230).

Before: `_axis_report_request` asked the verdict's run for its report only
"beside its output", and `_acceptance_report_spec` refused that for node's
runner (and go's and cargo's, whose report is their stdout). A red
`node --test` axis then ran as written, carried no report, and
`_attach_failing_ids` ran the whole command again on the same tree only to
read the failing IDs — a second run with the same identity and no declared
reason, so the run report counted it redundant and unasked.

Real git, a real confined `node --test`, the real `_measure_axes`; the only
thing set by hand is where command records go.
"""
from __future__ import annotations

import asyncio
import json
import shutil
from pathlib import Path

import pytest

from tests.conftest import run_git_cwd_first_stdout as _git
from tests.test_acceptance_gate import _st, _staging

pytestmark = pytest.mark.skipif(shutil.which("node") is None,
                                reason="needs node on PATH")

NODE_TEST = (
    "const test = require('node:test');\n"
    "const assert = require('node:assert');\n"
    "test('adds', () => assert.equal(1 + 1, 2));\n"
    "test('subtracts', () => assert.equal(2 - 1, 0));\n")
FAILING_ID = "test/a.test.js :: subtracts"


@pytest.fixture(autouse=True)
def _quiet(leerie, monkeypatch):
    monkeypatch.setattr(leerie, "_host_cpu_psi", lambda *a, **k: 0.0)
    leerie._DEPS_INSTALLED.clear()
    yield
    leerie._DEPS_INSTALLED.clear()


class World:
    """A JavaScript project whose `node --test` fails one case."""

    def __init__(self, leerie, tmp_path: Path, monkeypatch):
        self.leerie = leerie
        repo = tmp_path / "repo"
        (repo / "test").mkdir(parents=True)
        _git(repo, "init", "-q", "-b", "main")
        _git(repo, "config", "user.email", "t@x")
        _git(repo, "config", "user.name", "t")
        (repo / "test" / "a.test.js").write_text(NODE_TEST)
        (repo / ".leerie").mkdir()
        (repo / ".leerie" / "config.toml").write_text('test = "node --test"\n')
        (repo / ".gitignore").write_text(".leerie/\n")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-qm", "base")
        base = _git(repo, "rev-parse", "HEAD")
        self.st = _st(leerie, tmp_path, repo, base, working_branch="main",
                      base_sha=base)
        self.staging = _staging(self.st, repo)
        self.caps = dict(leerie.DEFAULT_CAPS)
        self.caps.update(worker_timeout_sec=120)
        self.records_dir = self.st.run_dir
        monkeypatch.setattr(leerie, "_COMMANDS_RECORD_RUN", self.records_dir)

    def records(self) -> list[dict]:
        f = self.records_dir / self.leerie.COMMANDS_RECORD_NAME
        if not f.exists():
            return []
        return [json.loads(line) for line in f.read_text().splitlines()]

    def test_runs(self) -> list[dict]:
        return [r for r in self.records()
                if "node --test" in " ".join(r.get("argv") or [])]

    def measure(self) -> dict:
        return asyncio.run(self.leerie._measure_axes(
            str(self.staging), {"tests": "node --test"}, self.st, self.caps,
            log_path=self.st.run_dir / "logs" / "axes.log",
            verbosity="quiet", label_prefix="baseline",
            failing_ids_axes={"tests"}))["tests"]


def test_a_red_node_axis_gives_its_verdict_and_failing_ids_in_one_run(
        leerie, tmp_path, monkeypatch):
    w = World(leerie, tmp_path, monkeypatch)
    res = w.measure()
    assert res["measured"] is True and res["passed"] is False, res
    # The failing case, read from the verdict's own run.
    assert res["failing_ids"] == [FAILING_ID], res
    assert res["failing_load_errors"] == []
    # node's own output is still the run's: its spec reporter's failure
    # detail on stdout, the JUnit one in the report file.
    assert "ERR_ASSERTION" in res["summary"], res["summary"]
    assert "<testcase" not in res["summary"], res["summary"]
    runs = w.test_runs()
    assert [r["purpose"] for r in runs] == ["measure"], runs
    # Nothing on this tree is run again, asked or not.
    redundant = leerie._report_commands(w.records())["redundant"]
    assert redundant["count"] == 0, redundant


def test_a_report_run_that_remains_is_a_declared_rerun(leerie, tmp_path,
                                                       monkeypatch):
    """`_attach_failing_ids` takes a report run only where the verdict's run
    carried none; it repeats a measured command, so it says why."""
    w = World(leerie, tmp_path, monkeypatch)
    # The verdict's run, as written: what a merge check's own job runs.
    monkeypatch.setattr(leerie, "_axis_report_request",
                        lambda *a, **k: None)
    res = w.measure()
    assert res["failing_ids"] == [FAILING_ID], res
    runs = w.test_runs()
    assert [(r["purpose"], r["rerun_reasons"]) for r in runs] == [
        ("measure", []), ("failing_ids", ["report_run"])], runs
    redundant = leerie._report_commands(w.records())["redundant"]
    assert redundant["unasked"]["count"] == 0, redundant
