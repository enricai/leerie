"""A repository's build, lint and test commands are read from it (DESIGN §6½
*A repository's build, lint and test commands are read from it*).

An undeclared axis came from a table of files to commands: `pyproject.toml`
gave a bare `pytest`, which is not on PATH after `uv sync` (lane LG2's uv
launch: "pytest: command not found" with uv installed and the install
green), and a Zig repository got no test command at all, so its runs ended
`done` with no test ever run. The `blt_discovery` worker reads the commands
from the repository; code holds each to one program the run can run.
"""
from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest


def _state(leerie, tmp_path, repo):
    root = tmp_path / ".leerie"
    (root / "runs" / "_t" / "logs").mkdir(parents=True)
    st = leerie.State(root, "_t")
    st.data = {"task": "t", "worker_count": 0,
               "planning_worktree": str(repo)}
    st.save()
    return st


def _exe(d: Path, name: str) -> Path:
    d.mkdir(parents=True, exist_ok=True)
    p = d / name
    p.write_text("#!/bin/sh\n")
    p.chmod(0o755)
    return p


def _ans(build="", lint="", test=""):
    return {ax: {"command": c, "evidence": "x"}
            for ax, c in (("build", build), ("lint", lint), ("test", test))}


@pytest.fixture()
def blt_reset(leerie, monkeypatch):
    monkeypatch.setattr(leerie, "_DISCOVERED_BLTS", {})


def test_there_is_no_table_of_files_to_commands(leerie, tmp_path, blt_reset):
    """Marker files alone name no command: before the worker has read the
    repository every undeclared axis is empty."""
    (tmp_path / "pyproject.toml").write_text("[project]\nname='x'\n")
    (tmp_path / "go.mod").write_text("module x\n")
    assert leerie._infer_build_lint_test(tmp_path) == {
        "build": "", "lint": "", "test": ""}


def test_resolve_blt_reads_the_discovered_commands_under_declared_ones(
        leerie, tmp_path, monkeypatch, blt_reset):
    monkeypatch.setattr(leerie, "_DISCOVERED_BLTS",
                        {leerie._repo_alias(): {"build": "", "lint": "ruff check .",
                         "test": "uv run pytest"}})
    (tmp_path / ".leerie").mkdir()
    (tmp_path / ".leerie" / "config.toml").write_text('lint = ""\n')
    assert leerie.resolve_blt(tmp_path) == {
        "build": "", "lint": "", "test": "uv run pytest"}


@pytest.mark.parametrize("cmd,kind", [
    ("uv run pytest && echo ok", "SHELL_OPERATOR"),
    ("pytest | tee x", "SHELL_OPERATOR"),
    ("cd sub", "NO_PROGRAM"),
    ("FOO=1", "NO_PROGRAM"),
    ("'unterminated", "UNPARSEABLE"),
    ("poetry run pytest", "UNKNOWN_PROGRAM"),
])
def test_a_command_the_run_cannot_run_is_named(leerie, tmp_path, monkeypatch,
                                               cmd, kind):
    monkeypatch.setenv("MISE_DATA_DIR", str(tmp_path / "md"))
    issues = leerie._blt_command_issues(_ans(test=cmd), tmp_path, [],
                                        str(tmp_path / "empty"))
    assert len(issues) == 1 and issues[0].startswith(kind), issues


def test_a_command_the_run_can_run_raises_nothing(leerie, tmp_path,
                                                  monkeypatch):
    monkeypatch.setenv("MISE_DATA_DIR", str(tmp_path / "md"))
    uv = tmp_path / "md" / "installs" / "uv" / "0.13.8"
    _exe(uv, "uv")
    _exe(tmp_path / "usr-bin", "make")
    _exe(tmp_path, "gradlew")
    issues = leerie._blt_command_issues(
        _ans(build="CI=1 make", lint="./gradlew check",
             test="uv run pytest -q"),
        tmp_path, [str(uv)], str(tmp_path / "usr-bin"))
    assert issues == []


