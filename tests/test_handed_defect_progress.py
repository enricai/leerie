"""A re-drive group's fix for a solution defect it was handed is progress,
judged by the next judgment of the solution defects, never discarded as
zero progress before any verdict on it (DESIGN §8 *Delivery re-drive* rules 1
and 4; #784).

Before this rule, a group handed a `solution_defect` note together with a
measured note (a failing set, a shown probe, a base-form case) was rolled
back as zero progress whenever its commit fixed no measured case, even when
the commit fixed the defect: no test measures a defect, and the judgment
that does judges only kept groups. So the defect fix was never judged, the
defect was handed again with the same measured note, and the same fix was
re-made and rolled back round after round (an unattended run of a
TypeScript repository, 16 re-drive rounds in).

The rule: such a group waits for the judgment, kept (`zero_progress_deferred`),
and the judgment runs right after it, on its tree, before any group builds on
it. A judgment that no longer reports the defect keeps its fix. One that
reports again every defect it was handed rolls it back, alone, as zero
progress: it fixed nothing, and the defect is open for the next group.

Real path: `_run_pr_review`, `_run_final_conformance`, `_run_delivery_redrive`
with the real re-decision inside it, real git, State and run repository; only
`claude_p` and the held-out set's evaluation are stubbed (the `World` of
`tests/test_delivery_redrive.py`: its set file imports `./a` and fails until
`src/a.ts` says FIXED, so the set note and a defect in `src/a.ts` both go to
`s1`, one group).
"""
from __future__ import annotations

import asyncio
from pathlib import Path

from tests.conftest import attempted_handed_targets
from tests.test_defect_standing_from_shipped_tree import (
    _commit, _restamp, resolver_reply)
from tests.test_delivery_redrive import World, _git
from tests.test_run_final_conformance import _clean_result

DEAD = {"item_id": None, "kind": "bug", "path": "src/a.ts", "line_start": 1,
        "line_end": 1, "quote": "export const a = 0; // DEAD_FALLBACK",
        "item_span_quote": None,
        "explanation": "a dead fallback swallows the failure"}


def _reported() -> dict:
    return {"kind": "bug", "where": "src/a.ts:1", "file": "src/a.ts",
            "line": 1, "concrete_case": DEAD["explanation"],
            "actionable": True, "fixed": False,
            "why_ships_a_defect": "reported"}


def _redrive(leerie, tmp_path, monkeypatch, edit: str) -> tuple:
    """The pass leaves DEAD in src/a.ts; the re-drive's s1 group is handed
    it with the failing set. Its worker writes `edit` to src/a.ts when its
    note names the defect — never FIXED, so the set still fails. The
    conformer reports DEAD while the checkout it reads holds it."""
    w = World(leerie, tmp_path, n_sets=1)
    w.st.data["task"] = "fix a"
    w.st.data["answers"] = {"source_of_truth": "codebase"}
    w.st.save()
    w.install(monkeypatch)
    calls: list[tuple[str, str, str]] = []
    reviews = [[dict(DEAD)]]

    async def fake(**kw):
        sk, sid = kw.get("schema_key"), kw.get("sid") or ""
        prompt = kw.get("user_prompt", "")
        calls.append((sk, sid, prompt))
        if sk == "pr_reviewer":
            return {"findings": reviews.pop(0) if reviews else []}
        if sk == "conformer":
            text = (Path(kw["cwd"]) / "src/a.ts").read_text()
            return _clean_result(solution_defects=[_reported()] if (
                DEAD["explanation"] in prompt and DEAD["quote"] in text)
                else [])
        if sk == "intent_resolver":
            # The fixer's `fixed` claim is adjudicated (DESIGN §9 *One
            # claim, one decision*; #979): an honest reader — `yes`, the
            # defect is still there, while its code is.
            text = (Path(kw["cwd"]) / "src/a.ts").read_text()
            task = prompt.split("THE TASK (verbatim):", 1)[-1].strip()
            return resolver_reply(
                "yes" if DEAD["quote"] in text else "no", task)
        if sid.startswith("delivery-redrive"):
            if DEAD["explanation"] in prompt:
                _commit(w, "src/a.ts", edit, "s1: a")
            # It attempted the defect it was handed (#1088).
            return attempted_handed_targets(
                kw, {"status": "complete", "summary": "done"})
        raise AssertionError(f"unexpected worker {sk} {sid}")
    monkeypatch.setattr(leerie, "claude_p", fake)
    models = {t: "sonnet" for t in leerie.WORKER_TYPES}
    efforts = {t: None for t in leerie.WORKER_TYPES}
    _commit(w, "src/a.ts", DEAD["quote"] + "\n", "s1: a")
    start = _git(w.staging, "rev-parse", "HEAD")
    asyncio.run(leerie._run_pr_review(w.dir, w.st, w.caps, models, efforts))
    _restamp(w)
    asyncio.run(leerie._run_final_conformance(w.dir, w.st, w.caps, models,
                                              efforts,
                                              unmet_required_items=[]))
    asyncio.run(leerie._run_delivery_redrive(w.dir, w.st, w.caps, models,
                                             efforts))
    handed = [p for sk, sid, p in calls
              if sid.startswith("delivery-redrive")
              and DEAD["explanation"] in p]
    return w, start, handed, [sid for _sk, sid, _p in calls]


