"""A round's held-out discovery runs only on a round its other checks kept
(DESIGN §8 *A round's held-out discovery runs only on a round its other
checks kept*; issue #1045).

A round's held-out measurement was one call: each set's plain run, its B*
vote, and up to ten discovery reruns of every defect file whose held cases
passed. All of it ran before the round's other checks, so a round a check
of minutes rejected had already paid ~50 minutes of measurement, most of it
discovery, on a commit then discarded. Discovery only adds failures, so it
can only reject a round: it now waits for the round's other checks, and runs
on a round they kept.

Real git, real pytest, the real acceptance gate and the real evaluation
tree; only `claude_p` (the workers) and the host's pressure readings are
stubbed. The re-drive's evaluator is World's stub, as in every re-drive
test, with the real ordering around it.
"""
from __future__ import annotations

import asyncio
import json
import shutil
from pathlib import Path

import pytest

from tests.conftest import run_git_cwd_first_stdout as _git
from tests.test_acceptance_gate import (FIXED, _caps, _make_sets,
                                        _repo, _st, _staging)
from tests.test_acceptance_held_case_intermittent import (REL, _base_for,
                                                          _Counter, _set)
from tests.test_acceptance_held_case_intermittent import _caps as _icaps
from tests.test_acceptance_held_case_intermittent import _repo as _irepo
from tests.test_acceptance_held_case_intermittent import _st as _ist
from tests.test_delivery_ratchet import (EFFORTS, ITEMS, MODELS, Workers,
                                         _judged_before)
from tests.test_delivery_redrive import DEFECT, World
from tests.test_round_charge_pause import _pause_like_main
from tests.test_round_charge_refund import _reload_world


@pytest.fixture(autouse=True)
def _quiet(leerie, monkeypatch):
    monkeypatch.setattr(leerie, "_host_cpu_psi", lambda *a, **k: 0.0)

    async def gate(caps, **_kw):
        return {"waited_sec": 0.0, "timed_out": False, "psi": 0.0,
                "readable": True}
    monkeypatch.setattr(leerie, "_confirm_gate", gate)

    async def unchanged(st, caps, models, efforts, staging, final, sha,
                        **_kw):
        return final
    monkeypatch.setattr(leerie, "_acceptance_audit_and_rewrite", unchanged)
    leerie._DEPS_INSTALLED.clear()
    yield
    leerie._DEPS_INSTALLED.clear()


# --- the measurement -------------------------------------------------------

CONTROL_REL = "acc/test_control_1.py"


def _measure(leerie, st, repo, sets, caps, label, *, deferred):
    async def go():
        if deferred:
            with leerie._discovery_deferred():
                return await leerie._evaluate_acceptance_sets(
                    st, caps, str(repo), sets, label)
        return await leerie._evaluate_acceptance_sets(
            st, caps, str(repo), sets, label)
    return asyncio.run(go())


