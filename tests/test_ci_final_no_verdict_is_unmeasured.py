"""Every gating merge check the final pass gives no verdict on the tree that
ships is in one list, `ci_parity.final.unmeasured`, with why, and the run is
not `done` on it (DESIGN §9 *A merge check's run that gives no measurement
is no verdict*; §6 *`done` rests on measurements that ran*; #1520).

Before, each way a check could end without a verdict had its own field and
the outcome read only some: a final tree that could not be made was
`skipped: "no final worktree"` and the pass returned; a red gate whose B*
reruns gave no verdict was `no_verdict`; a gate whose run was not started
read as failing on both sides and B* typed it `pre_existing`. Each ended
`done` with a merge check the run broke.

Real git repository and real check runs (tests/test_ci_parity.py's `env`),
through the real `_run_ci_parity_final` -> `_unmeasured_on_shipping_tree` ->
`_decide_outcome`. Only the tree creation (`_ci_worktree`) or the check's
launch (`_ci_run`) is refused, the way the host would refuse it."""
from __future__ import annotations

from tests.test_ci_parity import (  # noqa: F401
    PY, _baseline, _check, _commit, _final, _git, env)


def _red_build(env):
    """A build check the run's change makes red."""
    env["checks"][:] = [_check("build", [PY, "build.py"], kind="build")]
    _baseline(env)
    _commit(env, {"build.py": "import sys\nsys.exit(1)\n"})


def _refuse(leerie, monkeypatch, name):
    real = leerie._ci_worktree

    async def _wt(st, which, sha):
        if which == name:
            return None
        return await real(st, which, sha)
    monkeypatch.setattr(leerie, "_ci_worktree", _wt)


def _head(env):
    return _git(env["staging"], "rev-parse", "HEAD").strip()


def _line(ids_whys):
    return (f"{len(ids_whys)} of the repository's own merge check(s) gave no "
            "verdict on the tree that ships: " + ", ".join(
                f"{i} ({w})" for i, w in ids_whys))


def test_no_tree_of_the_final_commit_is_never_done(leerie, env, monkeypatch):
    """#1520: the final tree cannot be made. The red check is listed with
    why, the pass still compares what each check examines against the base,
    and the run is `unconverged` — on main it was `done` with no reason."""
    _red_build(env)
    _refuse(leerie, monkeypatch, "ci-final")
    sha = _head(env)
    assert _final(env) == []
    final = env["st"].data["ci_parity"]["final"]
    why = f"no tree of the final commit {sha[:12]} could be made"
    assert final["unmeasured"] == [{"id": "build", "why": why}]
    assert final["results"] == {"build": {"skipped": why}}
    assert "skipped" not in final and "no_verdict" not in final
    # The narrowing comparison against the base ran on this path too (on
    # main the pass returned first and recorded none).
    assert final["narrowing"] == {"changes": []}
    st = env["st"]
    assert leerie._decide_outcome(st, any_commits=True) == "unconverged"
    assert _line([("build", why)]) in st.data["outcome_reasons"]
    gaps = [e["detail"] for e in st.data.get("needs_human_verification")
            or [] if e.get("source") == leerie.CI_UNMEASURED_GAP_SOURCE]
    assert gaps == ["CI parity: run these merge checks on the PR branch by "
                    f"hand — they gave no verdict on the final tree: build "
                    f"({why})"]


def test_no_tree_reads_what_the_trees_record_holds(leerie, env, monkeypatch):
    """The converse: a check green in the record of the final commit's tree
    (an earlier pass on a commit with the same tree) is read, not listed,
    when no tree of the commit can be made — the run stays `done`."""
    env["checks"][:] = [_check("build", [PY, "build.py"], kind="build")]
    _baseline(env)
    _commit(env, {"src/a.txt": "changed\n"})
    assert _final(env) == []
    _git(env["staging"], "commit", "-q", "--allow-empty", "-m", "same tree")
    _refuse(leerie, monkeypatch, "ci-final")
    assert _final(env) == []
    final = env["st"].data["ci_parity"]["final"]
    assert final["sha"] == _head(env)
    assert final["unmeasured"] == []
    assert final["read"] == {"build": "the final pass"}
    st = env["st"]
    assert leerie._decide_outcome(st, any_commits=True) == "done", \
        st.data.get("outcome_reasons")


def test_a_red_b_star_left_with_no_verdict_is_never_done(leerie, env,
                                                       monkeypatch):
    """No base tree for the confirm: B* settles nothing. The red check is
    listed, never dropped as it was with `no_verdict`."""
    _red_build(env)
    _refuse(leerie, monkeypatch, "ci-confirm-base")
    assert _final(env) == []
    final = env["st"].data["ci_parity"]["final"]
    why = "red on the final tree, and no B* rerun gave a verdict"
    assert final["b_star"]["no_verdict"] == ["build"]
    assert final["unmeasured"] == [{"id": "build", "why": why}]
    st = env["st"]
    assert leerie._decide_outcome(st, any_commits=True) == "unconverged"
    assert _line([("build", why)]) in st.data["outcome_reasons"]


def test_a_run_not_started_is_never_a_failing_run(leerie, env, monkeypatch):
    """A gate whose final run was not started is listed with why; it is
    never sent to B*, whose reruns, not started either, typed it
    `pre_existing` and let the run end `done`."""
    _red_build(env)
    real = leerie._ci_run
    labels: list[str] = []

    async def _run(argv, *, tree, rec, st, caps, label, **kw):
        labels.append(label)
        if label.startswith(("final", "confirm")):
            return {"rc": None, "passed": False, "timed_out": False,
                    "dirty": False, "log": "", "skipped": "unset_variable"}
        return await real(argv, tree=tree, rec=rec, st=st, caps=caps,
                          label=label, **kw)
    monkeypatch.setattr(leerie, "_ci_run", _run)
    assert _final(env) == []
    final = env["st"].data["ci_parity"]["final"]
    assert final["unmeasured"] == [{"id": "build", "why": "unset_variable"}]
    assert final["pre_existing"] == [] and "b_star" not in final
    assert not [x for x in labels if x.startswith("confirm")]
    st = env["st"]
    assert leerie._decide_outcome(st, any_commits=True) == "unconverged"
    assert _line([("build", "unset_variable")]) in st.data["outcome_reasons"]
