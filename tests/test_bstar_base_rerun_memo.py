"""A base rerun's outcome is kept, and a history that agrees is reused
(DESIGN §9; #490).

The base a run confirms against is immutable, yet every base-paired B*
confirm reran its base side from zero: a candidate the base passes (a real
regression) cost `k` base reruns in every round, and one whose `k` base
reruns did not fit one budget never settled. These tests drive the real
`_confirm_against_base` against a real git repo and a real confined pytest
suite (`@needs_landlock`) and prove:

- a later confirm of the same candidate serves its base side from the kept
  history (no base rerun) and reaches the identical verdict, while the final
  side is still rerun `k` times;
- base reruns add up across confirms: a short history pays only the
  shortfall;
- a history that does not agree is never served (the base is re-drawn);
- a base rerun with no verdict is never kept.
"""
from __future__ import annotations

import asyncio

import pytest
from tests.conftest import needs_landlock, skip_without_landlock
from tests.test_bstar_base_verdict_memo import (  # noqa: F401  (fixture)
    CMD, _bare_state, _caps, memo_repo)


def _confirm(leerie, st, base, staging, cands, id_files, **caps):
    return asyncio.run(leerie._confirm_against_base(
        st, _caps(leerie, **caps), base_sha=base, final_tree=str(staging),
        cmd=CMD, candidates=cands, id_files=id_files, label="t",
        log_path=st.run_dir / "logs" / "t.log",
        deps_label="t-base", deps_log="t", run_prefix="t", confirm_label="t"))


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


def _history(leerie, st, base, cid):
    key = leerie._base_verdict_memo_key(base, CMD, (), ())
    return ((st.data.get("base_rerun_memo") or {}).get(key) or {}).get(cid)


@needs_landlock
@skip_without_landlock
def test_a_regression_confirmed_again_reruns_no_base(leerie, memo_repo,
                                                     monkeypatch):
    monkeypatch.setattr(leerie, "_host_cpu_psi", lambda path=None: 0.0)
    st, staging, base = memo_repo["st"], memo_repo["staging"], memo_repo["base"]
    cid, id_files = _regressed(leerie, st, staging)
    k = leerie.DEFAULT_CAPS["confirm_pairs"]

    calls = _spy(leerie, monkeypatch)
    v1 = _confirm(leerie, st, base, staging, [cid], id_files)
    assert v1["new"] == [cid]
    assert calls == {"base": k, "final": k}
    assert _history(leerie, st, base, cid) == "p" * k

    calls.update(base=0, final=0)
    # Drop the kept verdict and the final history, so only the base history
    # can serve (the final side's own memo: tests/test_bstar_final_rerun_memo.py).
    st.data.pop("bstar_verdict_memo", None)
    st.data.pop("final_rerun_memo", None)
    v2 = _confirm(leerie, st, base, staging, [cid], id_files)
    # The base side is served from the kept history; the final side is not.
    assert calls == {"base": 0, "final": k}
    assert v2["new"] == v1["new"] == [cid]
    assert v2["pre_existing"] == v1["pre_existing"] == []
    assert v2["resource_affected"] == v1["resource_affected"] == []
    assert v2["no_verdict"] == v1["no_verdict"] == []
    assert v2["pairs_run"] == k
    assert v2["per_id"][cid] == {"final_failed": k, "base_failed": 0,
                                 "final_runs": k, "base_runs": k}
    # Served reruns are not kept a second time.
    assert _history(leerie, st, base, cid) == "p" * k


@needs_landlock
@skip_without_landlock
def test_a_short_history_pays_only_the_shortfall(leerie, memo_repo,
                                                 monkeypatch):
    monkeypatch.setattr(leerie, "_host_cpu_psi", lambda path=None: 0.0)
    st, staging, base = memo_repo["st"], memo_repo["staging"], memo_repo["base"]
    cid, id_files = _regressed(leerie, st, staging)

    calls = _spy(leerie, monkeypatch)
    _confirm(leerie, st, base, staging, [cid], id_files, confirm_pairs=1)
    assert calls["base"] == 1
    assert _history(leerie, st, base, cid) == "p"

    calls.update(base=0, final=0)
    v = _confirm(leerie, st, base, staging, [cid], id_files, confirm_pairs=3)
    # The final side's agreeing history pays only its shortfall too.
    assert calls == {"base": 2, "final": 2}
    assert v["new"] == [cid]
    assert _history(leerie, st, base, cid) == "ppp"


@needs_landlock
@skip_without_landlock
def test_a_history_that_does_not_agree_is_redrawn(leerie, memo_repo,
                                                  monkeypatch):
    monkeypatch.setattr(leerie, "_host_cpu_psi", lambda path=None: 0.0)
    st, staging, base = memo_repo["st"], memo_repo["staging"], memo_repo["base"]
    cid, id_files = _regressed(leerie, st, staging)
    key = leerie._base_verdict_memo_key(base, CMD, (), ())
    st.data["base_rerun_memo"] = {key: {cid: "pf"}}
    st.save()
    k = leerie.DEFAULT_CAPS["confirm_pairs"]

    calls = _spy(leerie, monkeypatch)
    v = _confirm(leerie, st, base, staging, [cid], id_files)
    assert calls == {"base": k, "final": k}
    # The fresh base reruns pass it, as on a confirm with no history.
    assert v["new"] == [cid]
    assert _history(leerie, st, base, cid) == "pf" + "p" * k


