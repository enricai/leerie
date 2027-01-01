"""A case a round's commit turns failing is audited before it rolls the round
back (DESIGN §8; #1403).

One repository's run (leerie 0.113.401): every held-out set stubbed a
dependency's connection and asserted a call only the stub honours. The final
conformer, handed the review finding that quoted the real dependency, made
the fix in each of its three rounds; each was rolled back for the same three
passing cases, on byte-identical inputs, and the set audit — which types only
cases failing where it reads — never asked whether those cases could pass.

Real git, real pytest held-out sets, the real final pass, the real
acceptance repair loop and the real `_audit_heldout_breaks` /
`_acceptance_audit_in` / `_verify_set_audit_case`; `claude_p` answers the
conformer, the repair and the `set_auditor` (its quotes checked by code).
The delivery re-drive is driven on tests/test_delivery_redrive.py's World,
its break audit and its claim ruling stubbed: an excused break keeps the
group and becomes a set objection that ruling decides.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from tests.test_acceptance_gate import (  # noqa: F401  (fixtures by name)
    BUGGY, EFFORTS, MODELS, _caps, _confirm_at_once, _git, _make_sets,
    _no_set_audit, _repo, _st, _staging)
from tests.test_delivery_redrive import CONTROL, World
from tests.test_final_conformer_held_out_flip import (  # noqa: F401
    FIXED, _break_add, _conformer_result, run)

pytestmark = pytest.mark.real_break_audit


def _failing_cases(prompt: str) -> list[dict]:
    """The FAILING CASES block of a set_auditor payload."""
    head = prompt.index("FAILING CASES on this tree (")
    body = prompt[prompt.index(":\n", head) + 2:]
    return json.loads(body[:body.index("\n\n")])


def _auditor(verdict: str, quote: str, prod: str = "return a - b"):
    """A set_auditor answering every failing case with `verdict`; a
    `set_defect` is a `test_bug` quoting `quote` from the case's file and
    `prod` from `calc.py`: every case asked passed on the round's start, so
    an excuse names the line the round's change added there (DESIGN §8 *A
    case the set passed on an earlier commit fails only through what
    changed*; #1583)."""
    calls: list[dict] = []

    def answer(kw: dict) -> dict:
        calls.append(kw)
        cases = []
        for c in _failing_cases(kw["user_prompt"]):
            typed = verdict == "set_defect"
            cases.append({
                "case": c["case"], "verdict": verdict,
                "failure_origin": "case",
                "defect_kind": "test_bug" if typed else "none",
                "test_quote": ({"file": c["file"], "quote": quote} if typed
                               else {"file": "", "quote": ""}),
                "prod_quote": ({"file": "calc.py", "quote": prod} if typed
                               else {"file": "", "quote": ""}),
                "task_quote": "", "failure_quote": "",
                "reason": "only a stub could satisfy it" if typed
                          else "the change broke the reported behaviour"})
        return {"cases": cases}
    return answer, calls


def _final_pass(r, rounds: list, auditor) -> list[str]:
    c, staging = r["leerie"], r["staging"]
    heads: list[str] = []

    async def fake(**kw):
        if kw["schema_key"] == "set_auditor":
            return auditor(kw)
        i = len(heads)
        edit = rounds[i] if i < len(rounds) else None
        if edit is not None:
            edit(Path(kw["cwd"]))
            _git(Path(kw["cwd"]), "commit", "-qam", f"conformer: round {i}")
        heads.append(_git(staging, "rev-parse", "HEAD"))
        return _conformer_result(defect=i < len(rounds) - 1)
    r["monkeypatch"].setattr(c, "claude_p", fake)
    asyncio.run(c._run_final_conformance(
        r["st"].run_dir, r["st"], r["caps"],
        {"conformer": "sonnet", "set_auditor": "sonnet"},
        {"conformer": None, "set_auditor": None}))
    return heads


