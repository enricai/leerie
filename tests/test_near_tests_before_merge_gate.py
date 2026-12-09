"""A round's near tests go before its worker's merge-check gate when they cost
less (DESIGN §8; issue #900).

One re-drive round paid about 59 minutes of merge-check gate — two production
builds and a re-ask that only reformatted code — before its near tests, about
3 minutes of test runs, rejected it for a break its worker's first commit
already had. Here the same shape runs for real: a real git repository, the
real acceptance gate and the real re-drive, a real pytest near stage and real
B* reruns, a real merge check (a script) whose recorded cost is what a build
records. Only `claude_p` (the workers), the broker cgroup and the host-pressure
gate are stubbed. `_ci_round_regressions` (every merge-check measurement of a
round's commit) and `_run_streaming` are observed through the real functions.
"""
from __future__ import annotations

import asyncio
import os
import sys
import types

sys.path.insert(0, os.path.dirname(__file__))
from tests.conftest import run_git_cwd_first_stdout as _git  # noqa: E402
from tests.test_kept_rounds_keep_merge_checks_green import (  # noqa: E402
    ITEMS, _redrive_world)
from tests.test_near_tests_first import (  # noqa: E402
    T, _gate_world, _spy_discovery)

# What a production build records: far above any near stage here.
BUILD_SEC = 900.0


def _spy_gate(leerie, monkeypatch) -> list[str]:
    """The labels of every merge-check measurement of a round's commit."""
    labels: list[str] = []
    real = leerie._ci_round_regressions

    async def spy(st, caps, staging, pre, post, *, label):
        labels.append(label)
        return await real(st, caps, staging, pre, post, label=label)
    monkeypatch.setattr(leerie, "_ci_round_regressions", spy)
    return labels


def _spy_runs(leerie, monkeypatch) -> list[tuple[str, str]]:
    runs: list[tuple[str, str]] = []
    real = leerie._run_streaming

    async def spy(cmd, **kw):
        runs.append((str(kw.get("label") or ""), " ".join(cmd)))
        return await real(cmd, **kw)
    monkeypatch.setattr(leerie, "_run_streaming", spy)
    return runs


# --- the acceptance gate ------------------------------------------------------

def _acceptance(leerie, tmp_path, monkeypatch, *, build_sec: float):
    """a79384a4's round 1 (test_near_tests_first) with a gating merge check
    recorded at `build_sec`: round 1 fixes its held-out case and breaks
    test_mul, which imports what it edited; round 2 fixes both."""
    st, staging, start = _gate_world(leerie, tmp_path)
    script = tmp_path / "build.py"
    script.write_text("import sys\nsys.exit(0)\n")
    st.data["ci_parity"] = {
        "baseline_done": True, "base_sha": start, "prepare_sec": 0.0,
        "checks": [{"id": "build", "kind": "build", "cwd": ".", "env": [],
                    "prerequisites": [], "requires": [], "strict_argv": [],
                    "argv": [sys.executable, str(script)], "selected": True,
                    "gate": "plain",
                    "base": {"rc": 0, "wall_sec": build_sec}}]}
    st.save()

    def break_mul(p):
        (p / "calc.py").write_text(
            T.FIXED + "\n\ndef mul(a, b):\n    return a + b\n")
        T._git(p, "commit", "-qam", "conformer: fix add, break mul")

    def fix_both(p):
        (p / "calc.py").write_text(
            T.FIXED + "\n\ndef mul(a, b):\n    return a * b\n")
        T._git(p, "commit", "-qam", "conformer: fix add")
    caps = T._caps(leerie, 5)
    caps["confirm_intermittent_repeats"] = 2
    monkeypatch.setattr(leerie, "_host_cpu_psi", lambda *a, **k: 0.0)
    monkeypatch.setattr(leerie, "_cgroup_create", lambda *a, **k: None)
    monkeypatch.setattr(leerie, "claude_p", T.Workers([break_mul, fix_both]))
    gate_labels = _spy_gate(leerie, monkeypatch)
    runs = _spy_runs(leerie, monkeypatch)
    asyncio.run(leerie._run_acceptance_gate(st.run_dir, st, caps, T.MODELS,
                                            T.EFFORTS))
    return st, gate_labels, runs


