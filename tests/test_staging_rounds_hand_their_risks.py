"""#1412: every round that commits to staging hands its calls' typed risks
to its own record, and the PR lists them exactly while the round is kept
(DESIGN §9 *Every call of a committing worker hands its risks to what it
committed*).

Root cause: the rule reached a committing worker's risks only from the
loops that kept a record for them (a subtask's settle, a delivery re-drive
group). An acceptance repair round's conformer result was discarded whole;
a final-conformer round's `exercised: false` naming the resource it needs
reached only a warning, and the pass kept no record of which rounds stood;
a subtask conformer's I1 re-ask's newer report was discarded. One recorder
(`_add_round_risks`) and one reader (`_kept_round_risks`) now serve every
round on staging.

Driven on the real paths: the real `_run_final_conformance` and
`_run_acceptance_gate` (tests/test_final_conformer_held_out_flip.py's world:
a real git staging and real held-out evaluations, only `claude_p` and the
axis measurement stubbed) into the real `_format_pr_end_state_section`; the
real `_run_conformance_phase` (tests/test_run_conformance_phase.py's world).
"""
from __future__ import annotations

import asyncio
from pathlib import Path

from tests.test_acceptance_gate import EFFORTS, MODELS
from tests.test_final_conformer_held_out_flip import (  # noqa: F401
    WITH_SUB, _add_doc, _add_sub, _break_add, _conformer_result, _git, run)
from tests.test_run_conformance_phase import (  # noqa: F401  (fixture)
    _clean_result, _reask_stub, _run, _stub_measure_axes, _stub_run_conformer,
    env)


def _unexercised(resource: str) -> dict:
    return {"exercised": False,
            "unexercisable_reason": f"only fixtures ran; needs {resource}",
            "unexercisable_resource": resource}


def _needs_human(c, st) -> str:
    body = c._format_pr_end_state_section(st.data)
    if "## Needs human verification" not in body:
        return ""
    return body.split("## Needs human verification", 1)[1].split("\n## ")[0]


def _final_pass(r, rounds: list, resources: list[str]) -> list[str]:
    """The real final pass: round i applies `rounds[i]` and returns a
    result whose `production_evidence` names `resources[i]`."""
    c, staging = r["leerie"], r["staging"]
    heads: list[str] = []

    async def conformer(**kw):
        i = len(heads)
        edit = rounds[i] if i < len(rounds) else None
        if edit is not None:
            edit(Path(kw["cwd"]))
            _git(Path(kw["cwd"]), "commit", "-qam", f"conformer: round {i}")
        heads.append(_git(staging, "rev-parse", "HEAD"))
        res = _conformer_result(defect=i < len(rounds) - 1)
        if i < len(resources):
            res["production_evidence"] = _unexercised(resources[i])
        return res
    r["monkeypatch"].setattr(c, "claude_p", conformer)
    asyncio.run(c._run_final_conformance(
        r["st"].run_dir, r["st"], r["caps"],
        {"conformer": "sonnet"}, {"conformer": None}))
    return heads


def test_a_kept_final_rounds_resource_reaches_needs_human_verification(run):
    c, st = run["leerie"], run["st"]
    _final_pass(run, [_add_doc("NOTES.md")], ["a live payment gateway"])
    final = st.data["conformance"]["_final"]
    assert [(k["round"], [(e["kind"], e["source"], e["gap"], e["resource"])
                          for e in k["risks"]])
            for k in final["rounds"]] == [
        (0, [("unexercised_behavior", "conformer", "unverified_external",
              "a live payment gateway")])]
    assert ("- [ ] **final conformer round 0**: only fixtures ran; needs a "
            "live payment gateway" in _needs_human(c, st))


def test_a_rolled_back_final_round_takes_its_resource_with_its_commit(run):
    """Round 0 stands; round 1 breaks held-out cases and is rolled back to
    round 0's commit: only round 0's resource reaches the PR."""
    c, st = run["leerie"], run["st"]
    heads = _final_pass(run, [_add_doc("NOTES.md"), _break_add],
                        ["a live payment gateway", "a real message broker"])
    assert _git(run["staging"], "rev-parse", "HEAD") == heads[0]
    final = st.data["conformance"]["_final"]
    assert [k["round"] for k in final["rounds"]] == [0]
    section = _needs_human(c, st)
    assert "a live payment gateway" in section
    assert "a real message broker" not in section


def test_a_final_round_rolled_back_alone_lists_nothing(run):
    c, st = run["leerie"], run["st"]
    _final_pass(run, [_break_add], ["a real message broker"])
    assert "rounds" not in st.data["conformance"]["_final"]
    assert _needs_human(c, st) == ""


def test_a_final_rounds_clean_tree_reask_hands_its_risk_to_the_round(run):
    """Round 0 leaves its tree dirty; its I1 re-ask commits and reports the
    path unexercised: the re-ask's report is the kept round's."""
    c, st, staging = run["leerie"], run["st"], run["staging"]
    run["monkeypatch"].setattr(c, "_log_session_id", lambda p: "sess-final")
    sids: list[str] = []

    async def conformer(**kw):
        sids.append(kw["sid"])
        tree = Path(kw["cwd"])
        if "clean" in kw["sid"]:
            _git(tree, "add", "NOTES.md")
            _git(tree, "commit", "-qm", "conformer: note")
            return {"production_evidence": _unexercised("a live mail relay")}
        (tree / "NOTES.md").write_text("conformance note\n")
        return _conformer_result(defect=False)
    run["monkeypatch"].setattr(c, "claude_p", conformer)
    asyncio.run(c._run_final_conformance(
        st.run_dir, st, run["caps"], {"conformer": "sonnet"},
        {"conformer": None}))
    assert sids == ["final-conformer-r0", "final-conformer-r0-clean1"]
    assert (staging / "NOTES.md").exists()
    (k,) = st.data["conformance"]["_final"]["rounds"]
    assert [(e["source"], e["resource"]) for e in k["risks"]] == [
        ("conformer", "a live mail relay")]
    assert ("- [ ] **final conformer round 0**: only fixtures ran; needs a "
            "live mail relay" in _needs_human(c, st))


