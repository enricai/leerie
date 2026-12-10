"""A prerequisite that is a recorded check's step is that step (DESIGN §9
*A prerequisite that is a recorded check's step is that step*; #893).

A run recorded one CI job's build step as a check (`NODE_ENV=production`)
and typed the same build as the prerequisite of the job's next step, a
check that verifies its output. `_ci_prepare` compared a prerequisite only
with other prerequisites and ran it in the dependent's environment: every
CI-parity tree built twice on one commit, the first time without the
step's environment.

Driven through the real baseline (`_capture_ci_parity_baseline`), the real
final pass (`_run_ci_parity_final`) and the real `_ci_prepare` /
`_ci_measure` / `_ci_run` over real git trees and real child processes,
with `tests/test_ci_parity.py`'s stubs only (the worker, the broker, the
host-pressure gate). The build appends the mode it ran in to an untracked
file in its tree, so every assertion reads what really ran there.
"""
from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(__file__))
from test_ci_parity import (PY, _baseline, _check, _commit, _final,  # noqa: E402,F401
                            _git, _run, env)

pytestmark = pytest.mark.real_planning_worktree

WORKFLOW = """\
name: build
on:
  pull_request:
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - name: Build application
        run: python3 mkdist.py
        env:
          MODE: production
      - name: Verify build output
        run: python3 verify.py
  other:
    runs-on: ubuntu-latest
    steps:
      - run: python3 mkdist.py
      - run: python3 verify.py
"""
# Appends the mode it ran in to dist/runs and writes dist/out.txt.
MKDIST = ("import os, pathlib\n"
          "d = pathlib.Path('dist'); d.mkdir(exist_ok=True)\n"
          "m = os.environ.get('MODE', 'none')\n"
          "with open(d / 'runs', 'a') as f: f.write(m + '\\n')\n"
          "(d / 'out.txt').write_text(m)\n")
# Green only on a production build's output.
VERIFY = ("import pathlib, sys\n"
          "p = pathlib.Path('dist/out.txt')\n"
          "sys.exit(0 if p.exists() and p.read_text() == 'production' "
          "else 1)\n")
SRC = ".github/workflows/build.yml"
BUILD_ARGV = [PY, "mkdist.py"]


def _rec(cid: str, argv: list[str], job: str = "build", env=(),
         prereqs: list[dict] | None = None) -> dict:
    c = _check(cid, argv, kind="build", env=env)
    c["source"] = {"file": SRC, "job": job, "step": cid}
    c["prerequisites"] = prereqs or []
    return c


def _pre(argv: list[str] = BUILD_ARGV, cwd: str = ".") -> dict:
    return {"argv": list(argv), "cwd": cwd, "root": "none",
            "rootless_argv": []}


def _pair(verify_job: str = "build") -> list[dict]:
    return [_rec("ci-build", BUILD_ARGV, env=[("MODE", "production")]),
            _rec("ci-verify", [PY, "verify.py"], job=verify_job,
                 prereqs=[_pre()])]


@pytest.fixture
def lab(leerie, env, monkeypatch):
    _commit(env, {SRC: WORKFLOW, "mkdist.py": MKDIST, "verify.py": VERIFY,
                  ".gitignore": ".leerie/\n.flaky_ran\ndist/\n"})
    builds: list[tuple[str, str]] = []
    real = leerie._ci_run

    async def spy(argv, **kw):
        if list(argv) == BUILD_ARGV:
            env_ = {e["name"]: e["value"]
                    for e in (kw["rec"].get("env") or [])}
            builds.append((str(kw.get("label")), env_.get("MODE", "none")))
        return await real(argv, **kw)
    monkeypatch.setattr(leerie, "_ci_run", spy)
    env["builds"] = builds
    return env


def _runs(tree) -> list[str]:
    p = tree / "dist" / "runs"
    return p.read_text().split() if p.exists() else []


def test_the_step_check_is_the_setup_at_the_baseline_and_the_final(
        leerie, lab):
    """The build runs once per tree, in its step's environment, at the
    baseline and at the final pass; the verify check reads it and gates."""
    lab["checks"][:] = _pair()
    recs = _baseline(lab)
    assert recs["ci-build"]["gate"] == "plain"
    assert recs["ci-verify"]["gate"] == "plain", recs["ci-verify"]
    assert lab["builds"] == [("base-ci-build", "production")], lab["builds"]
    lab["builds"].clear()
    _commit(lab, {"note.txt": "change\n"})
    assert _final(lab) == []
    assert lab["builds"] == [("final-ci-build", "production")], lab["builds"]
    final = lab["st"].data["ci_parity"]["final"]
    assert final["results"]["ci-verify"]["rc"] == 0
    # The final pass's tree: the run's measurement-pool tree at the final
    # commit (#1107), its build output from the baseline's use undone.
    [tree] = [e["path"] for e in leerie._measure_pool(lab["st"], False)
              if e["tip"] == final["sha"]]
    assert _runs(tree) == ["production"]