def test_a_deferred_measurement_runs_no_discovery_and_owes_it(
        leerie, tmp_path):
    """Pass, then fail: the plain run passes the held case, so a measurement
    that discovers finds it failing on its first rerun. Deferred, the set is
    run once, reads passing for now, owes its rerun and is recorded as no
    verdict; the deferred discovery then runs that rerun, against the
    recorded measurement, and gives the verdict a measurement that
    discovers gives."""
    repo, own = _irepo(tmp_path)
    st = _ist(leerie, tmp_path, repo, own)
    marker = _Counter(st.run_dir, "runs")
    s_, cid = _set(leerie, st, repo, marker, _base_for("PF"))
    caps = _icaps(leerie)
    (res,) = _measure(leerie, st, repo, [s_], caps, "gate-r1", deferred=True)
    assert marker.read_text() == "1"            # the plain run alone
    assert res["passed"] is True and res["failing_files"] == []
    assert "discovery" not in res
    assert res["discovery_deferred"]["files"] == [REL]
    assert res["discovery_deferred"]["state"]["ran"] == [REL, CONTROL_REL]
    # Owed reruns are no verdict: nothing is recorded for the commit.
    assert leerie._heldout_results_on(st, [s_], res["sha"]) == {}
    # What a resume reads: the result as `state.json` keeps it.
    res = json.loads(json.dumps(res))
    (done,) = asyncio.run(leerie._acceptance_discover_deferred(
        st, caps, [s_], [res], "gate-r1"))
    # Each evaluation's private temp directory starts empty, so the seeded
    # sequence starts again: its first rerun passes as the plain run did,
    # its second fails.
    assert marker.read_text() == "2"
    assert done["passed"] is False and done["failing_files"] == [REL]
    assert done["failing_cases"] == {REL: [cid]}
    assert done["failing_basis"] == {REL: "held_case"}
    assert done["discovery"]["found"] == [REL]
    assert done["discovery"]["repeats_run"] == 2
    assert "discovery_deferred" not in done and done["sha"] == res["sha"]
    # Now it is the set's verdict on that commit.
    assert leerie._heldout_results_on(st, [s_], res["sha"]) == {1: done}


def test_two_sets_holding_the_same_inputs_are_measured_and_discovered_once(
        leerie, tmp_path, monkeypatch):
    """#1377: a set's result is a fact about what it holds, not its index.
    Two sets with the same files, bytes and held cases are one plain run
    and one owed discovery, and each takes that verdict as its own."""
    repo, own = _irepo(tmp_path)
    st = _ist(leerie, tmp_path, repo, own)
    marker = _Counter(st.run_dir, "runs")
    s_, cid = _set(leerie, st, repo, marker, _base_for("PF"))
    twin = {**s_, "index": 2}
    caps = _icaps(leerie)
    res = _measure(leerie, st, repo, [s_, twin], caps, "gate-r1",
                   deferred=True)
    assert marker.read_text() == "1"            # one plain run, not two
    assert [r["index"] for r in res] == [1, 2]
    assert res[1] == {**res[0], "index": 2}
    discovered: list[int] = []
    real = leerie._acceptance_set_discover

    async def spy(st_, caps_, wt, set_, *a, **kw):
        discovered.append(set_["index"])
        return await real(st_, caps_, wt, set_, *a, **kw)
    monkeypatch.setattr(leerie, "_acceptance_set_discover", spy)
    done = asyncio.run(leerie._acceptance_discover_deferred(
        st, caps, [s_, twin], json.loads(json.dumps(res)), "gate-r1"))
    assert discovered == [1]
    assert [(d["index"], d["passed"], d["failing_files"]) for d in done] == [
        (1, False, [REL]), (2, False, [REL])]
    assert done[1] == {**done[0], "index": 2}
    assert done[0]["failing_cases"] == {REL: [cid]}


def test_deferred_then_discovered_is_the_verdict_measured_whole(
        leerie, tmp_path):
    """A set whose plain run and every rerun pass, measured both ways, gives
    the same result field for field, but the commit it names: what the
    deferred discovery adds is exactly what a measurement that discovers
    records."""
    def whole_and_split(pattern):
        out = []
        for deferred in (False, True):
            base = tmp_path / f"{pattern}-{deferred}"
            base.mkdir()
            repo, own = _irepo(base)
            st = _ist(leerie, base, repo, own)
            s_, _cid = _set(leerie, st, repo, _Counter(st.run_dir, "runs"),
                            _base_for(pattern))
            (res,) = _measure(leerie, st, repo, [s_], _icaps(leerie),
                              "gate-r1", deferred=deferred)
            if deferred:
                (res,) = asyncio.run(leerie._acceptance_discover_deferred(
                    st, _icaps(leerie), [s_], [res], "gate-r1"))
            out.append({k: v for k, v in res.items() if k != "sha"})
        return out
    whole, split = whole_and_split("PPPPPPPPPPP")
    assert split == whole
    assert whole["passed"] is True and whole["discovery"]["repeats_run"] == 10


