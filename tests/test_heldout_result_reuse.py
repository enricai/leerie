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

import ast
import asyncio
import inspect
from pathlib import Path

from tests.source_calls import callers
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


def test_an_identical_set_of_another_index_takes_the_record_as_itself(
        leerie, tmp_path, monkeypatch):
    """#1377: a result is a fact about what a set holds, not who asks.
    A set with the same files, bytes and held cases as one measured on the
    commit takes that record and is not run — under its own index, so a
    verdict built from it still holds set 4 (#872's loss of set 2)."""
    st, staging, head, x, sets = _fixture(leerie, tmp_path)
    twin = {**sets[1], "index": 4}
    asyncio.run(leerie._evaluate_acceptance_sets(
        st, _caps(leerie, 3), str(staging), sets[1:2], "round", rev=x))
    runs = _spy(leerie, monkeypatch)
    got = asyncio.run(leerie._evaluate_acceptance_sets(
        st, _caps(leerie, 3), str(staging), [twin], "round", rev=x))
    assert runs == []
    assert [(r["index"], r["passed"], r["failing_files"]) for r in got] == [
        (4, False, ["acc/test_control_2.py"])]
    on = leerie._heldout_results_on(st, [sets[1], twin], x)
    assert [(i, on[i]["index"], on[i]["passed"]) for i in sorted(on)] == [
        (2, 2, False), (4, 4, False)]


# --- the lookup is the evaluation's own (#1089) -----------------------------

PROBE = ("from calc import add\n\n"
         "def test_probe():\n    assert add(2, 3) == 5\n")


