"""A held-out set case a re-drive fixer says is the set's own is audited
again, with the claim as an input, and until a ruling decides it the case is
contested: not handed as the reported defect reproducing, and no progress
when fixed (DESIGN §8 *A held-out case a fixer says is the set's own is
audited again*; #1096).

Before this rule a fixer had a typed answer for a probe and for a solution
defect, never for a held-out set case. Three fixers of one run showed, one by
running a corrected copy, that a set's harness escaped its fixture's pattern
twice; the claim lived only in prose, the case was handed again as "the
reported defect still reproduces", and the next fixer bent production code to
pass it — a regression that ended the run `unconverged`.

Real path: `_run_delivery_redrive` and `_acceptance_audit_and_rewrite` with
real git, State and run repository (`tests/test_delivery_redrive.World`);
stubbed only: `claude_p`, the set's evaluation (it names its failing case),
one audit sample's verdict (`_acceptance_audit_on_rev`), the rewrite writer,
the scope judge and the mechanical M1/M2 check.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

from tests.test_delivery_redrive import DEFECT, World

KEY = f"1:{DEFECT}"
CLAIM = {"test_file": DEFECT, "case": "case 1",
         "defect_kind": "harness_failure",
         "test_quote": "import { a } from './a';",
         "failure_quote": "pattern matched no capture",
         "reason": "the harness escapes the pattern twice"}


def _world(leerie, tmp_path, monkeypatch, *, audit: str, drives: list):
    """World with one shown set whose defect file fails, as case `case 1`,
    until src/a.ts says FIXED (a rewritten set passes). `drives` are the
    re-drive implementer's results in order (a callable edits first);
    `audit` is what the claim's audit sample finds: `sustained`,
    `overruled` or `abstained`."""
    w = World(leerie, tmp_path)
    w.install(monkeypatch)
    L = leerie
    seen: dict = {"claims": [], "prompts": []}

    async def fake_eval(st, caps, tree, sets, label, *, rev="HEAD",
                        confirm=True):
        text = w.a_text(rev)
        out = []
        for s_ in sets:
            fails = ("FIXED" not in text
                     and not str(s_["dir"]).endswith("-rewritten"))
            out.append({"index": s_["index"], "passed": not fails,
                        "unmeasured": False,
                        "failing_files": [DEFECT] if fails else [],
                        "failing_cases": ({DEFECT: ["case 1"]} if fails
                                          else {})})
        return out

    async def fake_claude_p(**kw):
        sid = kw.get("sid") or ""
        if sid.startswith("delivery-redrive"):
            seen["prompts"].append((sid, kw["user_prompt"]))
            r = drives.pop(0) if drives else {}
            if callable(r):
                r = r(w) or {}
            return {"status": "complete", "summary": "done", **r}
        return {"status": "complete", "summary": "done"}

    async def audit_on_rev(st, caps, models, efforts, tree_of, rev, s_,
                           label, *, tree_note, claims=None):
        seen["claims"].append(claims)
        failing = [{"case": "case 1", "file": DEFECT, "kind": "defect"}]
        out = {"failing_cases": failing, "findings": [], "kinds": [],
               "sample_kinds": [[], [], []], "samples": 3,
               "verdicts": {"case 1": "implementation_gap"},
               "failing_source": {"sha": rev}}
        if audit == "sustained" and claims:
            out.update(findings=[{"case": "case 1",
                                  "defect_kind": "harness_failure"}],
                       kinds=["harness_failure"],
                       verdicts={"case 1": "set_harness"})
        if audit == "abstained":
            out.update(samples=0, sample_kinds=[], verdicts={})
            out.pop("verdicts")
        return out

    async def rewrite(idx, task, st, caps, models, efforts, own, s_, note):
        new_dir = Path(str(s_["dir"]) + "-rewritten")
        shutil.copytree(s_["dir"], new_dir)
        return {"valid": True, **{k: s_.get(k) for k in L._SET_FIELDS},
                "dir": str(new_dir)}

    async def no_scope(*a, **k):
        return None
    monkeypatch.setattr(L, "_evaluate_acceptance_sets", fake_eval)
    monkeypatch.setattr(L, "claude_p", fake_claude_p)
    monkeypatch.setattr(L, "_acceptance_audit_on_rev", audit_on_rev)
    monkeypatch.setattr(L, "_acceptance_rewrite_set", rewrite)
    monkeypatch.setattr(L, "_acceptance_scope_judge_sets", no_scope)
    monkeypatch.setattr(L, "_acceptance_mechanical_findings",
                        lambda *a: [])
    return w, seen


def _rec(leerie, w) -> dict:
    return leerie._repo_record(w.st.data)["delivery_redrive"]


def _set(leerie, w) -> dict:
    return leerie._repo_record(w.st.data)["acceptance"]["sets"][0]


def _entries(prompt: str) -> list[dict]:
    """The typed entries of a re-drive note."""
    dec = json.JSONDecoder()
    i = prompt.index('[\n {\n  "kind"')
    entries, _end = dec.raw_decode(prompt[i:])
    return entries


def test_a_sustained_claim_rewrites_the_set_and_ends_its_work(
        leerie, tmp_path, monkeypatch):
    w, seen = _world(leerie, tmp_path, monkeypatch, audit="sustained",
                     drives=[{"set_case_objections": [dict(CLAIM)]}])
    w.run()
    rec = _rec(leerie, w)
    # The claim reached the audit as an input, with its kind and quotes.
    assert seen["claims"][0] == [{
        "case": "case 1", "defect_kind": "harness_failure", "file": DEFECT,
        "test_quote": CLAIM["test_quote"],
        "failure_quote": CLAIM["failure_quote"],
        "reason": CLAIM["reason"]}]
    (o,) = rec["set_objections"]
    assert (o["key"], o["case"], o["round"], o["group"]) == (
        KEY, "case 1", 1, 0)
    assert o["ruling"]["status"] == "sustained"
    s_ = _set(leerie, w)
    assert s_["rewrite"]["outcome"] == "replaced"
    assert s_["rewrite_rounds"] == 1
    assert s_["rewrite"]["triggers"] == ["set_audit"]
    # The audit is recorded with the claims it was given.
    assert s_["rewrite"]["original"]["dir"].endswith("set1")
    # The rewritten set passes on the tree: nothing is handed again, so no
    # fixer is told the reported defect still reproduces.
    assert [sid for sid, _p in seen["prompts"]] == [
        "delivery-redrive-r1-g0"]
    assert _rec(leerie, w)["rounds"][0]["groups"][0]["set_ruled"][
        "set_indices"] == [1]


def test_an_overruled_claim_leaves_the_case_a_defect(
        leerie, tmp_path, monkeypatch):
    w, seen = _world(leerie, tmp_path, monkeypatch, audit="overruled",
                     drives=[{"set_case_objections": [dict(CLAIM)]}])
    w.run()
    rec = _rec(leerie, w)
    assert [o["ruling"]["status"] for o in rec["set_objections"]] == [
        "overruled"]
    assert "rewrite" not in _set(leerie, w)
    assert leerie._redrive_contested_cases(rec) == {}
    # The next round is handed the case as a defect, with the runner's case
    # id and nothing contested.
    sids = [sid for sid, _p in seen["prompts"]]
    assert sids[:2] == ["delivery-redrive-r1-g0", "delivery-redrive-r2-g0"]
    e = next(x for x in _entries(seen["prompts"][1][1])
             if x.get("test_file") == DEFECT)
    assert e["kind"] == "defect"
    assert e["failing_cases"] == ["case 1"]
    assert "contested_cases" not in e


def test_an_unruled_claim_is_contested_and_fixing_it_alone_is_no_progress(
        leerie, tmp_path, monkeypatch):
    def fix(w):
        w.write("// FIXED\n", "fit production to the set")
    w, seen = _world(leerie, tmp_path, monkeypatch, audit="abstained",
                     drives=[{"set_case_objections": [dict(CLAIM)]}, fix])
    w.run()
    rec = _rec(leerie, w)
    assert rec["set_objections"][0]["ruling"]["status"] == "abstained"
    assert leerie._redrive_contested_cases(rec) == {KEY: {"case 1"}}
    # Round 2 is shown the case as contested, never as the defect alone.
    sid, prompt = seen["prompts"][1]
    assert sid == "delivery-redrive-r2-g0"
    e = next(x for x in _entries(prompt) if x.get("test_file") == DEFECT)
    assert e["contested_cases"] == ["case 1"]
    assert "CONTESTED CASES" in prompt
    # Its commit made only the contested case pass: no progress, undone.
    g = rec["rounds"][1]["groups"][0]
    assert g["fixed_cases"] == [f"{KEY}::case 1"]
    assert g["contested_fixed_cases"] == [f"{KEY}::case 1"]
    assert g["zero_progress"] is True
    assert g["rolled_back"] is True
    assert "FIXED" not in w.a_text("HEAD")


def test_only_a_handed_file_and_failing_case_is_kept(leerie):
    live = [{"kind": "defect", "key": KEY, "set_index": 1, "file": DEFECT,
             "failing_cases": ["case 1"]},
            {"kind": "defect", "key": "2:src/z.test.ts", "set_index": 2,
             "file": "src/z.test.ts", "failing_cases": []},
            {"kind": "unmet_item", "item_index": 0}]
    raw = [
        {**CLAIM, "test_file": "repo/" + DEFECT},          # suffix match
        {**CLAIM},                                           # duplicate
        {**CLAIM, "case": "case 9"},                         # not failing
        {**CLAIM, "test_file": "src/other.test.ts"},         # not handed
        {**CLAIM, "defect_kind": "none"},                    # no set kind
        {**CLAIM, "test_file": "src/z.test.ts", "case": "anything"},
        "not an object"]
    got = leerie._redrive_set_objections(raw, live)
    assert [(o["key"], o["file"], o["case"], o["set_index"]) for o in got] \
        == [(KEY, DEFECT, "case 1", 1),
            ("2:src/z.test.ts", "src/z.test.ts",
             "src/z.test.ts :: (file failed, no case named)", 2)]
    assert got[0]["test_quote"] == CLAIM["test_quote"]


def test_contested_cases_follow_the_latest_ruling(leerie):
    rec = {"set_objections": [
        {"key": KEY, "case": "a", "ruling": {"status": "abstained"}},
        {"key": KEY, "case": "a", "ruling": {"status": "overruled"}},
        {"key": KEY, "case": "b"},
        {"key": KEY, "case": "c", "ruling": {"status": "moot"}},
        {"key": KEY, "case": "d", "ruling": {"status": "sustained"}}]}
    contested = leerie._redrive_contested_cases(rec)
    assert contested == {KEY: {"b", "c"}}
    assert leerie._redrive_uncontested(
        [f"{KEY}::a", f"{KEY}::b", KEY, "2:x::b"], contested) == [
        f"{KEY}::a", "2:x::b"]


def test_a_sustained_claim_on_a_set_already_rewritten_marks_it_broken(
        leerie, tmp_path, monkeypatch):
    """The gate spent the set's one rewrite: a claim the audit sustains
    marks it broken — no second rewrite — and it leaves the work."""
    w, seen = _world(leerie, tmp_path, monkeypatch, audit="sustained",
                     drives=[{"set_case_objections": [dict(CLAIM)]}])
    rewrites: list[int] = []

    async def no_rewrite(idx, *a, **k):
        rewrites.append(idx)
        raise AssertionError("a spent rewrite is never drawn again")
    monkeypatch.setattr(leerie, "_acceptance_rewrite_set", no_rewrite)
    _set(leerie, w)["rewrite_rounds"] = 1
    w.st.save()
    w.run()
    rec = _rec(leerie, w)
    assert [o["ruling"]["status"] for o in rec["set_objections"]] == [
        "sustained"]
    s_ = _set(leerie, w)
    assert s_.get("broken") is True
    assert s_["rewrite_rounds"] == 1 and rewrites == []
    assert rec["rounds"][0]["groups"][0]["set_ruled"] == {
        "set_indices": [1], "failing": {}}
    assert [sid for sid, _p in seen["prompts"]] == [
        "delivery-redrive-r1-g0"]


def test_a_rewrite_on_a_claim_replaces_the_gates_verdict_of_that_set(
        leerie, tmp_path, monkeypatch):
    """The pass reads its failing sets from the gate's verdict on HEAD: a
    set the ruling rewrote has its entry there replaced by the rewritten
    set's result, so the next pass is never handed the old set."""
    w, seen = _world(leerie, tmp_path, monkeypatch, audit="sustained",
                     drives=[{"set_case_objections": [dict(CLAIM)]}])
    head = subprocess.run(
        ["git", "-C", str(w.staging), "rev-parse", "HEAD"],
        capture_output=True, text=True, check=True).stdout.strip()
    acc = leerie._repo_record(w.st.data)["acceptance"]
    acc["gate"] = {"final_sha": head, "final": [
        {"index": 1, "passed": False, "unmeasured": False,
         "failing_files": [DEFECT],
         "failing_cases": {DEFECT: ["case 1"]}}]}
    w.st.save()
    w.run()
    (r,) = leerie._repo_record(w.st.data)["acceptance"]["gate"]["final"]
    assert (r["index"], r["passed"], r["failing_files"]) == (1, True, [])