def test_a_break_the_audit_types_the_sets_own_keeps_the_round(run):
    """Round 0 turns the passing defect case of sets 2-5 failing; the audit
    types each a test bug, quoting the set: round 0 is kept, post-measured,
    and the cases stay failing cases of their sets (never dropped)."""
    staging = run["staging"]
    start = _git(staging, "rev-parse", "HEAD")
    answer, calls = _auditor("set_defect", "assert add(2, 3) == 5")
    heads = _final_pass(run, [_break_add], answer)
    assert len(heads) == 1
    assert _git(staging, "rev-parse", "HEAD") == heads[0] != start
    assert "round_rollbacks" not in run["st"].data
    assert run["axes"] == ["final-pre", "final-post"]
    # Sets 2-5, one audit each, told the tree is a round's commit.
    assert len(calls) == 4 * run["caps"].get(
        "set_audit_samples", run["leerie"].DEFAULT_CAPS["set_audit_samples"])
    assert all(run["leerie"].ACCEPTANCE_AUDIT_TREE_ROUND in kw["user_prompt"]
               for kw in calls)
    warnings = run["st"].data["conformance"]["_final"]["warnings"]
    assert ("final conformer round 0: 4 held-out case(s) its commit turned "
            "failing are the set's own (set audit) — not a break") in warnings
    store = run["st"].data["acceptance"]["break_audits"]
    assert sorted(len(v["audit"]["findings"]) for v in store.values()) == [
        1, 1, 1, 1]


def test_a_break_that_stands_ends_the_pass(run):
    """The audit types the broken cases implementation gaps: round 0 is
    rolled back and no round runs on its inputs again — one conformer call,
    though the round left a defect for a second."""
    staging = run["staging"]
    start = _git(staging, "rev-parse", "HEAD")
    answer, calls = _auditor("implementation_gap", "")
    heads = _final_pass(run, [_break_add, _break_add, _break_add], answer)
    assert len(heads) == 1
    assert _git(staging, "rev-parse", "HEAD") == start
    rows = run["st"].data["round_rollbacks"]
    assert [(x["label"], x["causes"]) for x in rows] == [
        ("round 0", ["broke_heldout_case"])]
    assert calls
    assert ("final conformer round 0: rolled back — broke 4 previously "
            "passing held-out case(s)") in run["st"].data["conformance"][
                "_final"]["warnings"]


def test_a_settled_bar_case_is_never_audited(run):
    """A bar case that fails again is a regression no worker types away:
    its break stands with no audit taken."""
    st = run["st"]
    for s_ in st.data["acceptance"]["sets"]:
        s_["settled_bar"] = {"run": "earlier", "set": s_["index"]}
    st.save()
    answer, calls = _auditor("set_defect", "assert add(2, 3) == 5")
    heads = _final_pass(run, [_break_add], answer)
    assert calls == []
    assert len(heads) == 1
    assert [x["label"] for x in st.data["round_rollbacks"]] == ["round 0"]