def _kept_round_with_a_handed_probe(leerie, tmp_path, monkeypatch):
    """A staging commit X a kept re-drive round left (the bug still in
    it), and item 0 unmet by its falsifier alone, whose confirmed sample's
    saved probe fails on X at its quoted assertion. Only the AST facts
    script behind the assertion reader is stubbed."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head)
    staging = _staging(st, repo)
    _git(staging, "commit", "-q", "--allow-empty", "-m", "a kept round")
    x = _git(staging, "rev-parse", "HEAD")
    pdir = st.run_dir / "acceptance" / "probes" / "i0-0123456789abcdef"
    (pdir / "acc").mkdir(parents=True)
    (pdir / "acc" / "test_probe.py").write_text(PROBE)
    smp = {"confirmed": True, "case_id": "acc/test_probe.py::test_probe",
           "assertion_quote": "assert add(2, 3) == 5",
           "probe_saved": {"dir": str(pdir), "file": "acc/test_probe.py"}}
    st.data["required_items"] = [{"text": "add sums"}]
    st.data["delivery_gate"] = {
        "items": [{"item_index": 0, "verdict": "unmet", "by": ["falsifier"],
                   "falsifier": {"samples": [smp]}}],
        "unmet_final": [{"item_index": 0, "item": "add sums",
                         "evidence": "add(2, 3) is -1", "by": ["falsifier"],
                         "evidence_by": {"falsifier": "add(2, 3) is -1"}}]}
    st.save()

    async def at_assertion(*a, **k):
        return "fail"
    monkeypatch.setattr(leerie, "_rerun_probe_verdict", at_assertion)
    probe = {"item_index": 0, "dir": str(pdir),
             "defect_files": ["acc/test_probe.py"],
             "assertion_quote": smp["assertion_quote"]}
    return st, staging, x, probe


def test_a_kept_rounds_recheck_reads_the_probes_the_round_measured(
        leerie, tmp_path, monkeypatch):
    """#1089: the round's own step runs each handed probe on its commit;
    the re-check after it, on that same commit, reads that measurement
    and runs no probe again — with the verdict the run would have given."""
    st, staging, x, probe = _kept_round_with_a_handed_probe(
        leerie, tmp_path, monkeypatch)
    caps = _caps(leerie, 3)
    runs = _spy(leerie, monkeypatch)
    step = asyncio.run(leerie._redrive_probe_runs(
        st, caps, staging, [probe], "redrive-r1g0-probes", rev=x))
    assert runs == [[1_000_000]]
    assert step[0]["verdict"] == "fail"
    assert "assert -1 == 5" in "\n".join(step[0]["messages"])
    assert _git(staging, "rev-parse", "HEAD") == x

    ver = asyncio.run(leerie._redrive_recheck_items(
        tmp_path / "leerie", st, caps, {}, {}, staging, [0]))

    assert runs == [[1_000_000]]
    assert ver == {0: {"unmet": True, "by": ["falsifier"],
                       "evidence": "add(2, 3) is -1",
                       "evidence_by": {"falsifier": "add(2, 3) is -1"}}}


PROBE_PASSES = ("from calc import add\n\n"
                "def test_zero():\n    assert add(0, 0) == 0\n")


def test_a_probe_several_items_share_runs_once_and_each_reads_its_verdict(
        leerie, tmp_path, monkeypatch):
    """#1377: a group handed 5 probes over 2 probe files — items 1 and 6
    saved one (passing on the commit), items 2, 4 and 9 another (failing at
    its quoted assertion), each in its own directory, the same bytes — runs
    each probe file once, not once per item, and every item reads the
    verdict and messages that one run gives."""
    cited = [(1, PROBE_PASSES), (2, PROBE), (4, PROBE), (6, PROBE_PASSES),
             (9, PROBE)]

    def world(base):
        base.mkdir()
        st, staging, x, _probe = _kept_round_with_a_handed_probe(
            leerie, base, monkeypatch)
        probes = []
        for i, body in cited:
            d = (st.run_dir / "acceptance" / "probes"
                 / f"i{i}-0123456789abcdef")
            (d / "acc").mkdir(parents=True)
            (d / "acc" / "test_probe.py").write_text(body)
            probes.append({"item_index": i, "dir": str(d),
                           "defect_files": ["acc/test_probe.py"],
                           "assertion_quote": body.splitlines()[-1].strip()})
        return st, staging, x, probes

    # Each item's probe run alone, in a run of its own: the verdict and
    # messages one run per item gave before #1377.
    alone = {}
    for n, (i, _body) in enumerate(cited):
        st_i, staging_i, x_i, probes_i = world(tmp_path / f"alone-{i}")
        alone.update(asyncio.run(leerie._redrive_probe_runs(
            st_i, _caps(leerie, 3), staging_i, probes_i[n:n + 1],
            "redrive-r1g0-probes", rev=x_i)))
    st, staging, x, probes = world(tmp_path / "group")
    runs = _spy(leerie, monkeypatch)
    got = asyncio.run(leerie._redrive_probe_runs(
        st, _caps(leerie, 3), staging, probes, "redrive-r1g0-probes", rev=x))
    assert runs == [[1_000_001, 1_000_002]]
    assert {i: r["verdict"] for i, r in got.items()} == {
        1: "pass", 2: "fail", 4: "fail", 6: "pass", 9: "fail"}
    assert got[1]["messages"] == got[6]["messages"] == []
    assert got[2]["messages"] == got[4]["messages"] == got[9]["messages"]
    assert "assert -1 == 5" in "\n".join(got[2]["messages"])
    assert got == alone
    # The record serves a later item's re-run of the same bytes on X.
    again = asyncio.run(leerie._redrive_probe_runs(
        st, _caps(leerie, 3), staging, probes[3:4], "recheck", rev=x))
    assert runs == [[1_000_001, 1_000_002]]
    assert again == {6: got[6]}


def test_a_set_repeated_in_one_evaluation_runs_once_and_answers_twice(
        leerie, tmp_path, monkeypatch):
    """The same set asked for twice in one evaluation is one measurement,
    never a set marked a twin of itself and left unmeasured."""
    st, staging, head, x, sets = _fixture(leerie, tmp_path)
    runs = _spy(leerie, monkeypatch)
    got = asyncio.run(leerie._evaluate_acceptance_sets(
        st, _caps(leerie, 3), str(staging), [sets[1], sets[1]], "round",
        rev=x))
    assert runs == [[2]]
    assert [(r["index"], r["passed"], r.get("unmeasured", False),
             r["failing_files"]) for r in got] == [
        (2, False, False, ["acc/test_control_2.py"])] * 2


def test_a_commit_on_record_prepares_nothing_and_keeps_the_order(
        leerie, tmp_path, monkeypatch):
    """Every caller is served by the evaluation itself: sets measured on
    the commit come back from the record, in the order asked, and only a
    set with no record there is run; with none left no tree is made."""
    st, staging, head, x, sets = _fixture(leerie, tmp_path)
    caps = _caps(leerie, 3)
    first = asyncio.run(leerie._evaluate_acceptance_sets(
        st, caps, str(staging), sets[:2], "redrive-r1g0", rev=x))
    runs = _spy(leerie, monkeypatch)
    mixed = asyncio.run(leerie._evaluate_acceptance_sets(
        st, caps, str(staging), [sets[2], sets[1], sets[0]], "recheck",
        rev=x))
    assert runs == [[3]]
    assert [(r["index"], r["passed"], r["sha"]) for r in mixed] == [
        (3, True, x), (2, False, x), (1, True, x)]
    assert mixed[1] == first[1]
    prepared: list[str] = []

    async def no_tree(st_, caps_, repo, wt, rev, **kw):
        prepared.append(rev)
        return "worktree_failed"
    monkeypatch.setattr(leerie, "_prepare_eval_tree", no_tree)
    again = asyncio.run(leerie._evaluate_acceptance_sets(
        st, caps, str(staging), sets, "again", rev="HEAD"))
    assert prepared == []
    assert runs == [[3]]
    assert again == [first[0], first[1], mixed[0]]


def test_the_gates_environment_control_measures_afresh(leerie, tmp_path,
                                                       monkeypatch):
    """`reuse=False` — the acceptance gate's pre-repair control, asking
    whether anything can be measured now — runs the set though its result
    on the commit is recorded, and the environment's answer is its own."""
    st, staging, head, x, sets = _fixture(leerie, tmp_path)
    caps = _caps(leerie, 3)
    asyncio.run(leerie._evaluate_acceptance_sets(
        st, caps, str(staging), sets[:1], "gate-initial", rev=x))

    async def no_tree(st_, caps_, repo, wt, rev, **kw):
        return "worktree_failed"
    monkeypatch.setattr(leerie, "_prepare_eval_tree", no_tree)
    (got,) = asyncio.run(leerie._evaluate_acceptance_sets(
        st, caps, str(staging), sets[:1], "gate-before", rev=x,
        reuse=False))
    assert (got["unmeasured"], got["unmeasured_reason"]) == (
        True, "worktree_failed")
    (kept,) = asyncio.run(leerie._evaluate_acceptance_sets(
        st, caps, str(staging), sets[:1], "gate-retry", rev=x))
    assert (kept["passed"], kept["sha"]) == (True, x)


def test_every_set_evaluation_goes_through_the_lookup(leerie):
    """Derivation guard (#1089): a set is run on a commit only through
    `_evaluate_acceptance_sets`, whose lookup serves what is recorded
    there. The one other runner of placed sets is the set audit's surrogate
    witness, on an independent fix's commit outside the run's history,
    which no evaluation records. The one evaluation that skips the lookup
    is the acceptance gate's pre-repair control."""
    tree = ast.parse(inspect.getsource(leerie))
    assert callers(tree, "_evaluate_acceptance_sets_inner") == {
        "_evaluate_acceptance_sets"}
    assert callers(tree, "_acceptance_run_placed") == {
        "_evaluate_acceptance_sets_inner", "_acceptance_audit_and_rewrite"}
    no_reuse = {fn.name for fn in ast.walk(tree)
                if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))
                for n in ast.walk(fn)
                if isinstance(n, ast.Call) and any(
                    k.arg == "reuse" and isinstance(k.value, ast.Constant)
                    and k.value.value is False for k in n.keywords)}
    assert no_reuse == {"_run_acceptance_gate_inner"}
