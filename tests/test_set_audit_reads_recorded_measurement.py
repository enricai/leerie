"""The set audit reads the set's measurement; it never takes it again
(DESIGN §8 *The audit reads the set's measurement; it never takes it
again*, issue #1053).

A held-out set's outcome on a commit is a measurement. After the repair
rounds the gate has recorded each still-failing set's result on the audited
commit (`heldout_results`), the rewrite's re-judgement records the rewritten
set's, and the surrogate witness has just run the set in its view. The audit,
the re-audit and the witness audit take their failing cases and runner
messages from those results; no held-out file runs for them. The checkout the
sets are staged in for the read-only auditor is made once per commit and
nothing is installed in it.

Real git repositories, the real pytest runner and the real sandbox; only
`claude_p` is stubbed.
"""
from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest

from tests.test_acceptance_gate import CONTROL_TEST, FIXED, _caps
from tests.test_acceptance_set_audit import (EFFORTS, MODELS, OVERSPECIFIED,
                                             OVERSPECIFIED_LINE, Workers, _audit_on_rev,
                                             _good_rewrite, _set, _setup,
                                             _typed)


@pytest.fixture(autouse=True)
def _fast(leerie, monkeypatch):
    leerie._DEPS_INSTALLED.clear()
    monkeypatch.setattr(leerie, "_host_cpu_psi", lambda *a, **k: 0.0)
    yield
    leerie._DEPS_INSTALLED.clear()


class Spy:
    """Every held-out file run (by label), every dependency install (by
    tree) and every helper checkout added (by path)."""

    def __init__(self, leerie, monkeypatch):
        self.runs: list[str] = []
        self.installs: list[str] = []
        self.adds: list[str] = []
        run_file = leerie._run_acceptance_file
        deps = leerie._ensure_worktree_deps
        add = leerie._worktree_add_detached_async

        async def _run_file(st, caps, tree, rel, log_path, label, **kw):
            self.runs.append(label)
            return await run_file(st, caps, tree, rel, log_path, label, **kw)

        async def _deps(wt, *a, **kw):
            self.installs.append(str(wt))
            return await deps(wt, *a, **kw)

        async def _add(st, wt, rev, **kw):
            self.adds.append(str(wt))
            return await add(st, wt, rev, **kw)
        monkeypatch.setattr(leerie, "_run_acceptance_file", _run_file)
        monkeypatch.setattr(leerie, "_ensure_worktree_deps", _deps)
        monkeypatch.setattr(leerie, "_worktree_add_detached_async", _add)

    def runs_of(self, prefix: str) -> list[str]:
        return [r for r in self.runs if r.startswith(prefix)]

    def audit_trees(self, paths: list[str]) -> list[str]:
        return [p for p in paths
                if "acceptance-audit" in os.path.basename(p)]


def _gate(leerie, st, staging, sha, sets):
    """The gate's measurement of `sets` on `sha`, recorded as the gate
    records it."""
    res = asyncio.run(leerie._evaluate_acceptance_sets(
        st, _caps(leerie, 1), str(staging), sets, "gate-initial", rev=sha))
    assert all(not r["passed"] and not r.get("unmeasured") for r in res)
    return res


def _still_failing_rewrite(kw):
    """A rewrite valid at the own start that still fails the integrated
    tree: the re-audit has a failing case to read."""
    wt = Path(kw["cwd"])
    (wt / "acc2").mkdir(exist_ok=True)
    (wt / "acc2" / "test_defect_r.py").write_text(OVERSPECIFIED)
    (wt / "acc2" / "test_control_r.py").write_text(CONTROL_TEST)
    return {"files": [
        {"path": "acc2/test_defect_r.py", "kind": "defect",
         "cases": ["sums through add"], "failure_mode": "assertion"},
        {"path": "acc2/test_control_r.py", "kind": "control",
         "cases": ["zero"], "failure_mode": "assertion"}]}


