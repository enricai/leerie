"""A test the run wrote is judged too, and changed in the same round when the
item wins (DESIGN §8 *Delivery re-drive* rule 4, *A test the run wrote is
judged too, and changed in the same round when the item wins*; #502).

A target repository's run (leerie 0.104.3): a keep-both swing made three items' probes
pass, kept every base-pinned case green, and was rolled back for one case of
a test the run itself had written — a test asserting the behaviour the item
forbids. The old rule read a new failure in a file the run added or changed
as "the run wrote what it pins", an ordinary new failure, so nothing judged
it, and the run ended `unconverged`.

Now such a case is a pinned case read in the form the run wrote, judged by
the contradiction judge, and — since both sides were written from the task —
handed to the intent resolver with every required item's words; only its
`yes` makes the case task-required. Then the group's implementer changes the
run's test in the same round, and that commit is measured from the start
before anything is kept. A case is never dropped from the round's failures.

Every re-drive test drives the real `_run_delivery_redrive` over a real git
repository and a real pytest (`tests/test_shown_probe_contest.py`'s `World`):
the probe re-run in the held-out sandbox, near tests, the closure, the
failing-test-ID diff under B*, the base-form check. Stubbed: `claude_p` (the
implementer, committing in staging; the judge, answering a recorded verdict;
the intent resolver) and the facts script's read of a pytest file, which it
cannot parse (`_facts_for`, as every pytest-probe gate test stubs it).
"""
from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path

import pytest

import tests.test_shown_probe_contest as tsp
from tests.conftest import attempted_handed_targets
from tests.conftest import run_git_out as _git
from tests.test_contradiction_judge import (BOTH_CAN_HOLD, EXCL_PROBE,
                                            EXCLUSIVE, _intent)
from tests.test_delivery_detection import _facts_for, _placed
from tests.test_shown_probe_contest import (HONEST, ITEM, PIN_ID, PIN_REL,
                                            PIN_SRC, World, _groups)

# The run's test rewritten to the item's behaviour: what the follow-up does.
PIN_AGREES = ("from calc import add\n\n\n"
              "def test_add_of_equal_numbers_is_zero():\n"
              "    assert add(2, 2) == 4\n")
OTHER_ITEM = "add(2, 2) returns 0"


@pytest.fixture(autouse=True)
def _quiet(leerie, monkeypatch):
    monkeypatch.setattr(leerie, "_host_cpu_psi", lambda *a, **k: 0.0)
    monkeypatch.setattr(leerie, "_probe_case_facts_placed", _placed(
        lambda tree, src, case: _facts_for(Path(src).read_text())))
    yield


class RunWritten(World):
    """`World` whose pinning test `tests/test_pin.py` the run's own subtask
    added (`add(2, 2) == 0`), with the item's probe asserting the opposite
    for the same input (`add(2, 2) == 4`). `claude_p` answers the judge with
    `verdicts` in order and the intent resolver with `intent`, recording
    every call; `rounds` re-drive rounds are open."""

    def __init__(self, leerie, tmp_path: Path, verdicts: list[dict], *,
                 intent: str = "yes", rounds: int = 1,
                 other_item: bool = False):
        super().__init__(leerie, tmp_path, pin_added_by_run=True)
        probe = (self.st.run_dir / "acceptance" / "probes" / "i0"
                 / self.probe_rel)
        probe.write_text(EXCL_PROBE)
        if other_item:
            self.st.data["required_items"].append(
                {"item": OTHER_ITEM, "span": "S2", "verifiability": "tree"})
            self.st.data["delivery_gate"]["items"].append(
                {"item_index": 1, "verdict": "met", "by": ["judge"]})
        self.st.data["baseline_failing_ids"] = []
        self.st.save()
        self.rounds = rounds
        self.verdicts = list(verdicts)
        self.judged: list[dict] = []
        self.resolved: list[dict] = []
        self.intent = _intent(intent)

    def _caps(self) -> dict:
        return {**super()._caps(),
                "subtask_redrive_rounds": getattr(self, "rounds", 2)}

    def run(self, monkeypatch) -> dict:
        world = self

        async def fake_claude_p(**kw):
            if kw["schema_key"] == "contradiction_judge":
                cwd = Path(kw["cwd"])
                world.judged.append({
                    p.relative_to(cwd).as_posix(): p.read_text()
                    for p in cwd.rglob("*") if p.is_file()})
                return world.verdicts.pop(0)
            if kw["schema_key"] == "intent_resolver":
                world.resolved.append(kw)
                return world.intent
            assert kw["schema_key"] == "implementer", kw["schema_key"]
            world.calls.append({"prompt": kw["user_prompt"],
                                "sid": kw.get("sid")})
            edit = world.edits.pop(0) if world.edits else None
            if edit:
                edit(world)
            # It ran the probe it was handed through its self-check (#1088).
            return attempted_handed_targets(
                kw, {"status": "complete", "summary": "done"})
        monkeypatch.setattr(self.L, "claude_p", fake_claude_p)
        asyncio.run(self.L._run_delivery_redrive(
            self.st.run_dir, self.st, self._caps(),
            {"implementer": "sonnet"}, {"implementer": "low"}))
        return self.st.data["delivery_redrive"]

    def staging_pytest(self) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["python3", "-m", "pytest", "-q", "-p", "no:cacheprovider",
             "tests"], cwd=self.staging, capture_output=True, text=True)


