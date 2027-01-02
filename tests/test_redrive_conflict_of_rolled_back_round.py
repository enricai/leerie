"""An own-defect conflict stands only while its round's commit does (DESIGN
§8 *A conflict stands only while its round's commit does*; #1597).

Measured (a target repository, TypeScript, leerie 0.113.492): re-drive round
r3g0 declared an own-defect conflict — its worker, given its own defect back,
answered `fixed` and the defect stayed — and 13 minutes later the flip (B*)
rolled r3g0 back. The conflict stayed: its defect was never handed again,
r4g0 from the same start finished clean with the defect's lines in the tree
that ships, and the outcome cited the rolled-back round. Leerie 0.113.451
did the same with r7g0, whose `own_defect` contests also kept two items'
probes stopped.

Real path: the flip replay of `tests/test_met_items_refalsified_after_kept_
rounds.py` — a real pytest repository, its run repository and staging, the
real `_run_delivery_redrive` with its real in-round judgment step, own-defect
hand-back (a resumed session), settle, the flip's real B* reruns and
rollback — with `claude_p` stubbed and the re-decision's workers replaced by
a judgment that reads the tree (a defect wherever the shared-cache line is).
Round 1 writes that line while fixing item 1 and undoing met item 0; handed
it back, its worker answers `fixed` and commits nothing: a conflict. The flip
rolls round 1 back. Round 2 writes the same line again. Synthetic text."""
from __future__ import annotations

from tests.conftest import attempted_handed_targets
from tests.conftest import run_git_out as _git
from tests.test_met_items_refalsified_after_kept_rounds import (
    BUGGY_ADD, FIXED_ADD, FIXED_MUL, Replay)
from tests.test_redrive_ceiling_counts_verdicts import (
    _kill, _owner_with_two_rounds, _process, _resume_undo)
from tests.test_round_worker_fixes_its_merge_checks import _resumable

DEFECT = "CACHE = {}  # shared by every call, never cleared"


def _write(staging, text: str, msg: str) -> None:
    (staging / "calc.py").write_text(text)
    _git(staging, "commit", "-qam", msg)


def _round1(staging) -> None:
    _write(staging, BUGGY_ADD + "\n\n" + FIXED_MUL + "\n\n" + DEFECT + "\n",
           "fix mul")


def _answers_without_a_commit(staging) -> None:
    pass


def _round2(staging) -> None:
    _write(staging, FIXED_ADD + "\n\n" + FIXED_MUL + "\n\n" + DEFECT + "\n",
           "fix mul, keep add")


def _repair(staging) -> None:
    _write(staging, FIXED_ADD + "\n\n" + FIXED_MUL, "drop the shared cache")


def _defect_rows(text: str) -> list[dict]:
    return [{"kind": "bug", "where": "calc.py CACHE", "file": "calc.py",
             "line": n, "line_end": n, "quote": DEFECT,
             "concrete_case": "a second call reads the first call's entry",
             "why_ships_a_defect": "a result computed for other arguments"}
            for n, ln in enumerate(text.splitlines(), 1) if ln == DEFECT]


def _run(leerie, tmp_path, monkeypatch):
    r = Replay(leerie, tmp_path, monkeypatch, judge_reads_tree=True,
               edit=[_round1, _answers_without_a_commit, _round2, _repair])
    inner = leerie.claude_p

    async def attempted(**kw):
        res = await inner(**kw)
        return (attempted_handed_targets(kw, res)
                if kw["schema_key"] == "implementer" else res)
    monkeypatch.setattr(leerie, "claude_p", attempted)
    seen = _resumable(leerie, monkeypatch, r.st.run_dir)

    async def redecide(leerie_dir, st, caps, models, efforts, on_error=None):
        st.data.setdefault("conformance", {})["_shipped"] = {
            "sha": _git(r.staging, "rev-parse", "HEAD"),
            "tree": _git(r.staging, "rev-parse", "HEAD^{tree}"),
            "residual_defects": _defect_rows(
                (r.staging / "calc.py").read_text()),
            "warnings": [], "blocked": False}
        st.save()
    monkeypatch.setattr(leerie, "_redecide_every_repository", redecide)
    r.run()
    return r, seen


def test_a_rolled_back_rounds_conflict_is_withdrawn_and_its_defect_driven(
        leerie, tmp_path, monkeypatch):
    r, seen = _run(leerie, tmp_path, monkeypatch)
    rec = r.st.data["delivery_redrive"]
    key = leerie._solution_defect_key(_defect_rows(DEFECT)[0])
    g1 = rec["rounds"][0]["groups"][0]
    g2 = rec["rounds"][1]["groups"][0]
    # Round 1 declared the conflict on its commit, then the flip took it.
    assert [e["defects"] for e in g1["own_defect_reasks"]] == [[key]]
    assert g1["defect_answers"][key] == {"answer": "fixed"}
    assert g1["rolled_back"] is True and g1["flip_regressed"]
    assert [f["group"] for f in rec["flip_rollbacks"]] == ["r1g0"]
    # The conflict went with the commit it was declared on.
    assert rec["conflicts"] == []
    [w] = rec["conflicts_withdrawn"]
    assert (w["round"], w["group"], w["own_defect"]) == (1, 0, True)
    assert w["pairs"][0][0] == key
    assert w["withdrawn"] == g1["rollback_reason"]
    assert "from passing on its start to failing on its commit" in \
        w["withdrawn"]
    assert key not in leerie._redrive_conflicted(rec)
    # Round 2 wrote the line again: it is ITS own defect, handed back to its
    # own worker in its own session, which repairs it.
    assert not g2.get("rolled_back")
    [back] = g2["own_defect_reasks"]
    assert back["defects"] == [key]
    [call] = [c for c in seen
              if c["sid"].startswith("delivery-redrive-r2-g0-defect")]
    assert call["resume"] == "S-delivery-redrive-r2-g0"
    assert key in call["prompt"]
    assert "a second call reads the first call's entry" in call["prompt"]
    # What ships has neither the line nor the regression.
    final = _git(r.staging, "rev-parse", "HEAD")
    assert final == g2["post_sha"]
    assert (r.staging / "calc.py").read_text() == FIXED_ADD + "\n\n" + \
        FIXED_MUL
    # The outcome names no conflict.
    r.L._decide_outcome(r.st, any_commits=True)
    reasons = r.st.data["outcome_reasons"]
    assert not any("declared a conflict" in x for x in reasons), reasons


