"""A saved probe's result on a commit is measured once (DESIGN §8 *A saved
probe's result on a commit is measured once*; #850).

Real git, the run's own repository, the real `_redrive_probe_flips`,
`_falsifier_kept_checkout`, `_ensure_worktree_deps`, `_confirm_new_failures`
(B*), `_saved_probe_rerun_verdict` and `_falsifier_gates` (a real pytest
run); only the probe's runner (`_capture_failing_test_ids`) and, for a
failing commit, the assertion reader (`_rerun_probe_verdict`) are stubbed in
the flip tests, and the AST facts script (`_probe_case_facts_placed`) in the
falsifier's. Every assertion is on which side actually ran, by its label.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from tests.test_delivery_detection import (_checkout, _facts_for, _placed,
                                           _repo, _st)
from tests.test_eval_tree_reuse import _commit
from tests.test_falsifier_checkout_reuse import env  # noqa: F401

pytestmark = pytest.mark.real_planning_worktree

CID = "probe.test::case"


@pytest.fixture()
def flips(leerie, env, monkeypatch, tmp_path):  # noqa: F811
    """`(st, staging, caps, smp, ran, verdict)`: `ran` lists the label of
    every probe run, `verdict[side]` is what a run on that side gives."""
    st, staging, caps = env
    caps["confirm_pairs"] = 2
    probe = tmp_path / "probe"
    probe.mkdir()
    (probe / "probe.test").write_text("probe\n")
    smp = {"probe_saved": {"dir": str(probe), "file": "probe.test"},
           "case_id": CID, "assertion_quote": "expect(x).toBe(1)"}
    ran: list[str] = []
    verdict = {"pre": "pass", "post": "pass"}

    async def capture(tree, cmd, st_, caps_, *, label, **k):
        ran.append(label)
        side = label.rsplit("-", 1)[1]
        if verdict[side] == "fail":
            return {"ids": [CID], "passed": [], "messages": {CID: "boom"}}
        return {"ids": [], "passed": [CID], "messages": {}}

    async def at_assertion(*a, **k):
        return "fail"
    monkeypatch.setattr(leerie, "_acceptance_cmd", lambda *a, **k: ["x"])
    monkeypatch.setattr(leerie, "_capture_failing_test_ids", capture)
    monkeypatch.setattr(leerie, "_rerun_probe_verdict", at_assertion)
    return st, staging, caps, smp, ran, verdict


def _flip(leerie, st, caps, smp, pre: str, post: str, label: str) -> dict:
    return asyncio.run(leerie._redrive_probe_flips(st, caps, smp, pre, post,
                                                   label=label))


def _set_pass(leerie, st, smp, sha: str, cases: list[str]) -> str:
    """A saved probe re-run as a one-file set that passed on `sha` (a
    round's handed probe on its commit), read by the real verdict."""
    saved = smp["probe_saved"]
    return asyncio.run(leerie._saved_probe_rerun_verdict(
        st, Path(saved["dir"]), saved["dir"], saved["file"], "",
        {"index": 1, "passed": True, "unmeasured": False,
         "failing_files": [], "sha": sha,
         "passing_cases": {saved["file"]: cases}}))


def test_a_start_the_round_measured_passing_is_not_run_again(leerie, flips):
    """The watch's start side: the round before ran the group's handed
    probe on that commit and it passed. The watch reads that, and runs the
    probe on the commit alone."""
    st, staging, caps, smp, ran, verdict = flips
    start = _commit(leerie, staging, {"src/a.txt": "2"})
    head = _commit(leerie, staging, {"src/a.txt": "3"})
    assert _set_pass(leerie, st, smp, start, [CID]) == "pass"
    out = _flip(leerie, st, caps, smp, start, head, "r2g0-watch-i1")
    assert (out["pre"], out["post"], out["flip"]) == ("pass", "pass", False)
    assert ran == ["flip-r2g0-watch-i1-post"]


def test_a_set_pass_that_did_not_run_the_case_is_no_reading(leerie, flips):
    """A set passes when its file passes, whatever cases ran: a case its
    report does not list as passed (skipped) records nothing, so the start
    is measured."""
    st, staging, caps, smp, ran, verdict = flips
    start = _commit(leerie, staging, {"src/a.txt": "2"})
    head = _commit(leerie, staging, {"src/a.txt": "3"})
    assert _set_pass(leerie, st, smp, start, ["probe.test::other"]) == "pass"
    _flip(leerie, st, caps, smp, start, head, "w")
    assert ran == ["flip-w-post", "flip-w-pre"]


def test_the_next_rounds_watch_reads_this_rounds_commit(leerie, flips):
    """A watched probe's commit side this round is the next round's start:
    measured once. The same call again runs nothing, and another probe's
    bytes or another commit is measured."""
    st, staging, caps, smp, ran, verdict = flips
    g0_pre = _commit(leerie, staging, {"src/a.txt": "2"})
    g0_post = _commit(leerie, staging, {"src/a.txt": "3"})
    g1_post = _commit(leerie, staging, {"src/a.txt": "4"})
    _flip(leerie, st, caps, smp, g0_pre, g0_post, "r1")
    assert ran == ["flip-r1-post", "flip-r1-pre"]
    ran.clear()
    again = _flip(leerie, st, caps, smp, g0_pre, g0_post, "r1again")
    assert (again["pre"], again["post"]) == ("pass", "pass")
    assert ran == []
    _flip(leerie, st, caps, smp, g0_post, g1_post, "r2")
    assert ran == ["flip-r2-post"]
    ran.clear()
    saved = Path(smp["probe_saved"]["dir"]) / smp["probe_saved"]["file"]
    saved.write_text("another probe\n")
    _flip(leerie, st, caps, smp, g0_post, g1_post, "r2new")
    assert ran == ["flip-r2new-post", "flip-r2new-pre"]


def test_a_final_tree_b_star_settled_failing_runs_only_the_start(
        leerie, flips):
    """The regression base check: the falsifier's B* settled the case
    failing on the final tree. The check measures the start alone, and B*'s
    pairs run only their start side: the final side is served."""
    st, staging, caps, smp, ran, verdict = flips
    own = _commit(leerie, staging, {"src/a.txt": "2"})
    final = _commit(leerie, staging, {"src/a.txt": "3"})
    body = Path(smp["probe_saved"]["dir"], smp["probe_saved"]["file"]
                ).read_bytes()
    leerie._probe_result_put(
        st, leerie._probe_result_key(body, CID, "tests", final), "fail",
        sha=final, case_id=CID, by="falsifier", settled=True)
    verdict.update(pre="pass", post="fail")
    out = _flip(leerie, st, caps, smp, own, final, "fs-i1-s0")
    assert (out["pre"], out["post"], out["flip"]) == ("pass", "fail", True)
    assert out["b_star"]["pairs_run"] == 2
    assert ran == ["flip-fs-i1-s0-pre"] * 3
    assert "flip-fs-i1-s0-post" not in ran


def test_a_single_reading_is_still_confirmed_by_b_star(leerie, flips):
    """A commit side whose only reading is one run is not served inside B*:
    the pairs re-run it. What B* then settles is recorded, so the same
    check again runs nothing."""
    st, staging, caps, smp, ran, verdict = flips
    own = _commit(leerie, staging, {"src/a.txt": "2"})
    final = _commit(leerie, staging, {"src/a.txt": "3"})
    verdict.update(pre="pass", post="fail")
    first = _flip(leerie, st, caps, smp, own, final, "a")
    assert first["flip"] is True
    assert ran == ["flip-a-post", "flip-a-pre"] + [
        "flip-a-pre", "flip-a-post"] * 2
    ran.clear()
    body = Path(smp["probe_saved"]["dir"], smp["probe_saved"]["file"]
                ).read_bytes()
    rec = st.data["probe_results"][
        leerie._probe_result_key(body, CID, "tests", final)]
    assert (rec["verdict"], rec["settled"], rec["by"]) == ("fail", True,
                                                           "flip")
    again = _flip(leerie, st, caps, smp, own, final, "b")
    assert (again["pre"], again["post"], again["flip"]) == ("pass", "fail",
                                                            True)
    # The start's single reading is re-run by B*; the settled commit not.
    assert ran == ["flip-b-pre"] * 2


# === the falsifier's confirm records what it settled ========================

PY_PROBE_REL = "falsify_probe/test_add_probe.py"
PY_ITEM = "add(2, 3) returns 5, the sum of its arguments"
PY_FAILS = ("from calc import add\n\n\n"
            "def test_add_returns_the_sum():\n"
            "    add(1, 1)\n"
            "    assert add(2, 3) == 5\n")


def test_a_confirmed_sample_records_its_case_settled_failing(
        leerie, tmp_path, monkeypatch):
    """A real pytest run: the falsifier's gates confirm the probe failing on
    the final commit under B*, and that reading is recorded for the probe's
    bytes, case and channel on that commit — what the base check reads."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    lane = _checkout(leerie, st, "falsifier-lane0", head, writer="falsifier")
    confirm = _checkout(leerie, st, "falsifier-confirm", head, writer=None)
    monkeypatch.setattr(leerie, "_probe_case_facts_placed", _placed(
        lambda tree, probe, case, **_kw: _facts_for(Path(probe).read_text())))
    p = lane / PY_PROBE_REL
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(PY_FAILS)
    res = {"verdict": "unmet_demonstrated", "probe_path": PY_PROBE_REL,
           "case_name": "test_add_returns_the_sum",
           "assertion_quote": "assert add(2, 3) == 5",
           "item_span_quote": "add(2, 3) returns 5", "entry_point": "add",
           "reason": "add subtracts"}
    out = asyncio.run(leerie._falsifier_gates(
        st, dict(leerie.DEFAULT_CAPS), res=res, lane=lane,
        confirm_tree=confirm, sha=head, item_text=PY_ITEM,
        acc_paths=set(), label="t"))
    assert out["confirmed"] is True, out
    key = leerie._probe_result_key(PY_FAILS.encode(), out["case_id"],
                                   "tests", head)
    rec = st.data["probe_results"][key]
    assert (rec["verdict"], rec["settled"], rec["by"], rec["sha"],
            rec["case_id"]) == ("fail", True, "falsifier", head,
                                out["case_id"])