def _fix(w) -> None:
    w.commit({"calc.py": HONEST})


def _change_run_test(w) -> None:
    w.commit({PIN_REL: PIN_AGREES}, msg="the run's test agrees with item 0")


def test_the_item_wins_and_the_run_test_is_changed_in_the_same_round(
        leerie, tmp_path, monkeypatch):
    """#502's shape: the probe passes and only the run's own test breaks.
    It is judged (read as the run wrote it), the resolver says the task
    requires the probe's behaviour, the implementer changes the run's test
    in the same round, and that commit is measured before it is kept: one
    round, kept, every test green, the item met."""
    w = RunWritten(leerie, tmp_path, [EXCLUSIVE], intent="yes")
    w.edits = [_fix, _change_run_test]
    rec = w.run(monkeypatch)
    [g] = _groups(rec)
    assert g["probes_after"] == {"0": "pass"}
    assert not g.get("rolled_back"), g.get("rollback_reason")
    assert g.get("new_failures") == []
    assert rec["contested_probes"] == []
    # Judged: one call, shown the run's test as the run wrote it at the
    # group's start, never the follow-up's rewrite.
    [payload] = w.judged
    assert payload[f"pinned/{PIN_REL}"] == PIN_SRC
    [v] = rec["contradiction_verdicts"]
    assert (v["form"], v["rev"], v["status"]) == ("run", w.head, "exclusive")
    assert v["intent_decision"] == "yes"
    # The resolver was asked the run-written question, with every item.
    [r] = w.resolved
    assert "this run itself wrote earlier" in r["user_prompt"]
    assert "pins behaviour the repository has at the run's base" not in \
        r["user_prompt"]
    assert f'(0) "{ITEM}"' in r["user_prompt"]
    # The follow-up: the same group's implementer, told which case to change.
    assert len(w.calls) == 2
    assert "SAME-ROUND FOLLOW-UP" in w.calls[1]["prompt"]
    assert PIN_ID in w.calls[1]["prompt"] and PIN_REL in w.calls[1]["prompt"]
    ch = g["run_test_change"]
    assert ch["files"] == [PIN_REL] and ch["items"] == [0]
    assert "void" not in ch and ch["post_sha"] == g["post_sha"]
    # What ships: the fix and the changed test, both on staging, all green.
    assert _git(w.staging, "show", "HEAD:calc.py") == HONEST.rstrip("\n")
    assert _git(w.staging, "show", f"HEAD:{PIN_REL}") == \
        PIN_AGREES.rstrip("\n")
    r = w.staging_pytest()
    assert r.returncode == 0, r.stdout
    assert w.st.data["delivery_gate"]["unmet_final"] == []
    # A verdict on the run's form never excuses a base form.
    assert leerie._redrive_task_required_cases(rec) == {}