def _rec(**g0) -> dict:
    return {
        "rounds": [{"round": 1, "groups": [{"group": 0, **g0}]},
                   {"round": 2, "groups": [{"group": 0}]}],
        "defects_driven": [],
        "conflicts": [
            {"pairs": [["d1", "n1"]], "round": 1, "group": 0,
             "own_defect": True, "reason": "own"},
            {"pairs": [["d2", "3:a.test.ts"]], "round": 1,
             "reason": "a trade: two rolled-back attempts"},
            {"pairs": [["d3", "n2"]], "round": 2, "group": 0,
             "own_defect": True, "reason": "kept round's"}],
        "contested_probes": [
            {"item_index": 4, "kind": "own_defect", "round": 1, "group": 0},
            {"item_index": 5, "kind": "own_defect", "round": 1, "group": 0},
            {"item_index": 6, "kind": "own_defect", "round": 2, "group": 0},
            {"item_index": 7, "round": 1}]}


def test_an_undone_groups_own_conflict_and_contests_are_withdrawn(leerie):
    for undone in ({"rolled_back": True, "rollback_reason": "flip"},
                   {"interrupted": {"refunded": True}}):
        rec = _rec(**undone)
        leerie._redrive_defects_unkept(rec)
        # The trade conflict and the kept round's conflict stand.
        assert [c["pairs"][0][0] for c in rec["conflicts"]] == ["d2", "d3"]
        assert leerie._redrive_conflicted(rec) == {"d2", "d3"}
        [w] = rec["conflicts_withdrawn"]
        assert w["pairs"] == [["d1", "n1"]]
        assert w["withdrawn"] == undone.get(
            "rollback_reason", "interrupted before it reached a verdict")
        assert [x["item_index"] for x in rec["contested_probes"]] == [6, 7]
        # Idempotent: a second call withdraws nothing more.
        leerie._redrive_defects_unkept(rec)
        assert len(rec["conflicts_withdrawn"]) == 1
        assert [c["pairs"][0][0] for c in rec["conflicts"]] == ["d2", "d3"]


def test_a_kept_groups_conflict_stands(leerie):
    rec = _rec()
    leerie._redrive_defects_unkept(rec)
    assert [c["pairs"][0][0] for c in rec["conflicts"]] == ["d1", "d2", "d3"]
    assert "conflicts_withdrawn" not in rec
    assert len(rec["contested_probes"]) == 4


def test_a_second_trades_contest_is_not_the_conflicts(leerie):
    # Item 5's contest was made by the group's retrade rollback (DESIGN §8
    # *An item in conflict gets no second trade*): it stands.
    rec = _rec(rolled_back=True, rollback_reason="r",
               item_conflict_retrade={"items": [5], "defects": ["d9"]})
    leerie._redrive_defects_unkept(rec)
    assert [x["item_index"] for x in rec["contested_probes"]] == [5, 6, 7]


def test_an_interrupted_rounds_conflict_is_withdrawn_on_resume(
        leerie, tmp_path, monkeypatch):
    """An interruption is an undo too. Real `_run_delivery_redrive` cut off
    mid-group and the real resume undo (`_resolve_in_flight_redrive`; the
    harness of `tests/test_redrive_ceiling_counts_verdicts.py`). Before the
    cut the group's settle had saved an own-defect conflict and its contest
    (seeded into the state on disk, as that step leaves it). The resume
    rolls the group back, and the conflict goes with it."""
    w = _owner_with_two_rounds(leerie, tmp_path, monkeypatch)
    _process(w, [_kill])
    rec = w.st.data["delivery_redrive"]
    flight = rec["in_flight"]
    rnd, gi = int(flight["round"]), int(flight["group"])
    rec.setdefault("conflicts", []).append(
        {"pairs": [["solution-defect-cut", f"r{rnd}g{gi}"]], "round": rnd,
         "group": gi, "own_defect": True, "reason": "declared before the cut",
         "defects": [], "handed": []})
    rec.setdefault("contested_probes", []).append(
        {"item_index": 0, "kind": "own_defect", "probe_test_file": "p.test.ts",
         "probe_key": "falsifier:x", "defects": [], "tests": [],
         "round": rnd, "group": gi})
    w.st.save()
    _resume_undo(w)
    rec = w.st.data["delivery_redrive"]
    g = next(ge for rd in rec["rounds"] if rd["round"] == rnd
             for ge in rd["groups"] if ge["group"] == gi)
    assert g["interrupted"]
    assert "in_flight" not in rec
    assert rec["conflicts"] == []
    [wd] = rec["conflicts_withdrawn"]
    assert wd["pairs"] == [["solution-defect-cut", f"r{rnd}g{gi}"]]
    assert wd["withdrawn"] == "interrupted before it reached a verdict"
    assert rec["contested_probes"] == []
    assert "solution-defect-cut" not in leerie._redrive_conflicted(rec)