def test_discovery_asks_again_then_drops_an_axis_it_cannot_run(
        leerie, tmp_path, monkeypatch, blt_reset):
    """Driven through `_discover_blt`: a test command whose program the run
    lacks is re-asked; one still unrunnable after the rounds leaves its
    axis empty, and the rest is recorded and used."""
    repo = tmp_path / "repo"
    repo.mkdir()
    md = tmp_path / "md"
    zig = md / "installs" / "zig" / "0.13.0"
    _exe(zig, "zig")
    monkeypatch.setenv("MISE_DATA_DIR", str(md))
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    st = _state(leerie, tmp_path, repo)
    st.data["provision"] = {"bin_paths": [str(zig)]}
    prompts: list[str] = []

    async def _fake(**kw):
        assert kw["schema_key"] == "blt_discovery"
        prompts.append(kw["user_prompt"])
        return _ans(build="zig build", test="make test")

    monkeypatch.setattr(leerie, "claude_p", _fake)
    caps = dict(leerie.DEFAULT_CAPS)
    asyncio.run(leerie._discover_blt(
        st, caps, {}, {}, repo,
        [{"kind": "install", "command": ["zig", "fetch"],
          "working_dir": "."}]))
    assert "(.) zig fetch" in prompts[0]
    assert len(prompts) >= 2
    assert "UNKNOWN_PROGRAM" in prompts[1]
    assert st.data["provision"]["blt"] == {
        "build": "zig build", "lint": "", "test": ""}
    assert leerie._infer_build_lint_test(repo) == {
        "build": "zig build", "lint": "", "test": ""}


def test_a_failed_worker_records_no_command(leerie, tmp_path, monkeypatch,
                                            blt_reset):
    repo = tmp_path / "repo"
    repo.mkdir()
    st = _state(leerie, tmp_path, repo)

    async def _boom(**kw):
        raise leerie.WorkerError("crashed")

    monkeypatch.setattr(leerie, "claude_p", _boom)
    asyncio.run(leerie._discover_blt(st, dict(leerie.DEFAULT_CAPS), {}, {},
                                     repo, []))
    assert st.data["provision"]["blt"] == {"build": "", "lint": "",
                                           "test": ""}


def test_resume_uses_the_recorded_commands(leerie, tmp_path, blt_reset):
    st = _state(leerie, tmp_path, tmp_path)
    st.data["provision"] = {"blt": {"build": "", "lint": "",
                                    "test": "mix test"}}
    leerie._resume_provision_env(st, {})
    assert leerie._infer_build_lint_test(tmp_path)["test"] == "mix test"


def test_the_worker_is_told_the_install_steps(leerie):
    up = leerie._blt_discovery_user_prompt([
        {"kind": "install", "command": ["uv", "sync"], "working_dir": "."},
        {"kind": "none", "command": [], "working_dir": "."},
        {"kind": "install", "command": ["pnpm", "install"],
         "working_dir": "web"}])
    assert "(.) uv sync" in up and "(web) pnpm install" in up
    assert "(none)" in leerie._blt_discovery_user_prompt([])


def test_the_memory_ceiling_follows_the_commands_read(leerie, tmp_path,
                                                      monkeypatch,
                                                      blt_reset):
    """The Node heap a repository declares lives in the scripts its commands
    run (N14-16). With no table, a run knows those commands only after
    phase 1½ reads them, so the ceiling resolved at start is resolved again
    then: an 8 GiB heap in package.json raises it."""
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "package.json").write_text(
        '{"scripts": {"test": "NODE_OPTIONS=--max-old-space-size=8192 '
        'vitest run"}}')
    node_bin = tmp_path / "node-bin"
    _exe(node_bin, "npm")
    monkeypatch.setenv("MISE_DATA_DIR", str(tmp_path / "md"))
    monkeypatch.setenv("PATH", str(node_bin))
    monkeypatch.delenv("LEERIE_WORKER_MEMORY_MAX", raising=False)
    monkeypatch.setattr(leerie, "_auto_worker_memory_max",
                        lambda *_a, **_k: 6 * 1024**3)
    monkeypatch.setattr(leerie, "_cgroup_slice_info", lambda: None)
    st = _state(leerie, tmp_path, repo)
    caps = dict(leerie.DEFAULT_CAPS)
    leerie._resolve_memory_caps(caps, repo)
    assert caps["worker_memory_max_bytes"] == 6 * 1024**3

    async def _fake(**kw):
        return _ans(test="npm run test")

    monkeypatch.setattr(leerie, "claude_p", _fake)
    asyncio.run(leerie._discover_blt(st, caps, {}, {}, repo, []))
    assert caps["worker_memory_max_bytes"] == (
        8192 * 1024 * 1024 + leerie._NODE_HEAP_HEADROOM_BYTES)