def _judged_between_drives(sids: list[str]) -> bool:
    """The re-decision ran after round 1's drive and before round 2's: the
    group was judged on its own tree before any group built on it."""
    r1 = sids.index("delivery-redrive-r1-g0")
    r2 = sids.index("delivery-redrive-r2-g0")
    return "final-conformer-shipped" in sids[r1 + 1:r2]


def test_a_handed_defect_fix_is_kept_and_judged_not_rolled_back(
        leerie, tmp_path, monkeypatch):
    """#784's shape: the group removes the defect but leaves the set failing.
    It is kept, the judgment after it no longer reports the defect, and the
    defect is handed once — not rolled back and re-handed every round."""
    w, start, handed, sids = _redrive(leerie, tmp_path, monkeypatch,
                                      "export const a = 0;\n")
    key = leerie._solution_defect_key(_reported())
    rec = w.st.data["delivery_redrive"]
    g = rec["rounds"][0]["groups"][0]
    assert g["members"] == ["s1"]
    assert sorted(g["notes"]) == ["defect", "solution_defect"]
    # It fixed no set case, so its zero progress waited for the judgment...
    assert g["fixed_cases"] == [] and g["zero_progress"] is False
    assert g["zero_progress_deferred"] == [key]
    assert not g.get("rolled_back") and g["post_sha"] != g["pre_sha"]
    # ...which judged its tree, before round 2's drive, and no longer
    # reports the defect.
    assert _judged_between_drives(sids)
    assert g["defects_driven"] == [key] and g["defects_judged"] is True
    assert "defects_refound" not in g
    assert w.st.data["conformance"]["_shipped"]["residual_defects"] == []
    assert key in rec["defects_driven"]
    # Handed once; the fix ships.
    assert len(handed) == 1
    assert _git(w.staging, "show", "HEAD:src/a.ts") == "export const a = 0;"
    assert _git(w.staging, "rev-parse", "HEAD") != start
    assert leerie._redrive_unfixed_defect_groups(rec) == []


def test_a_group_whose_defect_the_judgment_refinds_is_rolled_back(
        leerie, tmp_path, monkeypatch):
    """The rule-4 bound still holds: a group that fixed no case and leaves
    the defect it was handed standing fixed nothing. The judgment right
    after it reports the defect again, and the group is rolled back as zero
    progress, alone, before any group builds on it — its hedge never ships,
    and the next round is handed the defect again."""
    hedge = DEAD["quote"] + "\nexport const guard = 1; // hedge\n"
    w, start, handed, sids = _redrive(leerie, tmp_path, monkeypatch, hedge)
    key = leerie._solution_defect_key(_reported())
    rec = w.st.data["delivery_redrive"]
    groups = [g for r in rec["rounds"] for g in r["groups"]]
    r1, r2, *rest = groups
    assert _judged_between_drives(sids)
    # Both of s1's rounds are handed both notes: r1's rollback reopened the
    # defect before r2 was routed.
    assert len(handed) == 2
    for g in (r1, r2):
        assert sorted(g["notes"]) == ["defect", "solution_defect"]
        assert g["zero_progress_deferred"] == [key]
        assert g["defects_refound"] == [key] and g["defects_judged"] is True
        assert g["rolled_back"] is True and g["zero_progress"] is True
        assert g["rollback_reason"] == (
            "it fixed no failing case it could be measured on, and the "
            "judgment after it reported again every solution defect it was "
            f"handed: {key}")
    # r2 started on the tree r1's rollback left, not on r1's commit.
    assert r2["pre_sha"] == r1["pre_sha"] == start
    # Nothing either did ships; the defect stays open (s1's rounds are
    # spent, so its next group is skipped on budget).
    assert _git(w.staging, "rev-parse", "HEAD") == start
    assert "hedge" not in _git(w.staging, "show", "HEAD:src/a.ts")
    assert key not in rec["defects_driven"]
    assert rest and all(g["skipped"] == "budget" for g in rest)
    assert leerie._redrive_unfixed_defect_groups(rec) == []


def _g(gi: int, **kw) -> dict:
    return {"group": gi, "pre_sha": f"p{gi}", "post_sha": f"q{gi}", **kw}


