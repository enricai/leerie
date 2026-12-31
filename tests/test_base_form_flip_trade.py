"""A base-form case a group restored and a probe its commit flipped are a
trade pair, judged at the next round's start (DESIGN §8 *A confirmed probe's
reading is the task's to settle*, point 5; #1521).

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
    return {"base_form_driven": {f"base-form:{PIN}": {
        "file": PIN, "cases": list(cases), "fixed": [],
        "attempts": [{"round": rnd, "group": gi, "cases": list(cases)}]}}}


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
    # Restored, but carried by another group's attempt.
    ({"base_form_fixed": [CASE]}, 2, 0, 0),
])
def test_only_a_case_the_group_restored_and_carried_pairs(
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