# --- #594: a discovered command keeps every option it is run with ------------
#
# The shape seen on a run against this repository: the worker cited CI's test
# step, wrote in its own evidence that CI runs it "with -n 4 --timeout=600",
# and answered without either. Every test command leerie derives from the
# canonical one (the scoped replacement, the delivery gate's measurement, the
# final conformer's tests) was then serial with no per-test bound. And the
# run's install steps did not install the plugins CI installs in its own step.

_CI = """\
jobs:
  test:
    steps:
      - name: Install
        run: |
          pip install -r requirements.txt
          pip install pytest pytest-cov pytest-timeout pytest-xdist
      - name: Run tests
        run: python3 -m pytest tests/ -n 4 --timeout=600 -ra \\
          --cov=pkg --cov-report=xml
"""
_CI_SOURCE = ("python3 -m pytest tests/ -n 4 --timeout=600 -ra --cov=pkg "
              "--cov-report=xml")
_CI_INSTALL = ["pip", "install", "pytest", "pytest-cov", "pytest-timeout",
               "pytest-xdist"]


def _axis(command="", source="", source_file="", omitted=(), install=()):
    return {"command": command, "evidence": source_file,
            "source_file": source_file, "source": source,
            "omitted_options": [{"option": o, "reason": "coverage"}
                                for o in omitted],
            "install": [list(s) for s in install]}


def _ci_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    (repo / ".github" / "workflows").mkdir(parents=True)
    (repo / ".github" / "workflows" / "test.yml").write_text(_CI)
    (repo / "tests").mkdir()
    (repo / "tests" / "test_a.py").write_text("def test_a():\n    pass\n")
    return repo


def _bins(tmp_path: Path) -> str:
    d = tmp_path / "bin"
    for prog in ("python3", "pip"):
        _exe(d, prog)
    return str(d)


_DROPPED = _axis("python3 -m pytest tests/ -ra", _CI_SOURCE,
                 ".github/workflows/test.yml")
_KEPT = _axis("python3 -m pytest tests/ -n 4 --timeout=600 -ra",
              _CI_SOURCE, ".github/workflows/test.yml",
              omitted=("--cov", "--cov-report"), install=(_CI_INSTALL,))


def test_a_command_that_drops_its_sources_options_is_named(leerie, tmp_path):
    """The observed answer: every option it left out is named, and only
    those."""
    repo = _ci_repo(tmp_path)
    issues = leerie._blt_source_issues({"test": _DROPPED}, repo, [],
                                       _bins(tmp_path))
    assert len(issues) == 1, issues
    assert issues[0].startswith("DROPPED_OPTION: test command")
    assert "leaves out --cov, --cov-report, --timeout, -n, which" in issues[0]


def test_a_command_keeping_them_with_typed_omissions_passes(leerie,
                                                           tmp_path):
    repo = _ci_repo(tmp_path)
    assert leerie._blt_source_issues({"test": _KEPT}, repo, [],
                                     _bins(tmp_path)) == []


@pytest.mark.parametrize("source,source_file,kind", [
    # Cut short before an option: not the invocation CI runs.
    ("python3 -m pytest tests/", ".github/workflows/test.yml",
     "SOURCE_NOT_FOUND"),
    ("python3 -m pytest tests/ -n 8", ".github/workflows/test.yml",
     "SOURCE_NOT_FOUND"),
    (_CI_SOURCE, "../outside.yml", "SOURCE_NOT_FOUND"),
    (_CI_SOURCE, ".github/workflows/none.yml", "SOURCE_NOT_FOUND"),
    ("", ".github/workflows/test.yml", "NO_SOURCE"),
    (_CI_SOURCE, "", "NO_SOURCE"),
])
def test_a_source_the_repository_does_not_run_is_named(
        leerie, tmp_path, source, source_file, kind):
    repo = _ci_repo(tmp_path)
    (tmp_path / "outside.yml").write_text(_CI)
    entry = _axis("python3 -m pytest tests/ -n 4 --timeout=600 -ra", source,
                  source_file, omitted=("--cov", "--cov-report"))
    issues = leerie._blt_source_issues({"test": entry}, repo, [],
                                       _bins(tmp_path))
    assert [i.split(":", 1)[0] for i in issues] == [kind], issues


