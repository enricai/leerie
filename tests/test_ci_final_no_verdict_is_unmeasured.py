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
launch (`_ci_run`) is refused, the way the host would refuse it, or one step
of the pass (`_ci_measure`, `_ci_confirm_red`, `_ci_narrowed`) raises.

`done` also rests on the record itself: with gating checks, no record of the
final pass of the tree that ships — none, one of another commit, one an older
leerie wrote — is no verdict on any of them."""
from __future__ import annotations

import pytest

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


# ---- `done` rests on a record of the final pass of the tree that ships ----
#
# The list above is only as good as the record that holds it. A pass that
# raised was logged "advisory" and left no record (or one of another commit,
# which the outcome skips); a record an older leerie wrote was reused
# unchanged on resume. Each ended `done` with the red build check below.

def _raise_in(leerie, monkeypatch, name):
    async def _boom(*_a, **_k):
        raise RuntimeError("refused")
    monkeypatch.setattr(leerie, name, _boom)


def _raise_in_sync(leerie, monkeypatch, name):
    def _boom(*_a, **_k):
        raise RuntimeError("refused")
    monkeypatch.setattr(leerie, name, _boom)


@pytest.mark.parametrize("helper", ["_ci_measure", "_ci_confirm_red"])
def test_a_pass_that_raises_lists_every_check_it_left(leerie, env,
                                                    monkeypatch, helper):
    """The pass raises before the red check has a verdict: the exception
    still reaches the caller, and the record of the final commit lists the
    check with the exception's type — never its message. On the branch
    before this change: no record, and `done`."""
    _red_build(env)
    _raise_in(leerie, monkeypatch, helper)
    with pytest.raises(RuntimeError):
        _final(env)
    final = env["st"].data["ci_parity"]["final"]
    why = "the final pass raised RuntimeError before it gave a verdict"
    assert final["sha"] == _head(env)
    assert final["unmeasured"] == [{"id": "build", "why": why}]
    assert final["unmet"] == [] and final["raised"] == "RuntimeError"
    st = env["st"]
    assert leerie._decide_outcome(st, any_commits=True) == "unconverged"
    assert st.data["outcome_reasons"] == [_line([("build", why)])]
    gaps = [e["detail"] for e in st.data.get("needs_human_verification")
            or [] if e.get("source") == leerie.CI_UNMEASURED_GAP_SOURCE]
    assert gaps == ["CI parity: run these merge checks on the PR branch by "
                    f"hand — they gave no verdict on the final tree: build "
                    f"({why})"]
    # Not run again on the same commit: the record is its verdict (the step
    # still raises if it were reached).
    assert _final(env) == []
    assert env["st"].data["ci_parity"]["final"] is final


def test_a_pass_that_raises_keeps_the_red_it_confirmed(leerie, env,
                                                     monkeypatch):
    """The narrowing comparison raises after B* confirmed the build red: the
    confirmed red is a verdict and stays one, the run is not `done` on it.
    On the branch before this change: no record, and `done`."""
    _red_build(env)
    _raise_in(leerie, monkeypatch, "_ci_narrowed")
    with pytest.raises(RuntimeError):
        _final(env)
    final = env["st"].data["ci_parity"]["final"]
    assert [(u["id"], u["why"]) for u in final["unmet"]] == [("build", "red")]
    assert final["unmeasured"] == [] and final["raised"] == "RuntimeError"
    st = env["st"]
    assert leerie._decide_outcome(st, any_commits=True) == "unconverged"
    assert st.data["outcome_reasons"] == [
        "1 of the repository's own merge check(s) red on the final tree: "
        "build"]


def test_a_raise_after_the_whole_record_keeps_it(leerie, env, monkeypatch):
    """The converse: the pass kept its whole record, then a later step
    raised. Every check in the record has its verdict — none is relabelled
    as raised, and a green run stays `done`."""
    env["checks"][:] = [_check("build", [PY, "build.py"], kind="build")]
    _baseline(env)
    _commit(env, {"src/a.txt": "changed\n"})
    _raise_in_sync(leerie, monkeypatch, "_set_confirm_budget_gap")
    with pytest.raises(RuntimeError):
        _final(env)
    final = env["st"].data["ci_parity"]["final"]
    assert final["sha"] == _head(env)
    assert final["unmeasured"] == [] and "raised" not in final
    assert final["results"]["build"]["rc"] == 0
    st = env["st"]
    assert leerie._decide_outcome(st, any_commits=True) == "done", \
        st.data.get("outcome_reasons")


def test_no_record_of_the_tree_that_ships_is_never_done(leerie, env):
    """The pass never recorded the final commit (it raised before knowing
    it, or never ran): every gating check gave no verdict there."""
    _red_build(env)
    st = env["st"]
    assert "final" not in st.data["ci_parity"]
    assert leerie._decide_outcome(st, any_commits=True) == "unconverged"
    assert st.data["outcome_reasons"] == [
        _line([("build", "no record of the tree that ships")])]


def test_a_record_of_another_commit_is_never_done(leerie, env):
    """The last record is of an earlier commit, whose build was green: it
    says nothing of the tree that ships, whose build the run made red."""
    env["checks"][:] = [_check("build", [PY, "build.py"], kind="build")]
    _baseline(env)
    _commit(env, {"src/a.txt": "changed\n"})
    assert _final(env) == []
    _commit(env, {"build.py": "import sys\nsys.exit(1)\n"})
    st = env["st"]
    assert st.data["ci_parity"]["final"]["sha"] != _head(env)
    assert leerie._decide_outcome(st, any_commits=True) == "unconverged"
    assert st.data["outcome_reasons"] == [
        _line([("build", "no record of the tree that ships")])]


def test_an_older_record_is_reused_but_never_done(leerie, env):
    """Resume after an upgrade: the record an older leerie wrote of the
    final commit (`skipped: "no final worktree"`, nothing listed) is reused
    as the pass's — never run again unchanged — and its checks gave no
    verdict on the tree that ships."""
    _red_build(env)
    old = {"sha": _head(env), "results": {}, "unmet": [],
           "resource_affected": [], "pre_existing": [], "no_verdict": [],
           "unmeasured": [], "skipped": "no final worktree"}
    env["st"].data["ci_parity"]["final"] = old
    assert _final(env) == []
    st = env["st"]
    assert st.data["ci_parity"]["final"] is old
    assert leerie._decide_outcome(st, any_commits=True) == "unconverged"
    assert st.data["outcome_reasons"] == [
        _line([("build", "the record predates its verdict list")])]


def test_a_green_record_of_the_tree_that_ships_stays_done(leerie, env):
    """The converse: the pass measured the tree that ships and every check
    held — the run is `done`."""
    env["checks"][:] = [_check("build", [PY, "build.py"], kind="build")]
    _baseline(env)
    _commit(env, {"src/a.txt": "changed\n"})
    assert _final(env) == []
    st = env["st"]
    assert st.data["ci_parity"]["final"]["lists_no_verdict"] is True
    assert leerie._decide_outcome(st, any_commits=True) == "done", \
        st.data.get("outcome_reasons")


def test_no_gating_check_needs_no_record(leerie, env):
    """The converse: a repository with no gating merge check has nothing
    the final pass must record, and the run is `done` with no record."""
    env["checks"][:] = []
    _baseline(env)
    _commit(env, {"src/a.txt": "changed\n"})
    st = env["st"]
    assert leerie._ci_gating_recs(st) == []
    assert not (st.data.get("ci_parity") or {}).get("final")
    assert leerie._decide_outcome(st, any_commits=True) == "done", \
        st.data.get("outcome_reasons")
