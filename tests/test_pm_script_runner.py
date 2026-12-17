"""A package-manager script call names its runner through `package.json`
(DESIGN §9 *Which failures are new*).

Replay shape (barnacle 7cc87f9a, early replay): the test command was
`pnpm run test`, whose script is `vitest run`. `_acceptance_runner` matched
runners on the command's own words, found none, and `_capture_failing_test_
ids` returned None — so all three passes recorded `baseline_failing_ids:
null` on a red base, and the E3 diff, its intermittent discovery and N5's
execution route never ran.

The end-to-end tests use a stand-in `vitest` in the tree's
`node_modules/.bin` that writes the jest-compatible JSON report vitest
writes, run through the real `npm` (which puts `node_modules/.bin` on PATH
itself), so the whole path — resolution, the request given to the call,
report parsing — runs for real.
"""
from __future__ import annotations

import asyncio
import json
import shutil
import stat
from pathlib import Path

import pytest

from tests.conftest import (needs_landlock,
                            skip_without_landlock)
from tests.vitest_stub import VITEST_CLI

BARNACLE_SCRIPTS = {
    "test": "vitest run",
    "test:unit": "pnpm run test:inner -- --project unit",
    "test:inner": "vitest run",
    "test:all": "pnpm run lint && pnpm run test",
    "lint": "eslint .",
    "loop:a": "npm run loop:b",
    "loop:b": "npm run loop:a",
}


def _tree(tmp_path: Path, scripts: dict | None = None) -> Path:
    tree = tmp_path / "tree"
    tree.mkdir()
    (tree / "package.json").write_text(json.dumps(
        {"name": "barnacle", "scripts": scripts or BARNACLE_SCRIPTS}))
    return tree


@pytest.mark.parametrize("cmd,want", [
    ("pnpm run test", "vitest run"),
    ("pnpm test", "vitest run"),
    ("npm test", "vitest run"),
    ("npm run-script test", "vitest run"),
    ("yarn test", "vitest run"),
    ("bun run test", "vitest run"),
    ("npm run test -- --bail", "vitest run --bail"),
    ("pnpm run test --bail", "vitest run --bail"),
    # Only npm drops the `--`: pnpm and yarn 2+ pass it on to the script,
    # and yarn 1 and bun are read as they do (a request then refused,
    # never misplaced).
    ("pnpm run test -- --bail", "vitest run -- --bail"),
    ("yarn test -- --bail", "vitest run -- --bail"),
    ("bun run test -- --bail", "vitest run -- --bail"),
    # A script calling a script resolves too, arguments carried down.
    ("pnpm run test:unit", "vitest run -- --project unit"),
    ("pnpm run test:all", "eslint . && vitest run"),
])
def test_a_script_call_resolves_to_its_body(leerie, tmp_path, cmd, want):
    assert leerie._resolve_pm_script(cmd, _tree(tmp_path)) == want


@pytest.mark.parametrize("cmd", [
    "pnpm vitest run",            # not a script: the runner is named already
    "pnpm run nope",              # no such script
    "npm run loop:a",             # a cycle: stops, never loops
    "cd web && pnpm run test",    # another package.json would be the one
    "vitest run",
])
def test_what_does_not_resolve(leerie, tmp_path, cmd):
    assert leerie._resolve_pm_script(cmd, _tree(tmp_path)) is None


def test_no_package_json_resolves_nothing(leerie, tmp_path):
    assert leerie._resolve_pm_script("pnpm run test", tmp_path) is None


def test_the_replay_command_now_names_vitest(leerie, tmp_path):
    tree = _tree(tmp_path)
    assert leerie._acceptance_runner(
        "pnpm run test", leerie._RUNNER_REPORTS) is None
    assert leerie._reached_runner("pnpm run test", tree,
                                  leerie._RUNNER_REPORTS) == "vitest"
    rep = tmp_path / "r.json"
    spec = leerie._acceptance_report_spec("pnpm run test", rep, tree=tree)
    # The call runs as written, the request given to it (DESIGN §9 *Which
    # failures are new*), never its body in its place.
    assert spec == ("pnpm run test --reporter=default --reporter=json "
                    f"--outputFile.json={rep}", None, "jest-json")
    # A command that names its runner is left as written, the request after
    # it.
    assert leerie._acceptance_report_spec(
        "pnpm vitest run", rep, tree=tree)[0] == (
        "pnpm vitest run --reporter=default --reporter=json "
        f"--outputFile.json={rep}")


