"""Node's built-in runner (`node --test`) is a runner leerie reads, and every
runner list derives from the one table of read runners (DESIGN §8 *One table
says which runners leerie reads*; issue #1217).

Before: `_RUNNER_REPORTS` had no `node`, so `_capture_failing_test_ids`
returned None for a `node --test` probe and the falsifier's `case_fails` was
never true; and `_FALSIFIER_RUNNER_VERBS` was a hand-copied runner list that
lacked runners leerie reads (`rails`, `ruby`, `node`).
"""
from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.conftest import needs_landlock, skip_without_landlock

HAS_NODE = shutil.which("node") is not None
needs_node = pytest.mark.skipif(not HAS_NODE, reason="needs node on PATH")

A_TEST = """\
const { test, describe, it } = require('node:test');
const assert = require('node:assert');
test('adds', () => { assert.strictEqual(1 + 1, 2); });
test('broken add', () => { assert.strictEqual(1 + 1, 3); });
describe('outer', () => {
  describe('inner', () => { it('deep', () => { assert.equal(1, 2); }); });
});
test('sk', { skip: true }, () => {});
"""
# A file that never loads: node records it as a case named by its path.
B_TEST = "require('./missing-module');\n"

WANT = {
    "test/a.test.js :: adds": "passed",
    "test/a.test.js :: broken add": "failed",
    "test/a.test.js :: outer inner deep": "failed",
    "test/a.test.js :: sk": "skipped",
    "test/b.test.js :: (file failed to load)": "load_error",
}

# Node 24's report of the same two files (the leerie image's node), cut to
# what is read: its `classname` is the describe's name, node 26's is "test".
NODE24_REPORT = b"""<?xml version="1.0" encoding="utf-8"?>
<testsuites>
\t<testcase name="adds" time="0.002" classname="test" file="/w/test/a.test.js"/>
\t<testcase name="broken add" time="0.002" classname="test" file="/w/test/a.test.js" failure="x">
\t\t<failure type="testCodeFailure" message="Expected values to be strictly equal">
    at TestContext.&lt;anonymous&gt; (/w/test/a.test.js:4:42)
\t\t</failure>
\t</testcase>
\t<testsuite name="outer">
\t\t<testsuite name="inner">
\t\t\t<testcase name="deep" time="0.02" classname="inner" file="/w/test/a.test.js">
\t\t\t\t<failure type="testCodeFailure" message="1 == 2"/>
\t\t\t</testcase>
\t\t</testsuite>
\t</testsuite>
\t<testcase name="sk" time="0" classname="test" file="/w/test/a.test.js">
\t\t<skipped type="skipped" message="true"/>
\t</testcase>
\t<testcase name="test/b.test.js" time="0.1" classname="test" file="/w/test/b.test.js">
\t\t<failure type="testCodeFailure" message="test failed"/>
\t</testcase>
</testsuites>
"""


def _statuses(leerie, report: bytes, tree: str) -> dict[str, str]:
    rows = leerie._runner_report_cases("node-junit", report, tree)
    assert rows is not None
    return {r["id"]: r["status"] for r in rows}


def test_node_is_asked_through_node_options_keeping_its_value(leerie,
                                                               tmp_path):
    path = tmp_path / 'r "q" dir' / "report.xml"
    spec = leerie._acceptance_report_spec(
        "node --test test/a.test.js", path,
        base_env={"NODE_OPTIONS": "--max-old-space-size=512", "K": "v"})
    assert spec is not None
    cmd, env, kind = spec
    # The command runs as written: appended flags never reach node.
    assert (cmd, kind) == ("node --test test/a.test.js", "node-junit")
    q = str(path).replace('"', '\\"')
    assert env["NODE_OPTIONS"] == (
        "--max-old-space-size=512 --test-reporter=spec "
        "--test-reporter-destination=stdout --test-reporter=junit "
        f'--test-reporter-destination="{q}"')
    assert env["K"] == "v"


def test_a_runner_named_by_a_node_command_is_still_that_runner(leerie):
    assert leerie._acceptance_runner(
        "node node_modules/.bin/jest --ci", leerie._RUNNER_REPORTS) == "jest"
    assert leerie._acceptance_runner(
        "node --test", leerie._RUNNER_REPORTS) == "node"


def test_the_axis_verdict_run_carries_node_s_report(leerie, tmp_path,
                                                    monkeypatch):
    """The run that gives an axis its verdict asks node for its report too,
    keeping node's `spec` output on stdout (#1230): the command as written,
    the request in NODE_OPTIONS."""
    monkeypatch.setattr(leerie, "_measure_dir", lambda st, tree: tmp_path / "m")
    got = leerie._axis_report_request(None, str(tmp_path), "node --test", "l")
    assert got is not None
    assert (got["run_cmd"], got["kind"], got["runner"]) == (
        "node --test", "node-junit", "node")
    q = str(got["report"]).replace('"', '\\"')
    assert got["env"]["NODE_OPTIONS"].endswith(
        "--test-reporter=spec --test-reporter-destination=stdout "
        f'--test-reporter=junit --test-reporter-destination="{q}"')


