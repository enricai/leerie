"""A held-back round whose commit made held-back cases pass and was rolled
back for harm elsewhere is not spent the first time (DESIGN §8 *Delivery
re-drive* rule 6, rule 8 *A fix that passed is not a fix that did not
pass*; #1017).

The audit behind #1017 (b15-901, leerie 0.113.125–0.113.138): the one
held-back round made set 5's only failing case pass, was kept, and was rolled
back the next day by the flip check for a met item made unmet.
`held_round_done` had been set when the round was scheduled and nothing
cleared it, so the held-back set was never driven again and the run ended
`unconverged` on it.

These drive the real `_run_delivery_redrive` over `test_delivery_redrive`'s
World with four sets (sets 3 and 4 held back, failing until `src/a.ts` says
GENERAL; a control fails while it says BROKE). Only workers and, for the
flip, the item reads and the probe runs are stubbed.
"""
from __future__ import annotations

from tests.conftest import run_git_out as _git
from tests.test_delivery_redrive import CONTROL, World


def _world(leerie, tmp_path, monkeypatch, **kw) -> World:
    w = World(leerie, tmp_path, n_sets=4, **kw)
    w.caps["subtask_redrive_rounds"] = 6
    w.install(monkeypatch)
    return w


def _harms(leerie, monkeypatch) -> None:
    """`HARM<n>` in `src/a.ts` breaks set n's control alone, so two harms
    are two different trade pairs: neither rollback is a rule-5 conflict,
    which would stop the held-back set on its own."""
    inner = leerie._evaluate_acceptance_sets

    async def evaluate(st, caps, tree, sets, label, *, rev="HEAD",
                       confirm=True):
        out = await inner(st, caps, tree, sets, label, rev=rev,
                          confirm=confirm)
        text = _git(tree, "show", f"{rev}:src/a.ts")
        for r in out:
            if f"HARM{r['index']}" in text and CONTROL not in r[
                    "failing_files"]:
                r["failing_files"] = [*r["failing_files"], CONTROL]
                r["passed"] = False
        return out
    monkeypatch.setattr(leerie, "_evaluate_acceptance_sets", evaluate)


def _fix(text: str):
    return lambda w: w.write(f"export const a = 1; // {text}\n")


def _held(rec: dict) -> list[bool]:
    return [r["held_mode"] for r in rec["rounds"]]


def _final(w: World) -> list[bool]:
    return [r["passed"] for r in w.st.data["acceptance"]["gate"]["final"]]


def test_a_held_round_rolled_back_after_fixing_its_cases_runs_again(
        leerie, tmp_path, monkeypatch):
    w = _world(leerie, tmp_path, monkeypatch)
    _harms(leerie, monkeypatch)
    w.edits = [_fix("FIXED"), _fix("FIXED GENERAL HARM1"),
               _fix("FIXED GENERAL")]
    w.run()
    rec = w.st.data["delivery_redrive"]
    assert _held(rec) == [False, True, True]
    g2 = rec["rounds"][1]["groups"][0]
    assert g2["rolled_back"] is True
    assert g2["held_fixed_cases"] == ["3:src/h.test.ts", "4:src/h.test.ts"]
    assert g2["held_rollback_pass"] == g2["held_fixed_cases"]
    [e] = rec["held_rollback_passes"]
    assert e == {"round": 2, "group": 0, "pre_sha": g2["pre_sha"],
                 "commit": g2["post_sha"], "reason": g2["rollback_reason"],
                 "cases": g2["held_fixed_cases"]}
    # The next held-back round names the cases again and hands on the
    # rolled-back change and why — never the held-back sets' content.
    p3 = w.calls[2]["prompt"]
    assert "HELD-BACK ACCEPTANCE FAILURES" in p3
    assert "PREVIOUS HELD-BACK FIX:" in p3
    assert f"  git diff {e['pre_sha']} {e['commit']}\n" in p3
    assert g2["rollback_reason"] in p3
    assert "src/h.test.ts" not in p3 and w.calls[2]["staged"] == []
    assert "PREVIOUS HELD-BACK FIX:" not in w.calls[1]["prompt"]
    # The change is readable from the tree the fixer works in.
    assert "HARM1" in _git(w.staging, "show", f"{e['commit']}:src/a.ts")
    # It ships with every set passing.
    g3 = rec["rounds"][2]["groups"][0]
    assert not g3.get("rolled_back")
    assert _git(w.staging, "rev-parse", "HEAD") == g3["post_sha"]
    assert _final(w) == [True, True, True, True]
    assert rec["held_round_done"] is True


def test_a_second_such_rollback_spends_the_held_round(
        leerie, tmp_path, monkeypatch):
    w = _world(leerie, tmp_path, monkeypatch)
    _harms(leerie, monkeypatch)
    w.edits = [_fix("FIXED"), _fix("FIXED GENERAL HARM1"),
               _fix("FIXED GENERAL HARM2"), _fix("FIXED GENERAL")]
    w.run()
    rec = w.st.data["delivery_redrive"]
    assert _held(rec) == [False, True, True]
    assert len(w.calls) == 3
    assert [(e["round"], e["group"]) for e in
            rec["held_rollback_passes"]] == [(2, 0), (3, 0)]
    assert "held_rollback_pass" not in rec["rounds"][2]["groups"][0]
    assert rec["held_round_done"] is True
    assert not rec.get("conflicts")
    assert _final(w) == [True, True, False, False]