def _gate(r, repair, resource: str) -> list[dict]:
    """The real acceptance gate; its repair conformer applies `repair` and
    reports `production_evidence` naming `resource`."""
    c = r["leerie"]
    calls: list[dict] = []

    async def fixer(**kw):
        if not kw["sid"].startswith("acceptance-repair-"):
            return {}
        calls.append(kw)
        repair(Path(kw["cwd"]))
        return {"production_evidence": _unexercised(resource)}
    r["monkeypatch"].setattr(c, "claude_p", fixer)
    asyncio.run(c._run_acceptance_gate(r["st"].run_dir, r["st"], r["caps"],
                                       MODELS, EFFORTS))
    return calls


def test_a_kept_acceptance_repair_rounds_resource_reaches_the_pr(run):
    c, st = run["leerie"], run["st"]
    assert len(_gate(run, _add_sub, "a production database")) == 1
    gate = st.data["acceptance"]["gate"]
    (rnd,) = gate["rounds"]
    assert not rnd.get("rollback_reason")
    assert [(e["source"], e["resource"]) for e in rnd["risks"]] == [
        ("conformer", "a production database")]
    assert ("- [ ] **acceptance repair round 1**: only fixtures ran; needs a "
            "production database" in _needs_human(c, st))


def test_a_rolled_back_acceptance_repair_round_lists_nothing(run):
    """A repair that fixes no failing case is rolled back: its risk goes
    with its commit."""
    c, st = run["leerie"], run["st"]

    def doc_only(tree: Path) -> None:
        (tree / "NOTES.md").write_text("repair note\n")
        _git(tree, "add", "NOTES.md")
        _git(tree, "commit", "-qm", "conformer: note")
    _gate(run, doc_only, "a production database")
    rounds = st.data["acceptance"]["gate"]["rounds"]
    assert rounds and all(r.get("rollback_reason") for r in rounds)
    assert "a production database" not in c._format_pr_end_state_section(
        st.data)


def test_an_acceptance_rounds_clean_tree_reask_hands_its_risk_to_the_round(
        run):
    """The repair leaves its fix uncommitted; its I1 re-ask commits it and
    reports the path unexercised: the kept round carries the re-ask's
    report."""
    c, st = run["leerie"], run["st"]
    run["monkeypatch"].setattr(c, "_log_session_id", lambda p: "sess-1")
    sids: list[str] = []

    async def fixer(**kw):
        if not kw["sid"].startswith("acceptance-repair-"):
            return {}
        sids.append(kw["sid"])
        tree = Path(kw["cwd"])
        if "clean" in kw["sid"]:
            _git(tree, "commit", "-qam", "conformer: add sub")
            return {"production_evidence": _unexercised("a live mail relay")}
        (tree / "calc.py").write_text(WITH_SUB)
        return {}
    run["monkeypatch"].setattr(c, "claude_p", fixer)
    asyncio.run(c._run_acceptance_gate(st.run_dir, st, run["caps"],
                                       MODELS, EFFORTS))
    assert sids == ["acceptance-repair-r1", "acceptance-repair-r1-clean1"]
    (rnd,) = st.data["acceptance"]["gate"]["rounds"]
    assert not rnd.get("rollback_reason")
    assert [(e["source"], e["resource"]) for e in rnd["risks"]] == [
        ("conformer", "a live mail relay")]
    assert ("- [ ] **acceptance repair round 1**: only fixtures ran; needs a "
            "live mail relay" in _needs_human(c, st))


def test_a_subtask_conformers_reask_gives_the_rounds_newer_report(
        env, monkeypatch):
    """The I1 re-ask's `production_evidence` replaces the round's, so the
    register reads the newer report."""
    c, wt = env["leerie"], env["worktree"]

    def leave_uncommitted(w: Path):
        (w / "test_g.py").write_text("def test_g():\n    pass\n")

    report = _unexercised("a real browser session")
    calls: list[dict] = []

    async def reask(**kw):
        calls.append(kw)
        _run(["git", "add", "test_g.py"], cwd=Path(kw["cwd"]))
        _run(["git", "commit", "-q", "-m", "conformer: test g"],
             cwd=Path(kw["cwd"]))
        return {"production_evidence": report}
    _stub_run_conformer(c, [_clean_result()],
                        commits={0: leave_uncommitted})
    _stub_measure_axes(c, {})
    _reask_stub(c, monkeypatch)
    monkeypatch.setattr(c, "claude_p", reask)
    res, _w, _ = asyncio.run(c._run_conformance_phase(
        env["sid"], env["run_dir"], str(wt), env["subtask"],
        env["caps"], env["st"], env["models"], env["efforts"]))
    assert len(calls) == 1
    assert res["production_evidence"] == report
    assert [(e["source"], e["gap"], e["resource"])
            for e in c._typed_risks(res, "conformer")] == [
        ("conformer", "unverified_external", "a real browser session")]