def test_an_unmeasured_set_is_discovered_at_once(leerie, tmp_path):
    """A set its plain run leaves with no verdict is discovered as it is
    measured, deferred or not: what discovery finds can make it measured,
    which changes the sets a round's progress is counted over. Here the
    control fails once and then passes (B* types it resource-affected, the
    set unmeasured) while the held case passes its plain run and fails its
    first rerun."""
    repo, own = _irepo(tmp_path)
    st = _ist(leerie, tmp_path, repo, own)
    marker = _Counter(st.run_dir, "runs")
    s_, cid = _set(leerie, st, repo, marker, _base_for("PF"))
    (Path(s_["dir"]) / CONTROL_REL).write_text(
        "import os, pathlib\n\n"
        "def test_control():\n"
        "    m = pathlib.Path(os.environ['TMPDIR'], 'ctl-runs')\n"
        "    n = int(m.read_text()) if m.exists() else 0\n"
        "    m.write_text(str(n + 1))\n"
        "    assert n > 0\n")
    (res,) = _measure(leerie, st, repo, [s_], _icaps(leerie), "gate-r1",
                      deferred=True)
    assert "discovery_deferred" not in res
    assert res["discovery"]["found"] == [REL]
    assert res["unmeasured"] is False and res["failing_files"] == [REL]
    assert res["failing_cases"] == {REL: [cid]}


def test_a_rejected_rounds_results_say_the_reruns_did_not_run(leerie):
    res = [{"index": 1, "passed": True,
            "discovery_deferred": {"files": ["a.py"], "state": {"ran": []}}},
           {"index": 2, "passed": False, "failing_files": ["b.py"]}]
    assert leerie._acceptance_discovery_not_run(res, "fixed nothing") == [
        {"index": 1, "passed": True,
         "discovery_deferred": {"files": ["a.py"], "not_run": "fixed nothing"}},
        {"index": 2, "passed": False, "failing_files": ["b.py"]}]


def test_a_tree_that_cannot_be_prepared_leaves_discovery_unfinished(
        leerie, tmp_path, monkeypatch):
    repo, own = _irepo(tmp_path)
    st = _ist(leerie, tmp_path, repo, own)
    s_, _cid = _set(leerie, st, repo, _Counter(st.run_dir, "runs"),
                    _base_for("PF"))
    (res,) = _measure(leerie, st, repo, [s_], _icaps(leerie), "gate-r1",
                      deferred=True)

    async def broken(*a, **k):
        return "deps_failed"
    monkeypatch.setattr(leerie, "_prepare_eval_tree", broken)
    (done,) = asyncio.run(leerie._acceptance_discover_deferred(
        st, _icaps(leerie), [s_], [res], "gate-r1"))
    assert done["discovery"]["incomplete"] is True
    assert done["discovery"]["reason"] == "deps_failed"
    assert done["discovery"]["repeats_run"] == 0
    assert leerie._acceptance_discovery_stopped_short(done["discovery"])


# --- the acceptance gate ----------------------------------------------------

def _held_sets(leerie, st, staging, n):
    """`_make_sets`' sets with their defect case held, its ID read from a
    real failing run on the buggy tree as validation reads it."""
    sets = _make_sets(leerie, st, n)
    rel = sets[0]["defect_files"][0]
    src = Path(sets[0]["dir"]) / rel
    (staging / rel).parent.mkdir(parents=True, exist_ok=True)
    (staging / rel).write_text(src.read_text())
    obs: dict = {}
    try:
        v = asyncio.run(leerie._run_acceptance_file(
            st, _caps(leerie, n), str(staging), rel,
            st.run_dir / "logs" / "own-start.log", "own-start",
            validating=True, observed=obs))
    finally:
        (staging / rel).unlink()
        shutil.rmtree(staging / rel.split("/")[0])
    assert v is False and len(obs["failing_cases"]) == 1
    for s_ in sets:
        d = s_["defect_files"][0]
        s_["base_failing_cases"] = {d: [obs["failing_cases"][0].replace(
            rel, d)]}
    return sets