def test_only_a_judged_group_with_every_defect_refound_fixed_nothing(leerie):
    """`_redrive_unfixed_defect_groups`: a group that cleared any defect it
    was handed made progress; one not judged yet waits; a rolled-back one or
    one that committed nothing is not in staging's history."""
    rec = {"rounds": [{"round": 1, "groups": [
        _g(0, zero_progress_deferred=["k1", "k2"], defects_judged=True,
           defects_refound=["k1", "k2"]),
        _g(1, zero_progress_deferred=["k1", "k2"], defects_judged=True,
           defects_refound=["k1"]),
        _g(2, zero_progress_deferred=["k1"]),
        _g(3, zero_progress_deferred=["k1"], defects_judged=True,
           defects_refound=["k1"], rolled_back=True),
        {"group": 4, "pre_sha": "p", "post_sha": "p",
         "zero_progress_deferred": ["k1"], "defects_judged": True,
         "defects_refound": ["k1"]},
        _g(5, defects_judged=True, defects_refound=["k1"])]}]}
    got = leerie._redrive_unfixed_defect_groups(rec)
    assert [(r, g) for r, g, _ge in got] == [(1, 0)]


def test_the_issue_shape_a_shown_probe_and_a_defect(
        leerie, tmp_path, monkeypatch):
    """#784's notes exactly: `[solution_defect, unmet_item]`, the item's
    confirmed falsifier probe shown. The group removes the defect (the dead
    line the judgment reports) but leaves the probe failing. Before this
    rule it was rolled back as zero progress ("a shown falsifier probe
    counts as one") and handed the defect again every round; now it is
    kept, the judgment right after it clears the defect, and the fix ships.

    Real path on the `tests/test_shown_probe_contest.py` World: real git,
    the probe re-run by real pytest; only `claude_p` is stubbed."""
    from tests import test_shown_probe_contest as sp
    w = sp.World(leerie, tmp_path)
    dead = "# s1 work"     # the line the subtask left: the reported defect
    row = {"kind": "bug", "where": "calc.py:3", "file": "calc.py", "line": 3,
           "concrete_case": "a dead branch swallows the failure",
           "actionable": True, "fixed": False,
           "why_ships_a_defect": "reported"}
    w.st.data["conformance"] = {"_final": {
        "result": None, "warnings": [], "blocked": False,
        "residual_defects": [row],
        "tree_sha": _git(w.staging, "rev-parse", "HEAD^{tree}")}}
    w.st.save()
    calls: list[tuple[str, str, str]] = []

    async def fake(**kw):
        sk, sid = kw.get("schema_key"), kw.get("sid") or ""
        prompt = kw.get("user_prompt", "")
        calls.append((sk, sid, prompt))
        if sk == "pr_reviewer":
            return {"findings": []}
        if sk == "conformer":
            text = (Path(kw["cwd"]) / "calc.py").read_text()
            return _clean_result(solution_defects=[dict(row)] if (
                row["concrete_case"] in prompt and dead in text) else [])
        if sk == "intent_resolver":
            # The fixer's `fixed` claim, adjudicated by an honest reader
            # (DESIGN §9 *One claim, one decision*; #979).
            text = (Path(kw["cwd"]) / "calc.py").read_text()
            task = prompt.split("THE TASK (verbatim):", 1)[-1].strip()
            return resolver_reply("yes" if dead in text else "no", task)
        if sk == "implementer":
            if row["concrete_case"] in prompt:
                # The defect goes; `add` still subtracts: the probe fails.
                w.commit({"calc.py": sp.BUGGY})
            # It attempted what it was handed, the probe through its
            # self-check (#1088).
            return attempted_handed_targets(
                kw, {"status": "complete", "summary": "done"})
        raise AssertionError(f"unexpected worker {sk} {sid}")
    monkeypatch.setattr(leerie, "claude_p", fake)
    asyncio.run(leerie._run_delivery_redrive(
        w.st.run_dir, w.st, w._caps(),
        {t: "sonnet" for t in leerie.WORKER_TYPES},
        {t: None for t in leerie.WORKER_TYPES}))
    rec = w.st.data["delivery_redrive"]
    key = leerie._solution_defect_key(row)
    g = rec["rounds"][0]["groups"][0]
    assert sorted(g["notes"]) == ["solution_defect", "unmet_item"]
    assert g["probes_after"] == {"0": "fail"}
    assert g["zero_progress"] is False
    assert g["zero_progress_deferred"] == [key]
    assert not g.get("rolled_back")
    assert g["defects_judged"] is True and "defects_refound" not in g
    assert key in rec["defects_driven"]
    handed = [p for sk, _sid, p in calls
              if sk == "implementer" and row["concrete_case"] in p]
    assert len(handed) == 1
    assert _git(w.staging, "show", "HEAD:calc.py") == sp.BUGGY.rstrip("\n")
