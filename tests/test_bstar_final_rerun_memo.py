"""A final tree's B* reruns are kept, and a B* question already answered is
not asked again (DESIGN §9; #1066).

A run asked B* the same question twice — the acceptance repair round's
ratchet and the gate's post-repair check, same candidate, same base, same
final tree, same command — and the second reran its final side `k` more
times. The shipping diff then reran that same tree's final side again for
its own base. These tests drive the real `_confirm_against_base` against a
real git repo and a real confined pytest suite (`@needs_landlock`) and
prove:

- the identical question asked again reruns neither side and returns the
  same verdict and counts, and a `resource_affected` one its failure
  messages;
- the same final tree confirmed against another base serves its final side
  from the kept history, and reruns only the base;
- a final history that does not agree is re-drawn;
- a verdict reached on fewer pairs than the confirm needs is asked again,
  each side paying only its shortfall;
- a verdict with no complete set of pairs is never kept;
- `memoize=False` keeps nothing.
"""
from __future__ import annotations

import asyncio

from tests.conftest import needs_landlock, run_git_out, skip_without_landlock
from tests.test_bstar_base_verdict_memo import (  # noqa: F401  (fixture)
    CMD, _caps, memo_repo)


def _confirm(leerie, st, base, staging, cands, id_files, *, messages=None,
             memoize=True, **caps):
    return asyncio.run(leerie._confirm_against_base(
        st, _caps(leerie, **caps), base_sha=base, final_tree=str(staging),
        cmd=CMD, candidates=cands, id_files=id_files, label="t",
        log_path=st.run_dir / "logs" / "t.log", worktree="confirm-base",
        deps_label="t-base", deps_log="t", run_prefix="t", confirm_label="t",
        messages=messages, memoize=memoize, reuse=True))


def _spy(leerie, monkeypatch, base_result=None):
    """Count each side's real reruns; with `base_result`, the base side
    returns that instead of running."""
    calls = {"base": 0, "final": 0}
    real = leerie._capture_failing_test_ids

    async def wrapped(tree, cmd, st, caps, *, label, **kw):
        side = "base" if "-base" in label else "final"
        calls[side] += 1
        if side == "base" and base_result is not None:
            return base_result()
        return await real(tree, cmd, st, caps, label=label, **kw)

    monkeypatch.setattr(leerie, "_capture_failing_test_ids", wrapped)
    return calls


def _regressed(leerie, st, staging):
    got = asyncio.run(leerie._capture_failing_test_ids(
        str(staging), CMD, st, _caps(leerie), label="seed",
        log_path=st.run_dir / "logs" / "seed.log", timeout=120, serial=True))
    cid = next(c for c in got["ids"] if "test_regressed" in c)
    return cid, {cid: got["files"][cid]}


def _final_history(leerie, st, staging, cid):
    sha = asyncio.run(leerie._view_tree_sha(st, staging))
    key = leerie._final_rerun_memo_key(sha, CMD, (), ())
    return ((st.data.get("final_rerun_memo") or {}).get(key) or {}).get(cid)


def _same_tree_other_base(st, base):
    """Another base commit with the base's own tree: a different question
    for the verdict memo, the same final tree for the final history."""
    tree = run_git_out(st.run_repo, "rev-parse", f"{base}^{{tree}}")
    return run_git_out(st.run_repo, "commit-tree", tree, "-p", base, "-m",
                       "another base")


@needs_landlock
@skip_without_landlock
def test_the_identical_question_is_read_not_rerun(leerie, memo_repo,
                                                  monkeypatch):
    monkeypatch.setattr(leerie, "_host_cpu_psi", lambda path=None: 0.0)
    st, staging, base = memo_repo["st"], memo_repo["staging"], memo_repo["base"]
    cid, id_files = _regressed(leerie, st, staging)
    k = leerie.DEFAULT_CAPS["confirm_pairs"]

    calls = _spy(leerie, monkeypatch)
    m1: dict = {}
    v1 = _confirm(leerie, st, base, staging, [cid], id_files, messages=m1)
    assert calls == {"base": k, "final": k}
    assert v1["new"] == [cid]
    assert m1[cid] and len(m1[cid]) == k

    calls.update(base=0, final=0)
    m2: dict = {}
    v2 = _confirm(leerie, st, base, staging, [cid], id_files, messages=m2)
    # Neither side reruns the question already answered.
    assert calls == {"base": 0, "final": 0}
    assert v2["new"] == v1["new"] == [cid]
    assert v2["pre_existing"] == v1["pre_existing"] == []
    assert v2["resource_affected"] == v1["resource_affected"] == []
    assert v2["no_verdict"] == v1["no_verdict"] == []
    assert v2["per_id"][cid] == {**v1["per_id"][cid], "pass_pairs_run": k,
                                 "pass_complete": True}
    assert v1["per_id"][cid] == {"final_failed": k, "base_failed": 0,
                                 "final_runs": k, "base_runs": k}
    # A `new` verdict keeps no messages: only a `resource_affected` one's are
    # ever read (the intermittent-regression typing).
    assert m2 == {}


