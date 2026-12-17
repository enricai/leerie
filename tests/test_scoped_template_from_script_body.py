"""The scoped test template is read from the command the canonical test
command runs (DESIGN §8 *The runner is read from the command the canonical
runs, never guessed beside it*; #1219).

A canonical `npm test` names no runner; its `package.json` body does. Before
this rule the argv table read only the literal canonical words, so every
script call got `no_scoped_runner:npm` however readable its body, and no
held-out set or falsifier probe could run on such a repository; jest and
vitest were inferred instead from a config file's mere presence, which handed
a repository whose `npm test` runs pytest a jest template.
"""
from __future__ import annotations

import asyncio
import json
import types
from pathlib import Path

import pytest

from tests.conftest import measure_run_dir


def _repo(tmp_path: Path, canonical: str, scripts: dict[str, str],
          files: dict[str, str] | None = None) -> Path:
    root = tmp_path / "repo"
    (root / ".leerie").mkdir(parents=True)
    (root / ".leerie" / "config.toml").write_text(
        f"test = {json.dumps(canonical)}\n")
    (root / "package.json").write_text(json.dumps({"scripts": scripts}))
    for rel, text in (files or {}).items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)
    return root


def _st(root: Path):
    run_dir = measure_run_dir(root, beside=True)
    return types.SimpleNamespace(
        repo_root=root, state_root=run_dir.parent.parent, run_dir=run_dir,
        run_id="r1", data={"verbosity": "quiet"}, save=lambda: None)


# (canonical, scripts, diff-form template, named-test-files template)
BODIES = [
    ("npm test", {"test": "node --test"},
     "node --test {test_files}", "node --test {test_files}"),
    ("npm test", {"test": "pytest -q tests"},
     "pytest -q {test_files}", "pytest -q {test_files}"),
    ("npm test", {"test": "rspec"}, "rspec {test_files}", "rspec {test_files}"),
    # A config-less jest: no `jest.config.*` anywhere.
    ("pnpm run test", {"test": "jest --ci"},
     "npx jest --ci --findRelatedTests {files} --passWithNoTests",
     "npx jest --ci --runTestsByPath {test_files} --passWithNoTests"),
    # The body's environment is part of what the canonical runs.
    ("yarn test", {"test": "NODE_ENV=test vitest run"},
     "NODE_ENV=test npx vitest related --run {files} --passWithNoTests",
     "NODE_ENV=test npx vitest run {test_files} --passWithNoTests"),
    # A script calling a script; a suite-level coverage option is dropped.
    ("npm test", {"test": "npm run unit", "unit": "jest --coverage"},
     "npx jest --findRelatedTests {files} --passWithNoTests",
     "npx jest --runTestsByPath {test_files} --passWithNoTests"),
]


@pytest.mark.parametrize("canonical,scripts,diff,direct", BODIES)
def test_a_script_call_gets_its_bodys_template(leerie, tmp_path, canonical,
                                               scripts, diff, direct):
    root = _repo(tmp_path, canonical, scripts)
    assert leerie.resolve_blt_scoped(root).get("test") == diff
    assert leerie.resolve_test_files_scoped(root) == direct


@pytest.mark.parametrize("canonical,direct", [
    ("pnpm vitest run", "pnpm vitest run {test_files} --passWithNoTests"),
    ("pnpm exec jest --ci",
     "pnpm exec jest --ci --runTestsByPath {test_files} --passWithNoTests"),
    ("yarn jest", "yarn jest --runTestsByPath {test_files} --passWithNoTests"),
    ("bunx vitest", "bunx vitest run {test_files} --passWithNoTests"),
    ("npx vitest run", "npx vitest run {test_files} --passWithNoTests")])
def test_a_launched_runner_keeps_its_launcher(leerie, tmp_path, canonical,
                                              direct):
    """A runner a package manager launches (no script of that name) keeps
    the repository's launcher, which finds its own installed runner."""
    root = _repo(tmp_path, canonical, {"build": "tsc"})
    assert leerie.resolve_test_files_scoped(root) == direct


def test_held_out_set_command_renders_over_the_body(leerie, tmp_path):
    """`_acceptance_cmd`, the one renderer of every held-out set and
    falsifier probe: an `npm test` running pytest gets a command over
    exactly the set's file, its body's own path positional dropped."""
    root = _repo(tmp_path, "npm test", {"test": "pytest -q tests"})
    assert leerie._acceptance_cmd(_st(root), ["tests/test_x.py"]) == (
        "pytest -q tests/test_x.py")