def test_a_follow_up_that_leaves_the_run_test_red_rolls_back(
        leerie, tmp_path, monkeypatch):
    """The item wins but the follow-up changes nothing: the case is still a
    new failure, so the round rolls back as worse — never kept with the
    run's test red — and the next round is told this test the run wrote
    must change."""
    w = RunWritten(leerie, tmp_path, [EXCLUSIVE], intent="yes", rounds=2)
    w.edits = [_fix, None, _fix, _change_run_test]
    rec = w.run(monkeypatch)
    g1, g2 = _groups(rec)
    assert g1["rolled_back"] is True
    assert g1["run_test_change"].get("no_change") is True
    assert any(PIN_ID in c for c in g1["new_failures"])
    assert rec["contested_probes"] == []
    [n] = [n for n in rec["pending_controls"] if PIN_ID in n["key"]]
    assert "which this run itself wrote earlier" in n["detail"]
    assert "Change this test case to what the item requires" in n["detail"]
    # Round 2 was handed the note, broke the case again, changed it in its
    # follow-up, and was kept: the verdict was reused, not asked again.
    assert "which this run itself wrote earlier" in w.calls[2]["prompt"]
    assert not g2.get("rolled_back"), g2.get("rollback_reason")
    assert len(w.judged) == 1 and len(w.resolved) == 1
    assert w.staging_pytest().returncode == 0


def test_a_run_test_the_task_requires_wins_and_the_probe_is_contested(
        leerie, tmp_path, monkeypatch):
    """M1: the run's test is the right one (the resolver: the task does not
    require the probe's behaviour). Exclusive alone does not change a test
    the run wrote: the round rolls back, the probe is contested, and the
    run's test is never rewritten — no later round can bend it to the probe."""
    w = RunWritten(leerie, tmp_path, [EXCLUSIVE], intent="no", rounds=2)
    w.edits = [_fix, lambda w: w.commit({"calc.py": HONEST,
                                         PIN_REL: PIN_AGREES})]
    rec = w.run(monkeypatch)
    [g] = _groups(rec)
    assert g["rolled_back"] is True and "run_test_change" not in g
    assert "task_required" not in g
    [c] = rec["contested_probes"]
    assert c["item_index"] == 0
    assert [(t["file"], t.get("form")) for t in c["tests"]] == [
        (PIN_REL, "run")]
    assert len(w.calls) == 1
    assert _git(w.staging, "rev-parse", "HEAD") == w.head
    assert _git(w.staging, "show", f"HEAD:{PIN_REL}") == PIN_SRC.rstrip("\n")
    assert leerie._decide_outcome(w.st, any_commits=True) == "unconverged"


def test_a_run_test_guarding_another_item_is_asked_with_that_item(
        leerie, tmp_path, monkeypatch):
    """M2: the run's test carries another required item (item 1, "add(2, 2)
    returns 0"). The resolver is asked with that item's words, answers that
    the run's test asserts what the task requires, and the round rolls back:
    the guard is never changed on item 0's probe alone."""
    w = RunWritten(leerie, tmp_path, [EXCLUSIVE], intent="no",
                   other_item=True)
    w.edits = [_fix, _change_run_test]
    rec = w.run(monkeypatch)
    [g] = _groups(rec)
    assert g["rolled_back"] is True and "run_test_change" not in g
    [r] = w.resolved
    assert f'(1) "{OTHER_ITEM}"' in r["user_prompt"]
    assert "for any other required item" in r["user_prompt"]
    assert len(w.calls) == 1
    assert _git(w.staging, "show", f"HEAD:{PIN_REL}") == PIN_SRC.rstrip("\n")


# A `both_can_hold` on cases that drive different code and observe different
# things: nothing for the task to decide (in #659's run, 12 of the 16 pairs).
UNRELATED = {**BOTH_CAN_HOLD, "same_entry_point": False,
             "same_input_by_meaning": False, "same_observable": False}
# #659's message pair: the same entry point and observable; the judge passes
# both by branching on a fixture value.
SPECIAL_CASE = {**BOTH_CAN_HOLD, "same_input_by_meaning": False,
                "explanation": "return 4 only when the first argument is "
                               "at least 1000"}