FAKE_VITEST = VITEST_CLI + r'''
import json, os
root = os.getcwd()
json.dump({"testResults": [{
    "name": os.path.join(root, "src/password.test.ts"),
    "assertionResults": [
        {"fullName": "every sample has a special other than - or _",
         "status": "failed",
         "failureMessages": ["AssertionError: expected 1 to be +0"]},
        {"fullName": "length is 24", "status": "passed",
         "failureMessages": []}]}]}, open(out, "w"))
sys.exit(1)
'''


def _with_fake_vitest(tree: Path) -> None:
    b = tree / "node_modules" / ".bin"
    b.mkdir(parents=True)
    (b / "vitest").write_text(FAKE_VITEST)
    (b / "vitest").chmod((b / "vitest").stat().st_mode | stat.S_IXUSR)


def _state(leerie, tmp_path, tree):
    root = tmp_path / "state"
    (root / "runs" / "run-a" / "logs").mkdir(parents=True)
    st = leerie.State(root, "run-a", repo_root=tree)
    st.data = {"task": "x", "verbosity": "quiet"}
    st.save()
    return st


# The end-to-end runs go through the real manager, as the run does.
needs_npm = pytest.mark.skipif(shutil.which("npm") is None,
                               reason="npm is not installed")

WANT = "src/password.test.ts :: every sample has a special other than - or _"


@needs_landlock
@skip_without_landlock
@needs_npm
def test_the_axis_ids_are_captured_through_the_script(leerie, tmp_path):
    """`_attach_failing_ids` on a red package-script axis (`npm run test` here) — the call that
    left `baseline_failing_ids` null in all three replay passes."""
    tree = _tree(tmp_path, {"test": "vitest run"})
    _with_fake_vitest(tree)
    st = _state(leerie, tmp_path, tree)
    res = {"ran": True, "measured": True, "passed": False,
           "summary": "1 failed"}
    ok = asyncio.run(leerie._attach_failing_ids(
        res, str(tree), "npm run test", st, dict(leerie.DEFAULT_CAPS),
        log_path=st.run_dir / "logs" / "t.log", label="base-baseline",
        timeout=600))
    assert ok is True
    assert res["failing_ids"] == [WANT]
    assert res["failing_id_files"] == {WANT: "src/password.test.ts"}


@needs_landlock
@skip_without_landlock
@needs_npm
def test_a_nested_script_serial_capture_reaches_the_runner(leerie, tmp_path):
    # npm passes the script's words on only after its own `--`.
    tree = _tree(tmp_path, {"test": "npm run test:inner --",
                            "test:inner": "vitest run"})
    _with_fake_vitest(tree)
    st = _state(leerie, tmp_path, tree)
    got = asyncio.run(leerie._capture_failing_test_ids(
        str(tree), "npm run test", st, dict(leerie.DEFAULT_CAPS),
        label="t", log_path=st.run_dir / "logs" / "t.log", timeout=60,
        serial=True))
    assert got is not None and got["kind"] == "jest-json"
    assert got["ids"] == [WANT]
    assert got["messages"][WANT].startswith("AssertionError")


@needs_landlock
@skip_without_landlock
@needs_npm
def test_a_held_out_set_file_run_through_a_script_gets_its_cases(leerie,
                                                                 tmp_path):
    """The held-out runs go through the same resolution: a scoped template
    calling a package script yields the runner's per-case report (the
    held-case rule reads its messages)."""
    tree = _tree(tmp_path, {"test": "vitest run"})
    _with_fake_vitest(tree)
    (tree / ".leerie").mkdir()
    (tree / ".leerie" / "config.toml").write_text(
        'test_scoped = "npm run test -- {test_files}"\n')
    (tree / "src").mkdir()
    (tree / "src" / "password.test.ts").write_text("// placed set file\n")
    st = _state(leerie, tmp_path, tree)
    obs: dict = {}
    v = asyncio.run(leerie._run_acceptance_file(
        st, dict(leerie.DEFAULT_CAPS), str(tree), "src/password.test.ts",
        st.run_dir / "logs" / "a.log", "acceptance-t", cases_out=obs))
    assert v is False
    # A case's ID names its file relative to the tree it ran in, though
    # vitest's report names it absolutely (DESIGN §8 *A case has one name in
    # every tree*): validation and evaluation run in different trees.
    (cid,) = obs["failing_cases"]
    assert cid == WANT
    assert str(tree) not in cid
    assert obs["failing_messages"][cid].startswith("AssertionError")
