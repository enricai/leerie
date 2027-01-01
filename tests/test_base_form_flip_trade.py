"""A base-form case a group restored and a probe its commit flipped are a
trade pair, judged at the next round's start — or, when no round follows, at
the next pass's start or the re-drive's end (DESIGN §8 *A confirmed probe's
reading is the task's to settle*, point 5; #1521, #1531).

Live (a measurement run, leerie 0.113.452): a delivery re-drive round handed
only `base_form_case` notes — an opus base-form escalation — restored seven
pinned cases, and its commit turned required item 3's confirmed falsifier
probe from passing to failing; it was rolled back. The flip pairing knew
only handed probes and defects, so `trade_pairs` stayed empty, nothing
reached the contradiction judge, and the cases stayed base-form work round
after round until the run ended unconverged.

The replay drives the real `_run_delivery_redrive` (real git, the real
pytest runner, B*, the flip rollback) with only `claude_p`, the base-form
measurement and the TS facts script stubbed: one pinned case (`add(2, 3) ==
-1`, add subtracting at the base) fails in its base form on the run's head,
where add was fixed to sum; the only way to restore it is to make add
subtract again, which flips item 0's confirmed probe (`add(2, 3) == 5`).
Synthetic text.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

import tests.test_met_items_refalsified_after_kept_rounds as _met
from tests.conftest import run_git_out as _git
from tests.test_met_items_refalsified_after_kept_rounds import (
    BUGGY_ADD, BUGGY_MUL, Replay)

PIN = "test_pin.py"
PIN_SRC = ("from calc import add\n\n\n"
           "def test_add_pins_the_difference():\n"
           "    assert add(2, 3) == -1\n")
CASE = "test_pin.py :: test_add_pins_the_difference"
EXCLUSIVE = {
    "same_entry_point": True, "same_input_by_meaning": True,
    "same_observable": True, "mutually_exclusive": True,
    "needs_new_distinction": False,
    "evidence": [
        {"test": "pinned", "quote": "assert add(2, 3) == -1"},
        {"test": "independent", "quote": "assert add(2, 3) == 5"}],
    "explanation": "Both call add(2, 3) and assert its value: -1 and 5."}
BOTH_CAN_HOLD = {**EXCLUSIVE, "mutually_exclusive": False,
                 "explanation": "an implementation can tell them apart"}
# `mutually_exclusive` claimed without one of the facts it rests on:
# `_contradiction_status` gives `unsettled`.
UNSETTLED = {**EXCLUSIVE, "same_observable": False}


def _repo_with_pin(tmp_path: Path) -> tuple[Path, str, str]:
    """`_met._repo`, its base also holding the pinned test `PIN`, which
    passes there (add subtracts) and fails on the run's head (add sums)."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@x")
    _git(repo, "config", "user.name", "t")
    (repo / "calc.py").write_text(BUGGY_ADD + "\n\n" + BUGGY_MUL)
    (repo / "conftest.py").write_text(
        "import sys, pathlib\n"
        "sys.path.insert(0, str(pathlib.Path(__file__).parent))\n")
    (repo / "test_smoke.py").write_text("def test_smoke():\n    pass\n")
    (repo / PIN).write_text(PIN_SRC)
    (repo / ".leerie").mkdir()
    (repo / ".leerie" / "config.toml").write_text(
        'test_scoped = "python3 -m pytest -q -p no:cacheprovider '
        '{test_files}"\n'
        'test = "python3 -m pytest -q -p no:cacheprovider"\n')
    (repo / ".gitignore").write_text(".leerie/runs/\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    base = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "-q", "-b", "sub-s1")
    (repo / "calc.py").write_text(_met.FIXED_ADD + "\n\n" + BUGGY_MUL)
    _git(repo, "commit", "-qam", "s1 work")
    _git(repo, "checkout", "-q", "main")
    _git(repo, "merge", "-q", "--no-ff", "-m", "leerie: integrate s1",
         "sub-s1")
    return repo, base, _git(repo, "rev-parse", "HEAD")


def _restore_pin(staging: Path) -> None:
    # The pinned case passes in its base form again; item 0's probe fails.
    (staging / "calc.py").write_text(BUGGY_ADD + "\n\n" + BUGGY_MUL)
    _git(staging, "commit", "-qam", "restore the pinned add")


class World:
    """The replay, the base-form case its only work, the judge answering
    `verdict` (or raising, a `WorkerError` instance)."""

    def __init__(self, leerie, tmp_path, monkeypatch, verdict):
        monkeypatch.setattr(_met, "_repo", _repo_with_pin)
        self.L = leerie
        self.r = r = Replay(leerie, tmp_path, monkeypatch,
                            edit=[_restore_pin] * 3)
        st = r.st
        gate = st.data["delivery_gate"]
        gate["unmet_final"] = []
        for x in gate["items"]:
            x["verdict"] = "met"
        st.data["acceptance"] = {"sets": [], "gate": {}}

        async def base_form(st_, caps, staging, before, **kw):
            text = _git(staging, "show", "HEAD:calc.py")
            fails = ([] if kw.get("reach_of") or "a - b" in text
                     else [CASE])
            return {"files": [PIN], "unmeasured": [], "unsettled": [],
                    "passed": [c for c in [CASE] if c not in fails],
                    "changed": [{"id": c, "file": PIN,
                                 "message": "assert 5 == -1"}
                                for c in fails]}
        monkeypatch.setattr(leerie, "_base_form_regressions", base_form)

        async def dropped(*a, **kw):
            return []
        monkeypatch.setattr(leerie, "_redrive_dropped_cases", dropped)
        self.verdict = verdict
        self.judged: list[dict] = []
        self.models: list[str] = []
        inner = leerie.claude_p
        world = self

        async def workers(**kw):
            if kw["schema_key"] == "contradiction_judge":
                cwd = Path(kw["cwd"])
                world.judged.append({
                    p.relative_to(cwd).as_posix(): p.read_text()
                    for p in cwd.rglob("*") if p.is_file()})
                if isinstance(world.verdict, Exception):
                    raise world.verdict
                return world.verdict
            if kw["schema_key"] == "implementer":
                world.models.append(kw["model"])
            return await inner(**kw)
        monkeypatch.setattr(leerie, "claude_p", workers)
        tree = asyncio.run(leerie._view_tree_sha(st, r.staging))
        st.data["existing_behaviour"] = {
            "tree_sha": tree, "base": leerie._diff_base(st), "files": [PIN],
            "changed": [{"id": CASE, "file": PIN,
                         "message": "assert 5 == -1"}]}
        st.save()

    def run(self) -> dict:
        self.r.run()
        return self.r.st.data["delivery_redrive"]


def _groups(rec: dict) -> list[dict]:
    return [g for rd in rec["rounds"] for g in rd["groups"]]


def _the_trade(rec: dict) -> dict:
    (t,) = rec["base_form_trades"]
    assert (t["case"], t["file"], t["item_index"]) == (CASE, PIN, 0)
    assert t["probe_key"].startswith("falsifier:")
    assert t["case_id"].endswith("test_add_returns_the_sum")
    assert t["probe"]["file"] == _met.PROBE_REL
    assert (t["round"], t["group"]) == (1, 0)
    assert [f"base-form:{CASE}", f"0:{t['probe_key']}"] in rec["trade_pairs"]
    return t


def test_an_exclusive_case_is_task_required_and_not_driven_again(
        leerie, tmp_path, monkeypatch):
    """The round restoring the case flips item 0's probe and is rolled
    back; the next round's start judges the case against that probe, finds
    them exclusive, and the case is task-required: no escalation drives it,
    nothing rides along. Before #1521 no pair formed, the judge was never
    called, and the opus escalation drove the case again."""
    w = World(leerie, tmp_path, monkeypatch, EXCLUSIVE)
    rec = w.run()
    (g,) = _groups(rec)
    assert g["notes"] == ["base_form_case"] and g["rolled_back"] is True
    assert [c["item_index"] for c in g["flip_regressed"]] == [0]
    t = _the_trade(rec)
    assert g["base_form_vs_probe"] == [
        {"case": CASE, "item_index": 0, "probe_key": t["probe_key"]}]
    assert (t["status"], t["rule"]) == ("exclusive", "task_required")
    # The judge was shown the case as the base has it, and the probe.
    (payload,) = w.judged
    assert payload[f"pinned/{PIN}"] == PIN_SRC
    assert payload[f"independent/{_met.PROBE_REL}"] == _met.PROBE_SRC
    assert list(leerie._redrive_task_required_cases(rec)) == [CASE]
    # It is in the run's one task-required set (#1518), which every
    # base-form hold reads.
    assert CASE in leerie._task_required_cases(w.r.st)
    assert w.models == ["sonnet"]
    assert leerie._redrive_base_form_open(w.r.st, rec) == []
    assert leerie._redrive_base_form_riding(w.r.st, rec) == []


def test_a_both_can_hold_pair_stays_a_hard_target_for_both(
        leerie, tmp_path, monkeypatch):
    """Judged `both_can_hold`, nothing is excused: the case's opus
    escalation still drives it, the verdict is reused when that round flips
    the probe again (one judge call), the case rides along after its two
    attempts, and the probe stays a control of every later group."""
    w = World(leerie, tmp_path, monkeypatch, BOTH_CAN_HOLD)
    rec = w.run()
    g1, g2 = _groups(rec)
    assert g1["rolled_back"] is True and g2["rolled_back"] is True
    assert [c["item_index"] for c in g2["flip_regressed"]] == [0]
    t = _the_trade(rec)
    assert (t["status"], t["rule"]) == ("both_can_hold", "regression")
    assert len(w.judged) == 1
    assert w.models == ["sonnet", leerie.MODEL_BASE_FORM_ESCALATION]
    assert leerie._redrive_task_required_cases(rec) == {}
    assert CASE not in leerie._task_required_cases(w.r.st)
    riding = leerie._redrive_base_form_riding(w.r.st, rec)
    assert [n["cases"] for n in riding] == [[CASE]]
    (flip,) = [n for n in rec["pending_controls"]
               if n["key"] == "met-item-0"]
    assert flip["probe"]["file"] == _met.PROBE_REL


def _resume(leerie, st):
    st.release_lock()
    st2 = leerie.State(st.state_root, st.run_id)
    assert st2.load()
    return st2


def test_a_trade_left_undecided_by_a_crash_is_judged_on_resume_with_no_new_call(
        leerie, tmp_path, monkeypatch):
    """A trade on disk with no decision — the run stopped after the
    rollback saved it — is decided at the next round's start from the
    verdict already recorded for the same case and probe: no second call,
    the same task-required set. A decided trade is never asked again."""
    w = World(leerie, tmp_path, monkeypatch, EXCLUSIVE)
    w.run()
    st = w.r.st
    st.data["delivery_redrive"]["base_form_trades"][0].pop("status")
    st.data["delivery_redrive"]["base_form_trades"][0].pop("rule")
    st.save()
    st2 = _resume(leerie, st)
    rec = st2.data["delivery_redrive"]
    got = asyncio.run(leerie._redrive_judge_base_form_trades(
        st2, w.r.caps, _met.MODELS, _met.EFFORTS, w.r.staging, rec))
    assert got == [CASE]
    assert len(w.judged) == 1
    assert rec["base_form_trades"][0]["status"] == "exclusive"
    assert list(leerie._redrive_task_required_cases(rec)) == [CASE]
    assert asyncio.run(leerie._redrive_judge_base_form_trades(
        st2, w.r.caps, _met.MODELS, _met.EFFORTS, w.r.staging, rec)) == []
    assert len(w.judged) == 1
    # Stopped before the judge ran at all: asked on resume.
    rec["base_form_trades"][0].pop("status")
    rec["contradiction_verdicts"] = []
    st2.save()
    st3 = _resume(leerie, st2)
    rec3 = st3.data["delivery_redrive"]
    assert asyncio.run(leerie._redrive_judge_base_form_trades(
        st3, w.r.caps, _met.MODELS, _met.EFFORTS, w.r.staging,
        rec3)) == [CASE]
    assert len(w.judged) == 2
    assert list(leerie._redrive_task_required_cases(rec3)) == [CASE]
    assert CASE in leerie._task_required_cases(st3)


def test_a_failed_call_decides_nothing_and_the_case_stays_work(
        leerie, tmp_path, monkeypatch):
    """A judge that fails decides nothing: the trade stays undecided (asked
    at each round's start), and the case is still base-form work."""
    w = World(leerie, tmp_path, monkeypatch, leerie.WorkerError("down"))
    rec = w.run()
    (t,) = rec["base_form_trades"]
    assert "status" not in t
    assert len(w.judged) >= 1
    assert leerie._redrive_task_required_cases(rec) == {}
    assert CASE not in leerie._task_required_cases(w.r.st)
    assert w.models == ["sonnet", leerie.MODEL_BASE_FORM_ESCALATION]


# --- the pair builder ---------------------------------------------------

def _rec(cases=(CASE,), rnd=1, gi=0) -> dict:
    return {"base_form_open": [{
                "kind": "base_form_case", "key": f"base-form:{PIN}",
                "file": PIN, "cases": list(cases)}],
            "base_form_driven": {f"base-form:{PIN}": {
                "file": PIN, "cases": list(cases), "fixed": [],
                "attempts": [{"round": rnd, "group": gi,
                              "cases": list(cases)}]}}}


def _sample(tmp_path: Path, lead_sets=()) -> dict:
    d = tmp_path / "probe"
    d.mkdir(exist_ok=True)
    (d / _met.PROBE_REL).parent.mkdir(parents=True, exist_ok=True)
    (d / _met.PROBE_REL).write_text(_met.PROBE_SRC)
    return {"confirmed": True, "case_id": "p :: test_add_returns_the_sum",
            "case_name": "test_add_returns_the_sum",
            "assertion_quote": "assert add(2, 3) == 5",
            "lead_sets": list(lead_sets),
            "probe_saved": {"dir": str(d), "file": _met.PROBE_REL}}


@pytest.mark.parametrize("ge,rnd,gi,expect", [
    ({"base_form_fixed": [CASE]}, 1, 0, 1),
    # Not restored by the group: its commit traded nothing for it.
    ({"base_form_fixed": []}, 1, 0, 0),
    # Restored by a group no attempt handed it to: its commit traded the
    # case for the probe all the same (#1528).
    ({"base_form_fixed": [CASE]}, 2, 0, 1),
])
def test_only_a_case_the_group_restored_pairs_whatever_it_was_handed(
        leerie, tmp_path, ge, rnd, gi, expect):
    got = leerie._redrive_base_form_flip_trades(
        _rec(), ge, rnd, gi, {3: [_sample(tmp_path)]}, [], None)
    assert len(got) == expect
    if expect:
        (t,) = got
        assert (t["case"], t["file"], t["item_index"]) == (CASE, PIN, 3)
        assert t["probe"]["case_name"] == "test_add_returns_the_sum"


def test_a_probe_no_fixer_may_see_pairs_but_is_never_judged(leerie, tmp_path,
                                                            monkeypatch):
    (t,) = leerie._redrive_base_form_flip_trades(
        _rec(), {"base_form_fixed": [CASE]}, 1, 0,
        {3: [_sample(tmp_path, lead_sets=[5])]}, [0], None)
    assert t["probe"] is None
    # An unreadable saved probe is no key: nothing pairs.
    assert leerie._redrive_base_form_flip_trades(
        _rec(), {"base_form_fixed": [CASE]}, 1, 0,
        {3: [{"confirmed": True, "case_id": "x"}]}, [], None) == []

    async def never(*a, **kw):
        raise AssertionError("judged a probe no fixer may see")
    monkeypatch.setattr(leerie, "_contradiction_verdict", never)
    monkeypatch.setattr(leerie, "_diff_base", lambda st: "b" * 40)
    rec = {"base_form_trades": [t], "contradiction_verdicts": []}
    assert asyncio.run(leerie._redrive_judge_base_form_trades(
        None, {}, {}, {}, tmp_path, rec)) == []
    assert "status" not in t


def test_a_trade_is_recorded_once_and_its_pair_joins_trade_pairs(leerie,
                                                                 tmp_path):
    (t,) = leerie._redrive_base_form_flip_trades(
        _rec(), {"base_form_fixed": [CASE]}, 1, 0,
        {3: [_sample(tmp_path)]}, [], None)
    rec: dict = {}
    pairs = {("1:falsifier:aa", "3:falsifier:bb")}
    assert leerie._redrive_base_form_trades_record(rec, [t], pairs) == [t]
    assert leerie._redrive_base_form_trades_record(rec, [dict(t)],
                                                   pairs) == []
    assert rec["base_form_trades"] == [t]
    assert rec["trade_pairs"] == sorted(
        [["1:falsifier:aa", "3:falsifier:bb"],
         [f"base-form:{CASE}", f"3:{t['probe_key']}"]])


# --- the re-drive's end is a round's start no group follows (#1531) --------

def _last_round(leerie, monkeypatch, w):
    """Make the round whose commit records the trade the re-drive's last:
    its drive spends the whole re-drive budget, so the next pass of the
    inner loop stops on the budget before any round's start."""
    inner = leerie.claude_p
    st = w.r.st

    async def spend(**kw):
        out = await inner(**kw)
        if kw["schema_key"] == "implementer":
            st.data["redrive_spent_sec"] = float(
                w.r.caps["redrive_budget_sec"]) * 10
        return out
    monkeypatch.setattr(leerie, "claude_p", spend)


def _changed_reason(leerie, st) -> str:
    """The V7 reason the real `_decide_outcome` gives the case still
    failing in its base form, read from the run's `outcome_reasons`."""
    assert leerie._decide_outcome(st, any_commits=True) == "unconverged"
    (reason,) = [r for r in st.data["outcome_reasons"]
                 if "(existing_behaviour_changed)" in r]
    return reason


def test_a_trade_the_last_round_made_is_judged_at_the_end_exclusive(
        leerie, tmp_path, monkeypatch):
    """The only round restores the case, flips item 0's probe, is rolled
    back and spends the budget: no round's start follows. The re-drive's
    end judges the pair, the verdict is `exclusive`, and the case is in the
    run's one task-required set before `done`. Before #1531 the trade stayed
    undecided, the judge was never called, and the case stayed a change."""
    w = World(leerie, tmp_path, monkeypatch, EXCLUSIVE)
    _last_round(leerie, monkeypatch, w)
    rec = w.run()
    (g,) = _groups(rec)
    assert g["rolled_back"] is True and len(rec["rounds"]) == 1
    t = _the_trade(rec)
    assert (t["status"], t["rule"]) == ("exclusive", "task_required")
    assert rec["done"] is True
    (payload,) = w.judged
    assert payload[f"pinned/{PIN}"] == PIN_SRC
    assert payload[f"independent/{_met.PROBE_REL}"] == _met.PROBE_SRC
    assert w.models == ["sonnet"]
    assert list(leerie._task_required_cases(w.r.st)) == [CASE]
    # The final check moves it out of `changed`: the PR lists it as the
    # task's change, the outcome counts no regression for it.
    eb = {"changed": [{"id": CASE, "file": PIN, "message": "m"}]}
    assert leerie._existing_behaviour_task_required(w.r.st, eb) is True
    assert eb["changed"] == []
    assert [r["id"] for r in eb["task_required"]] == [CASE]


def test_a_trade_the_last_round_made_judged_both_can_hold_stays_a_change(
        leerie, tmp_path, monkeypatch):
    """Judged `both_can_hold` at the end: nothing is excused, the case stays
    a change, and the outcome's words say the judge found both can hold and
    no change kept both."""
    w = World(leerie, tmp_path, monkeypatch, BOTH_CAN_HOLD)
    _last_round(leerie, monkeypatch, w)
    rec = w.run()
    t = _the_trade(rec)
    assert (t["status"], t["rule"]) == ("both_can_hold", "regression")
    assert t["answered"] is True and "unread" not in t
    assert len(w.judged) == 1 and w.models == ["sonnet"]
    assert CASE not in leerie._task_required_cases(w.r.st)
    reason = _changed_reason(leerie, w.r.st)
    assert reason.endswith(
        f"; of these, {CASE} can hold beside item 0's confirmed probe (the "
        "contradiction judge's verdict), and no re-drive change kept both")


def test_a_trade_the_last_round_made_judged_unsettled_is_named_unsettled(
        leerie, tmp_path, monkeypatch):
    """Judged `unsettled` at the end (`mutually_exclusive` claimed without
    the facts it rests on) and the intent question answered `no`: nothing
    is excused, the case stays a change, and the outcome's words say the
    judge could not settle it and a person decides — never that the judge
    found the case can hold beside the probe, a verdict nobody reached
    (#1539)."""
    asked: list[str] = []

    async def resolve(st, qid, question, context, *a):
        asked.append(qid)
        return "no"
    monkeypatch.setattr(leerie, "resolve_intent_conflict", resolve)
    w = World(leerie, tmp_path, monkeypatch, UNSETTLED)
    _last_round(leerie, monkeypatch, w)
    rec = w.run()
    t = _the_trade(rec)
    assert (t["status"], t["rule"]) == ("unsettled", "regression")
    assert t["answered"] is True and "unread" not in t
    assert len(w.judged) == 1 and len(asked) == 1
    assert CASE not in leerie._task_required_cases(w.r.st)
    reason = _changed_reason(leerie, w.r.st)
    assert reason.endswith(
        f"; of these, the contradiction judge could not settle whether "
        f"{CASE} can hold beside item 0's confirmed probe (a person "
        "decides)")
    assert "can hold beside item 0's confirmed probe (the contradiction " \
        "judge's verdict)" not in reason


def test_a_trade_no_judge_answered_is_named_as_no_verdict_read(
        leerie, tmp_path, monkeypatch):
    """The pair's facts cannot be read (`_contradiction_facts` errs, as for
    any language the facts script does not parse): `_contradiction_verdict`
    records `unsettled` with no judge call. That is no verdict (DESIGN §8
    *A pinned case no verdict reads is no evidence either way*): the trade
    records that no judge answered and why, the intent question says no
    judge's verdict could be read, and the real `_decide_outcome`'s reason
    names the case as one no contradiction verdict was read for, with the
    reason — never that the judge could not settle it, nor that it found
    both can hold (#1539)."""
    async def facts(*a, **kw):
        return {"error": "no parse"}
    monkeypatch.setattr(leerie, "_contradiction_facts", facts)
    asked: list[str] = []

    async def resolve(st, qid, question, context, *a):
        asked.append(question)
        return "no"
    monkeypatch.setattr(leerie, "resolve_intent_conflict", resolve)
    w = World(leerie, tmp_path, monkeypatch, BOTH_CAN_HOLD)
    _last_round(leerie, monkeypatch, w)
    rec = w.run()
    t = _the_trade(rec)
    why = ["the pinned case's facts could not be read",
           "the independent case's facts could not be read"]
    assert w.judged == []
    assert (t["status"], t["rule"]) == ("unsettled", "regression")
    assert CASE not in leerie._task_required_cases(w.r.st)
    reason = _changed_reason(leerie, w.r.st)
    assert reason.endswith(
        f"; of these, no contradiction verdict was read for {CASE} against "
        f"item 0's confirmed probe ({'; '.join(why)}) — a person decides")
    assert "could not settle" not in reason
    assert "can hold beside" not in reason
    (question,) = asked
    assert ("No independent judge's verdict on whether one implementation "
            f"can pass both could be read ({'; '.join(why)}).") in question
    assert "judge could not settle" not in question
    assert (t["answered"], t["unread"]) == (False, why)


def test_a_failed_call_at_the_end_stays_undecided_and_never_task_required(
        leerie, tmp_path, monkeypatch):
    """A judge that fails at the re-drive's end decides nothing: asked once
    there, the trade stays undecided, the case a change, and the outcome
    says no verdict read it."""
    w = World(leerie, tmp_path, monkeypatch, leerie.WorkerError("down"))
    _last_round(leerie, monkeypatch, w)
    rec = w.run()
    (t,) = rec["base_form_trades"]
    assert "status" not in t
    assert len(w.judged) == 1
    assert leerie._redrive_task_required_cases(rec) == {}
    assert CASE not in leerie._task_required_cases(w.r.st)
    assert _changed_reason(leerie, w.r.st).endswith(
        f"; of these, no verdict read {CASE} against item 0's confirmed "
        "probe its restoring change flipped")


def test_an_unfinished_re_drive_resumed_judges_the_trade_with_no_new_call(
        leerie, tmp_path, monkeypatch):
    """A re-drive stopped after the last round's rollback, before its end
    (`done` unset, the trade undecided on disk): the resumed re-drive does
    no round — its budget is spent — and judges the trade at its end from
    the verdict already recorded for the same case and probe."""
    w = World(leerie, tmp_path, monkeypatch, EXCLUSIVE)
    _last_round(leerie, monkeypatch, w)
    w.run()
    st = w.r.st
    rec = st.data["delivery_redrive"]
    for k in ("status", "rule"):
        rec["base_form_trades"][0].pop(k)
    rec.pop("done")
    st.save()
    st2 = _resume(leerie, st)
    w.r.st = st2
    rec2 = w.run()
    assert len(rec2["rounds"]) == 1
    assert (rec2["base_form_trades"][0]["status"],
            rec2["base_form_trades"][0]["rule"]) == ("exclusive",
                                                     "task_required")
    assert rec2["done"] is True
    assert len(w.judged) == 1
    assert list(leerie._task_required_cases(st2)) == [CASE]


def test_a_case_a_trade_settles_leaves_every_contest_that_named_it(
        leerie, tmp_path, monkeypatch):
    """A recorded contest naming the case a trade's verdict settles
    task-required is decided again then (DESIGN §8 *A case the task
    requires to change conflicts with no item*): the case leaves it, a
    contest left with no case is lifted, one with another case keeps it."""
    w = World(leerie, tmp_path, monkeypatch, EXCLUSIVE)
    _last_round(leerie, monkeypatch, w)
    w.run()
    st = w.r.st
    rec = st.data["delivery_redrive"]
    rec["base_form_trades"][0].pop("status")
    rec["base_form_trades"][0].pop("rule")
    rec["contradiction_verdicts"] = []
    other = {"id": "test_x.py :: test_other", "file": "test_x.py"}
    rec["contested_probes"] = [
        {"item_index": 1, "probe_test_file": "p1.py", "round": 1,
         "group": 0, "tests": [{"id": CASE, "file": PIN}]},
        {"item_index": 0, "probe_test_file": "p0.py", "round": 1,
         "group": 0, "tests": [{"id": CASE, "file": PIN}, other]}]
    st.save()
    got = asyncio.run(leerie._redrive_judge_base_form_trades(
        st, w.r.caps, _met.MODELS, _met.EFFORTS, w.r.staging, rec))
    assert got == [CASE]
    assert rec["contested_probes"] == [
        {"item_index": 0, "probe_test_file": "p0.py", "round": 1,
         "group": 0, "tests": [other]}]
    (lifted,) = rec["contests_lifted"]
    assert (lifted["item_index"], lifted["cases"]) == (1, [CASE])


def test_the_trade_words_name_only_cases_still_failing(leerie):
    """`_base_form_trade_text`: each decided non-task-required trade in the
    words of its own status — `both_can_hold` that the case can hold beside
    the probe, `unsettled` that the judge could not settle it (#1539) — then
    an undecided one with a shown probe, each sorted; a case no longer in
    `changed`, a task-required trade and a probe no fixer may see are not
    named. Case `d` has one trade of each decided status: neither status's
    words take the other's."""
    changed = [{"id": "b"}, {"id": "a"}, {"id": "c"}, {"id": "d"}]
    trades = [
        {"case": "b", "item_index": 2, "status": "unsettled",
         "rule": "regression", "answered": True, "probe": {}},
        {"case": "a", "item_index": 1, "status": "both_can_hold",
         "rule": "regression", "answered": True, "probe": {}},
        {"case": "a", "item_index": 3, "status": "both_can_hold",
         "rule": "regression", "answered": True, "probe": {}},
        {"case": "d", "item_index": 6, "status": "unsettled",
         "rule": "regression", "answered": True, "probe": {}},
        {"case": "d", "item_index": 7, "status": "both_can_hold",
         "rule": "regression", "answered": True, "probe": {}},
        {"case": "c", "item_index": 0, "probe": {"file": "p.py"}},
        {"case": "c", "item_index": 4, "probe": None},
        {"case": "gone", "item_index": 0, "status": "both_can_hold",
         "rule": "regression", "answered": True, "probe": {}},
        {"case": "b", "item_index": 5, "status": "exclusive",
         "rule": "task_required", "probe": {}},
        {"case": "a", "item_index": 8, "status": "unsettled",
         "rule": "task_required", "probe": {}}]
    assert leerie._base_form_trade_text(changed, trades) == (
        "; of these, a can hold beside item 1's confirmed probe and item "
        "3's confirmed probe (the contradiction judge's verdict), and no "
        "re-drive change kept both; d can hold beside item 7's confirmed "
        "probe (the contradiction judge's verdict), and no re-drive change "
        "kept both; the contradiction judge could not settle whether b can "
        "hold beside item 2's confirmed probe (a person decides); the "
        "contradiction judge could not settle whether d can hold beside "
        "item 6's confirmed probe (a person decides); no verdict read c "
        "against item 0's confirmed probe its restoring change flipped")
    assert leerie._base_form_trade_text(changed, None) == ""
    assert leerie._base_form_trade_text([], trades) == ""


def test_a_trade_no_judge_answered_is_worded_as_none_whatever_its_status(
        leerie):
    """`_base_form_trade_text` words a decided trade by whether a judge
    answered it first (#1539): one recorded with no call (`answered`
    False) is "no contradiction verdict was read", with its `unread`
    reasons, per case and reason; a trade with no `answered` (recorded
    before the field) is no answer either — a status alone does not tell an
    answer from none. An answered `unsettled` keeps the judge's words."""
    changed = [{"id": "a"}, {"id": "b"}, {"id": "c"}]
    why = ["the pinned case's facts could not be read"]
    trades = [
        {"case": "b", "item_index": 1, "status": "unsettled",
         "rule": "regression", "answered": False, "unread": why,
         "probe": {}},
        {"case": "b", "item_index": 2, "status": "unsettled",
         "rule": "regression", "answered": False, "unread": why,
         "probe": {}},
        {"case": "a", "item_index": 0, "status": "unsettled",
         "rule": "regression", "probe": {}},
        {"case": "c", "item_index": 3, "status": "unsettled",
         "rule": "regression", "answered": True, "probe": {}}]
    assert leerie._base_form_trade_text(changed, trades) == (
        "; of these, the contradiction judge could not settle whether c "
        "can hold beside item 3's confirmed probe (a person decides); no "
        "contradiction verdict was read for a against item 0's confirmed "
        "probe (no judge's answer recorded) — a person decides; no "
        "contradiction verdict was read for b against item 1's confirmed "
        "probe and item 2's confirmed probe (the pinned case's facts could "
        "not be read) — a person decides")


def test_the_intent_question_names_a_judge_only_when_one_answered(leerie):
    """`_contradiction_question` on an `unsettled`, either form: that the
    judge could not settle the pair only when one answered; a verdict
    recorded with no call says no judge's verdict could be read, and why
    (#1539)."""
    base = {"case": "t.py :: test_x", "file": "t.py", "item_index": 0,
            "probe_test_file": "p/test_p.py", "status": "unsettled"}
    answered = {**base, "mutually_exclusive": True}
    none = {**base, "failures": ["the pinned file at the base or the probe "
                                 "is unreadable"]}
    for form in ({}, {"form": "run", "rev": "abc"}):
        q = leerie._contradiction_question({**answered, **form}, "item")
        assert ("An independent judge could not settle whether one "
                "implementation can pass both.") in q
        q = leerie._contradiction_question({**none, **form}, "item")
        assert ("No independent judge's verdict on whether one "
                "implementation can pass both could be read (the pinned "
                "file at the base or the probe is unreadable).") in q
        assert "could not settle" not in q


def test_every_status_a_base_form_trade_reports_has_its_own_words(leerie):
    """`_BASE_FORM_TRADE_WORDS` names every contradiction status but
    `exclusive` — which a base-form trade's rule always makes task-required
    (`_contradiction_rule`), so the case is not in `changed` — and no two
    statuses share words (#1539). A status added without words fails here,
    not in the run's outcome."""
    words = leerie._BASE_FORM_TRADE_WORDS
    assert set(words) == set(leerie.CONTRADICTION_STATUSES) - {"exclusive"}
    assert len(set(words.values())) == len(words)
    assert leerie._contradiction_rule(
        {"status": "exclusive"}) == "task_required"