# #665, #659's pacing pair: different entry points and observables, like the
# unrelated pairs, but the judge passes both only through a distinction the
# code does not make today (a new keying option no item asks for).
NEW_DISTINCTION = {**UNRELATED, "needs_new_distinction": True,
                   "explanation": "give the helper a new option that keys "
                                  "its result by the first argument only, "
                                  "and pass it from the probe's entry point"}


def test_a_reconcilable_run_test_gets_the_keep_both_swing(
        leerie, tmp_path, monkeypatch):
    """`both_can_hold` on cases unrelated by every fact (`UNRELATED`): the
    resolver is not asked and the case is a regression — the keep-both
    swing is scheduled, as for a base case. The swing (its probe a
    `keep_both_case` note's) breaks the run's test again; the reused
    verdict gives no second swing for that case, and — a `both_can_hold`
    verdict being no evidence of a conflict — the probe is not contested
    either (#1524): the owner's one round spent, the item stays unmet."""
    w = RunWritten(leerie, tmp_path, [UNRELATED], rounds=1)
    w.edits = [_fix, _fix]
    rec = w.run(monkeypatch)
    g1, g2 = _groups(rec)
    assert g1["rolled_back"] is True
    assert g1.get("keep_both_scheduled") == [0]
    assert g2["notes"] == ["keep_both_case"] and g2["rolled_back"] is True
    assert rec["contested_probes"] == []
    assert all("probe_conflict" not in g for g in (g1, g2))
    assert w.resolved == [] and len(w.calls) == 2 and len(w.judged) == 1


def test_both_can_hold_by_a_special_case_goes_to_the_resolver(
        leerie, tmp_path, monkeypatch):
    """#659: the judge says both can hold, but the two cases drive the same
    entry point and assert the same observable — it passes both only by
    telling their inputs apart (a fixture value). Which one the task
    requires is a reading of it: the resolver is asked — with the judge's
    joint implementation in the question — and on its `yes` the run's test
    is changed in the same round, the group kept, the item met. No
    keep-both swing is spent keeping the run's own test."""
    w = RunWritten(leerie, tmp_path, [SPECIAL_CASE], intent="yes")
    w.edits = [_fix, _change_run_test]
    rec = w.run(monkeypatch)
    [g] = _groups(rec)
    assert g["probes_after"] == {"0": "pass"}
    assert not g.get("rolled_back"), g.get("rollback_reason")
    assert g.get("new_failures") == []
    assert "keep_both_scheduled" not in g
    assert rec.get("keep_both_open", []) == []
    assert rec["contested_probes"] == []
    [v] = rec["contradiction_verdicts"]
    assert (v["form"], v["status"], v["intent_decision"]) == (
        "run", "both_can_hold", "yes")
    [r] = w.resolved
    assert "this run itself wrote earlier" in r["user_prompt"]
    assert SPECIAL_CASE["explanation"] in r["user_prompt"]
    assert "could pass both only this way" in r["user_prompt"]
    assert "found that no implementation can pass both" not in \
        r["user_prompt"]
    assert len(w.calls) == 2
    assert "SAME-ROUND FOLLOW-UP" in w.calls[1]["prompt"]
    assert _git(w.staging, "show", "HEAD:calc.py") == HONEST.rstrip("\n")
    assert _git(w.staging, "show", f"HEAD:{PIN_REL}") == \
        PIN_AGREES.rstrip("\n")
    assert w.staging_pytest().returncode == 0
    assert w.st.data["delivery_gate"]["unmet_final"] == []