def test_the_audit_is_read_not_taken_again_and_is_shown_the_leads(run):
    """`_audit_heldout_breaks` on the same commit and cases reads its
    record; what the round was handed reaches the auditor as leads."""
    c, st, staging = run["leerie"], run["st"], run["staging"]
    caps = run["caps"]
    sets = st.data["acceptance"]["sets"]
    start = _git(staging, "rev-parse", "HEAD")
    before = asyncio.run(c._acceptance_sets_on(st, caps, str(staging), sets,
                                               start, "start"))
    _break_add(staging)
    _git(staging, "commit", "-qam", "break")
    head = _git(staging, "rev-parse", "HEAD")
    after = asyncio.run(c._acceptance_sets_on(st, caps, str(staging), sets,
                                              head, "head"))
    broken = c._acceptance_broken_cases(before, after)
    keys = c._acceptance_failing_keys(after, {r["index"] for r in after})
    answer, calls = _auditor("set_defect", "assert add(2, 3) == 5")

    async def fake(**kw):
        return answer(kw)
    run["monkeypatch"].setattr(c, "claude_p", fake)
    leads = c._break_audit_leads([{
        "kind": "review", "text": "the real dependency drops the third "
        "argument, so the call never reaches its target"}])
    models = {"set_auditor": "sonnet"}
    efforts = {"set_auditor": None}
    got = asyncio.run(c._audit_heldout_breaks(
        st, caps, models, efforts, keys, broken, head, start=start,
        label="t", handed=leads))
    assert [e["break"] for e in got] == sorted(broken) and len(got) == 4
    assert {e["defect_kind"] for e in got} == {"test_bug"}
    assert {e["test_quote"] for e in got} == {"assert add(2, 3) == 5"}
    n = len(calls)
    assert all("WHAT THE ROUND WAS HANDED" in kw["user_prompt"]
               and "drops the third argument" in kw["user_prompt"]
               for kw in calls)
    again = asyncio.run(c._audit_heldout_breaks(
        st, caps, models, efforts, keys, broken, head, start=start,
        label="t", handed=leads))
    assert again == got
    assert len(calls) == n
    # A verdict depends on the round's start (what counts as changed,
    # #1583): another start audits again, and its record replaces the
    # first's.
    other = asyncio.run(c._audit_heldout_breaks(
        st, caps, models, efforts, keys, broken, head, start=head,
        label="t", handed=leads))
    assert len(calls) == 2 * n
    # From the round's own commit nothing the round changed is new, so no
    # excuse counts.
    assert other == []
    assert {v["start"] for v in st.data["acceptance"]["break_audits"]
            .values()} == {head}


MIXED_CASES = ("from calc import add\n\n"
               "def test_two_and_three():\n    assert add(2, 3) == 5\n\n"
               "def test_three_and_zero():\n    assert add(3, 0) == 3\n")
# Fixes add(2, 3) and breaks add(3, 0), which passed before.
TRADE_FIX = ("def add(a, b):\n"
             "    return a + b if a == 2 else a * b\n")


@pytest.mark.parametrize("verdict, kept", [("set_defect", True),
                                           ("implementation_gap", False)])
def test_an_acceptance_repair_round_break_is_audited(
        leerie, tmp_path, monkeypatch, verdict, kept):
    """The repair round fixes one failing case and turns a passing one
    failing: typed the set's own, the break is excused and the round kept;
    typed a gap, it is rolled back as before."""
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head, working_branch="main")
    staging = _staging(st, repo)
    start = _git(staging, "rev-parse", "HEAD")
    sets = _make_sets(leerie, st, 1)
    (Path(sets[0]["dir"]) / "acc" / "test_defect_1.py").write_text(
        MIXED_CASES)
    st.data["acceptance"] = {"sets": sets}
    answer, calls = _auditor(verdict, "assert add(3, 0) == 3",
                             prod="return a + b if a == 2 else a * b")
    def trade(p: Path) -> None:
        (p / "calc.py").write_text(TRADE_FIX)
        _git(p, "commit", "-qam", "conformer: trade")
    fixers = [trade, lambda p: None]

    async def fake(**kw):
        if kw["schema_key"] == "set_auditor":
            return answer(kw)
        fixers.pop(0)(Path(kw["cwd"]))
        return {}
    monkeypatch.setattr(leerie, "claude_p", fake)
    asyncio.run(leerie._run_acceptance_gate(
        st.run_dir, st, _caps(leerie, 5), MODELS, EFFORTS))
    r1 = st.data["acceptance"]["gate"]["rounds"][0]
    assert calls
    assert len(r1["fixed_cases"]) == 1
    if kept:
        assert r1["broken_cases"] == []
        assert len(r1["excused_breaks"]) == 1
        assert "three_and_zero" in r1["excused_breaks"][0]
        assert not r1.get("rollback_reason")
        assert _git(staging, "rev-parse", "HEAD") != start
    else:
        assert len(r1["broken_cases"]) == 1
        assert "excused_breaks" not in r1
        assert r1["rollback_reason"] == (
            "broke previously passing held-out case(s)")
        assert _git(staging, "rev-parse", "HEAD") == start
        assert (staging / "calc.py").read_text() == BUGGY


