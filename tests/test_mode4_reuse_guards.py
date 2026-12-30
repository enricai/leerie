"""Measurement reuse and test selection guards fail a test when they break
(#1197; failure mode 4, needless tests).

Each section pins one guard whose deliberate break left every executing
test green (or that no test executed in-process). Every test calls the real
function and asserts values; the mutation each one kills is named in its
docstring or its parameter's comment. Synthetic templates and paths only: no per-language table here
beyond what leerie's own tables (`_RUNNER_DIRECT_SELECTORS`) say.
"""
from __future__ import annotations

import asyncio
import os
import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "orchestrator"))
import leerie as _leerie  # noqa: E402

from tests.conftest import (  # noqa: E402
    _run, init_git_repo, run_git_cwd_first_stdout)
from tests.test_ci_parity import (  # noqa: E402,F401
    PY, _baseline, _check, _git, env)
from tests.test_per_repo_measurement import (  # noqa: E402,F401
    _fresh_install_memos, two_repos)


# === `_ci_round_regressions`: a round that moved nothing runs no check =====

@pytest.mark.parametrize("moved", [False, True])
def test_a_round_that_moved_nothing_runs_no_merge_check(
        leerie, env, monkeypatch, moved):  # noqa: F811
    """DESIGN §8 *A kept repair keeps the repository's merge checks green*:
    a round whose commit is its start changed nothing to break. Killed by
    dropping `or pre_sha == post_sha`. The converse (a round that moved)
    measures once, so the guard is not passing by measuring nothing."""
    env["checks"][:] = [_check("lint", [PY, "lint.py", "src"])]
    _baseline(env)
    st = env["st"]
    pre = st.data["ci_parity"]["base_sha"]
    if moved:
        (env["staging"] / "src" / "b.txt").write_text("fine\n")
        _git(env["staging"], "add", "-A")
        _git(env["staging"], "commit", "-qm", "round")
    post = _git(env["staging"], "rev-parse", "HEAD").strip()
    assert (pre != post) is moved
    # The round's start, its reading kept as a run's final CI-parity pass
    # keeps it before any round (a start no record holds is measured: DESIGN
    # §8 *A kept repair never narrows what a merge check examines*).
    rec, = st.data["ci_parity"]["checks"]
    leerie._ci_remember(st, _git(env["staging"], "rev-parse",
                                 f"{pre}^{{tree}}").strip(),
                        {leerie._ci_result_id(rec): {
                            "rc": 0, "passed": True, "dirty": False,
                            "timed_out": False, "duration_sec": 1.0}},
                        "the final pass")
    ran: list[str] = []
    real = leerie._ci_measure

    async def measure(*a, **k):
        ran.append(k.get("label"))
        return await real(*a, **k)

    monkeypatch.setattr(leerie, "_ci_measure", measure)
    out = _run(leerie._ci_round_regressions(
        st, env["caps"], env["staging"], pre, post, label="r1g1"))
    if moved:
        assert (out["checks"], out["broke"], ran) == (
            ["lint"], [], ["r1g1-post"])
    else:
        assert (out, ran) == ({}, [])
        assert post not in (st.data["ci_parity"].get("measured") or {})


# === `_install_provider_tips` / `_record_view_install`: a kept tree's key ===
# === carries the provider tips its install was made at                    ===

A, B = "1" * 40, "2" * 40