@needs_landlock
@skip_without_landlock
def test_a_resource_affected_answer_keeps_its_messages(leerie, memo_repo,
                                                       monkeypatch):
    """Mixed final evidence — the first final rerun fails, the rest pass —
    is `resource_affected`; asked again, it is read with the failure
    messages it was reached on."""
    monkeypatch.setattr(leerie, "_host_cpu_psi", lambda path=None: 0.0)
    st, staging, base = memo_repo["st"], memo_repo["staging"], memo_repo["base"]
    cid, id_files = _regressed(leerie, st, staging)
    k = leerie.DEFAULT_CAPS["confirm_pairs"]
    calls = {"base": 0, "final": 0}
    real = leerie._capture_failing_test_ids

    async def wrapped(tree, cmd, st_, caps, *, label, **kw):
        side = "base" if "-base" in label else "final"
        calls[side] += 1
        if side == "final" and calls["final"] > 1:
            return {"ids": [], "files": {}, "passed": [cid], "messages": {},
                    "cases": {cid: "passed"}, "case_files": {}}
        return await real(tree, cmd, st_, caps, label=label, **kw)

    monkeypatch.setattr(leerie, "_capture_failing_test_ids", wrapped)
    m1: dict = {}
    v1 = _confirm(leerie, st, base, staging, [cid], id_files, messages=m1)
    assert v1["resource_affected"] == [cid]
    assert calls == {"base": k, "final": k}
    assert len(m1[cid]) == 1 and "assert False" in m1[cid][0]
    assert _final_history(leerie, st, staging, cid) == "f" + "p" * (k - 1)

    calls.update(base=0, final=0)
    m2: dict = {}
    v2 = _confirm(leerie, st, base, staging, [cid], id_files, messages=m2)
    assert calls == {"base": 0, "final": 0}
    assert v2["resource_affected"] == [cid]
    assert v2["new"] == []
    assert v2["per_id"][cid] == {"final_failed": 1, "base_failed": 0,
                                 "final_runs": k, "base_runs": k,
                                 "pass_pairs_run": k, "pass_complete": True}
    assert m2 == {cid: m1[cid]}

    # Against another base the mixed final history is re-drawn, never served.
    calls.update(base=0, final=0)
    _confirm(leerie, st, _same_tree_other_base(st, base), staging, [cid],
             id_files)
    assert calls == {"base": k, "final": k}


@needs_landlock
@skip_without_landlock
def test_the_same_tree_against_another_base_reruns_only_the_base(
        leerie, memo_repo, monkeypatch):
    monkeypatch.setattr(leerie, "_host_cpu_psi", lambda path=None: 0.0)
    st, staging, base = memo_repo["st"], memo_repo["staging"], memo_repo["base"]
    cid, id_files = _regressed(leerie, st, staging)
    k = leerie.DEFAULT_CAPS["confirm_pairs"]

    calls = _spy(leerie, monkeypatch)
    v1 = _confirm(leerie, st, base, staging, [cid], id_files)
    assert v1["new"] == [cid]
    assert _final_history(leerie, st, staging, cid) == "f" * k

    other = _same_tree_other_base(st, base)
    assert other != base
    calls.update(base=0, final=0)
    v2 = _confirm(leerie, st, other, staging, [cid], id_files)
    # The final tree's agreeing history is served; the new base is rerun.
    assert calls == {"base": k, "final": 0}
    assert v2["new"] == [cid]
    assert v2["per_id"][cid] == {"final_failed": k, "base_failed": 0,
                                 "final_runs": k, "base_runs": k}
    # Served reruns are not kept a second time.
    assert _final_history(leerie, st, staging, cid) == "f" * k


