"""A held-out set's result on a commit is measured once, whoever measured it
(DESIGN §8 *A finished verdict is reused only on the commit it was measured
on*, #872).

Issue #872: the delivery re-drive's last kept round measured its shown sets
on the commit that ships, and the re-drive's end then measured every set
there again, because covering the final verdict reused only the gate's own
`final`. These tests drive the real evaluation (real git, a real pytest
runner; only B*'s reruns and held-case discovery are stubbed, as in
tests/test_acceptance_gate.py) and count which sets the runner is handed.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

from tests.test_acceptance_gate import (  # noqa: F401  (fixtures by name)
    FAILING_CONTROL, FIXED, _caps, _clear_deps_memo, _confirm_at_once, _git,
    _make_sets, _no_set_audit, _repo, _st, _staging)


def _fixture(leerie, tmp_path):
    """Three sets over a staging commit X with the fix; set 2 has a control
    that fails anywhere, so its recorded result is a failure that the final
    verdict must carry, not a pass a re-measure could equally produce."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    staging = _staging(st, repo)
    (staging / "calc.py").write_text(FIXED)
    _git(staging, "commit", "-q", "-am", "the fix")
    x = _git(staging, "rev-parse", "HEAD")
    sets = _make_sets(leerie, st, 3)
    (Path(sets[1]["dir"]) / "acc"
     / "test_control_2.py").write_text(FAILING_CONTROL)
    return st, staging, head, x, sets


def _spy(leerie, monkeypatch) -> list[list[int]]:
    """The set indices each `_acceptance_run_placed` call runs."""
    runs: list[list[int]] = []
    real = leerie._acceptance_run_placed

    async def spy(st, caps, wt, sets, label, **kw):
        runs.append([s_["index"] for s_ in sets])
        return await real(st, caps, wt, sets, label, **kw)
    monkeypatch.setattr(leerie, "_acceptance_run_placed", spy)
    return runs


def _gate_of_another_commit(st, sets, sha):
    st.data["acceptance"] = {"sets": sets, "gate": {
        "final": [{"index": s_["index"], "passed": False,
                   "failing_files": [s_["defect_files"][0]], "sha": sha}
                  for s_ in sets],
        "final_sha": sha}}
    st.save()


def test_the_redrive_end_measures_only_the_sets_the_round_did_not(
        leerie, tmp_path, monkeypatch):
    st, staging, head, x, sets = _fixture(leerie, tmp_path)
    caps = _caps(leerie, 3)
    runs = _spy(leerie, monkeypatch)
    # The last kept round measures its shown sets {1, 2} on X.
    failing, unmeasured = asyncio.run(leerie._redrive_measure(
        st, caps, staging, sets, sets[:2], "redrive-r3g0"))
    assert runs == [[1, 2]]
    assert unmeasured == []
    assert sorted(failing) == ["2:acc/test_control_2.py"]
    _gate_of_another_commit(st, sets, head)
    runs.clear()

    assert asyncio.run(leerie._acceptance_final_cover(
        st, caps, str(staging), x, "redrive-final")) is True

    # Only set 3, held back from the round, is run on X.
    assert runs == [[3]]
    gate = st.data["acceptance"]["gate"]
    assert gate["final_sha"] == x
    assert [(r["index"], r["passed"], r["sha"]) for r in gate["final"]] == [
        (1, True, x), (2, False, x), (3, True, x)]
    assert gate["final"][1]["failing_files"] == ["acc/test_control_2.py"]
    # The residual is the recorded failure's, over the merged verdict.
    assert gate["residual"]
    assert leerie._acceptance_any_fails(gate["final"])


def test_every_set_on_record_runs_nothing(leerie, tmp_path, monkeypatch):
    st, staging, head, x, sets = _fixture(leerie, tmp_path)
    caps = _caps(leerie, 3)
    asyncio.run(leerie._evaluate_acceptance_sets(
        st, caps, str(staging), sets, "redrive-r1g0", rev=x))
    _gate_of_another_commit(st, sets, head)
    prepared: list[str] = []

    async def no_tree(st_, caps_, repo, wt, rev, **kw):
        prepared.append(rev)
        return "worktree_failed"
    monkeypatch.setattr(leerie, "_prepare_eval_tree", no_tree)

    assert asyncio.run(leerie._acceptance_final_cover(
        st, caps, str(staging), x, "redrive-final")) is True
    assert prepared == []
    gate = st.data["acceptance"]["gate"]
    assert gate["final_sha"] == x
    assert [(r["index"], r["passed"]) for r in gate["final"]] == [
        (1, True), (2, False), (3, True)]
    assert "final_unremeasured" not in gate