def _gate_world(leerie, tmp_path, monkeypatch, fixers, *, regress=None,
                n_sets=1, repeats=2):
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head, working_branch="main",
             required_items=ITEMS)
    staging = _staging(st, repo)
    start = _git(staging, "rev-parse", "HEAD")
    st.data["delivery_gate"] = {"judged_before": _judged_before(start, [])}
    st.data["acceptance"] = {"sets": _held_sets(leerie, st, staging, n_sets)}
    st.save()
    caps = {**_caps(leerie, n_sets), "acceptance_intermittent_repeats":
            repeats}
    events: list[str] = []
    w = Workers(fixers, regress=regress or {})

    async def workers(**kw):
        events.append(f"worker {kw['sid']}")
        return await w(**kw)
    real_run = leerie._run_acceptance_file

    async def run(st_, caps_, tree, rel, log_path, label, **kw):
        events.append(f"run {label} {rel}")
        return await real_run(st_, caps_, tree, rel, log_path, label, **kw)
    monkeypatch.setattr(leerie, "claude_p", workers)
    monkeypatch.setattr(leerie, "_run_acceptance_file", run)
    asyncio.run(leerie._run_acceptance_gate(st.run_dir, st, caps, MODELS,
                                            EFFORTS))
    return st, staging, events


def _discover_runs(events, label):
    return [e for e in events
            if e.startswith(f"run acceptance-{label}-discover")]


def test_a_round_its_ratchet_rejects_pays_no_discovery(
        leerie, tmp_path, monkeypatch):
    """Round 1 fixes the case but regresses a met item (the read rejects
    it); round 2 fixes it cleanly. Round 1's sets ran their plain runs and
    no discovery rerun; round 2's ran every round of discovery, after its
    ratchet's read."""
    from tests.test_delivery_ratchet import _fix, _hedge_and_fix
    st, staging, events = _gate_world(
        leerie, tmp_path, monkeypatch, [_hedge_and_fix, _fix],
        regress={1: [[1], [], [1]]})
    r1, r2 = st.data["acceptance"]["gate"]["rounds"]
    assert r1["rolled_back"] is True
    assert r1["rollback_reason"] == "regressed a previously met required item"
    # Plain runs, then nothing: not one discovery rerun on round 1.
    assert [e for e in events if e.startswith("run acceptance-gate-r1 ")] \
        == ["run acceptance-gate-r1 acc/test_defect_1.py",
            "run acceptance-gate-r1 acc/test_control_1.py"]
    assert _discover_runs(events, "gate-r1") == []
    (res1,) = r1["results"]
    assert res1["passed"] is True and "discovery" not in res1
    assert res1["discovery_deferred"] == {
        "files": ["acc/test_defect_1.py"],
        "not_run": "regressed a previously met required item"}
    # Round 2: kept, its discovery run in full, after its ratchet's read.
    assert not r2.get("rollback_reason")
    assert _discover_runs(events, "gate-r2") == [
        "run acceptance-gate-r2-discover1 acc/test_defect_1.py",
        "run acceptance-gate-r2-discover2 acc/test_defect_1.py"]
    read = events.index("worker delivery_ratchet-acceptance-r2-p0-s0")
    assert events.index(_discover_runs(events, "gate-r2")[0]) > read
    (res2,) = r2["results"]
    assert res2["passed"] is True and "discovery_deferred" not in res2
    assert res2["discovery"]["repeats_run"] == 2
    assert res2["discovery"]["found"] == []
    gate = st.data["acceptance"]["gate"]
    assert gate["final"] == r2["results"]
    assert leerie._heldout_results_on(
        st, st.data["acceptance"]["sets"], r2["sha"]) == {1: res2}