def test_the_audit_and_the_reaudit_read_the_recorded_results(
        leerie, tmp_path, monkeypatch):
    repo, head, st, staging, sha = _setup(leerie, tmp_path, OVERSPECIFIED)
    s1 = st.data["acceptance"]["sets"][0]
    (gate,) = _gate(leerie, st, staging, sha, [s1])
    spy = Spy(leerie, monkeypatch)
    w = Workers(audit=lambda kw, n: _typed(kw),
                rewrite=_still_failing_rewrite)
    monkeypatch.setattr(leerie, "claude_p", w)
    asyncio.run(leerie._acceptance_audit_and_rewrite(
        st, _caps(leerie, 1), MODELS, EFFORTS, str(staging),
        [gate], sha, witness=True))
    s1 = st.data["acceptance"]["sets"][0]
    # The rewritten set was judged again on the tree, and still fails...
    assert spy.runs_of("acceptance-gate-rewrite-1")
    assert s1["rewrite"]["outcome"] == "replaced"
    assert s1["rewrite"]["result"]["passed"] is False
    # ...but neither the audit nor the re-audit ran a held-out file.
    assert spy.runs_of("acceptance-audit-") == []
    assert spy.runs_of("acceptance-reaudit-") == []
    # Each read its failing case and runner message from the record.
    audit_prompts = [c["user_prompt"] for c in w.of("set_auditor")
                     if c["sid"].startswith("set-auditor-audit-1-")]
    reaudit_prompts = [c["user_prompt"] for c in w.of("set_auditor")
                       if c["sid"].startswith("set-auditor-reaudit-1-")]
    assert len(audit_prompts) == 3 and len(reaudit_prompts) == 3
    (gate_case,) = gate["failing_cases"]["acc/test_defect_1.py"]
    assert gate_case in audit_prompts[0] and "plus_impl" in audit_prompts[0]
    (rw_case,) = s1["rewrite"]["result"]["failing_cases"][
        "acc2/test_defect_r.py"]
    assert rw_case in reaudit_prompts[0] and "plus_impl" in reaudit_prompts[0]
    assert gate_case not in reaudit_prompts[0]
    # The record says where the failing cases came from.
    assert s1["audit"]["failing_source"] == {"reused": True, "sha": sha}
    # One checkout of the commit for the audit and the re-audit, never
    # installed.
    assert len(spy.audit_trees(spy.adds)) == 1, spy.adds
    assert spy.audit_trees(spy.installs) == []
    # Torn down with the gate.
    assert not any(Path(p).exists() for p in spy.audit_trees(spy.adds))


def test_every_set_audited_on_a_commit_shares_one_uninstalled_checkout(
        leerie, tmp_path, monkeypatch):
    repo, head, st, staging, sha = _setup(leerie, tmp_path, OVERSPECIFIED)
    s2 = _set(st, 2, OVERSPECIFIED.replace("plus_impl", "sum_impl"))
    st.data["acceptance"]["sets"].append(s2)
    st.save()
    sets = st.data["acceptance"]["sets"]
    gate = _gate(leerie, st, staging, sha, sets)
    spy = Spy(leerie, monkeypatch)

    def audit(kw, n):
        return {"cases": [
            c for k, name in ((1, "plus_impl"), (2, "sum_impl"))
            for c in _typed(kw, file=f"acc/test_defect_{k}.py",
                            quote=OVERSPECIFIED_LINE.replace("plus_impl",
                                                             name))["cases"]
            if f"test_defect_{k}" in c["case"]]}
    w = Workers(audit=audit, rewrite=_good_rewrite)
    monkeypatch.setattr(leerie, "claude_p", w)
    asyncio.run(leerie._acceptance_audit_and_rewrite(
        st, _caps(leerie, 1), MODELS, EFFORTS, str(staging), gate, sha,
        witness=True))
    audited = {c["sid"].split("-s")[0] for c in w.of("set_auditor")}
    assert audited == {"set-auditor-audit-1", "set-auditor-audit-2"}
    assert spy.runs_of("acceptance-audit-") == []
    assert len(spy.audit_trees(spy.adds)) == 1, spy.adds
    assert spy.audit_trees(spy.installs) == []
    # Both audits read their own set's recorded failing case.
    for k, r in ((1, gate[0]), (2, gate[1])):
        (case,) = r["failing_cases"][f"acc/test_defect_{k}.py"]
        prompts = [c["user_prompt"] for c in w.of("set_auditor")
                   if c["sid"].startswith(f"set-auditor-audit-{k}-")]
        assert case in prompts[0]
        assert ("plus_impl" if k == 1 else "sum_impl") in prompts[0]