@needs_landlock
@skip_without_landlock
def test_a_base_rerun_with_no_verdict_is_not_kept(leerie, memo_repo,
                                                  monkeypatch):
    monkeypatch.setattr(leerie, "_host_cpu_psi", lambda path=None: 0.0)
    st, staging, base = memo_repo["st"], memo_repo["staging"], memo_repo["base"]
    cid, id_files = _regressed(leerie, st, staging)

    _spy(leerie, monkeypatch, base_result=lambda: None)
    v = _confirm(leerie, st, base, staging, [cid], id_files)
    assert v["new"] == []
    assert _history(leerie, st, base, cid) is None


@needs_landlock
@skip_without_landlock
def test_a_kept_rerun_answers_its_candidate_in_a_larger_set(leerie, memo_repo,
                                                           monkeypatch):
    """#1202: a confirm that asks a kept candidate again together with a new
    one reruns only the new one's file, on both sides, and keeps the same
    verdict; on origin/main every file of the pass reran."""
    monkeypatch.setattr(leerie, "_host_cpu_psi", lambda path=None: 0.0)
    st, staging, base = memo_repo["st"], memo_repo["staging"], memo_repo["base"]
    got = asyncio.run(leerie._capture_failing_test_ids(
        str(staging), CMD, st, _caps(leerie), label="seed",
        log_path=st.run_dir / "logs" / "seed.log", timeout=120, serial=True))
    regressed = next(c for c in got["ids"] if "test_regressed" in c)
    broken = next(c for c in got["ids"] if "test_broken" in c)
    id_files = {c: got["files"][c] for c in (regressed, broken)}
    assert id_files[regressed] != id_files[broken]
    k = leerie.DEFAULT_CAPS["confirm_pairs"]

    _confirm(leerie, st, base, staging, [regressed], id_files)
    # Only the kept reruns may answer, not the kept verdict.
    st.data.pop("bstar_verdict_memo", None)
    runs: list[tuple[str, list[str]]] = []
    real = leerie._capture_failing_test_ids

    async def spy(tree, cmd, st, caps, *, label, **kw):
        runs.append(("base" if "-base" in label else "final",
                     sorted(kw.get("files") or [])))
        return await real(tree, cmd, st, caps, label=label, **kw)
    monkeypatch.setattr(leerie, "_capture_failing_test_ids", spy)

    v = _confirm(leerie, st, base, staging, [broken, regressed], id_files)
    only_new = [id_files[broken]]
    assert sorted(runs) == sorted([("base", only_new)] * k
                                  + [("final", only_new)] * k)
    assert v["new"] == [regressed]
    assert v["pre_existing"] == [broken]
    assert v["per_id"][regressed] == {"final_failed": k, "base_failed": 0,
                                      "final_runs": k, "base_runs": k}
    # The served candidate's kept reruns are not kept a second time; the
    # measured one's are.
    assert _history(leerie, st, base, regressed) == "p" * k
    assert _history(leerie, st, base, broken) == "f" * k
    sha = asyncio.run(leerie._view_tree_sha(st, staging))
    fin = st.data["final_rerun_memo"][
        leerie._final_rerun_memo_key(sha, CMD, (), ())]
    assert fin == {regressed: "f" * k, broken: "f" * k}


# --- pure: serving accounting -----------------------------------------------


def test_served_once_per_kept_rerun_and_never_from_a_mixed_history(
        leerie, tmp_path):
    st = _bare_state(leerie, tmp_path)
    key = leerie._base_verdict_memo_key("sha", "cmd", (), ())
    other = leerie._base_verdict_memo_key("sha2", "cmd", (), ())
    side = leerie._SideResult
    used: dict = {}
    leerie._record_base_rerun(st, key, ["a", "b", "c"],
                              side(frozenset({"a"}), frozenset({"b"})), used)
    leerie._record_base_rerun(st, key, ["a", "b", "c"],
                              side(frozenset({"a"}), frozenset({"b"})), used)
    assert st.data["base_rerun_memo"][key] == {"a": "ff", "b": "pp",
                                               "c": "aa"}

    # Recording counts each kept rerun as used by the confirm recording it.
    assert used == {"a": 2, "b": 2, "c": 2}

    used = {}
    # Per candidate: the kept status of each one with an unused agreeing
    # rerun; serving itself consumes nothing.
    assert leerie._base_rerun_served(st, key, ["a", "b", "c"], used) == \
        {"a": "f", "b": "p", "c": "a"}
    assert used == {}
    # Each kept rerun serves one confirm once: a candidate whose kept reruns
    # this confirm used is left out, the others are still served.
    used = {"a": 2, "b": 1}
    assert leerie._base_rerun_served(st, key, ["a", "b"], used) == {"b": "p"}
    # A candidate with no history is left out; the others in its set are
    # still served. Another key serves nothing.
    assert leerie._base_rerun_served(st, key, ["a", "z"], {}) == {"a": "f"}
    assert leerie._base_rerun_served(st, other, ["a"], {}) == {}
    # A history that does not agree is unsettled.
    leerie._record_base_rerun(st, key, ["a"],
                              side(frozenset(), frozenset({"a"})), {})
    assert leerie._base_rerun_served(st, key, ["a", "b"], {}) == {"b": "p"}


def test_kept_reruns_survive_a_resume(leerie, tmp_path):
    st = _bare_state(leerie, tmp_path)
    key = leerie._base_verdict_memo_key("sha", "cmd", (), ())
    leerie._record_base_rerun(st, key, ["t::x"], leerie._SideResult(
        frozenset(), frozenset({"t::x"})), {})
    root, run_id = st.leerie_root, st.run_id
    st.release_lock()
    st2 = leerie.State(root, run_id)
    assert st2.load()
    assert leerie._base_rerun_served(st2, key, ["t::x"], {}) == {"t::x": "p"}