# The fix subtracts only on the second run of an evaluation (each starts
# with an empty private temp directory): the round's plain runs pass (the
# defect first, then the control, which reads 0 either way), and only
# discovery's second rerun, in its own evaluation, shows the defect again.
FLAKY = ("import os, pathlib\n\n"
         "def add(a, b):\n"
         "    m = pathlib.Path(os.environ['TMPDIR'], 'calc-runs')\n"
         "    n = int(m.read_text()) if m.exists() else 0\n"
         "    m.write_text(str(n + 1))\n"
         "    return a + b if n != 1 else a - b\n")


def test_discovery_on_a_kept_round_can_still_roll_it_back(
        leerie, tmp_path, monkeypatch):
    def flaky(staging: Path):
        (staging / "calc.py").write_text(FLAKY)
        _git(staging, "commit", "-qam", "conformer: fix add, mostly")

    def clean(staging: Path):
        (staging / "calc.py").write_text(FIXED)
        _git(staging, "commit", "-qam", "conformer: fix add")
    st, staging, events = _gate_world(leerie, tmp_path, monkeypatch,
                                      [flaky, clean])
    r1, r2 = st.data["acceptance"]["gate"]["rounds"]
    # Its plain runs passed and every other check kept it ...
    assert r1["ratchet"]["regressed"] == []
    read = events.index("worker delivery_ratchet-acceptance-r1-p0-s0")
    assert events.index(_discover_runs(events, "gate-r1")[0]) > read
    # ... then discovery found the held case failing on its second rerun,
    # and the round's verdict, taken again, fixed nothing.
    assert _discover_runs(events, "gate-r1") == [
        "run acceptance-gate-r1-discover1 acc/test_defect_1.py",
        "run acceptance-gate-r1-discover2 acc/test_defect_1.py"]
    (res1,) = r1["results"]
    assert res1["failing_files"] == ["acc/test_defect_1.py"]
    assert res1["discovery"]["found"] == ["acc/test_defect_1.py"]
    assert r1["fixed_cases"] == []
    assert r1["rollback_reason"] == "fixed no failing case"
    assert r1["rolled_back"] is True
    # Rolled back, its kept-ratchet evidence never recorded; round 2 kept.
    assert not r2.get("rollback_reason")
    assert st.data["delivery_ratchet"]["evidence"]["0"]["sha"] == r2["sha"]
    assert (staging / "calc.py").read_text() == FIXED


# --- the delivery re-drive --------------------------------------------------

def _redrive(leerie, tmp_path, monkeypatch, edits, *, found=False,
             paused_at_settle=False):
    """World's re-drive with its evaluator owing discovery on a group's own
    measurement, as the real one does, and the deferred discovery observed:
    `found` makes it find the defect case failing. `paused_at_settle`:
    leerie's own rate-limit pause cuts the first group off as it settles,
    after every step of its verdict is on record, and the run resumes as
    `main()` would resume it."""
    w = World(leerie, tmp_path)
    w.install(monkeypatch)
    stub = leerie._evaluate_acceptance_sets
    measured: list[tuple[str, bool]] = []

    async def evaluate(st, caps, tree, sets, label, *, rev="HEAD",
                       confirm=True):
        owed = leerie._DISCOVERY_DEFERRED.get()
        measured.append((label, owed))
        out = await stub(st, caps, tree, sets, label, rev=rev,
                         confirm=confirm)
        if owed:
            for r in out:
                r["discovery_deferred"] = {"files": [DEFECT],
                                           "state": {"ran": [DEFECT]}}
        return out
    discovered: list[str] = []

    async def discover(st, caps, sets, results, label):
        discovered.append(label)
        out = []
        for r in results:
            r = {k: v for k, v in r.items() if k != "discovery_deferred"}
            if found and DEFECT not in r["failing_files"]:
                r.update(passed=False, failing_files=[*r["failing_files"],
                                                      DEFECT])
            out.append(r)
        return out
    monkeypatch.setattr(leerie, "_evaluate_acceptance_sets", evaluate)
    monkeypatch.setattr(leerie, "_acceptance_discover_deferred", discover)
    w.edits = list(edits)
    if paused_at_settle:
        settle = leerie._settle_redrive_group
        pauses = {"left": 1}

        async def paused(*a, **k):
            if pauses["left"]:
                pauses["left"] -= 1
                raise leerie.RateLimitedExit(None, "rate limited")
            return await settle(*a, **k)
        monkeypatch.setattr(leerie, "_settle_redrive_group", paused)
        with pytest.raises(leerie.RateLimitedExit):
            w.run()
        _pause_like_main(leerie, w, "rate_limit")
        _reload_world(leerie, w, tmp_path)
    w.run()
    return w, measured, discovered


