"""The CI-parity baseline is of the run's recorded cut, on a fresh run and on
every resume alike (DESIGN §9 *The base's merge checks run beside the waves*,
issue #995).

The evidence run: a rate-limit stop cut the baseline short after wave 1 was
integrated; the resume took the base commit from staging's moved head and
re-measured every check on a tree carrying wave 1, recorded as "the base",
and threw away ~55 minutes already measured on the real base. A check the
run's wave broke would have been red "at the baseline": no gate, a false
done.

Driven through the real `_capture_ci_parity_baseline` and
`_run_ci_parity_baseline` against a real git repository with real child
processes (`tests/test_ci_parity.py`'s harness: only the `ci_checks` worker,
the broker and the host-pressure gate are stubbed).
"""
from __future__ import annotations

import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from test_ci_parity import (PY, WORKFLOW, _baseline, _check,  # noqa: E402
                            _commit, _git, env)  # noqa: F401
from tests.conftest import _run  # noqa: E402
from tests.model_time import HANG_SEC


def _record_cut(env) -> str:
    """What `phase_execute` records at the run-branch cut, before the
    baseline starts."""
    cut = _git(env["staging"], "rev-parse", "HEAD").strip()
    env["st"].repo_set("base_sha", cut)
    env["st"].save()
    return cut


def test_a_resume_after_a_wave_measures_the_recorded_cut(env):
    """A wave integrated a change that breaks the build before the baseline
    (re)started: the build is still measured on the cut, green there, so it
    gates — the wave's breakage is the run's, not the base's."""
    st = env["st"]
    env["checks"][:] = [_check("build", [PY, "build.py"], kind="build")]
    cut = _record_cut(env)
    _commit(env, {"BROKEN": "x\n"})  # wave 1, integrated before the resume
    moved = _git(env["staging"], "rev-parse", "HEAD").strip()
    assert moved != cut

    recs = _baseline(env)

    assert st.data["ci_parity"]["base_sha"] == cut
    assert (recs["build"]["gate"], recs["build"]["base"]["rc"]) == ("plain", 0)
    assert "reason" not in recs["build"]


def test_selection_reads_the_cut_not_a_waves_workflow(env):
    """A wave rewrote the workflow, dropping the lint step: selection's
    provenance reads the cut's workflow, where the step is, so the check is
    selected and measured, never deselected by the run's own edit."""
    env["checks"][:] = [_check("lint", [PY, "lint.py", "src"])]
    _record_cut(env)
    edited = (WORKFLOW.replace("      - run: python3 lint.py src --strict\n", "")
              .replace("      - run: python3 lint.py src\n", ""))
    assert "lint.py" not in edited
    _commit(env, {".github/workflows/ci.yml": edited})

    recs = _baseline(env)

    assert recs["lint"]["selected"] is True
    assert recs["lint"].get("reason") is None
    assert (recs["lint"]["gate"], recs["lint"]["base"]["rc"]) == ("plain", 0)


