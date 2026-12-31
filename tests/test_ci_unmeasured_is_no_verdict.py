"""A merge check's run that gives no measurement is no verdict (DESIGN §9
*A merge check's run that gives no measurement is no verdict*, #815).

On a real run the strict form `biome check src --error-on-warnings` exited
127 (bare `biome` not on PATH) on the base and on the final tree; both logs
parsed to no diagnostics, the per-diagnostic ratchet compared nothing with
nothing, and the run ended `done` with the lint check recorded as held.

Driven on the real path with `tests/test_ci_parity.py`'s fixture: real git,
real child processes, only the worker (`claude_p`), the broker
(`_cgroup_create`) and the host-pressure gate stubbed.
"""
from __future__ import annotations

import os

import pytest

from tests.conftest import _run
from tests.test_ci_parity import (  # noqa: F401
    PY, _baseline, _check, _commit, _final, _git, env)


def _trace(env, line: str) -> None:
    """Make `line` a command the workflow runs, so a strict form built from
    its words passes provenance (`_ci_strict_problems`)."""
    wf = env["staging"] / ".github" / "workflows" / "ci.yml"
    wf.write_text(wf.read_text() + f"      - run: {line}\n")


def test_a_strict_form_that_cannot_start_at_the_baseline_drops_alone(
        leerie, env):
    _trace(env, "no-such-linter-815 src --strict")
    _git(env["staging"], "commit", "-qam", "trace")
    env["checks"][:] = [_check(
        "lint", [PY, "lint.py", "src"],
        strict=["no-such-linter-815", "src", "--strict"])]
    rec = _baseline(env)["lint"]
    # The strict form really ran, and really could not start.
    assert rec["base"]["strict_rc"] == 127
    # Never a ratchet with an empty side: dropped alone, typed, and the
    # plain check (green here) still gates.
    assert "ratchet" not in rec
    assert rec["base"]["strict_unmeasured"] == (
        "exit 127: the command could not be found or run")
    assert "diagnostics" not in rec["base"]
    assert rec["gate"] == "plain"
    assert rec["selected"] is True
    # The final pass runs the plain gate only: no ratchet read at all.
    _commit(env, {"src/a.txt": "fine\nWARN fresh\n"})
    assert _final(env) == []
    res = env["st"].data["ci_parity"]["final"]["results"]["lint"]
    assert res == {"rc": 0, "dirty": False,
                   "duration_sec": res["duration_sec"]}
    assert env["st"].data["ci_parity"]["final"]["unmeasured"] == []


def _ratchet_on_a_script_the_run_deletes(env) -> dict:
    """A strict form `./lint.sh src --strict` red at the base with a real
    diagnostic (src/old.txt's WARN): a diagnostic ratchet. Then the run
    deletes the script and adds a new warning in a file it changed."""
    (env["staging"] / "lint.sh").write_text(
        '#!/bin/sh\nexec python3 lint.py "$@"\n')
    os.chmod(env["staging"] / "lint.sh", 0o755)
    _trace(env, "./lint.sh src --strict")
    _git(env["staging"], "add", "-A")
    _git(env["staging"], "commit", "-qm", "strict lint script")
    env["checks"][:] = [_check("lint", [PY, "lint.py", "src"],
                               strict=["./lint.sh", "src", "--strict"])]
    rec = _baseline(env)["lint"]
    assert rec["ratchet"] == "diagnostic"
    assert rec["base"]["diagnostics"] == {
        "src/old.txt\tlint/style WARN legacy": 1}
    _git(env["staging"], "rm", "-q", "lint.sh")
    _commit(env, {"src/a.txt": "fine\nWARN fresh\n"})
    return rec