def test_the_node24_report_reads_each_case_by_its_suites(leerie):
    assert _statuses(leerie, NODE24_REPORT, "/w") == WANT
    msgs = leerie._parse_runner_report("node-junit", NODE24_REPORT,
                                       "/w")["messages"]
    assert leerie._evidence_line(
        msgs["test/a.test.js :: broken add"], "test/a.test.js") == 4


def test_a_file_that_failed_after_its_cases_ran_is_no_load_error(leerie):
    report = b"""<testsuites>
<testcase name="ok c" classname="test" file="/w/t/c.test.js"/>
<testcase name="t/c.test.js" classname="test" file="/w/t/c.test.js">
<failure type="uncaughtException" message="late"/></testcase>
</testsuites>"""
    assert _statuses(leerie, report, "/w") == {
        "t/c.test.js :: ok c": "passed",
        "t/c.test.js :: t/c.test.js": "failed"}


def test_the_falsifier_finds_a_nested_case_by_its_name(leerie):
    ids = [k for k, v in WANT.items() if v in ("failed", "load_error")]
    assert leerie._falsifier_case_id(ids, "outer > inner > deep") == (
        "test/a.test.js :: outer inner deep")
    assert leerie._falsifier_case_id(ids, "broken add") == (
        "test/a.test.js :: broken add")


def _node_tree(tmp_path: Path) -> Path:
    tree = tmp_path / "tree"
    (tree / "test").mkdir(parents=True)
    (tree / "test" / "a.test.js").write_text(A_TEST)
    (tree / "test" / "b.test.js").write_text(B_TEST)
    return tree


@needs_node
def test_real_node_writes_the_report_leerie_reads(leerie, tmp_path):
    tree = _node_tree(tmp_path)
    report = tmp_path / "out dir" / "r.xml"
    report.parent.mkdir()
    cmd, env, kind = leerie._acceptance_report_spec(
        "node --test test/a.test.js test/b.test.js", report,
        base_env=dict(os.environ))
    subprocess.run(["bash", "-c", cmd], cwd=tree, env=env,
                   capture_output=True, check=False, timeout=120)
    assert _statuses(leerie, report.read_bytes(), str(tree)) == WANT


def _state(leerie, tmp_path, tree):
    root = tmp_path / "state"
    (root / "runs" / "run-a" / "logs").mkdir(parents=True)
    st = leerie.State(root, "run-a", repo_root=tree)
    st.data = {"task": "x", "verbosity": "quiet"}
    st.save()
    return st


@needs_node
@needs_landlock
@skip_without_landlock
def test_capture_returns_the_failing_ids_of_a_node_test_run(leerie,
                                                           tmp_path):
    """The step #1217 names: the falsifier's confirm run is
    `_capture_failing_test_ids`, None for `node --test` before."""
    tree = _node_tree(tmp_path)
    st = _state(leerie, tmp_path, tree)
    got = asyncio.run(leerie._capture_failing_test_ids(
        str(tree), "node --test test/a.test.js test/b.test.js", st,
        dict(leerie.DEFAULT_CAPS), label="t",
        log_path=st.run_dir / "logs" / "t.log", timeout=120, serial=True))
    assert got is not None and got["kind"] == "node-junit"
    assert sorted(got["ids"]) == sorted(
        k for k, v in WANT.items() if v in ("failed", "load_error"))
    assert leerie._falsifier_case_id(got["ids"], "deep") == (
        "test/a.test.js :: outer inner deep")


def test_every_read_runner_counts_as_running_the_probe(leerie, tmp_path):
    """Derived, both directions: each read runner and each launcher counts,
    and nothing else is in the list."""
    assert leerie._FALSIFIER_RUNNER_VERBS == (
        frozenset(leerie._RUNNER_REPORTS) | leerie._RUNNER_LAUNCHERS)
    for runner in [*leerie._RUNNER_REPORTS, *leerie._RUNNER_LAUNCHERS]:
        assert leerie._falsifier_runs_probe(
            f"{runner} test/p.test.js", "test/p.test.js", tmp_path,
            frozenset()), runner
    assert leerie._falsifier_runs_probe(
        "node --test test/p.test.js", "test/p.test.js", tmp_path,
        frozenset())
    assert not leerie._falsifier_runs_probe(
        "cat test/p.test.js", "test/p.test.js", tmp_path, frozenset())


@pytest.mark.parametrize("canonical,want", [
    ("node --test", ("node --test {test_files}", "node")),
    ("node --test --test-concurrency=1",
     ("node --test --test-concurrency=1 {test_files}", "node")),
    # A positional selection of the repo's own is narrower than the suite.
    ("node --test test/", (None, "no_scoped_runner:not a bare node command")),
])
def test_a_bare_node_test_command_has_a_scoped_template(leerie, canonical,
                                                        want):
    assert leerie._infer_scoped_test_template(canonical) == want