def test_a_skipped_audit_is_abstained_not_moot(leerie):
    failing = {"index": 1, "passed": False, "failing_files": [DEFECT],
               "failing_cases": {DEFECT: ["case 1"]}}
    passing = {"index": 1, "passed": True, "failing_files": []}
    skipped = {"failing_cases": [], "findings": [], "samples": 0,
               "skipped": "a set path already exists in the audited tree"}
    sampled = {"failing_cases": [{"case": "case 1"}], "findings": [],
               "samples": 3}
    counted = {**sampled, "findings": [{"case": "case 1"}]}
    status = leerie._set_objection_status
    assert status(False, skipped, failing, "case 1") == "abstained"
    assert status(False, skipped, passing, "case 1") == "moot"
    assert status(False, None, failing, "case 1") == "abstained"
    assert status(False, sampled, failing, "case 1") == "overruled"
    assert status(False, sampled, failing, "case 2") == "moot"
    assert status(False, counted, failing, "case 1") == "sustained"
    assert status(True, counted, failing, "case 1") == "barred"


def test_a_ruled_set_leaves_the_pass_with_its_failing_files_now(leerie):
    F = {KEY: {"set_index": 1, "file": DEFECT},
         "2:src/b.test.ts": {"set_index": 2, "file": "src/b.test.ts"}}
    assert leerie._redrive_apply_set_ruling(F, {}) is F
    new = {"1:src/n.test.ts": {"set_index": 1, "file": "src/n.test.ts"}}
    got = leerie._redrive_apply_set_ruling(
        F, {"set_ruled": {"set_indices": [1], "failing": new}})
    assert got == {"2:src/b.test.ts": F["2:src/b.test.ts"], **new}