def test_a_set_changed_since_the_round_is_measured_again(
        leerie, tmp_path, monkeypatch):
    st, staging, head, x, sets = _fixture(leerie, tmp_path)
    caps = _caps(leerie, 3)
    runs = _spy(leerie, monkeypatch)
    asyncio.run(leerie._redrive_measure(st, caps, staging, sets, sets[:2],
                                        "redrive-r1g0"))
    # Set 1's defect file is rewritten after the round: another key.
    d1 = Path(sets[0]["dir"]) / "acc"
    (d1 / "test_defect_1.py").write_text(
        (d1 / "test_defect_1.py").read_text() + "# rewritten\n")
    _gate_of_another_commit(st, sets, head)
    runs.clear()
    asyncio.run(leerie._acceptance_final_cover(
        st, caps, str(staging), x, "redrive-final"))
    assert runs == [[1, 3]]


def test_a_result_of_another_commit_is_not_taken(leerie, tmp_path,
                                                monkeypatch):
    st, staging, head, x, sets = _fixture(leerie, tmp_path)
    caps = _caps(leerie, 3)
    runs = _spy(leerie, monkeypatch)
    asyncio.run(leerie._redrive_measure(st, caps, staging, sets, sets[:2],
                                        "redrive-r1g0"))
    _git(staging, "commit", "-q", "--allow-empty", "-m", "a later round")
    y = _git(staging, "rev-parse", "HEAD")
    _gate_of_another_commit(st, sets, head)
    runs.clear()
    asyncio.run(leerie._acceptance_final_cover(
        st, caps, str(staging), y, "redrive-final"))
    assert runs == [[1, 2, 3]]
    assert st.data["acceptance"]["gate"]["final_sha"] == y


def test_no_verdict_and_unconfirmed_evaluations_record_nothing(
        leerie, tmp_path):
    st, staging, head, x, sets = _fixture(leerie, tmp_path)
    leerie._heldout_result_put(st, sets[0], {
        "index": 1, "passed": False, "unmeasured": True,
        "failing_files": [], "sha": x})
    assert "heldout_results" not in st.data
    asyncio.run(leerie._evaluate_acceptance_sets(
        st, _caps(leerie, 3), str(staging), sets[:1], "validity", rev=x,
        confirm=False))
    assert leerie._heldout_results_on(st, sets, x) == {}
    asyncio.run(leerie._evaluate_acceptance_sets(
        st, _caps(leerie, 3), str(staging), sets[:1], "round", rev=x))
    got = leerie._heldout_results_on(st, sets, x)
    assert list(got) == [1]
    assert (got[1]["passed"], got[1]["sha"]) == (True, x)


def test_an_identical_set_of_another_index_is_measured_for_itself(
        leerie, tmp_path):
    """Two sets with the same files, bytes and held cases are still two
    sets: each keeps its own result under its own index, so a verdict that
    takes set 1's record never stands it in for set 2 (which would leave
    set 2 out of the final verdict)."""
    st, staging, head, x, sets = _fixture(leerie, tmp_path)
    twin = {**sets[0], "index": 4}
    asyncio.run(leerie._evaluate_acceptance_sets(
        st, _caps(leerie, 3), str(staging), sets[:1], "round", rev=x))
    assert list(leerie._heldout_results_on(st, [sets[0], twin], x)) == [1]
    asyncio.run(leerie._evaluate_acceptance_sets(
        st, _caps(leerie, 3), str(staging), [twin], "round", rev=x))
    got = leerie._heldout_results_on(st, [sets[0], twin], x)
    assert sorted(got) == [1, 4]
    assert [got[i]["index"] for i in (1, 4)] == [1, 4]