def test_the_witness_audit_reads_the_witness_run(leerie, tmp_path,
                                                 monkeypatch):
    repo, head, st, staging, sha = _setup(leerie, tmp_path, OVERSPECIFIED)
    s1 = st.data["acceptance"]["sets"][0]
    (gate,) = _gate(leerie, st, staging, sha, [s1])
    spy = Spy(leerie, monkeypatch)

    def fix(kw):
        (Path(kw["cwd"]) / "calc.py").write_text(FIXED)
        return {"summary": "fixed add", "files_changed": ["calc.py"]}
    # The audit's typing does not check (bad quote), so the witness runs.
    w = Workers(audit=lambda kw, n: _typed(kw, quote="not in the set file!"),
                rewrite=_good_rewrite, surrogate=fix)
    monkeypatch.setattr(leerie, "claude_p", w)
    asyncio.run(leerie._acceptance_audit_and_rewrite(
        st, _caps(leerie, 1), MODELS, EFFORTS, str(staging), [gate], sha,
        witness=True))
    s1 = st.data["acceptance"]["sets"][0]
    assert s1["rewrite"]["triggers"] == ["surrogate_witness"]
    assert spy.runs_of("acceptance-surrogate-1")
    assert spy.runs_of("acceptance-surrogate-audit-") == []
    assert spy.runs_of("acceptance-audit-") == []
    prompts = [c["user_prompt"] for c in w.of("set_auditor")
               if c["sid"].startswith("set-auditor-surrogate-audit-1-")]
    assert len(prompts) == 3
    (case,) = gate["failing_cases"]["acc/test_defect_1.py"]
    assert case in prompts[0] and "plus_impl" in prompts[0]
    note = w.of("acceptance_writer")[0]["user_prompt"]
    assert case in note


def test_a_set_with_no_recorded_result_is_measured_once_and_recorded(
        leerie, tmp_path, monkeypatch):
    repo, head, st, staging, sha = _setup(leerie, tmp_path, OVERSPECIFIED)
    s1 = st.data["acceptance"]["sets"][0]
    assert leerie._heldout_results_on(st, [s1], sha) == {}
    spy = Spy(leerie, monkeypatch)
    w = Workers()
    monkeypatch.setattr(leerie, "claude_p", w)
    caps = _caps(leerie, 1)

    async def twice():
        async with leerie._acceptance_reader_trees(st, caps) as tree_of:
            first = await leerie._acceptance_audit_on_rev(
                st, caps, MODELS, EFFORTS, tree_of, sha, s1, "audit-1",
                tree_note=leerie.ACCEPTANCE_AUDIT_TREE_AFTER_REPAIR)
            n = len(spy.runs)
            second = await leerie._acceptance_audit_on_rev(
                st, caps, MODELS, EFFORTS, tree_of, sha, s1, "reaudit-1",
                tree_note=leerie.ACCEPTANCE_AUDIT_TREE_AFTER_REPAIR)
            return first, n, second
    first, n_first, second = asyncio.run(twice())
    # Measured the way every set is: in the evaluation tree, recorded.
    assert n_first > 0 and spy.runs_of("acceptance-audit-1")
    assert first["failing_source"] == {"reused": False, "label": "audit-1",
                                       "sha": sha}
    (recorded,) = leerie._heldout_results_on(st, [s1], sha).values()
    (case,) = recorded["failing_cases"]["acc/test_defect_1.py"]
    assert [c["case"] for c in first["failing_cases"]] == [case]
    # The second audit of the same set on the same commit runs nothing.
    assert len(spy.runs) == n_first
    assert second["failing_source"] == {"reused": True, "sha": sha}
    assert second["failing_cases"] == first["failing_cases"]
    assert len(spy.audit_trees(spy.adds)) == 1
    assert spy.audit_trees(spy.installs) == []


def test_the_measured_failures_are_the_results_cases_and_last_messages(
        leerie):
    set_ = {"defect_files": ["d.py"], "control_files": ["c.py"]}
    result = {
        "failing_files": ["d.py", "c.py"],
        "failing_cases": {"d.py": ["d :: one", "d :: two"]},
        "failing_run_messages": {"d.py": {"d :: one": ["first", "", "last"],
                                          "d :: two": [""]}}}
    assert leerie._acceptance_measured_failures(set_, result) == [
        {"case": "d :: one", "file": "d.py", "kind": "defect",
         "failure_message": "last"},
        {"case": "d :: two", "file": "d.py", "kind": "defect",
         "failure_message": ""},
        {"case": "c.py :: (file failed, no case named)", "file": "c.py",
         "kind": "control", "failure_message": ""}]
    long = "x" * (leerie._AUDIT_FAILURE_MSG_MAX + 50)
    capped = leerie._acceptance_measured_failures(set_, {
        "failing_files": ["d.py"], "failing_cases": {"d.py": ["d :: one"]},
        "failing_run_messages": {"d.py": {"d :: one": [long]}}})
    assert capped[0]["failure_message"] == long[
        :leerie._AUDIT_FAILURE_MSG_MAX]
    assert leerie._acceptance_measured_failures(
        set_, {"index": 1, "passed": True, "failing_files": []}) == []