def test_a_ratchet_that_reads_nothing_on_the_final_tree_is_no_verdict(
        leerie, env):
    _ratchet_on_a_script_the_run_deletes(env)
    st = env["st"]
    unmet = _final(env)
    fin = st.data["ci_parity"]["final"]
    res = fin["results"]["lint"]
    assert res["strict_rc"] == 127
    # Never read as "no new diagnostics": no verdict, listed unmeasured.
    assert "new_diagnostics" not in res
    assert res["strict_unmeasured"] == (
        "exit 127: the command could not be found or run")
    assert fin["unmeasured"] == [{
        "id": "lint",
        "why": "exit 127: the command could not be found or run"}]
    assert unmet == []
    gaps = [e for e in st.data.get("needs_human_verification") or []
            if e.get("source") == leerie.CI_UNMEASURED_GAP_SOURCE]
    assert len(gaps) == 1
    assert gaps[0]["detail"] == (
        "CI parity: run these merge checks on the PR branch by hand — they "
        "gave no verdict on the final tree: lint (exit 127: the command "
        "could not be found or run)")
    # The PR lists it with the checks the run could not settle.
    groups = leerie._pr_not_verified(st.data, lambda _sid: True)
    assert ("- [ ] " + gaps[0]["detail"]) in groups[
        "Regression checks the run could not settle"]


def test_done_does_not_rest_on_a_ratchet_that_read_nothing(leerie, env,
                                                          monkeypatch):
    _ratchet_on_a_script_the_run_deletes(env)
    st = env["st"]
    _final(env)
    sha = st.data["ci_parity"]["final"]["sha"]
    # The final pass's commit is the tree that ships.
    monkeypatch.setattr(leerie, "_shipping_tree",
                        lambda s: leerie._commit_tree(s, sha))
    reasons = leerie._unmeasured_on_shipping_tree(st)
    assert ("1 of the repository's own merge check(s) gave no verdict on "
            "the tree that ships: lint (exit 127: the command could not be "
            "found or run)") in reasons
    assert leerie._decide_outcome(st, any_commits=True) == "unconverged"


def test_a_measured_ratchet_still_catches_the_new_diagnostic(leerie, env):
    """The converse: the same ratchet with its script kept reads the new
    warning (the measurement the deleted script hid)."""
    _ratchet_on_a_script_the_run_deletes(env)
    _git(env["staging"], "checkout", "-q", "HEAD~1", "--", "lint.sh")
    _git(env["staging"], "commit", "-qm", "keep the script")
    unmet = _final(env)
    assert [(u["id"], u["why"], u["diagnostics"]) for u in unmet] == [
        ("lint", "new_diagnostics", ["src/a.txt\tlint/style WARN fresh"])]
    fin = env["st"].data["ci_parity"]["final"]
    assert fin["unmeasured"] == []
    assert not [e for e in env["st"].data.get("needs_human_verification")
                or [] if e.get("source") == "ci_unmeasured"]


def test_a_round_with_an_unmeasured_side_breaks_nothing_and_says_so(
        leerie, env):
    rec = _ratchet_on_a_script_the_run_deletes(env)
    st = env["st"]
    pre = st.data["ci_parity"]["base_sha"]
    post = _git(env["staging"], "rev-parse", "HEAD").strip()
    assert rec["ratchet"] == "diagnostic"
    out = _run(leerie._ci_round_regressions(
        st, env["caps"], env["staging"], pre, post, label="r1g1"))
    assert out["ratchets_unmeasured"] == ["lint"]
    assert out["broke"] == []
    # The record is the tree's (`_ci_tree`).
    tree = _git(env["staging"], "rev-parse", f"{post}^{{tree}}").strip()
    kept = st.data["ci_parity"]["measured"][tree]["results"]["lint"]
    assert kept["strict_unmeasured"] == (
        "exit 127: the command could not be found or run")
    assert "diagnostics" not in kept


@pytest.mark.parametrize("run,why", [
    ({"rc": 0}, None),
    ({"rc": 1}, None),
    ({"rc": 2, "killed": False}, None),
    ({"rc": 127}, "exit 127: the command could not be found or run"),
    ({"rc": 126}, "exit 126: the command could not be found or run"),
    ({"rc": None}, "no exit code"),
    ({"rc": 1, "timed_out": True}, "timed out"),
    ({"rc": None, "skipped": "db_reset"}, "db_reset"),
    ({"rc": None, "error": "OSError: boom"}, "OSError: boom"),
    ({"rc": 137, "killed": True},
     "exit 137: killed by the container's limits"),
])
def test_what_gives_no_measurement(leerie, run, why):
    assert leerie._ci_run_unmeasured(run) == why
