"""DESIGN §8 *A failing case is classified before a fixing round is spent on
it* (#1079): the gate runs M1/M2 and the set audit on its first failing
measurement, before any repair round; a set they trigger is rewritten once
and judged again on the same tree, a set still typed broken gets no repair
round, and the surrogate witness — itself a fix of the report — runs only
after the repair rounds, reading the pre-repair audit when the rounds left
the commit where it was.

Real git repos, real pytest and the real gate throughout; only `claude_p` is
stubbed.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

from tests.conftest import run_git_cwd_first_stdout as _git
from tests.test_acceptance_gate import (  # noqa: F401  (autouse fixtures)
    CONTROL_TEST, DEFECT_TEST, FIXED, _caps, _clear_deps_memo, _commit_fix,
    _confirm_at_once, _repo, _st, _staging)
from tests.test_acceptance_set_audit import (  # noqa: F401  (autouse _fast)
    EFFORTS, MODELS, OVERSPECIFIED, Workers, _failing, _fast, _good_rewrite,
    _run, _set, _setup, _typed)


def _gate(leerie, tmp_path, monkeypatch, defect_text, workers, *,
          fixed: bool):
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head, working_branch="main")
    staging = _staging(st, repo)
    if fixed:
        _commit_fix(staging)
    st.data["acceptance"] = {"validity_base": head,
                             "sets": [_set(st, 1, defect_text)]}
    st.save()
    monkeypatch.setattr(leerie, "claude_p", workers)
    asyncio.run(leerie._run_acceptance_gate(
        st.run_dir, st, _caps(leerie, 1), MODELS, EFFORTS))
    return st, staging


def _keys(workers) -> list[str]:
    return [c["schema_key"] for c in workers.calls]


def test_a_set_the_audit_types_broken_is_rewritten_before_any_repair_round(
        leerie, tmp_path, monkeypatch):
    """The issue's shape: the integrated tree is a correct fix, and the set's
    one case also pins what no correct fix gives. On origin/main two
    high-effort repair rounds ran first."""
    w = Workers(audit=lambda kw, n: _typed(kw), rewrite=_good_rewrite)
    st, _ = _gate(leerie, tmp_path, monkeypatch, OVERSPECIFIED, w,
                  fixed=True)
    assert _keys(w) == ["set_auditor"] * 3 + ["acceptance_writer"]
    # The auditor is told the tree has had no repair round yet.
    for c in w.of("set_auditor"):
        assert (f"FAILING CASES on this tree "
                f"({leerie.ACCEPTANCE_AUDIT_TREE_BEFORE_REPAIR};"
                in c["user_prompt"])
        assert leerie.ACCEPTANCE_AUDIT_TREE_AFTER_REPAIR not in c["user_prompt"]
    gate = st.data["acceptance"]["gate"]
    assert gate["rounds"] == [] and gate["pre_audited"] is True
    s = st.data["acceptance"]["sets"][0]
    assert s["rewrite"]["triggers"] == ["set_audit"]
    assert s["rewrite"]["outcome"] == "replaced"
    assert s["defect_files"] == ["acc2/test_defect_r.py"]
    # The rewritten set's verdict is the repair's start and the gate's end.
    (r,) = gate["initial"]
    assert (r["passed"], r["failing_files"]) == (True, [])
    assert [x["passed"] for x in gate["final"]] == [True]
    assert "residual" not in gate


def test_a_set_still_broken_after_its_rewrite_gets_no_repair_round(
        leerie, tmp_path, monkeypatch):
    def still_bad(kw):
        wt = Path(kw["cwd"])
        (wt / "acc2").mkdir(exist_ok=True)
        (wt / "acc2" / "test_defect_r.py").write_text(OVERSPECIFIED)
        (wt / "acc2" / "test_control_r.py").write_text(CONTROL_TEST)
        return {"files": [
            {"path": "acc2/test_defect_r.py", "kind": "defect",
             "cases": ["sums"], "failure_mode": "assertion"},
            {"path": "acc2/test_control_r.py", "kind": "control",
             "cases": ["zero"], "failure_mode": "assertion"}]}

    def audit(kw, n):
        f = ("acc2/test_defect_r.py" if "acc2/test_defect_r.py"
             in kw["user_prompt"] else "acc/test_defect_1.py")
        return _typed(kw, file=f)
    w = Workers(audit=audit, rewrite=still_bad)
    st, _ = _gate(leerie, tmp_path, monkeypatch, OVERSPECIFIED, w,
                  fixed=True)
    s = st.data["acceptance"]["sets"][0]
    assert s["broken"] is True
    # Audit, rewrite, re-audit — and no conformer: a broken set's case is
    # one no correct fix can pass.
    assert _keys(w) == (["set_auditor"] * 3 + ["acceptance_writer"]
                        + ["set_auditor"] * 3)
    gate = st.data["acceptance"]["gate"]
    assert gate["rounds"] == [] and "before_sha" not in gate
    assert [x["passed"] for x in gate["final"]] == [False]
    # Still recorded as measured; the outcome skips a broken set.
    assert gate["residual"]["failing_sets"] == 1


def test_a_real_gap_is_audited_first_and_repaired_without_a_witness(
        leerie, tmp_path, monkeypatch):
    """A fair set on an unfixed tree: the audit types nothing, the repair
    closes the gap, and no surrogate fix is paid for."""
    w = Workers(conformer=_commit_fix)
    st, _ = _gate(leerie, tmp_path, monkeypatch, DEFECT_TEST, w,
                  fixed=False)
    assert _keys(w) == ["set_auditor"] * 3 + ["conformer"]
    gate = st.data["acceptance"]["gate"]
    assert gate["pre_audited"] is True
    assert not gate["rounds"][0].get("rollback_reason")
    assert [x["passed"] for x in gate["final"]] == [True]
    s = st.data["acceptance"]["sets"][0]
    assert "rewrite" not in s and not s.get("broken")


def test_after_rounds_that_moved_nothing_the_witness_reads_the_first_audit(
        leerie, tmp_path, monkeypatch):
    """The repair cannot close the gap and every round leaves the commit as
    it was: the post-repair pass reads the audit taken on that commit before
    the rounds instead of taking it again, and goes on to the witness."""
    def fix(kw):
        (Path(kw["cwd"]) / "calc.py").write_text(FIXED)
        return {"summary": "fixed add", "files_changed": ["calc.py"]}
    w = Workers(surrogate=fix)
    st, staging = _gate(leerie, tmp_path, monkeypatch, DEFECT_TEST, w,
                        fixed=False)
    keys = _keys(w)
    assert keys.count("set_auditor") == 3
    assert keys.index("set_auditor") < keys.index("conformer") \
        < keys.index("surrogate_fixer")
    assert keys.count("surrogate_fixer") == 1
    gate = st.data["acceptance"]["gate"]
    assert gate["audited"] is True and gate["pre_audited"] is True
    s = st.data["acceptance"]["sets"][0]
    head = _git(staging, "rev-parse", "HEAD")
    assert s["audit"]["failing_source"]["sha"] == head
    # The set passes on the independent fix: fair, not rewritten.
    assert "rewrite" not in s
    assert [x["passed"] for x in gate["final"]] == [False]


def test_a_rewrites_verdict_stands_only_on_the_commit_it_was_measured_on(
        leerie, tmp_path, monkeypatch):
    repo, head, st, staging, sha = _setup(leerie, tmp_path, OVERSPECIFIED)
    other = {"index": 1, "passed": True, "unmeasured": False,
             "failing_files": [], "sha": "0" * 40}
    st.data["acceptance"]["sets"][0].update(
        rewrite_rounds=1, rewrite={"outcome": "replaced", "result": other})
    w = Workers()
    # Measured on another commit: the verdict passed in is the one kept.
    assert _run(leerie, st, staging, sha, w, monkeypatch) == _failing()
    same = dict(other, sha=sha)
    st.data["acceptance"]["sets"][0]["rewrite"]["result"] = same
    assert _run(leerie, st, staging, sha, w, monkeypatch) == [same]
    assert w.calls == []
