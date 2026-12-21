"""#1408: every call of a committing worker hands its typed risks to the
record of what it committed, whichever loop makes the call (DESIGN §9 *Every
call of a committing worker hands its risks to what it committed*).

Root cause: a result's `self_reported_risks` (and its `exercised: false`
tier) were read only where the subtask settle consumed its implementer's
result. A delivery re-drive group's drive, every re-ask of a group's or a
subtask's worker, and a subtask's continuation on the same branch returned
results whose risks no code read — in the measured run, a kept re-drive
round's `unverified_external` risk naming the real connection it needs, and
the PR asked for no check.

Driven on the real paths: the whole `_run_delivery_redrive` (the `World` of
tests/test_delivery_redrive.py) into the real `_format_pr_end_state_section`,
and the real `_settle_subtask` (the `settle_env` of
tests/test_risk_register.py) into `risk_register`.
"""
from __future__ import annotations

import asyncio

from tests.test_delivery_redrive import World
from tests.test_risk_register import (  # noqa: F401  (fixture)
    _complete_impl_result, settle_env)

RESOURCE = "a real connection of the client library"
DETAIL = ("the fix calls a private-by-convention method of the client "
          "library; tests use fakes")
EXTERNAL = {"kind": "external_contract_assumption", "detail": DETAIL,
            "gap": "unverified_external", "resource": RESOURCE,
            "where_paths": ["src/a.ts"]}
GAP = {"kind": "untested_change", "detail": "the fallback branch runs in "
       "no test", "gap": "test_missing", "where_paths": ["src/a.ts"]}


def _with_risks(leerie, monkeypatch, by_call: dict[int, list[dict]],
                evidence: dict[int, dict] | None = None):
    """Wrap World's stubbed `claude_p`: its n-th call (0-based) returns the
    risks `by_call[n]` and the `production_evidence` `evidence[n]`."""
    worker = leerie.claude_p
    n = [0]

    async def spawn(**kw):
        res = await worker(**kw)
        risks = by_call.get(n[0])
        ev = (evidence or {}).get(n[0])
        n[0] += 1
        if risks:
            res = {**res, "self_reported_risks": risks}
        if ev:
            res = {**res, "production_evidence": ev}
        return res
    monkeypatch.setattr(leerie, "claude_p", spawn)


def _pr(leerie, st) -> str:
    return leerie._format_pr_end_state_section(st.data)


def test_a_kept_rounds_external_risk_reaches_needs_human_verification(
        leerie, tmp_path, monkeypatch):
    w = World(leerie, tmp_path)
    w.install(monkeypatch)
    _with_risks(leerie, monkeypatch, {0: [EXTERNAL]})
    w.edits = [lambda w: w.write("export const a = 1; // FIXED\n")]
    w.run()
    g = w.st.data["delivery_redrive"]["rounds"][0]["groups"][0]
    assert not g.get("rolled_back")
    [risk] = g["risks"]
    assert (risk["gap"], risk["resource"], risk["detail"],
            risk["where_paths"]) == (
        "unverified_external", RESOURCE, DETAIL, ["src/a.ts"])
    body = _pr(leerie, w.st)
    human = body.split("## Needs human verification", 1)[1].split("\n## ")[0]
    assert RESOURCE in human
    assert (f"- [ ] **s1 (delivery re-drive r1g0)**: {DETAIL} (`src/a.ts`)"
            in human)


def test_a_rolled_back_round_takes_its_risks_with_its_commit(
        leerie, tmp_path, monkeypatch):
    w = World(leerie, tmp_path)
    w.install(monkeypatch)
    _with_risks(leerie, monkeypatch, {0: [EXTERNAL], 1: [EXTERNAL]})

    def trade(w):
        w.write("export const a = 1; // FIXED BROKE\n")
    w.edits = [trade, trade]
    w.run()
    groups = [g for r in w.st.data["delivery_redrive"]["rounds"]
              for g in r["groups"]]
    assert groups and all(g["rolled_back"] for g in groups)
    # Recorded on the group, read by nothing while the group is gone.
    assert all(g["risks"][0]["resource"] == RESOURCE for g in groups)
    assert leerie._kept_group_risks(w.st.data) == []
    assert RESOURCE not in _pr(leerie, w.st)