def test_redrive_verdict_counts_breaks_without_the_excused(leerie):
    """`_redrive_verdict(excused=)`: an excused case is no break and no
    progress; a broken control file whose only failure is excused is no
    control break either."""
    F = {"1:a.py": {"kind": "defect", "failing_cases": ["a.py :: t1"]}}
    F1 = {"1:a.py": {"kind": "defect", "failing_cases": ["a.py :: t2"]},
          "2:c.py": {"kind": "control", "failing_cases": ["c.py :: k"]}}
    raw = leerie._redrive_verdict(F, F1, [])
    assert raw["broke_cases"] == ["1:a.py::a.py :: t2", "2:c.py::c.py :: k"]
    assert raw["ctl_new"] == ["2:c.py"] and raw["worse"]
    v = leerie._redrive_verdict(
        F, F1, [], excused=["1:a.py::a.py :: t2", "2:c.py::c.py :: k"])
    assert v["broke_cases"] == [] and v["ctl_new"] == []
    assert v["fixed_cases"] == raw["fixed_cases"] == ["1:a.py::a.py :: t1"]
    assert v["worse"] is False


@pytest.mark.parametrize("excuse", [True, False])
def test_a_redrive_groups_excused_break_is_kept_and_ruled_as_a_claim(
        leerie, tmp_path, monkeypatch, excuse):
    """A re-drive group fixes the defect and turns the control file failing.
    Excused by the break audit, the group is kept, and since no audit or
    rewrite follows the re-drive the case becomes a set objection the
    group's own ruling (`_redrive_rule_set_objections`) decides; not
    excused, the group is rolled back as before."""
    w = World(leerie, tmp_path)
    w.install(monkeypatch)
    start = _git(w.staging, "rev-parse", "HEAD")
    key = f"1:{CONTROL}"
    asked: list[list[str]] = []

    async def audit(st, caps, models, efforts, after, broken, rev, **kw):
        asked.append(sorted(broken))
        return ([{"break": key, "key": key, "set_index": 1, "file": CONTROL,
                  "case": leerie._audit_file_case_id(CONTROL),
                  "defect_kind": "coupling", "test_quote": "import { b }",
                  "failure_quote": "", "reason": "only a stub holds it"}]
                if excuse and key in broken else [])
    monkeypatch.setattr(leerie, "_audit_heldout_breaks", audit)
    ruled: list[list[dict]] = []

    async def rule(st, caps, models, efforts, staging, rec, vrec, ge, basis,
                   **kw):
        ruled.append(list(ge.get("set_objections") or []))
    monkeypatch.setattr(leerie, "_redrive_rule_set_objections", rule)

    def trade(w):
        w.write("export const a = 1; // FIXED BROKE\n")
    w.edits = [trade, trade]
    w.run()
    g1 = w.st.data["delivery_redrive"]["rounds"][0]["groups"][0]
    assert asked and asked[0] == [key]
    if excuse:
        assert g1["excused_breaks"] == [key]
        assert not g1.get("rolled_back") and not g1["worse"]
        assert g1["ctl_new"] == []
        assert _git(w.staging, "rev-parse", "HEAD") != start
        objs = [(o["key"], o["case"], o["defect_kind"])
                for o in w.st.data["delivery_redrive"]["set_objections"]]
        assert objs == [(key, leerie._audit_file_case_id(CONTROL),
                         "coupling")]
        assert [(o["key"], o["case"]) for o in ruled[0]] == [
            (key, leerie._audit_file_case_id(CONTROL))]
    else:
        assert "excused_breaks" not in g1
        assert g1["worse"] and g1["rolled_back"]
        assert g1["ctl_new"] == [key]