def test_a_held_round_that_fixed_no_held_case_stays_spent(
        leerie, tmp_path, monkeypatch):
    w = _world(leerie, tmp_path, monkeypatch)
    w.edits = [_fix("FIXED"), _fix("FIXED tidied"), _fix("FIXED GENERAL")]
    w.run()
    rec = w.st.data["delivery_redrive"]
    assert _held(rec) == [False, True]
    g2 = rec["rounds"][1]["groups"][0]
    assert g2["rolled_back"] is True and g2["held_fixed_cases"] == []
    assert "held_rollback_passes" not in rec
    assert rec["held_round_done"] is True
    assert _final(w) == [True, True, False, False]


def test_a_kept_held_round_a_flip_rolls_back_runs_again(
        leerie, tmp_path, monkeypatch):
    """The b15-901 shape: the held-back round is kept, and the pass's
    re-read of a met item finds its confirmed probe flipped by that round's
    commit. The real `roll_back_flips` undoes it; its held-back round is
    not spent, so the next one runs with the undone change."""
    items = [{"item": "a does X", "span": "S1", "verifiability": "tree"}]
    w = _world(leerie, tmp_path, monkeypatch, items=items,
               claims={"s1": [{"item_index": 0, "kind": "deliverable"}]})
    w.st.data["delivery_gate"]["items"] = [
        {"item_index": 0, "item": "a does X", "verdict": "met",
         "by": ["judge"]}]
    w.st.save()
    w.edits = [_fix("FIXED"), _fix("FIXED GENERAL"),
               _fix("FIXED GENERAL kept")]
    smp = {"confirmed": True, "case_id": "probe::case",
           "probe_saved": {"dir": str(tmp_path), "file": "probe.py"}}
    flipped: list[str] = []

    def held_kept(st) -> bool:
        rec = st.data.get("delivery_redrive") or {}
        return any(r["held_mode"] and any(
            g.get("post_sha") and not g.get("rolled_back")
            for g in r["groups"]) for r in rec.get("rounds") or [])

    async def recheck(leerie_dir, st, caps, models, efforts, staging, idx):
        if held_kept(st) and not flipped:
            return {i: {"unmet": True, "evidence": "flipped",
                        "by": ["falsifier"],
                        "falsifier": {"samples": [smp]}} for i in idx}
        return {i: {"unmet": False, "evidence": "", "by": []} for i in idx}

    async def culprit(st, caps, steps, item_index, smp_, where):
        for key, name, pre, post, _accepted in steps:
            if not flipped and key["round"] == 2:
                flipped.append(name)
                return {"item_index": item_index, **key, "pre_sha": pre,
                        "post_sha": post, "case_id": smp_["case_id"],
                        "probe_saved": dict(smp_["probe_saved"]),
                        "b_star": {"new": [smp_["case_id"]]}}
        return None

    async def ratchet(*a, **k):
        return {"regressed": [], "new_failures": []}

    monkeypatch.setattr(leerie, "_redrive_recheck_items", recheck)
    monkeypatch.setattr(leerie, "_redrive_apply_read", lambda *a, **k: None)
    monkeypatch.setattr(leerie, "_probe_flip_culprit", culprit)
    monkeypatch.setattr(leerie, "_delivery_ratchet", ratchet)
    w.run()
    rec = w.st.data["delivery_redrive"]
    assert flipped == ["r2g0"]
    assert _held(rec) == [False, True, True]
    g2 = rec["rounds"][1]["groups"][0]
    assert g2["rolled_back"] is True and g2["flip_regressed"]
    assert g2["held_rollback_pass"] == ["3:src/h.test.ts", "4:src/h.test.ts"]
    [e] = rec["held_rollback_passes"]
    assert (e["round"], e["group"], e["pre_sha"], e["commit"]) == (
        2, 0, g2["pre_sha"], g2["post_sha"])
    assert e["reason"] == g2["rollback_reason"]
    assert "from passing on its start to failing on its commit" in e[
        "reason"]
    p3 = w.calls[2]["prompt"]
    assert f"  git diff {e['pre_sha']} {e['commit']}\n" in p3
    g3 = rec["rounds"][2]["groups"][0]
    assert not g3.get("rolled_back")
    assert _final(w) == [True, True, True, True]


def test_reprieve_reads_typed_fields_only(leerie):
    f = leerie._redrive_held_rollback_reprieve
    rec: dict = {"held_round_done": True}
    kw = {"pre_sha": "p", "commit": "c", "reason": "r"}
    assert f(rec, {"held_fixed_cases": []}, rnd=1, gi=0, **kw) is False
    assert rec == {"held_round_done": True}
    ge = {"held_fixed_cases": ["3:x"]}
    assert f(rec, ge, rnd=2, gi=0, **kw) is True
    assert rec["held_round_done"] is False
    # A resume replaying the same verdict records nothing more.
    rec["held_round_done"] = True
    assert f(rec, ge, rnd=2, gi=0, **kw) is True
    assert len(rec["held_rollback_passes"]) == 1
    # Another group of the same round is the same held-back round.
    assert f(rec, ge, rnd=2, gi=1, **kw) is True
    # A second held-back round spends it.
    rec["held_round_done"] = True
    assert f(rec, ge, rnd=4, gi=0, **kw) is False
    assert rec["held_round_done"] is True
    assert [(e["round"], e["group"]) for e in rec["held_rollback_passes"]] \
        == [(2, 0), (2, 1), (4, 0)]