def test_a_source_read_through_a_link_is_not_found(leerie, tmp_path):
    repo = _ci_repo(tmp_path)
    (tmp_path / "outside.yml").write_text(_CI)
    (repo / "ci.yml").symlink_to(tmp_path / "outside.yml")
    entry = dict(_KEPT, source_file="ci.yml", install=[])
    issues = leerie._blt_source_issues({"test": entry}, repo, [],
                                       _bins(tmp_path))
    assert [i.split(":", 1)[0] for i in issues] == ["SOURCE_NOT_FOUND"]


def test_a_manifest_script_is_read_as_its_file_writes_it(leerie, tmp_path):
    """A script in a JSON manifest is one quoted string on its line."""
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "package.json").write_text(
        '{"scripts": {"test": "vitest run --maxWorkers=2 --reporter=dot"}}')
    entry = {"command": "npx vitest run --maxWorkers=2", "evidence": "x",
             "source_file": "package.json",
             "source": "vitest run --maxWorkers=2 --reporter=dot",
             "omitted_options": [{"option": "--reporter",
                                  "reason": "output_format"}],
             "install": []}
    assert leerie._blt_source_issues({"test": entry}, repo, [],
                                     _bins(tmp_path)) == []
    entry["omitted_options"] = []
    issues = leerie._blt_source_issues({"test": entry}, repo, [],
                                       _bins(tmp_path))
    assert [i.split(":", 1)[0] for i in issues] == ["DROPPED_OPTION"]
    assert "leaves out --reporter, which" in issues[0]


def test_a_command_cited_from_a_docs_code_span_is_found(leerie, tmp_path):
    """A README writes a command in a code span inside a sentence; the
    whole invocation is found there, one cut short before an option is
    not."""
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "README.md").write_text(
        "Run the suite with `./run-tests -n 4 --timeout=600`.\n")
    entry = {"command": "./run-tests -n 4 --timeout=600", "evidence": "x",
             "source_file": "README.md",
             "source": "./run-tests -n 4 --timeout=600",
             "omitted_options": [], "install": []}
    assert leerie._blt_source_issues({"test": entry}, repo, [],
                                     _bins(tmp_path)) == []
    entry["source"] = "./run-tests"
    issues = leerie._blt_source_issues({"test": entry}, repo, [],
                                       _bins(tmp_path))
    assert [i.split(":", 1)[0] for i in issues] == ["SOURCE_NOT_FOUND"]


def test_an_install_step_the_file_does_not_run_is_named(leerie, tmp_path):
    repo = _ci_repo(tmp_path)
    (repo / ".github" / "workflows" / "test.yml").write_text(
        _CI + "      - run: sudo pip install pytest-cov pytest-timeout\n")
    entry = dict(_KEPT, install=[["pip", "install", "pytest-xdist"],
                                 ["sudo", "pip", "install", "pytest-cov",
                                  "pytest-timeout"]])
    issues = leerie._blt_source_issues({"test": entry}, repo, [],
                                       _bins(tmp_path))
    assert [i.split(":", 1)[0] for i in issues] == [
        "INSTALL_NOT_FOUND", "INSTALL_INVALID"], issues