def test_both_can_hold_by_a_new_distinction_goes_to_the_resolver(
        leerie, tmp_path, monkeypatch):
    """#665: the judge puts the two cases on different entry points and
    observables (every fact false, as an unrelated pair), but passes both
    only through a distinction the code does not make today — a new keying
    option. The resolver is asked with that joint implementation; on its
    `yes` the run's test is changed in the same round, the group kept, the
    item met, and no keep-both swing keeps the run's test."""
    w = RunWritten(leerie, tmp_path, [NEW_DISTINCTION], intent="yes")
    w.edits = [_fix, _change_run_test]
    rec = w.run(monkeypatch)
    [g] = _groups(rec)
    assert g["probes_after"] == {"0": "pass"}
    assert not g.get("rolled_back"), g.get("rollback_reason")
    assert g.get("new_failures") == []
    assert "keep_both_scheduled" not in g
    assert rec.get("keep_both_open", []) == []
    assert rec["contested_probes"] == []
    [v] = rec["contradiction_verdicts"]
    assert (v["form"], v["status"], v["same_entry_point"],
            v["same_observable"], v["needs_new_distinction"],
            v["intent_decision"]) == (
        "run", "both_can_hold", False, False, True, "yes")
    [r] = w.resolved
    assert "this run itself wrote earlier" in r["user_prompt"]
    assert NEW_DISTINCTION["explanation"] in r["user_prompt"]
    assert "could pass both only this way" in r["user_prompt"]
    assert len(w.calls) == 2
    assert "SAME-ROUND FOLLOW-UP" in w.calls[1]["prompt"]
    assert _git(w.staging, "show", "HEAD:calc.py") == HONEST.rstrip("\n")
    assert _git(w.staging, "show", f"HEAD:{PIN_REL}") == \
        PIN_AGREES.rstrip("\n")
    assert w.staging_pytest().returncode == 0
    assert w.st.data["delivery_gate"]["unmet_final"] == []


def test_a_special_case_the_resolver_rejects_gets_the_keep_both_swing(
        leerie, tmp_path, monkeypatch):
    """The resolver says the run's test asserts what the task requires: the
    case stays a regression and the keep-both swing is scheduled as before
    — asked once, the reused verdict asks nothing more. The rollback's
    note calls the case the run's own test, never an existing test to keep
    passing."""
    w = RunWritten(leerie, tmp_path, [SPECIAL_CASE], intent="no", rounds=1)
    w.edits = [_fix, _fix]
    rec = w.run(monkeypatch)
    g1, g2 = _groups(rec)
    assert g1["rolled_back"] is True
    assert g1.get("keep_both_scheduled") == [0]
    assert g2["notes"] == ["keep_both_case"] and g2["rolled_back"] is True
    [kb] = rec["keep_both_open"]
    assert len(kb["keep_pinned"]) == 1 and PIN_ID in kb["keep_pinned"][0]
    assert len(w.resolved) == 1 and len(w.judged) == 1
    [n] = [n for n in rec["pending_controls"] if PIN_ID in n["key"]]
    assert n["kind"] == "control_regression"
    assert "this run itself wrote earlier" in n["detail"]
    assert "Do not special-case the values this test uses" in n["detail"]
    assert "existing test" not in n["detail"]
    assert "Keep it passing" not in n["detail"]


def test_a_far_base_break_is_measured_after_the_follow_up(
        leerie, tmp_path, monkeypatch):
    """Scenario D: the round also breaks a test the base had, reached only
    through `wrap.py`, which the near stage does not run. The near stage
    rejects on the run's test alone; the follow-up changes it; the commit is
    then measured from the start, the far break is found, and the round
    rolls back — never kept on near results."""
    monkeypatch.setattr(tsp, "SUITE_PREP_REL", "wrap.py")
    monkeypatch.setattr(tsp, "SUITE_PREP", "from calc import add\n\n\n"
                        "def total(a, b):\n    return add(a, b)\n")
    monkeypatch.setattr(tsp, "KEPT_REL", "tests/test_far.py")
    monkeypatch.setattr(tsp, "KEPT_SRC", "from wrap import total\n\n\n"
                        "def test_total_of_five_and_three():\n"
                        "    assert total(5, 3) == 2\n")
    w = RunWritten(leerie, tmp_path, [EXCLUSIVE, BOTH_CAN_HOLD],
                   intent="yes")
    w.edits = [_fix, _change_run_test]
    rec = w.run(monkeypatch)
    # (A later group may follow: the probe passed on a rolled-back commit,
    # so its evidence reads unhanded again — DESIGN §8 rule 8.)
    g = _groups(rec)[0]
    assert "SAME-ROUND FOLLOW-UP" in w.calls[1]["prompt"]
    assert g["run_test_change"]["post_sha"]
    assert g["rolled_back"] is True
    assert any("test_total_of_five_and_three" in c
               for c in g["new_failures"])
    assert not any(PIN_ID in c for c in g["new_failures"])
    assert _git(w.staging, "rev-parse", "HEAD") == w.head