def test_a_group_re_asks_risk_is_the_groups(leerie, tmp_path, monkeypatch):
    """The drive discloses nothing; the merge-check re-ask of the same
    worker discloses the external risk."""
    w = World(leerie, tmp_path)
    w.install(monkeypatch)
    monkeypatch.setattr(leerie, "_log_session_id", lambda _p: "sess-1")
    _with_risks(leerie, monkeypatch, {1: [EXTERNAL]})

    async def gate(st, caps, tree, pre, *, label, reask):
        await reask("the lint check your commit broke: fix it", "checks")
        return {}, []
    monkeypatch.setattr(leerie, "_merge_check_gate", gate)
    w.edits = [lambda w: w.write("export const a = 1; // FIXED\n")]
    w.run()
    g = w.st.data["delivery_redrive"]["rounds"][0]["groups"][0]
    assert not g.get("rolled_back")
    assert [r["resource"] for r in g["risks"]] == [RESOURCE]
    assert f"**s1 (delivery re-drive r1g0)**: {DETAIL}" in _pr(leerie, w.st)


UNEXERCISED = {"exercised": False,
               "unexercisable_reason": "needs a live session",
               "unexercisable_resource": "a live browser session"}
EXERCISED = {"exercised": True, "how": "ran it", "observed": "ok"}


def test_a_later_calls_report_replaces_the_groups_unexercised_entry(
        leerie, tmp_path, monkeypatch):
    """The drive could not exercise the path; the same worker's re-ask did:
    its newer report answers the earlier entry, which leaves the PR."""
    w = World(leerie, tmp_path)
    w.install(monkeypatch)
    monkeypatch.setattr(leerie, "_log_session_id", lambda _p: "sess-1")
    _with_risks(leerie, monkeypatch, {},
                evidence={0: UNEXERCISED, 1: EXERCISED})
    asked: list[str] = []

    async def gate(st, caps, tree, pre, *, label, reask):
        asked.append(label)
        await reask("the lint check your commit broke: fix it", "checks")
        return {}, []
    monkeypatch.setattr(leerie, "_merge_check_gate", gate)
    w.edits = [lambda w: w.write("export const a = 1; // FIXED\n")]
    w.run()
    g = w.st.data["delivery_redrive"]["rounds"][0]["groups"][0]
    assert not g.get("rolled_back") and asked
    assert g.get("risks", []) == []
    assert "a live browser session" not in _pr(leerie, w.st)


def test_a_kept_rounds_unexercised_report_reaches_needs_human(
        leerie, tmp_path, monkeypatch):
    w = World(leerie, tmp_path)
    w.install(monkeypatch)
    _with_risks(leerie, monkeypatch, {}, evidence={0: UNEXERCISED})
    w.edits = [lambda w: w.write("export const a = 1; // FIXED\n")]
    w.run()
    g = w.st.data["delivery_redrive"]["rounds"][0]["groups"][0]
    assert [(r["kind"], r["resource"]) for r in g["risks"]] == [
        ("unexercised_behavior", "a live browser session")]
    assert ("- [ ] **s1 (delivery re-drive r1g0)**: needs a live session"
            in _pr(leerie, w.st))


def test_a_kept_rounds_test_gap_is_listed_as_unmeasured(
        leerie, tmp_path, monkeypatch):
    w = World(leerie, tmp_path)
    w.install(monkeypatch)
    _with_risks(leerie, monkeypatch, {0: [GAP, GAP]})
    w.edits = [lambda w: w.write("export const a = 1; // FIXED\n")]
    w.run()
    g = w.st.data["delivery_redrive"]["rounds"][0]["groups"][0]
    # One entry, though the call repeated it.
    assert [r["gap"] for r in g["risks"]] == ["test_missing"]
    body = _pr(leerie, w.st)
    gaps = body.split("Reported test gaps the run could not measure", 1)[1]
    assert ("- [ ] **s1 (delivery re-drive r1g0)**: [test_missing] the "
            "fallback branch runs in no test (`src/a.ts`) — disclosed by a "
            "delivery re-drive round, which no coverage measurement follows"
            in gaps)
    assert "## Needs human verification" not in body


def _settle(c, env):
    return asyncio.run(c._settle_subtask(
        env["sid"], env["run_dir"], env["caps"], env["st"], env["models"],
        env["efforts"]))


def _accepting_conformer(c, monkeypatch, seen: dict):
    async def conf(sid_, leerie_dir, worktree, subtask, caps, st, models,
                   efforts, impl_res=None):
        seen["impl_res"] = impl_res
        n = len(c._open_risks((st.data.get("risk_register") or {}).get(sid_),
                              impl_res))
        return ({"subtask_id": sid_, "solution_defects": [],
                 "file_updates": [], "risk_dispositions": ["accepted"] * n},
                [], None)
    monkeypatch.setattr(c, "_run_conformance_phase", conf)