def test_an_acceptance_round_its_near_tests_reject_pays_no_merge_check(
        leerie, tmp_path, monkeypatch):
    st, gate_labels, runs = _acceptance(leerie, tmp_path, monkeypatch,
                                        build_sec=BUILD_SEC)
    gate = st.data["acceptance"]["gate"]
    r1, r2 = gate["rounds"]
    # Rejected on its near test, confirmed under B*.
    assert r1["rolled_back"] is True
    assert [i.split(" :: ")[0] for i in r1["ratchet"]["new_failures"]] == [
        "test_mul.py"]
    # Before any merge check was measured on its commit, and nobody re-asked.
    assert not [lab for lab in gate_labels
                if lab.startswith("acceptance-r1")], gate_labels
    assert "merge_check_reasks" not in r1
    assert "merge_checks" not in r1["ratchet"]
    # Round 2's near tests held: its gate ran once on its commit, and the
    # ratchet read it rather than measure again.
    assert gate_labels == ["acceptance-r2"]
    assert not r2.get("rollback_reason")
    assert r2["ratchet"]["merge_checks"]["post_sha"] == r2["sha"]
    assert r2["ratchet"]["merge_checks"]["broke"] == []
    # Its near stage ran once, before the gate, and was the verdict's: the
    # near test is run once in round 2, the far one once by its closure.
    r2_runs = [c for lab, c in runs if lab.startswith("acceptance-r2-")
               and "install" not in lab and "discovery" not in lab]
    assert sum("test_mul" in c for c in r2_runs) == 1, r2_runs
    assert sum("test_far" in c for c in r2_runs) == 1, r2_runs


def test_merge_checks_recorded_cheaper_keep_the_gate_first(
        leerie, tmp_path, monkeypatch):
    # Near tests recorded at more than the merge checks wait for them, as
    # before: the gate measures round 1's commit, then its tests reject it.
    st, gate_labels, _runs = _acceptance(leerie, tmp_path, monkeypatch,
                                         build_sec=0.0)
    r1 = st.data["acceptance"]["gate"]["rounds"][0]
    assert gate_labels[0] == "acceptance-r1"
    assert r1["rolled_back"] is True
    assert [i.split(" :: ")[0] for i in r1["ratchet"]["new_failures"]] == [
        "test_mul.py"]


# --- the delivery re-drive --------------------------------------------------

CALC = "def add(a, b):\n    return a + b\n"
# Recorded at about a second: a near stage dearer than checks recorded at
# none, far cheaper than a build.
TEST_CALC = ("import time\n\nfrom calc import add\n\n\ndef test_add():\n"
             "    time.sleep(1)\n    assert add(2, 3) == 5\n")
TEST_OTHER = "def test_other():\n    assert True\n"


def _redrive_setup(leerie, tmp_path, monkeypatch, *, build_sec: float):
    """A re-drive world whose start has calc.py, test_calc.py (importing it)
    and test_other.py measured, and its merge checks green and recorded at
    `build_sec` each. Returns it and the start's IDs."""
    real_ids = leerie._redrive_test_ids
    w = _redrive_world(leerie, tmp_path, monkeypatch, [])
    monkeypatch.setattr(leerie, "_redrive_test_ids", real_ids)
    cfg = w.repo / ".leerie" / "config.toml"
    cfg.write_text(cfg.read_text()
                   + 'test = "python3 -m pytest -q -p no:cacheprovider"\n')
    (w.staging / "calc.py").write_text(CALC)
    (w.staging / "test_calc.py").write_text(TEST_CALC)
    (w.staging / "test_other.py").write_text(TEST_OTHER)
    _git(w.staging, "add", "-A")
    _git(w.staging, "commit", "-qm", "calc and its tests")
    # The group's start, measured: every file's duration recorded.
    start = asyncio.run(leerie._redrive_test_ids(w.st, w.caps, w.staging,
                                                 "start-ids"))
    assert start is not None and start["ids"] == []
    # The merge checks measured on that tree; then what builds record.
    assert asyncio.run(leerie._run_ci_parity_final(w.dir, w.st, w.caps)) == []
    for got in w.st.data["ci_parity"]["measured"].values():
        got["prepare_sec"] = 0.0
        for res in got["results"].values():
            res["wall_sec"] = build_sec
    w.st.save()
    return w, start