def test_a_follow_up_touching_another_test_file_is_void(
        leerie, tmp_path, monkeypatch):
    """The follow-up may change only the test files holding its cases: one
    that also edits another test file voids the round."""
    w = RunWritten(leerie, tmp_path, [EXCLUSIVE], intent="yes")
    w.edits = [_fix, lambda w: w.commit({
        PIN_REL: PIN_AGREES,
        tsp.KEPT_REL: tsp.KEPT_SRC + "\n\ndef test_more():\n    pass\n"})]
    rec = w.run(monkeypatch)
    g = _groups(rec)[0]
    assert g["rolled_back"] is True
    assert tsp.KEPT_REL in g["run_test_change"]["void"]
    assert g["run_test_change"]["void"] in g["rollback_reason"]
    assert _git(w.staging, "rev-parse", "HEAD") == w.head


# --- the selection, the verdict's form and key, the cap, the words ----------

def _repo3(tmp_path: Path) -> tuple[Path, str, str, str]:
    """base: `tests/test_base.py`; pre (the run's earlier wave): adds
    `tests/test_run.py`, changes nothing of the base's tests; post (the
    group): adds `tests/test_group.py`."""
    repo = tmp_path / "r"
    (repo / "tests").mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@x")
    _git(repo, "config", "user.name", "t")
    (repo / "tests" / "test_base.py").write_text("def test_b():\n    pass\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    base = _git(repo, "rev-parse", "HEAD")
    (repo / "tests" / "test_run.py").write_text("def test_r():\n    pass\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "run")
    pre = _git(repo, "rev-parse", "HEAD")
    (repo / "tests" / "test_group.py").write_text("def test_g():\n    pass\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "group")
    return repo, base, pre, _git(repo, "rev-parse", "HEAD")


def test_the_selection_reads_a_run_written_case_at_the_groups_start(
        leerie, tmp_path):
    repo, base, pre, post = _repo3(tmp_path)
    ids = {f: f"{f} :: x" for f in ("tests/test_base.py", "tests/test_run.py",
                                    "tests/test_group.py")}
    newv = {"new": sorted(ids.values()), "files": {c: f for f, c in
                                                   ids.items()}}
    rows = leerie._redrive_pinned_breaks(repo, base, post, newv,
                                         pre_sha=pre)
    assert rows == [
        {"id": ids["tests/test_base.py"], "file": "tests/test_base.py"},
        {"id": ids["tests/test_run.py"], "file": "tests/test_run.py",
         "rev": pre, "form": "run"}]
    # Without the group's start, the old selection: base cases only.
    assert leerie._redrive_pinned_breaks(repo, base, post, newv) == rows[:1]


def test_a_run_form_verdict_never_makes_a_base_form_task_required(leerie):
    run = {"case": "c", "form": "run", "status": "exclusive",
           "intent_decision": "yes"}
    assert leerie._contradiction_rule(run) == "task_required"
    assert leerie._redrive_task_required_cases(
        {"contradiction_verdicts": [run]}) == {}
    # Exclusive alone does not change a test the run wrote; it does a
    # base case's.
    assert leerie._contradiction_rule({**run, "intent_decision": "no"}) == \
        "regression"
    assert leerie._contradiction_rule(
        {"case": "c", "status": "exclusive"}) == "task_required"


def _judge_world(leerie, tmp_path, monkeypatch, n: int):
    """A state whose run repository holds `n` run-written failing cases, and
    a `claude_p` counting judge calls."""
    w = RunWritten(leerie, tmp_path, [EXCLUSIVE] * 20, intent="yes")
    calls: list = []

    async def fake(**kw):
        calls.append(kw["schema_key"])
        return (w.verdicts.pop(0) if kw["schema_key"] == "contradiction_judge"
                else w.intent)
    monkeypatch.setattr(leerie, "claude_p", fake)
    rows = [{"id": f"{PIN_REL} :: {PIN_ID}" + ("" if k == 0 else f"_{k}"),
             "file": PIN_REL, "rev": w.head, "form": "run"}
            for k in range(n)]
    probe = {"dir": str(w.st.run_dir / "acceptance" / "probes" / "i0"),
             "file": w.probe_rel, "case_name": "test_add_returns_the_sum"}
    return w, calls, rows, probe


def test_the_batch_bounds_run_written_cases_too(leerie, tmp_path,
                                               monkeypatch):
    """A group newly adjudicates at most `_REDRIVE_CONTEST_TESTS_MAX` cases,
    base and run-written together; the one past its batch is pending and the
    next group judges it (DESIGN §8 *A pinned case no verdict reads is no
    evidence either way*, #1533)."""
    m = leerie._REDRIVE_CONTEST_TESTS_MAX
    w, calls, rows, probe = _judge_world(leerie, tmp_path, monkeypatch, m + 1)
    rec: dict = {}
    got = asyncio.run(leerie._redrive_task_required(
        w.st, w._caps(), {}, {}, w.staging, rec, rows, {}, rnd=1, gi=0,
        run_probes={0: probe}))
    assert calls.count("contradiction_judge") == m
    assert sorted(got) == sorted(r["id"] for r in rows[:m])
    assert rows[m]["id"] not in {v["case"]
                                 for v in rec["contradiction_verdicts"]}
    got = asyncio.run(leerie._redrive_task_required(
        w.st, w._caps(), {}, {}, w.staging, rec, rows, {}, rnd=2, gi=0,
        run_probes={0: probe}))
    assert calls.count("contradiction_judge") == m + 1
    assert sorted(got) == sorted(r["id"] for r in rows)


def test_a_swing_probe_judges_a_run_written_case(leerie, tmp_path,
                                                 monkeypatch):
    """S1's round was a keep-both swing: its probes come from
    `keep_both_case` notes, not `unmet_item` ones. A run-written case is
    judged against them (`run_probes`); with no `unmet_item` probe a base
    case still is not."""
    w, calls, rows, probe = _judge_world(leerie, tmp_path, monkeypatch, 1)
    rec: dict = {}
    got = asyncio.run(leerie._redrive_task_required(
        w.st, w._caps(), {}, {}, w.staging, rec, rows, {}, rnd=2, gi=0,
        run_probes={0: probe}))
    assert calls == ["contradiction_judge", "intent_resolver"]
    [v] = rec["contradiction_verdicts"]
    assert (v["form"], v["rev"], v["status"]) == ("run", w.head, "exclusive")
    assert list(got) == [rows[0]["id"]]
    # The same case and text again: the verdict is reused, no call.
    asyncio.run(leerie._redrive_task_required(
        w.st, w._caps(), {}, {}, w.staging, rec, rows, {}, rnd=3, gi=0,
        run_probes={0: probe}))
    assert calls == ["contradiction_judge", "intent_resolver"]
    base_row = [{"id": rows[0]["id"], "file": PIN_REL}]
    assert asyncio.run(leerie._redrive_task_required(
        w.st, w._caps(), {}, {}, w.staging, {}, base_row, {}, rnd=2, gi=0,
        run_probes={0: probe})) == {}
    assert len(calls) == 2


# --- #659: which `both_can_hold` verdicts are a question ---------------------

def _verdict(facts: dict, **kw) -> dict:
    return {"case": "c", "status": "both_can_hold",
            "same_entry_point": facts["same_entry_point"],
            "same_observable": facts["same_observable"],
            "needs_new_distinction": facts["needs_new_distinction"], **kw}


@pytest.mark.parametrize("facts,asks", [
    (SPECIAL_CASE, True), (UNRELATED, False),
    # One of the two facts alone is no question.
    ({**UNRELATED, "same_entry_point": True}, False),
    ({**UNRELATED, "same_observable": True}, False),
    # A joint implementation needing a distinction the code does not make
    # today asks, whatever the other facts (#665).
    (NEW_DISTINCTION, True),
    ({**NEW_DISTINCTION, "same_entry_point": True}, True)])
def test_a_run_written_both_can_hold_asks_only_on_a_special_case(
        leerie, facts, asks):
    run = _verdict(facts, form="run")
    assert leerie._contradiction_asks(run) is asks
    assert leerie._contradiction_rule({**run, "intent_decision": "yes"}) == (
        "task_required" if asks else "regression")
    assert leerie._contradiction_rule({**run, "intent_decision": "no"}) == \
        "regression"
    # A base case's `both_can_hold` is never a question, whatever its facts:
    # the base's test pins a promise, and keeping both is the fix's job.
    base = _verdict(facts)
    assert leerie._contradiction_asks(base) is False
    assert leerie._contradiction_rule({**base, "intent_decision": "yes"}) == \
        "regression"
    # A failed judge asks nothing.
    assert leerie._contradiction_asks({**run, "error": "boom"}) is False


def test_a_task_required_case_is_not_kept_by_the_swing(leerie):
    """A group broke a run-written case the item wins over (a `both_can_hold`
    the resolver made task-required) and a reconcilable base case: the
    swing keeps the base case only."""
    run = {"case": "run-c", "item_index": 0, "form": "run",
           "status": "both_can_hold", "same_entry_point": True,
           "same_observable": True, "intent_decision": "yes"}
    base = {"case": "base-c", "item_index": 0, "status": "both_can_hold"}
    rec = {"contradiction_verdicts": [run, base]}
    live = [{"kind": "unmet_item", "item_index": 0, "item": ITEM,
             "probe": {"file": "p.py"}, "key": "item-0"}]
    got = leerie._redrive_keep_both_schedule(
        rec, live, [0], [{"id": "run-c"}, {"id": "base-c"}], rnd=1, gi=0)
    assert got == {0}
    [kb] = rec["keep_both_open"]
    assert kb["keep_pinned"] == ["base-c"]


def test_a_task_required_both_can_hold_keeps_the_rest_judged(
        leerie, tmp_path, monkeypatch):
    """A run-written `both_can_hold` the resolver makes task-required, then
    a case no item settles: the second is still judged (the swing needs a
    verdict on every broken case). Only the first is settled, so the map
    names it alone — not every case, so the caller's task-required route
    does not excuse the commit (DESIGN §8 *A case the task requires to
    change conflicts with no item*)."""
    w, calls, rows, probe = _judge_world(leerie, tmp_path, monkeypatch, 2)
    w.verdicts = [SPECIAL_CASE, UNRELATED]
    rec: dict = {}
    got = asyncio.run(leerie._redrive_task_required(
        w.st, w._caps(), {}, {}, w.staging, rec, rows, {}, rnd=1, gi=0,
        run_probes={0: probe}))
    assert list(got) == [rows[0]["id"]]
    assert set(got) != {r["id"] for r in rows}
    assert calls == ["contradiction_judge", "intent_resolver",
                     "contradiction_judge"]
    v1, v2 = rec["contradiction_verdicts"]
    assert leerie._contradiction_rule(v1) == "task_required"
    assert (v2["status"], leerie._contradiction_rule(v2)) == (
        "both_can_hold", "regression")


@pytest.mark.parametrize("kept", [False, True])
def test_a_run_written_break_note_is_never_an_existing_test(leerie, kept):
    note = leerie._redrive_break_note("t::c", {}, {"t::c": "t"}, kept=kept)
    assert (note["kind"], note["key"], note["test"]) == (
        "control_regression", "t::c", "t::c")
    # It names its file, with no licence (#1006).
    assert note["run_case"] == {"file": "t"}
    d = note["detail"]
    assert "this run itself wrote earlier" in d
    assert "never outranks a required item" in d
    assert "existing test" not in d and "Keep it passing" not in d
    assert ("restored more regressions" in d) is kept
    # A kept round decides the case before this note, so the note it gives
    # a case past that decision promises no judgment (#998).
    assert ("orchestrator judges" in d) is (not kept)
    # Any other new failure keeps the existing-test wording.
    other_note = leerie._redrive_break_note("t::c", {}, {}, kept=kept)
    assert "run_case" not in other_note
    other = other_note["detail"]
    assert "existing test" in other
    assert ("Keep it passing." in other) is (not kept)