@pytest.mark.parametrize("made_at,now,want", [
    (A, A, "moved"),             # nothing moved: the install is kept
    (A, B, "inputs_changed"),    # the provider moved after the install
    (None, B, "moved"),          # no install-time record: tips read now
])
def test_a_kept_trees_install_key_carries_its_provider_tips(
        leerie, two_repos, tmp_path, monkeypatch,  # noqa: F811
        made_at, now, want):
    """DESIGN §8 *A view moves to the next tip when the install's inputs are
    unchanged*: in a run of several repositories a consumer's install read
    its providers' run branches, so their tips are inputs. The record is
    made with the tips the install was made at (`_DEPS_PROVIDER_TIPS`),
    read now only without one. Kills: `_install_provider_tips` → `return
    {}` (row 3), its `if made_at is not None` → `if False` (row 2), and
    `_record_view_install` dropping its `_KEYED_INPUTS` entry (every row).
    Real git and the real `_install_keys`; the tips' source, the move and
    the remake are stubbed."""
    run = tmp_path / "run"
    reg = tmp_path / "reg"
    init_git_repo(reg)
    tip = run_git_cwd_first_stdout(reg, "rev-parse", "HEAD")
    wt = leerie._run_worktrees(run, "beta") / "r1-measure-1"
    wt.mkdir(parents=True)
    st = types.SimpleNamespace(data={}, run_dir=run, run_id="r1",
                               save=lambda: None)
    _fresh_install_memos(leerie, monkeypatch)
    for memo in ("_KEPT_TREES", "_KEPT_INSTALLS", "_KEYED_INPUTS",
                 "_TREE_INSTALL_KEYS", "_KEPT_REBUILT"):
        monkeypatch.setattr(leerie, memo, {})
    key = os.path.realpath(wt)
    leerie._KEPT_TREES[key] = (reg, tip)
    leerie._INSTALL_OUTPUTS[key] = ((), b"")
    if made_at is not None:
        leerie._DEPS_PROVIDER_TIPS[key] = {"alpha": made_at}
    monkeypatch.setattr(leerie, "_tips_for_tree",
                        lambda _s, _t: {"alpha": now})
    reads = (frozenset(), frozenset())
    with leerie._bound_repo("beta"):
        asyncio.run(leerie._record_view_install(st, key, reads))
    recorded = {"alpha": made_at if made_at is not None else now}
    made = leerie._KEPT_INSTALLS[key]
    assert made[0] == leerie._install_keys(reg, tip, [], reads, recorded)[0]
    assert leerie._KEYED_INPUTS.get(made[0]) == ([], reads, recorded)

    moved: list[str] = []
    added: list[str] = []
    monkeypatch.setattr(leerie, "_move_view",
                        lambda *a: moved.append(a[2]))

    async def no_teardown(*_a):
        return None

    async def add(_st, path, sha, repo=None):
        added.append(sha)
        return types.SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr(leerie, "_kept_teardown", no_teardown)
    monkeypatch.setattr(leerie, "_worktree_add_detached_async", add)
    with leerie._bound_repo("beta"):
        got = asyncio.run(leerie._reuse_or_rebuild_kept_tree(
            st, reg, wt, tip))
    if want == "moved":
        assert (got, moved, added) == (None, [tip], [])
    else:
        assert (got.returncode, moved, added) == (0, [], [tip])
        assert leerie._KEPT_REBUILT[key] == want


# === `_derive_test_files_scoped`: the direct form, or nothing ==============

def _declared(runner: str, selector: str) -> str:
    """A declared impact-analysis template for `runner`: wrapped, with an
    environment and options, as an operator writes one."""
    return f"FOO=1 npx {runner} {selector} --ci {{files}} --passWithNoTests"


@pytest.mark.parametrize("runner", sorted(
    _leerie._RUNNER_DIRECT_SELECTORS))
def test_every_runners_declared_template_derives_its_direct_form(
        leerie, runner):
    """Only the selector and `{files}` change (DESIGN §9 *Operands that are
    already test files take the runner's direct form*)."""
    affected, direct = leerie._RUNNER_DIRECT_SELECTORS[runner]
    assert leerie._derive_test_files_scoped(_declared(runner, affected)) == (
        f"FOO=1 npx {runner} {direct} --ci {{test_files}} --passWithNoTests")


@pytest.mark.parametrize("template", [
    # Two runners named: which one runs is not leerie's to guess. Kills
    # `if len(found) != 1` → `== 0` (derives from the first).
    "npx vitest related --run {files} --config tools/jest",
    # The selector's raw hit sits inside another quoted word, so the
    # derived text scans to other tokens. Kills the rescan's
    # `rescanned[0] != want` dropped.
    "npx vitest 'related' --run {files} --reporter \"x related y\"",
    # The selector named twice, once quoted. `after.count(affected) != 1`
    # and the rescan each refuse it alone, so disabling either one leaves
    # it refused: red only with both disabled.
    "npx vitest related --run {files} 'related'",
])
def test_a_template_not_read_as_one_runner_derives_nothing(leerie, template):
    assert leerie._derive_test_files_scoped(template) is None


# === `_measurement_budget`: never above the ceiling ========================

@pytest.mark.parametrize("records,files,floor,want", [
    ([{"sec": 1000}], None, 60, 600),            # finished, headroom over
    ([{"sec": 100, "files": 1}], 10, 60, 600),   # scaled over the ceiling
    ([], None, 900, 600),                        # a floor over the ceiling
    ([{"sec": 100}], None, 60, 150),             # under it: headroom only
])
def test_a_budget_never_exceeds_the_ceiling(leerie, records, files, floor,
                                            want):
    """DESIGN §9 *A measurement's budget is its own command's recorded
    time*. Kills dropping the final `min(budget, ceiling)`."""
    assert leerie._measurement_budget(records, files, floor, 600) == want


