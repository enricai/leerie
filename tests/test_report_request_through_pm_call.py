"""A runner a package-manager script call starts is asked through the call
(DESIGN §9 *Which failures are new*, #1321).

The observed shape: the test command was a wrapper starting `pnpm run test`,
whose script runs vitest, beside a `pretest` hook. leerie read the runner from
the body and could only run the body in the call's place, so a call behind a
wrapper got no report request and a script with a hook got none either: no run
of five carried any test result, and every round ran the whole suite. The
request now rides the call itself, in the one form each manager forwards, so
the manager runs its hooks and the run that gives the verdict gives the report.

The forwarding facts are each manager's own (measured on npm 11, pnpm 10 and
12, yarn 1 and 4, bun 1, bare and behind an `exec "$@"` wrapper): npm passes a
script only the words after a `--`, the others pass bare words on.
"""
from __future__ import annotations

import json
import shutil
import stat
from pathlib import Path

import pytest

from tests.conftest import needs_landlock, skip_without_landlock
from tests.test_one_measurement_per_change import CMD, Run
from tests.vitest_stub import VITEST_CLI

SCRIPTS = {"test": "vitest run", "pretest": "make db", "e2e": "playwright test",
           "unit": "pytest -q tests", "go": "go test ./...",
           "inner": "npm run test --", "eats": "npm run test",
           "lint": "eslint ."}
VITEST = "--reporter=default --reporter=json --outputFile.json={p}"


def _tree(tmp_path: Path) -> Path:
    tree = tmp_path / "tree"
    tree.mkdir()
    (tree / "package.json").write_text(json.dumps({"scripts": SCRIPTS}))
    return tree


def _spec(leerie, tmp_path: Path, cmd: str, why: dict | None = None):
    tree = _tree(tmp_path)
    return leerie._acceptance_report_spec(cmd, tmp_path / "r", base_env={},
                                          why=why, tree=tree)


@pytest.mark.parametrize("prefix", ["", "./w.sh ", "CI=1 ", "tsc && "])
@pytest.mark.parametrize("call,form", [
    # npm takes a bare `--flag` as its own setting: the words go after `--`.
    ("npm test", "npm test -- {v}"),
    ("npm run test", "npm run test -- {v}"),
    ("npm run-script test", "npm run-script test -- {v}"),
    # npm already given a `--` passes on everything after it.
    ("npm test -- --bail", "npm test -- --bail {v}"),
    # pnpm, yarn and bun pass bare words on; a `--` would reach the runner.
    ("pnpm run test", "pnpm run test {v}"),
    ("pnpm test", "pnpm test {v}"),
    ("yarn test", "yarn test {v}"),
    ("yarn run test", "yarn run test {v}"),
    ("bun run test", "bun run test {v}"),
    # A script calling a script: the outer call takes the words, and the
    # inner npm call passes them on after its own `--`.
    ("pnpm run inner", "pnpm run inner {v}"),
    ("npm run inner", "npm run inner -- {v}"),
])
def test_the_request_rides_the_call_in_its_managers_form(leerie, tmp_path,
                                                         prefix, call, form):
    got = _spec(leerie, tmp_path, prefix + call)
    v = VITEST.format(p=tmp_path / "r")
    assert got == (prefix + form.format(v=v), {}, "jest-json")


def test_a_script_with_a_hook_is_asked_through_its_call(leerie, tmp_path):
    """The manager runs `pretest` itself: the hook is no reason to give the
    report up, nor to run the body in the call's place."""
    v = VITEST.format(p=tmp_path / "r")
    assert _spec(leerie, tmp_path, "./scripts/db.sh pnpm run test")[0] == \
        f"./scripts/db.sh pnpm run test {v}"


@pytest.mark.parametrize("cmd,kind", [
    ("pnpm run unit", "junit"),        # PYTEST_ADDOPTS: no forwarding
    ("npm run e2e", "playwright-json")])
def test_a_request_of_variables_needs_no_words_on_the_call(
        leerie, tmp_path, cmd, kind):
    run_cmd, env, got_kind = _spec(leerie, tmp_path, cmd)
    assert got_kind == kind
    if kind == "junit":
        assert run_cmd == cmd
        assert env["PYTEST_ADDOPTS"] == f"--junitxml={tmp_path / 'r'}"
    else:
        assert run_cmd == f"{cmd} -- --reporter=json"
        assert env["PLAYWRIGHT_JSON_OUTPUT_FILE"] == str(tmp_path / "r")


def test_a_report_on_standard_output_is_the_calls(leerie, tmp_path):
    assert _spec(leerie, tmp_path, "pnpm run go")[0] == (
        f"pnpm run go -json >{tmp_path / 'r'}")


@pytest.mark.parametrize("cmd,reason", [
    # pnpm passes the `--` on: the words would be the runner's operands.
    ("pnpm run test -- src/a.test.ts", "flags_unplaced"),
    ("yarn test -- src/a.test.ts", "flags_unplaced"),
    # The call is not the last command, or runs in another.
    ("pnpm run test && echo done", "flags_unplaced"),
    ("pnpm run test | tee out", "flags_unplaced"),
    ("pnpm run test # a comment", "flags_unplaced"),
    # A script whose own npm call has no `--` keeps option words as npm's.
    ("pnpm run eats", "flags_unplaced"),
    ("sh -c 'pnpm run test'", "no_runner"),
    ("docker compose run app pnpm run test", "runner_in_container"),
    # Another `package.json` would be the one read.
    ("cd web && pnpm run test", "no_runner"),
    ("pnpm run lint", "no_runner"),
])
def test_where_the_call_cannot_carry_the_request(leerie, tmp_path, cmd,
                                                 reason):
    why: dict = {}
    assert _spec(leerie, tmp_path, cmd, why) is None
    assert why["reason"] == reason