def test_discovery_keeps_cis_options_and_installs_what_they_need(
        leerie, tmp_path, monkeypatch, blt_reset):
    """Real path through discovery and the scoped command every test
    measurement is rendered from: the worker's first answer drops CI's
    `-n 4 --timeout=600` (as observed); it is asked again, and the run's
    canonical command, its scoped template, the command rendered over named
    test files and the install steps all carry CI's form."""
    repo = _ci_repo(tmp_path)
    monkeypatch.setenv("MISE_DATA_DIR", str(tmp_path / "md"))
    monkeypatch.setenv("PATH", _bins(tmp_path))
    st = _state(leerie, tmp_path, repo)
    st.repo_root = repo
    answers = [{"build": _axis(), "lint": _axis(), "test": _DROPPED},
               {"build": _axis(), "lint": _axis(), "test": _KEPT}]
    prompts: list[str] = []

    async def _fake(**kw):
        prompts.append(kw["user_prompt"])
        return answers[min(len(prompts), len(answers)) - 1]

    monkeypatch.setattr(leerie, "claude_p", _fake)
    install = asyncio.run(leerie._discover_blt(
        st, dict(leerie.DEFAULT_CAPS), {}, {}, repo,
        [{"kind": "install", "command": ["pip", "install", "-r",
                                         "requirements.txt"],
          "working_dir": "."}]))
    assert len(prompts) == 2
    assert "DROPPED_OPTION" in prompts[1]
    assert st.data["provision"]["blt"]["test"] == (
        "python3 -m pytest tests/ -n 4 --timeout=600 -ra")
    assert leerie.resolve_blt_scoped(repo)["test"] == (
        "python3 -m pytest -n 4 --timeout=600 -ra {test_files}")
    assert leerie._acceptance_cmd(st, ["tests/test_a.py"], str(repo)) == (
        "python3 -m pytest -n 4 --timeout=600 -ra tests/test_a.py")
    # As CI runs it, made to run on the image (`_normalize_pip_installs`).
    assert [[w for w in s["command"] if w != "--break-system-packages"]
            for s in install] == [_CI_INSTALL]
    assert "--break-system-packages" in install[0]["command"]
    assert st.data["provision"]["blt_install"] == install


def test_a_command_still_dropping_options_is_kept_not_emptied(
        leerie, tmp_path, monkeypatch, blt_reset, capsys):
    """After the re-asks a runnable command missing an option still
    measures, so it is kept and the gap is logged; an empty test axis would
    measure nothing."""
    repo = _ci_repo(tmp_path)
    monkeypatch.setenv("MISE_DATA_DIR", str(tmp_path / "md"))
    monkeypatch.setenv("PATH", _bins(tmp_path))
    st = _state(leerie, tmp_path, repo)
    calls: list[int] = []

    async def _fake(**kw):
        calls.append(1)
        return {"build": _axis(), "lint": _axis(), "test": _DROPPED}

    monkeypatch.setattr(leerie, "claude_p", _fake)
    install = asyncio.run(leerie._discover_blt(
        st, dict(leerie.DEFAULT_CAPS), {}, {}, repo, []))
    assert len(calls) >= 2
    assert st.data["provision"]["blt"]["test"] == (
        "python3 -m pytest tests/ -ra")
    assert install == []
    out = capsys.readouterr()
    assert "kept as read — DROPPED_OPTION" in out.out + out.err


def test_phase_provision_appends_the_steps_to_the_recipe(leerie, tmp_path,
                                                        monkeypatch):
    """`phase_provision` records the recipe with discovery's install steps
    after its own, so every tree installs them."""
    import contextlib
    repo = _ci_repo(tmp_path)
    (repo / "requirements.txt").write_text("")
    st = _state(leerie, tmp_path, repo)
    st.data["prescribed_procedure"] = {}
    step = {"kind": "install",
            "command": ["pip", "install", "pytest-xdist",
                        "--break-system-packages"],
            "working_dir": "."}

    async def _none(*a, **k):
        return None

    async def _blt(*a, **k):
        return [step]

    @contextlib.asynccontextmanager
    async def _checkout(*a, **k):
        yield repo

    monkeypatch.setattr(leerie, "_discover_tools", _none)
    monkeypatch.setattr(leerie, "_judge_checkout", _checkout)
    monkeypatch.setattr(leerie, "_provision_hook_and_toolchain", _none)
    monkeypatch.setattr(
        leerie, "_detect_recipe_from_lockfiles",
        lambda _r: [{"kind": "install",
                     "command": ["pip", "install", "-r", "requirements.txt"],
                     "working_dir": ".", "timeout_s": 600}])
    monkeypatch.setattr(leerie, "_discover_blt", _blt)
    asyncio.run(leerie.phase_provision(repo, st, dict(leerie.DEFAULT_CAPS),
                                       {}, {}))
    got = [e["command"] for e in st.data["provision"]["recipe"]]
    assert len(got) == 2
    assert [w for w in got[0] if w != "--break-system-packages"] == [
        "pip", "install", "-r", "requirements.txt"]
    assert got[1] == step["command"]