# === `_whole_axis_breadth`, in-process =====================================
# Its callers run in the hook process, which coverage never sees.

MAX = _leerie.WHOLE_AXIS_SELECTION_MAX


def _tree(n_tests: int) -> list[str]:
    return ([f"t/a{i}.test.ts" for i in range(n_tests)]
            + [f"s/b{i}.ts" for i in range(MAX + 10)])


@pytest.mark.parametrize("sel,fed,axis,n,want", [
    ({"t/a1.test.ts"}, True, "test", MAX + 1, True),   # fed by xargs
    ({"$_"}, False, "test", MAX + 1, True),            # built by the shell
    ({"t"}, False, "test", MAX, False),                # at the bound
    ({"t"}, False, "test", MAX + 1, True),             # over it
    ({"s"}, False, "test", MAX + 1, False),            # no test file reached
    ({"s"}, False, "lint", MAX + 1, True),             # every file counts
    ({"t/*.test.ts"}, False, "test", MAX + 1, True),   # a glob
    ({"-k"}, False, "test", MAX + 1, False),           # names no path
    ({"<abs>/t"}, False, "test", MAX + 1, True),       # absolute, under cwd
    ({"."}, False, "test", MAX + 1, True),             # the root
])
def test_whole_axis_breadth(leerie, tmp_path, sel, fed, axis, n, want):
    """DESIGN §9 *A conformer cannot re-run a whole axis, and code enforces
    it*. Kills: `fed or` dropped, the expansion check emptied, `>` → `>=`,
    the test-axis filter dropped, the absolute → relative step dropped, the
    glob match dropped, `p == "."` dropped."""
    for f in _tree(n):
        (tmp_path / f).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / f).write_text("x")
    sel = {w.replace("<abs>", str(tmp_path)) for w in sel}
    assert leerie._whole_axis_breadth(
        sel, fed=fed, cwd=tmp_path, axis=axis, globs=[],
        files=lambda: _tree(n)) is want


@pytest.mark.parametrize("sel,fed,want", [
    ({"t"}, False, False),
    ({"t/*.test.ts"}, False, False),
    ({"t"}, True, True),
])
def test_whole_axis_breadth_with_no_cwd(leerie, sel, fed, want):
    """With no directory no path is reached; only a shell-built selection
    is the axis. Kills the `cwd is None` return dropped."""
    assert leerie._whole_axis_breadth(
        sel, fed=fed, cwd=None, axis="test", globs=[],
        files=lambda: _tree(MAX + 1)) is want


def test_whole_axis_breadth_lists_a_real_tree(leerie, tmp_path):
    """With no `files`, git lists the tree (tracked and untracked)."""
    init_git_repo(tmp_path)
    for f in _tree(MAX + 1):
        (tmp_path / f).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / f).write_text("x")
    assert leerie._whole_axis_breadth({"t"}, fed=False, cwd=tmp_path,
                                      axis="test", globs=[]) is True
    assert leerie._whole_axis_breadth({"t/a1.test.ts"}, fed=False,
                                      cwd=tmp_path, axis="test",
                                      globs=[]) is False


# === `_render_scoped` / `_acceptance_cmd`: package, target, test-file and ===
# === derived forms                                                         ===

@pytest.mark.parametrize("template,files,want", [
    ("go test {test_packages}", ["src/a.go", "docs/x.md"], None),
    ("go test {test_packages}", ["pkg/a_test.go", "tests/test_x.py"],
     "go test ./pkg"),
    ("go test {test_packages}", ["a_test.go"], "go test ."),
    ("cargo test {test_targets}", ["src/lib.rs"], None),
    ("cargo test {test_targets}", ["tests/it.rs", "src/lib.rs"],
     "cargo test --test it"),
])
def test_render_scoped_package_and_target_forms(leerie, template, files,
                                                want):
    """Kills: `if not pkgs: return None` dropped, the `_test.go` filter
    dropped, `if not targets: return None` dropped."""
    assert leerie._render_scoped(template, files, "b") == want


GO_TEST = ("package pkg\n\nfunc TestA(t *testing.T) {}\n"
           "func TestB(t *testing.T) {}\nfunc helper() {}\n")