def test_a_subtask_re_asks_risk_reaches_the_register(settle_env,
                                                     monkeypatch):
    """The implementer leaves its tree unclean; the I1 re-ask of the same
    worker cleans it and discloses the external risk."""
    c, sid = settle_env["leerie"], settle_env["sid"]
    worktree = c._subtask_worktree_path(settle_env["run_dir"], sid)

    async def impl(sid_, leerie_dir, caps, st, models, efforts,
                   continuation=False, note=""):
        (worktree / "scratch.txt").write_text("left behind\n")
        return _complete_impl_result(sid_, risks=False)
    monkeypatch.setattr(c, "_run_implementer", impl)
    monkeypatch.setattr(c, "_log_session_id", lambda _p: "sess-1")

    async def reask(**kw):
        (worktree / "scratch.txt").unlink()
        return {"status": "complete", "summary": "cleaned",
                "self_reported_risks": [
                    {**EXTERNAL, "where_paths": ["src.py"]}]}
    monkeypatch.setattr(c, "claude_p", reask)
    seen: dict = {}
    _accepting_conformer(c, monkeypatch, seen)
    res = _settle(c, settle_env)
    assert res["status"] == "complete", res
    assert [x["resource"] for x in seen["impl_res"]["self_reported_risks"]
            ] == [RESOURCE]
    [entry] = settle_env["st"].data["risk_register"][sid]
    assert (entry["gap"], entry["resource"], entry["where_paths"],
            entry["disposition"]) == (
        "unverified_external", RESOURCE, ["src.py"], "accepted")


def test_a_continuations_result_carries_the_earlier_calls_risks(
        settle_env, monkeypatch):
    """The first call is sent back on the same branch (a result naming a
    path off its repository) after disclosing the external risk; the call
    that completes discloses nothing, and the risk still reaches the
    register."""
    c, sid = settle_env["leerie"], settle_env["sid"]
    calls: list[bool] = []

    async def impl(sid_, leerie_dir, caps, st, models, efforts,
                   continuation=False, note=""):
        calls.append(continuation)
        res = _complete_impl_result(sid_, risks=False)
        if len(calls) == 1:
            res.update(status="blocked", blocker="the path is elsewhere",
                       blocker_kind="other",
                       repo_mismatches=["../elsewhere/x.py"],
                       self_reported_risks=[
                           {**EXTERNAL, "where_paths": ["src.py"]}])
        return res
    monkeypatch.setattr(c, "_run_implementer", impl)
    seen: dict = {}
    _accepting_conformer(c, monkeypatch, seen)
    res = _settle(c, settle_env)
    assert res["status"] == "complete", res
    assert calls == [False, True]
    [entry] = settle_env["st"].data["risk_register"][sid]
    assert (entry["resource"], entry["detail"]) == (RESOURCE, DETAIL)


def test_a_subtask_re_asks_unexercised_report_reaches_the_register(
        settle_env, monkeypatch):
    """The first call reports the path exercised and leaves its tree
    unclean; the I1 re-ask, the newer report, could not exercise it and
    names the resource — the register holds that report."""
    c, sid = settle_env["leerie"], settle_env["sid"]
    worktree = c._subtask_worktree_path(settle_env["run_dir"], sid)

    async def impl(sid_, leerie_dir, caps, st, models, efforts,
                   continuation=False, note=""):
        (worktree / "scratch.txt").write_text("left behind\n")
        return _complete_impl_result(sid_, risks=False)
    monkeypatch.setattr(c, "_run_implementer", impl)
    monkeypatch.setattr(c, "_log_session_id", lambda _p: "sess-1")

    async def reask(**kw):
        (worktree / "scratch.txt").unlink()
        return {"status": "complete", "summary": "cleaned",
                "production_evidence": UNEXERCISED}
    monkeypatch.setattr(c, "claude_p", reask)
    seen: dict = {}
    _accepting_conformer(c, monkeypatch, seen)
    res = _settle(c, settle_env)
    assert res["status"] == "complete", res
    [entry] = settle_env["st"].data["risk_register"][sid]
    assert (entry["kind"], entry["gap"], entry["resource"]) == (
        "unexercised_behavior", "unverified_external",
        "a live browser session")