def _break_add(w) -> None:
    (w.staging / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    _git(w.staging, "commit", "-qam", "fix: add, broken")


def _redrive(leerie, tmp_path, monkeypatch, *, build_sec: float):
    """A re-drive whose group's commit breaks test_calc, a test importing
    what it changed."""
    w, _start = _redrive_setup(leerie, tmp_path, monkeypatch,
                               build_sec=build_sec)
    w.edits = [_break_add]
    gate_labels = _spy_gate(leerie, monkeypatch)
    discovery = _spy_discovery(types.SimpleNamespace(leerie=leerie),
                               monkeypatch)
    w.run()
    g1 = w.st.data["delivery_redrive"]["rounds"][0]["groups"][0]
    return w, g1, gate_labels, discovery


def test_a_redrive_group_its_near_tests_reject_pays_no_merge_check(
        leerie, tmp_path, monkeypatch):
    w, g1, gate_labels, discovery = _redrive(leerie, tmp_path, monkeypatch,
                                             build_sec=BUILD_SEC)
    assert g1["rolled_back"] is True
    assert [i.split(" :: ")[0] for i in g1["new_failures"]] == [
        "test_calc.py"]
    # No merge check measured its commit, nobody was re-asked, and its
    # closure and discovery never ran.
    assert gate_labels == [], gate_labels
    assert "merge_check_reasks" not in g1
    assert not [c for c in discovery
                if str(c.get("label") or "").startswith("redrive-r1g0")]
    # The test it broke goes to the next group as a control.
    keys = {n["key"] for n in
            w.st.data["delivery_redrive"]["pending_controls"]}
    assert any(k.startswith("test_calc.py") for k in keys), keys


def test_a_redrive_group_whose_merge_checks_cost_less_is_gated_first(
        leerie, tmp_path, monkeypatch):
    w, g1, gate_labels, _d = _redrive(leerie, tmp_path, monkeypatch,
                                      build_sec=0.0)
    assert g1["rolled_back"] is True
    assert [i.split(" :: ")[0] for i in g1["new_failures"]] == [
        "test_calc.py"]
    assert gate_labels[:1] == ["redrive-r1g0"], gate_labels


def test_a_run_test_follow_up_its_near_tests_reject_pays_no_merge_check(
        leerie, tmp_path, monkeypatch):
    """The same-round follow-up is a worker session with its own gate: its
    near tests go first there too, and a break they confirm is recorded as
    its commit's near stage, with no merge check measured and nobody
    re-asked."""
    w, start = _redrive_setup(leerie, tmp_path, monkeypatch,
                              build_sec=BUILD_SEC)
    pre = _git(w.staging, "rev-parse", "HEAD")
    w.edits = [_break_add]
    gate_labels = _spy_gate(leerie, monkeypatch)
    ge: dict = {}
    licensed = [("test_other.py :: test_other.test_other",
                 {"file": "test_other.py", "item_index": 0})]
    label = "redrive-r1g0"
    head = asyncio.run(leerie._redrive_run_test_change(
        w.dir, w.st, w.caps, {"implementer": "sonnet"}, w.staging, ["s1"],
        licensed, ITEMS, ge, effort="low", label=label, pre_sha=pre,
        post_sha=pre,
        near_first=lambda: leerie._near_before_gate(
            w.st, w.caps, w.staging, pre, start, label=label,
            log_path=w.st.run_dir / "logs" / leerie._REDRIVE_LOG)))
    rtc = ge["run_test_change"]
    assert head == _git(w.staging, "rev-parse", "HEAD") != pre
    assert rtc["near"]["post_sha"] == head
    assert [i.split(" :: ")[0] for i in rtc["near"]["verdict"]["new"]] == [
        "test_calc.py"]
    assert gate_labels == [], gate_labels
    assert "merge_checks" not in rtc
    assert "merge_check_reasks" not in rtc