@pytest.mark.parametrize("key,template,files,want", [
    ("test_files_scoped", "go test {test_packages}", ["pkg/a_test.go"],
     "go test ./pkg -run '^(TestA|TestB)$'"),
    ("test_files_scoped", "go test {test_packages}", ["pkg/a.go"], None),
    ("test_files_scoped", "cargo test {test_targets}", ["tests/it.rs"],
     "cargo test --test it"),
    ("test_files_scoped", "cargo test {test_targets}",
     ["tests/it.rs", "src/lib.rs"], None),
    ("test_files_scoped", "runx {test_files}", ["tests/test_a.py"],
     "runx tests/test_a.py"),
    ("test_files_scoped", "runx {test_files}",
     ["tests/test_a.py", "src/a.py"], None),
    ("test_files_scoped", "runx {test_files} {nope}", ["tests/test_a.py"],
     None),
    ("test_scoped", "FOO=1 npx vitest related --run {files}",
     ["src/a.test.ts"], "FOO=1 npx vitest run --run src/a.test.ts"),
    ("test_scoped", "npx jest --findRelatedTests {files}",
     ["src/a.test.ts"], "npx jest --runTestsByPath src/a.test.ts"),
])
def test_acceptance_cmd_over_named_test_files(leerie, tmp_path, key,
                                              template, files, want):
    """The held-out sets' command over named test files (DESIGN §9
    *Operands that are already test files take the runner's direct form*),
    from a `.leerie/config.toml` declaration. Kills: the non-test-file
    refusal, the non-integration-file refusal, the `-run` selection, the
    unknown-placeholder refusal, a declared `test_files_scoped` ignored,
    and a declared `test_scoped` used without its derived direct form."""
    (tmp_path / ".leerie").mkdir()
    (tmp_path / ".leerie" / "config.toml").write_text(
        f"{key} = '{template}'\n")
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "a_test.go").write_text(GO_TEST)
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.test.ts").write_text("x\n")
    st = types.SimpleNamespace(repo_root=tmp_path, data={})
    assert leerie._acceptance_cmd(st, files, str(tmp_path)) == want


def test_acceptance_cmd_refuses_a_package_with_no_test_function(
        leerie, tmp_path):
    """A `{test_packages}` run selects the files' own test functions; with
    none it would run the package's other tests. Kills `if not names:
    return None` dropped."""
    (tmp_path / ".leerie").mkdir()
    (tmp_path / ".leerie" / "config.toml").write_text(
        "test_files_scoped = 'go test {test_packages}'\n")
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "a_test.go").write_text(
        "package pkg\n\nfunc helper() {}\n")
    st = types.SimpleNamespace(repo_root=tmp_path, data={})
    assert leerie._acceptance_cmd(st, ["pkg/a_test.go"], str(tmp_path)) \
        is None


# === `_process_constraints`: the test-selection limit in every repository ==

def test_a_limit_forbids_every_repositorys_test_command(
        leerie, two_repos, tmp_path):  # noqa: F811
    """DESIGN §9 *A limit the task puts on which tests run binds leerie's
    own runs*: in a run of several repositories each one's canonical test
    command is forbidden whole, and one the task prescribes is exempt.
    Kills: the loop reading only the first repository, and the prescribed
    exemption dropped."""
    quote = "run only the touched test files"
    roots = {}
    for alias in ("alpha", "beta"):
        r = tmp_path / alias
        (r / ".leerie").mkdir(parents=True)
        (r / ".leerie" / "config.toml").write_text(
            f'test = "make check-{alias}"\n')
        roots[alias] = r
    res = {"process_constraints": {
        "forbidden_commands": [],
        "test_selection_limit": {"limit": "touched_only",
                                 "evidence_quote": quote}}}
    pc = leerie._process_constraints(res, {}, sources=[quote],
                                     repo_root=roots)
    assert [(e["command"], e["scope"], e.get("from_limit"))
            for e in pc["entries"]] == [
        ("make check-alpha", "whole_suite", True),
        ("make check-beta", "whole_suite", True)]
    pc = leerie._process_constraints(
        res, {"is_prescribed": True, "commands": ["make check-beta"]},
        sources=[quote], repo_root=roots)
    assert [e["command"] for e in pc["entries"]] == ["make check-alpha"]
    assert pc["dropped"] == [{"command": "make check-beta",
                              "reason": "prescribed",
                              "evidence_quote": quote}]