def test_a_redrive_group_rejected_first_pays_no_discovery(
        leerie, tmp_path, monkeypatch):
    """Fixing the defect broke the control: the group is worse on its plain
    verdict, rolled back, and its sets' discovery never runs."""
    w, measured, discovered = _redrive(
        leerie, tmp_path, monkeypatch,
        [lambda w: w.write("export const a = 1; // FIXED BROKE\n"),
         lambda w: w.write("export const a = 1; // FIXED\n")])
    g1, g2 = (r["groups"][0]
              for r in w.st.data["delivery_redrive"]["rounds"])
    assert g1["worse"] and g1["rolled_back"]
    assert g1["discovery_not_run"] == ["set 1"]
    # The group's own measurement deferred it; the start's did not.
    assert ("redrive-r1g0", True) in measured
    assert ("redrive-start", False) in measured
    assert "redrive-r1g0" not in discovered
    # The next group was kept: its discovery ran, once.
    assert not g2.get("rolled_back") and "discovery_not_run" not in g2
    assert discovered == ["redrive-r2g0", "redrive-r2g0-held"]


def test_a_redrive_groups_discovery_can_roll_it_back(
        leerie, tmp_path, monkeypatch):
    """Kept on its plain verdict and every other check, the group's
    discovery finds the defect case failing again: its verdict, taken
    again, fixed nothing, and it is rolled back."""
    w, _measured, discovered = _redrive(
        leerie, tmp_path, monkeypatch,
        [lambda w: w.write("export const a = 1; // FIXED\n")], found=True)
    g1 = w.st.data["delivery_redrive"]["rounds"][0]["groups"][0]
    assert discovered[0] == "redrive-r1g0"
    assert g1["fixed_cases"] == [] and g1["zero_progress"] is True
    assert g1["rolled_back"] is True
    assert "discovery_not_run" not in g1


def test_a_redrive_groups_discovery_is_read_from_its_record_on_resume(
        leerie, tmp_path, monkeypatch):
    """A group whose discovery ran and was recorded (`discover@<commit>`)
    and that a pause then cut off is finished from its record: the resume
    reads that discovery, never runs it again, and keeps the group."""
    w, measured, discovered = _redrive(
        leerie, tmp_path, monkeypatch,
        [lambda w: w.write("export const a = 1; // FIXED\n")],
        paused_at_settle=True)
    rec = w.st.data["delivery_redrive"]
    assert rec["done"] and "in_flight" not in rec
    g1 = rec["rounds"][0]["groups"][0]
    assert not g1.get("rolled_back") and g1["fixed_cases"]
    # Run once, before the pause; the resume measured nothing again either.
    assert discovered == ["redrive-r1g0", "redrive-r1g0-held"]
    assert [m for m in measured if m[0] == "redrive-r1g0"] == [
        ("redrive-r1g0", True)]
    assert "FIXED" in w.a_text("HEAD")
    w.st.release_lock()