def test_a_step_out_of_the_pass_runs_in_its_own_environment(leerie, lab):
    """A pass over the dependent alone runs the prerequisite once, with the
    environment of the check that is its step, never the dependent's."""
    lab["checks"][:] = _pair()
    _baseline(lab)
    st = lab["st"]
    verify = next(r for r in st.data["ci_parity"]["checks"]
                  if r["id"] == "ci-verify")
    sha = _git(lab["staging"], "rev-parse", "HEAD")
    lease = _run(leerie._ci_worktree(st, "ci-alone", sha))
    assert lease is not None
    wt = lease["path"]
    try:
        lab["builds"].clear()
        _run(leerie._ci_prepare(wt, [verify], st, lab["caps"], "alone"))
        assert lab["builds"] == [("alone-ci-verify-pre0", "production")]
        assert _runs(wt) == ["production"]
    finally:
        leerie._release_measurement_tree(lease)


def test_an_unselected_record_lends_no_environment(leerie, lab):
    """A matching record the run did not select passed no provenance, so
    its env is no step's: the prerequisite runs in the dependent's."""
    lab["checks"][:] = _pair()
    _baseline(lab)
    st = lab["st"]
    checks = st.data["ci_parity"]["checks"]
    build = next(r for r in checks if r["id"] == "ci-build")
    build.update({"selected": False, "reason": "not_merge_gating"})
    verify = next(r for r in checks if r["id"] == "ci-verify")
    sha = _git(lab["staging"], "rev-parse", "HEAD")
    lease = _run(leerie._ci_worktree(st, "ci-unsel", sha))
    assert lease is not None
    wt = lease["path"]
    try:
        lab["builds"].clear()
        _run(leerie._ci_prepare(wt, [verify], st, lab["caps"], "unsel"))
        assert lab["builds"] == [("unsel-ci-verify-pre0", "none")]
        assert _runs(wt) == ["none"]
    finally:
        leerie._release_measurement_tree(lease)


def test_a_step_of_another_job_is_not_this_prerequisite(leerie, lab):
    """The same argv cited by another job is no step of this one: the
    prerequisite runs as its own setup, in the dependent's environment."""
    lab["checks"][:] = _pair(verify_job="other")
    _baseline(lab)
    labels = [lbl for lbl, _m in lab["builds"]]
    assert labels == ["base-ci-verify-pre0", "base-ci-build"], lab["builds"]
    assert lab["builds"][0][1] == "none"


def test_the_baseline_runs_the_step_it_would_have_read(leerie, lab):
    """An axis's kept base result for the step check is not read: the
    baseline runs it, since it is the verify check's setup in the
    baseline's tree."""
    lab["checks"][:] = _pair()
    st = lab["st"]
    _run(leerie._discover_ci_checks(lab["run_dir"], st, lab["caps"],
                                    {"ci_checks": "sonnet"},
                                    {"ci_checks": "medium"}))
    sha = _git(lab["staging"], "rev-parse", "HEAD")
    st.data["ci_parity"]["measured"] = {sha: {"label": "build axis",
                                              "results": {"ci-build": {
        "rc": 0, "passed": True, "dirty": False, "timed_out": False,
        "killed": None, "duration_sec": 1.0, "wall_sec": 1.0,
        "by": "build axis"}}}}
    recs = _baseline(lab)
    assert lab["builds"] == [("base-ci-build", "production")], lab["builds"]
    assert recs["ci-verify"]["gate"] == "plain", recs["ci-verify"]


def test_the_step_match_is_literal(leerie):
    """Same file, job, cwd and argv as run; anything else is no step."""
    build, verify = _pair()
    assert leerie._ci_prereq_step(verify, _pre(), [build], []) is build
    assert leerie._ci_prereq_step(verify, _pre(cwd="./"), [build],
                                  []) is build
    assert leerie._ci_prereq_step(verify, _pre(cwd="sub"), [build],
                                  []) is None
    assert leerie._ci_prereq_step(verify, _pre([PY, "mkdist.py", "-x"]),
                                  [build], []) is None
    other = dict(build, source={"file": SRC, "job": "other", "step": "b"})
    assert leerie._ci_prereq_step(verify, _pre(), [other], []) is None
    assert leerie._ci_prereq_step(verify, _pre(), [], [build]) is build
    nojob = dict(verify, source={"file": SRC, "job": "", "step": ""})
    assert leerie._ci_prereq_step(nojob, _pre(), [build], []) is None
    # Before the baseline, as a plain gate or a coverage ratchet the pass
    # runs its plain argv; a strict gate or a diagnostic ratchet does not.
    assert leerie._ci_plain_measured({})
    assert leerie._ci_plain_measured({"base": {}, "gate": "plain"})
    assert leerie._ci_plain_measured({"base": {}, "ratchet": "coverage"})
    assert not leerie._ci_plain_measured({"base": {}, "gate": "strict"})
    assert not leerie._ci_plain_measured({"base": {},
                                          "ratchet": "diagnostic"})