def test_a_baseline_a_stop_cut_short_keeps_what_it_finished(env, monkeypatch):
    """A stop cancels the baseline while its second check runs; the first
    finished at the cut. A wave is integrated, then the resume runs only the
    unfinished check, at the cut, and keeps the finished one's record."""
    leerie, st = env["leerie"], env["st"]
    env["checks"][:] = [_check("build", [PY, "build.py"], kind="build"),
                        _check("lint", [PY, "lint.py", "src"])]
    cut = _record_cut(env)
    real_run = leerie._ci_run
    labels: list[str] = []
    gate: dict = {}

    async def stopped_at_lint(*a, **k):
        labels.append(k["label"])
        if k["label"] == "base-lint":
            gate["started"].set()
            await asyncio.wait_for(asyncio.Event().wait(), HANG_SEC)
        return await real_run(*a, **k)
    monkeypatch.setattr(leerie, "_ci_run", stopped_at_lint)

    async def first():
        gate["started"] = asyncio.Event()
        await leerie._capture_ci_parity_baseline(
            env["run_dir"], st, env["caps"], {"ci_checks": "sonnet"},
            {"ci_checks": "medium"})
        await gate["started"].wait()
        await leerie._cancel_ci_parity_baseline(st)
    _run(first())

    assert labels == ["base-build", "base-lint"]
    found = st.data["ci_parity"]
    assert "baseline_done" not in found
    prog = found["baseline_progress"]
    assert prog["base_sha"] == cut
    assert sorted(prog["checks"]) == ["build"]
    assert prog["checks"]["build"]["base"]["rc"] == 0
    assert isinstance(prog["prepare_sec"], float)
    # A value no prepare here measures, so the finished record can only
    # carry it by reading the kept one.
    prog["prepare_sec"] = first_prepare = 1234.5

    _commit(env, {"BROKEN": "x\n"})  # wave 1, integrated before the resume
    labels.clear()

    async def counted(*a, **k):
        labels.append(k["label"])
        return await real_run(*a, **k)
    monkeypatch.setattr(leerie, "_ci_run", counted)
    recs = _baseline(env)

    assert labels == ["base-lint"]
    ci = st.data["ci_parity"]
    assert ci["baseline_done"] is True and ci["base_sha"] == cut
    assert "baseline_progress" not in ci
    # What preparing every selected check took: the first prepare's, never
    # the resume's over the one check left.
    assert ci["prepare_sec"] == first_prepare
    assert (recs["build"]["gate"], recs["build"]["base"]["rc"]) == ("plain", 0)
    assert (recs["lint"]["gate"], recs["lint"]["base"]["rc"]) == ("plain", 0)


def test_a_kept_check_whose_argv_changed_runs_again(env, monkeypatch):
    """Progress is of a check's argv at the cut: a kept record of another
    argv under the same id is not taken."""
    leerie, st = env["leerie"], env["st"]
    env["checks"][:] = [_check("build", [PY, "build.py"], kind="build")]
    cut = _record_cut(env)
    st.data["ci_parity"] = {
        "discovery": {"config_files": [".github/workflows/ci.yml"],
                      "checks": list(env["checks"]), "excluded": []},
        "axis_env": {},
        "baseline_progress": {"base_sha": cut, "checks": {"build": {
            "id": "build", "argv": [PY, "other.py"], "selected": True,
            "gate": "plain", "base": {"rc": 0, "dirty": False}}}}}
    real_run = leerie._ci_run
    labels: list[str] = []

    async def counted(*a, **k):
        labels.append(k["label"])
        return await real_run(*a, **k)
    monkeypatch.setattr(leerie, "_ci_run", counted)

    recs = _baseline(env)

    assert labels == ["base-build"]
    assert recs["build"]["argv"] == [PY, "build.py"]


SUITE = {"check_id": "e2e", "argv": ["npx", "playwright", "test"],
         "runner": "playwright", "template": "npx playwright test {test_files}",
         "env": [], "prerequisites": [], "requires": ["browser"],
         "source": {"file": ".github/workflows/e2e.yml"}}


def test_the_browser_suite_a_stop_kept_is_not_run_again(env, monkeypatch):
    """The browser suite's run at the cut, kept by a baseline a stop cut
    short, is taken whole for the same candidate; another candidate's
    record is not."""
    leerie, st = env["leerie"], env["st"]
    monkeypatch.setattr(leerie, "_browser_suite_candidate",
                        lambda *a, **k: dict(SUITE))
    trees: list[str] = []

    async def no_tree(st_, name, sha, **k):
        trees.append(name)
        return None
    monkeypatch.setattr(leerie, "_ci_worktree", no_tree)
    kept = {**SUITE, "viable": True,
            "base": {"rc": 0, "timed_out": False, "passed": 3, "failed": 0,
                     "skipped": 0, "load_error": 0}}

    ci: dict = {"checks": []}
    _run(leerie._establish_browser_suite(st, env["caps"], ci, "c" * 40,
                                         kept=kept))
    assert trees == []
    assert ci["browser_suite"] == kept

    ci = {"checks": []}
    _run(leerie._establish_browser_suite(
        st, env["caps"], ci, "c" * 40,
        kept={**kept, "argv": ["npx", "playwright", "test", "--x"]}))
    assert trees == ["ci-browser"]
    assert ci["browser_suite"]["base"] == {"why": "no base worktree"}