@needs_landlock
@skip_without_landlock
def test_a_final_history_that_does_not_agree_is_redrawn(leerie, memo_repo,
                                                        monkeypatch):
    monkeypatch.setattr(leerie, "_host_cpu_psi", lambda path=None: 0.0)
    st, staging, base = memo_repo["st"], memo_repo["staging"], memo_repo["base"]
    cid, id_files = _regressed(leerie, st, staging)
    sha = asyncio.run(leerie._view_tree_sha(st, staging))
    key = leerie._final_rerun_memo_key(sha, CMD, (), ())
    st.data["final_rerun_memo"] = {key: {cid: "pf"}}
    st.save()
    k = leerie.DEFAULT_CAPS["confirm_pairs"]

    calls = _spy(leerie, monkeypatch)
    v = _confirm(leerie, st, base, staging, [cid], id_files)
    assert calls == {"base": k, "final": k}
    assert v["new"] == [cid]
    assert _final_history(leerie, st, staging, cid) == "pf" + "f" * k


@needs_landlock
@skip_without_landlock
def test_a_verdict_on_fewer_pairs_is_asked_again_paying_the_shortfall(
        leerie, memo_repo, monkeypatch):
    monkeypatch.setattr(leerie, "_host_cpu_psi", lambda path=None: 0.0)
    st, staging, base = memo_repo["st"], memo_repo["staging"], memo_repo["base"]
    cid, id_files = _regressed(leerie, st, staging)

    calls = _spy(leerie, monkeypatch)
    _confirm(leerie, st, base, staging, [cid], id_files, confirm_pairs=1)
    assert calls == {"base": 1, "final": 1}

    calls.update(base=0, final=0)
    v = _confirm(leerie, st, base, staging, [cid], id_files, confirm_pairs=3)
    assert calls == {"base": 2, "final": 2}
    assert v["new"] == [cid]
    assert v["per_id"][cid]["final_runs"] == 3
    assert _final_history(leerie, st, staging, cid) == "fff"


@needs_landlock
@skip_without_landlock
def test_an_incomplete_verdict_is_not_kept(leerie, memo_repo, monkeypatch):
    monkeypatch.setattr(leerie, "_host_cpu_psi", lambda path=None: 0.0)
    st, staging, base = memo_repo["st"], memo_repo["staging"], memo_repo["base"]
    cid, id_files = _regressed(leerie, st, staging)
    k = leerie.DEFAULT_CAPS["confirm_pairs"]

    # Every base rerun ends with no verdict: no complete pair.
    calls = _spy(leerie, monkeypatch, base_result=lambda: None)
    v = _confirm(leerie, st, base, staging, [cid], id_files)
    assert v["new"] == []
    assert not st.data.get("bstar_verdict_memo")

    calls.update(base=0, final=0)
    _confirm(leerie, st, base, staging, [cid], id_files)
    # Asked again: the base really reruns.
    assert calls["base"] == k


@needs_landlock
@skip_without_landlock
def test_memoize_false_keeps_nothing(leerie, memo_repo, monkeypatch):
    monkeypatch.setattr(leerie, "_host_cpu_psi", lambda path=None: 0.0)
    st, staging, base = memo_repo["st"], memo_repo["staging"], memo_repo["base"]
    cid, id_files = _regressed(leerie, st, staging)
    k = leerie.DEFAULT_CAPS["confirm_pairs"]

    calls = _spy(leerie, monkeypatch)
    _confirm(leerie, st, base, staging, [cid], id_files, memoize=False)
    _confirm(leerie, st, base, staging, [cid], id_files, memoize=False)
    assert calls == {"base": 2 * k, "final": 2 * k}
    assert "final_rerun_memo" not in st.data
    assert "bstar_verdict_memo" not in st.data


def test_keys_are_discriminating(leerie):
    fk = leerie._final_rerun_memo_key
    vk = leerie._bstar_verdict_memo_key
    assert fk("t", "c", (), ()) == fk("t", "c", (), ())
    assert len({fk("t", "c", (), ()), fk("u", "c", (), ()),
                fk("t", "d", (), ()), fk("t", "c", (("a", "b"),), ()),
                fk("t", "c", (), ("x",))}) == 5
    assert fk("t", "c", (), ("x", "y")) == fk("t", "c", (), ("y", "x"))
    assert len({vk("b", "t", "c", (), (), ()), vk("b2", "t", "c", (), (), ()),
                vk("b", "u", "c", (), (), ()), vk("b", "t", "d", (), (), ()),
                vk("b", "t", "c", (("a", "b"),), (), ()),
                vk("b", "t", "c", (), ("x",), ()),
                vk("b", "t", "c", (), (), ("x",))}) == 7
