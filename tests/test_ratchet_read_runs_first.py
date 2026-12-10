"""The ratchet's read of the met items is one of a round's cheapest-first
checks (DESIGN §8 *The ratchet's read of the met items is one of these
checks*; issue #840).

Both re-drive rounds of one run were rolled back only because the ratchet's
judge found a met item unmet — a read of minutes needing nothing the tests
produce — after 40 to 50 minutes of held-out, closure and B* measurement
that could not change the verdict. Here the same shape runs for real: the
real re-drive and acceptance gate, a real pytest closure (one slow file),
real merge checks, real B* reruns. Only `claude_p` (the workers), the broker
cgroup, the host-pressure gate and the re-drive's held-out evaluator are
stubbed. The observer of test runs is a pass-through of `_measure_blt`.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

from tests.conftest import run_git_cwd_first_stdout as _git
from tests.test_acceptance_gate import _caps, _make_sets, _repo, _st, _staging
from tests.test_delivery_ratchet import (EFFORTS, ITEMS, MODELS, Workers,
                                         _fix, _hedge_and_fix, _judged_before)
from tests.test_kept_rounds_keep_merge_checks_green import GREEN, _quiet_ci
from tests.test_merge_checks_run_first import (REDRIVE_SLOW_SEC, SLOW_TEST,
                                               _round_runs,
                                               _slow_redrive_world, _spy)

MET = {"item": "a keeps its guard", "span": "S2", "verifiability": "tree"}
REQUIREMENT = "the guard on a stays; no fallback replaces it"
INVENTED = "a = fallback(a)"


def _redrive(leerie, tmp_path, monkeypatch, *, read_sec: float,
             drops_guard: bool):
    """A re-drive group over a slow real closure, with item 1 met before it.
    The group's commit drops the guard item 1 asks for when `drops_guard`;
    the judge reads item 1 unmet exactly when the tree it reads lacks it.
    `read_sec`: what this run recorded a read of the met items costing."""
    w = _slow_redrive_world(leerie, tmp_path, monkeypatch,
                            comment_only=False)
    w.st.data["required_items"].append(MET)
    w.st.data["delivery_gate"]["items"] = [
        {"item_index": 1, "item": MET["item"], "verdict": "met", "by": [],
         "judge": {"met_evidence": "src/a.ts guards"}}]
    w.st.data["delivery_ratchet"] = {"read_sec": read_sec}
    w.st.save()
    tail = "// no guard\n" if drops_guard else ""
    w.edits = [lambda w: w.write(GREEN + tail, "fix: narrowed")]
    line = len(GREEN.splitlines()) + 1
    implementer = leerie.claude_p
    judged: list[dict] = []

    async def workers(**kw):
        if kw["schema_key"] == "implementer":
            return await implementer(**kw)
        if kw["schema_key"] == "verifiability_classifier":
            return {"items": [{"item_index": i, "verifiability": "in_tree",
                               "reason": "r"} for i in (0, 1)]}
        assert kw["schema_key"] == "delivery_ratchet", kw["schema_key"]
        text = (Path(kw["cwd"]) / "src" / "a.ts").read_text()
        judged.append({"sid": kw["sid"], "guarded": "no guard" not in text})
        if "no guard" not in text:
            return {"verdicts": [{"item_index": 1, "met": True, "parts": [],
                                  "evidence": "src/a.ts guards",
                                  "evidence_files": []}]}
        # Unmet: one part citing the line that dropped the guard (on the
        # group's commit, verified) and a quote of no line there (dropped).
        return {"verdicts": [{
            "item_index": 1, "met": False, "evidence": "the guard is gone",
            "evidence_files": ["src/a.ts"],
            # It answers the item's one checklist entry, its text.
            "parts": [{"requirement": REQUIREMENT, "kind": "static",
                       "checklist_index": 0,
                       "status": "unmet", "cites": [
                           {"path": "src/a.ts", "line_start": line,
                            "line_end": line, "quote": "// no guard"},
                           {"path": "src/a.ts", "line_start": line,
                            "line_end": line, "quote": INVENTED}]}]}]}
    monkeypatch.setattr(leerie, "claude_p", workers)
    tests, _checks = _spy(leerie, monkeypatch)
    w.run()
    g1 = w.st.data["delivery_redrive"]["rounds"][0]["groups"][0]
    return w, g1, tests, judged


def test_a_cheap_read_finding_a_regression_rejects_the_group_before_tests(
        leerie, tmp_path, monkeypatch):
    w, g1, tests, judged = _redrive(leerie, tmp_path, monkeypatch,
                                    read_sec=0.01, drops_guard=True)
    assert g1["rolled_back"] is True
    assert g1["ratchet_regressed"] == [1]
    assert g1["rollback_reason"] == \
        "it made required item(s) [1], met before it, unmet"
    # The slow closure never ran: the read decided first.
    assert _round_runs(tests, "redrive-r1g0") == []
    assert g1["tests_not_run"] == \
        "the read of the met items rejected the round first"
    assert g1["ratchet"]["read_first"] is True
    assert g1["ratchet"]["judge"]["confirmed"] == [1]
    # One read of the group's commit: sample 1 flagged it, two more
    # confirmed it, and the ratchet read none of it again.
    assert [j["sid"] for j in judged] == [
        "delivery_ratchet-redrive-r1g0-p0-s0",
        "delivery_ratchet-redrive-r1g0-p0-s1",
        "delivery_ratchet-redrive-r1g0-p0-s2"]
    assert not any(j["guarded"] for j in judged)
    # The regressed item goes to the next round as a typed note.
    notes = {n["key"] for n in
             w.st.data["delivery_redrive"]["pending_controls"]}
    assert "met-item-1" in notes
    # The read recorded its own cost, which places the next read.
    sec = leerie._ratchet_read_recorded_sec(w.st)
    assert sec is not None and 0 < sec < REDRIVE_SLOW_SEC


def test_a_read_first_rejection_hands_the_next_round_what_it_found(
        leerie, tmp_path, monkeypatch):
    """The rollback note a regression read before the tests leaves carries
    what the read's judge found unmet, as the ratchet's own judge's does
    (DESIGN §8 *A repair that regresses met work is rolled back*, #841): the
    early read's judge record is the ratchet's, its `unmet` included."""
    w, g1, tests, _judged = _redrive(leerie, tmp_path, monkeypatch,
                                     read_sec=0.01, drops_guard=True)
    assert g1["ratchet"]["read_first"] is True
    assert _round_runs(tests, "redrive-r1g0") == []
    line = len(GREEN.splitlines()) + 1
    note = next(n for n in w.st.data["delivery_redrive"]["pending_controls"]
                if n["key"] == "met-item-1")
    assert note["detail"] == (
        "an earlier re-drive attempt made this required item, verified met "
        f"before it, unmet again and was reverted. Keep it met: {MET['item']}"
        "\nWhat the ratchet's judge found unmet on that attempt's commit — "
        f"do not rebuild it:\n- {REQUIREMENT}"
        f"\n  src/a.ts:{line}-{line}: // no guard")
    assert INVENTED not in note["detail"]


def test_a_read_that_costs_more_than_the_tests_keeps_its_place(
        leerie, tmp_path, monkeypatch):
    _w, g1, tests, judged = _redrive(leerie, tmp_path, monkeypatch,
                                     read_sec=10_000.0, drops_guard=True)
    # Rolled back for the same item, after its tests, as before.
    assert g1["rolled_back"] is True
    assert g1["ratchet_regressed"] == [1]
    assert _round_runs(tests, "redrive-r1g0") != []
    assert not g1.get("tests_not_run")
    assert "read_first" not in g1["ratchet"]
    assert len(judged) == 3


def test_an_early_read_that_finds_nothing_is_the_ratchets_own(
        leerie, tmp_path, monkeypatch):
    _w, g1, tests, judged = _redrive(leerie, tmp_path, monkeypatch,
                                     read_sec=0.01, drops_guard=False)
    # The read found item 1 held, so the group's tests ran ...
    assert _round_runs(tests, "redrive-r1g0") != []
    assert not g1.get("tests_not_run")
    assert not g1.get("ratchet_regressed")
    # ... and the ratchet took that read as its own: one judge call on the
    # group's commit, before the tests, never a second one after them.
    assert [j["sid"] for j in judged] == [
        "delivery_ratchet-redrive-r1g0-p0-s0"]
    assert judged[0]["guarded"] is True
    assert g1["ratchet"]["judge"]["judged"] == [1]
    assert g1["ratchet"]["judge"]["confirmed"] == []
    assert g1["ratchet"]["regressed"] == []


def test_an_acceptance_round_a_cheap_read_rejects_runs_no_tests(
        leerie, tmp_path, monkeypatch):
    repo, head = _repo(tmp_path)
    (repo / "test_slow.py").write_text(SLOW_TEST)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "a slow test")
    st = _st(leerie, tmp_path, repo, head, working_branch="main",
             required_items=ITEMS)
    staging = _staging(st, repo)
    start = _git(staging, "rev-parse", "HEAD")
    st.data["delivery_gate"] = {"judged_before": _judged_before(start, [])}
    st.data["acceptance"] = {"sets": _make_sets(leerie, st, 5)}
    st.data["delivery_ratchet"] = {"read_sec": 0.01}
    st.save()
    caps = _caps(leerie, 5)
    _quiet_ci(leerie, monkeypatch, caps)
    monkeypatch.setattr(leerie, "_host_cpu_psi", lambda *a, **k: 0.0)

    async def unchanged(st, caps, models, efforts, staging, final, sha,
                        **_kw):
        return final
    monkeypatch.setattr(leerie, "_acceptance_audit_and_rewrite", unchanged)
    # Round 1 fixes the case but hedges: the judge marks item 1 unmet in 2
    # of 3 samples. Round 2 fixes it cleanly.
    w = Workers([_hedge_and_fix, _fix], regress={1: [[1], [], [1]]})
    monkeypatch.setattr(leerie, "claude_p", w)
    tests, _checks = _spy(leerie, monkeypatch)
    asyncio.run(leerie._run_acceptance_gate(st.run_dir, st, caps, MODELS,
                                            EFFORTS))
    r1, r2 = st.data["acceptance"]["gate"]["rounds"]
    assert r1["rolled_back"] is True
    assert r1["rollback_reason"] == "regressed a previously met required item"
    assert r1["ratchet"]["read_first"] is True
    assert r1["ratchet"]["regressed"] == [1]
    assert _round_runs(tests, "acceptance-r1") == []
    # Round 1 was read once (3 samples), round 2 once (nothing flagged).
    sids = [c["sid"] for c in w.of("delivery_ratchet")]
    assert [s for s in sids if "acceptance-r1-" in s] == [
        "delivery_ratchet-acceptance-r1-p0-s0",
        "delivery_ratchet-acceptance-r1-p0-s1",
        "delivery_ratchet-acceptance-r1-p0-s2"]
    assert [s for s in sids if "acceptance-r2-" in s] == [
        "delivery_ratchet-acceptance-r2-p0-s0"]
    # The kept round's tests ran.
    assert not r2.get("rollback_reason")
    assert _round_runs(tests, "acceptance-r2") != []
    assert "_fallback" not in (staging / "calc.py").read_text()


def test_the_recorded_cost_is_the_newest_reads_wall(leerie, tmp_path):
    st = leerie.State(tmp_path / "state", "run-c", repo_root=tmp_path)
    assert leerie._ratchet_read_recorded_sec(st) is None
    st.data["delivery_ratchet"] = {"verifiability": {"0": "in_tree"}}
    assert leerie._ratchet_read_recorded_sec(st) is None
    st.data["delivery_ratchet"]["read_sec"] = 42.5
    assert leerie._ratchet_read_recorded_sec(st) == 42.5
    st.data["delivery_ratchet"]["read_sec"] = True
    assert leerie._ratchet_read_recorded_sec(st) is None