def test_the_held_out_file_launches_the_bodys_runner(leerie, tmp_path,
                                                     monkeypatch):
    """`_run_acceptance_file`, executed with only the process boundary
    stubbed: the command launched is the body's runner over the file."""
    root = _repo(tmp_path, "npm test", {"test": "jest"},
                 {"src/a.test.js": "\n"})
    ran: list[str] = []

    async def fake(argv, **kw):
        ran.append(argv[-1] if argv[:2] == ["bash", "-c"] else " ".join(argv))
        return 1, ""
    monkeypatch.setattr(leerie, "_run_streaming", fake)
    asyncio.run(leerie._run_acceptance_file(
        _st(root), dict(leerie.DEFAULT_CAPS), str(root), "src/a.test.js",
        tmp_path / "l.log", "t"))
    assert len(ran) == 1, ran
    assert ran[0].startswith(
        "npx jest --runTestsByPath src/a.test.js --passWithNoTests"), ran


@pytest.mark.parametrize("scripts", [
    {"test": "jest", "pretest": "make db"},
    {"test": "jest", "posttest": "make clean"},
    {"test": "npm run unit", "unit": "pytest", "preunit": "make db"}])
def test_a_hooked_script_gets_no_template_and_says_why(leerie, tmp_path,
                                                       scripts):
    """The manager runs the hook around the body; a template over the body
    would skip it, so none is inferred, and the skip names the hook."""
    root = _repo(tmp_path, "npm test", scripts)
    assert leerie.resolve_blt_scoped(root).get("test") is None
    assert leerie.resolve_test_files_scoped(root) is None
    assert leerie._inferred_scoped_test_template(root) == (
        None, "no_scoped_runner:a package script it runs has a pre/post hook")


@pytest.mark.parametrize("body", ["jest src", "vitest -t name",
                                  "vitest --project=api", "jest --shard 1/2",
                                  "vitest watch"])
def test_a_narrowed_js_runner_is_not_bare(leerie, tmp_path, body):
    """A positional filter or a selecting option says the canonical runs
    less than the suite: appending a set's files to it would run both."""
    root = _repo(tmp_path, "npm test", {"test": body})
    template, why = leerie._inferred_scoped_test_template(root)
    assert template is None
    assert why.startswith("no_scoped_runner:not a bare "), why


def test_a_runner_config_alone_decides_nothing(leerie, tmp_path):
    """A `jest.config.js` beside an `npm test` that runs pytest: the
    template is pytest's, the runner the canonical runs. And a config with a
    canonical that runs no readable runner gets none."""
    root = _repo(tmp_path / "1", "npm test", {"test": "pytest"},
                 {"jest.config.js": "module.exports = {};\n"})
    assert leerie.resolve_test_files_scoped(root) == "pytest {test_files}"
    other = _repo(tmp_path / "2", "make test", {},
                  {"vitest.config.ts": "export default {};\n"})
    assert leerie.resolve_test_files_scoped(other) is None
    assert leerie._inferred_scoped_test_template(other) == (
        None, "no_scoped_runner:make")


def test_the_hook_is_the_templates_concern_never_the_reports(leerie,
                                                             tmp_path):
    """A template replaces the call by its body, so a hook any script the
    call reaches has (a nested script's included) leaves no template; the
    axis's report request goes through the call, whose manager runs the
    hook, so the same hook is no reason to give the report up (DESIGN §9
    *Which failures are new*, #1321)."""
    root = _repo(tmp_path, "npm test",
                 {"test": "npm run unit --", "unit": "jest", "preunit": "x"})
    assert leerie._pm_script_body("npm test", root) == (None, True)
    assert leerie._inferred_scoped_test_template(root)[0] is None
    got = leerie._axis_report_request(_st(root), str(root), "npm test", "t")
    assert got is not None
    assert got["run_cmd"] == (
        f"npm test -- --json --outputFile={got['report']}")
    clean = _repo(tmp_path / "c", "npm test",
                  {"test": "npm run unit", "unit": "jest"})
    assert leerie._pm_script_body("npm test", clean) == ("jest", False)