@pytest.mark.parametrize("cmd,body", [
    ("npm test -- --bail", "vitest run --bail"),
    ("npm test -- --a -- --b", "vitest run --a -- --b"),
    ("pnpm test -- --bail", "vitest run -- --bail"),
    ("yarn test -- --bail", "vitest run -- --bail"),
    ("bun run test -- --bail", "vitest run -- --bail"),
    ("pnpm test --bail", "vitest run --bail"),
])
def test_only_npm_drops_the_calls_dashdash(leerie, tmp_path, cmd, body):
    assert leerie._resolve_pm_script(cmd, _tree(tmp_path)) == body


def test_a_wrapped_call_is_read_as_its_body(leerie, tmp_path):
    tree = _tree(tmp_path)
    assert leerie._pm_call_body("./w.sh --db x pnpm run test", tree) == \
        "./w.sh --db x vitest run"
    assert leerie._pm_call_body("cd web && pnpm run test", tree) is None
    assert leerie._reached_runner("./w.sh pnpm run test", tree,
                                  leerie._RUNNER_REPORTS) == "vitest"
    assert leerie._reached_runner("./w.sh pnpm run test", None,
                                  leerie._RUNNER_REPORTS) is None


# --- The real call, the real manager ----------------------------------------

needs_npm = pytest.mark.skipif(shutil.which("npm") is None,
                               reason="npm is not installed")
needs_pnpm = pytest.mark.skipif(shutil.which("pnpm") is None,
                                reason="pnpm is not installed")

HOOK = "HOOK-RAN-1321"
CALL = "./w.sh npm run test"


class WrappedCall(Run):
    """The observed shape over real git, a real confined command and the
    real npm: a wrapper starting a package script, a `pretest` hook beside
    it, the script running the repository's pytest."""

    def __init__(self, leerie, tmp_path, monkeypatch, **kw):
        super().__init__(leerie, tmp_path, monkeypatch, **kw)
        self.commit(w_DOT_sh='#!/bin/sh\nexec "$@"\n',
                    package_DOT_json=json.dumps({"scripts": {
                        "test": CMD, "pretest": f"echo {HOOK}"}}))
        (self.staging / "w.sh").chmod(0o755)
        self.commit()

    def cmd(self) -> str:
        return CALL


@needs_landlock
@skip_without_landlock
@needs_npm
def test_a_wrapped_hooked_call_gives_verdict_and_report_in_one_run(
        leerie, tmp_path, monkeypatch, capsys):
    run = WrappedCall(leerie, tmp_path, monkeypatch, test_other_ok="False")
    capsys.readouterr()
    res = run.measure()
    assert res["passed"] is False, res
    # The failing test is named from the run that failed, the call as
    # written, the hook run by the manager: no second run.
    assert res["failing_ids"] == [
        "tests/test_other.py :: tests.test_other.test_other"], res
    assert [c for c in run.runs if "npm run test" in c] and all(
        "npm run test" in c for c in run.runs), run.runs
    assert len(run.runs) == 1, run.runs
    assert "no_test_report" not in run.st.data
    out = capsys.readouterr().out
    assert HOOK in out or HOOK in (run.run_dir / "logs" / "m.log").read_text(
        errors="replace"), "the pretest hook did not run"


@needs_landlock
@skip_without_landlock
@needs_npm
def test_a_wrapped_hooked_call_that_passes_fills_the_ledger(
        leerie, tmp_path, monkeypatch):
    """A clean run's report enters the ledger, so a later tree can carry
    it: what no run of five did on the observed repository."""
    run = WrappedCall(leerie, tmp_path, monkeypatch)
    res = run.measure()
    assert res["passed"] is True, res
    assert res["failing_ids"] == []
    assert set(run.ledger()) and all(
        all(v is True for v in files.values())
        for files in run.ledger().values()), run.ledger()


FAKE_VITEST = VITEST_CLI + r'''
import json, os
root = os.getcwd()
args = sys.argv[1:]
json.dump({"args": args, "testResults": [{
    "name": os.path.join(root, "src/a.test.ts"),
    "assertionResults": [
        {"fullName": "a fails", "status": "failed",
         "failureMessages": ["AssertionError: no"]}]}]}, open(out, "w"))
sys.exit(1)
'''


@needs_landlock
@skip_without_landlock
@pytest.mark.parametrize("manager", [
    pytest.param("npm", marks=needs_npm),
    pytest.param("pnpm", marks=needs_pnpm)])
def test_the_runner_gets_the_request_through_each_managers_call(
        leerie, tmp_path, manager):
    """The words reach the runner as its last arguments through the real
    manager, in that manager's form: the report is written and read."""
    import asyncio
    tree = tmp_path / "tree"
    b = tree / "node_modules" / ".bin"
    b.mkdir(parents=True)
    (b / "vitest").write_text(FAKE_VITEST)
    (b / "vitest").chmod((b / "vitest").stat().st_mode | stat.S_IXUSR)
    (tree / "package.json").write_text(json.dumps({"name": "t", "scripts": {
        "test": "vitest run", "pretest": "true"}}))
    root = tmp_path / "state"
    (root / "runs" / "run-a" / "logs").mkdir(parents=True)
    st = leerie.State(root, "run-a", repo_root=tree)
    st.data = {"task": "x", "verbosity": "quiet"}
    st.save()
    got = asyncio.run(leerie._capture_failing_test_ids(
        str(tree), f"{manager} run test", st, dict(leerie.DEFAULT_CAPS),
        label="t", log_path=st.run_dir / "logs" / "t.log", timeout=120))
    assert got is not None and got["kind"] == "jest-json"
    assert got["ids"] == ["src/a.test.ts :: a fails"]
