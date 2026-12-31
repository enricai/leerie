"""A re-drive commit its verdict rolls back is never judged (DESIGN §8 *A
defect the group's own lines introduce is judged, and given back, in the
round*; #1509, a regression of #1314).

Whether the round is rolled back is one decision, taken before the in-round
judgment, and both the judgment and the rollback read it. The judgment gate
had been `not void` while the rollback read `worse or void`: a worse commit
whose passing probe broke pinned cases no verdict settles as task-required
(no broken-case hand-back reaches them) fell through to the judgment — a
whole-PR review on opus and the final conformance over the whole suite —
and was rolled back right after (keep-both swing or contest), its result
unused. Measured on a target repository (leerie 0.113.450): two such rounds
in one run, about 17 min each. Worse, a judgment that found own defects
there handed the rejected commit back instead of rolling it back.

Real `_run_delivery_redrive` over the real git repository and real pytest
of `test_shown_probe_contest`'s World and `test_redrive_restored_
regressions`' RealWorld; only `claude_p` and the contradiction verdict are
stubbed, and `_own_defect_judge` is wrapped to record the commit it judges.
"""
from __future__ import annotations

from tests.conftest import run_git_out as _git
from tests.test_keep_both_redrive import (  # noqa: F401  (fixture import)
    FITTED, HONEST, World, _drive, _groups, _inject_verdict, _quiet_host)
from tests.test_redrive_restored_regressions import (  # noqa: F401
    HONEST as RW_HONEST, SCALE, SCALE_REL, UTIL, RealWorld, _drives,
    _quiet_b_star)


def _spy_judge(leerie, monkeypatch, own_on_first: bool = False) -> list[str]:
    """Record each commit `_own_defect_judge` is asked to judge. With
    `own_on_first`, its first judgment reports one own defect (the judgment
    a worker would be handed back); otherwise the real judge runs."""
    seen: list[str] = []
    real = leerie._own_defect_judge

    async def judge(*a, **kw):
        seen.append(a[-1])
        if own_on_first and len(seen) == 1:
            d = {"kind": "logic", "where": "calc.py:2", "file": "calc.py",
                 "explanation": "synthetic own defect", "quote": "a + b",
                 "concrete_case": "add(1, 1)"}
            return {"own": [d],
                    "reported": [leerie._solution_defect_key(d)]}
        return await real(*a, **kw)
    monkeypatch.setattr(leerie, "_own_defect_judge", judge)
    return seen


def test_a_keep_both_rollback_is_never_judged_and_the_kept_swing_is(
        leerie, tmp_path, monkeypatch):
    """Round 1 makes the probe pass and breaks the pinned case; the judge
    says both can hold: a keep-both swing is scheduled and round 1 rolled
    back — with no judgment of its commit. Round 2's swing keeps both and
    is kept: judged, exactly once, on its own commit."""
    seen = _spy_judge(leerie, monkeypatch)
    w = World(leerie, tmp_path)
    _inject_verdict(leerie, monkeypatch, "both_can_hold")
    w.edits = [lambda w: w.commit({"calc.py": HONEST}),
               lambda w: w.commit({"calc.py": FITTED})]
    rec, calls = _drive(w, leerie, monkeypatch, rounds=3)
    g1, g2 = _groups(rec)
    assert g1["worse"] is True and g1["rolled_back"] is True
    assert g1["keep_both_scheduled"] == [0]
    assert "judged_in_round" not in g1 and "own_defects" not in g1
    assert not g2.get("rolled_back")
    assert seen == [g2["post_sha"]]
    assert g1["post_sha"] != g2["post_sha"]
    assert _git(w.staging, "show", "HEAD:calc.py") == FITTED.rstrip("\n")


def test_a_contested_probe_rollback_is_never_judged(
        leerie, tmp_path, monkeypatch):
    """The judge cannot verify a joint implementation (`unsettled`): the
    probe is contested at once and the round rolled back — its commit never
    judged."""
    seen = _spy_judge(leerie, monkeypatch)
    w = World(leerie, tmp_path)
    _inject_verdict(leerie, monkeypatch, "unsettled")
    w.edits = [lambda w: w.commit({"calc.py": HONEST})]
    rec, calls = _drive(w, leerie, monkeypatch, rounds=3)
    [g] = _groups(rec)
    assert g["worse"] is True and g["rolled_back"] is True
    assert [c["item_index"] for c in rec["contested_probes"]] == [0]
    assert "judged_in_round" not in g
    assert seen == []
    assert len(calls) == 1


def test_a_rejected_commit_is_never_handed_back_its_own_defects(
        leerie, tmp_path, monkeypatch):
    """Had the rejected round been judged and its own lines found to carry
    a defect, its worker was re-asked on a commit the verdict had already
    rolled back. Not judged, it is rolled back as decided: no own-defect
    hand-back, no re-ask of round 1's worker, the keep-both swing next."""
    seen = _spy_judge(leerie, monkeypatch, own_on_first=True)
    w = World(leerie, tmp_path)
    _inject_verdict(leerie, monkeypatch, "both_can_hold")
    w.edits = [lambda w: w.commit({"calc.py": HONEST}),
               lambda w: w.commit({"calc.py": FITTED})]
    rec, calls = _drive(w, leerie, monkeypatch, rounds=3)
    g1 = _groups(rec)[0]
    assert g1["rolled_back"] is True and g1["keep_both_scheduled"] == [0]
    assert "own_defect_reasks" not in g1 and "own_defects" not in g1
    assert g1["post_sha"] not in seen
    # The second call is the keep-both swing on opus, never a re-ask.
    assert len(calls) == 2
    assert calls[1]["model"] == leerie.MODEL_KEEP_BOTH_ESCALATION
    assert "keep_both_case" in calls[1]["prompt"]


def test_a_group_kept_beside_a_pinned_break_is_still_judged(
        leerie, tmp_path, monkeypatch, _quiet_b_star):
    """A passing probe broke a pinned case, but the group restored two
    regressions, which pay for it: not worse, kept. A pinned break alone
    never withholds the judgment of a commit the run keeps."""
    seen = _spy_judge(leerie, monkeypatch)
    w = RealWorld(leerie, tmp_path)
    w.edits = [lambda w: w.commit({"calc.py": RW_HONEST, "util.py": UTIL,
                                   SCALE_REL: SCALE})]
    w.run(monkeypatch)
    g = _drives(w)[0]
    assert g["probes_after"] == {"0": "pass"}, g
    assert (g["restored"], g["broken"]) == (2, 1) and not g["worse"], g
    assert not g.get("rolled_back"), g
    assert seen == [g["post_sha"]]


def test_the_kept_decision(leerie):
    """Kept only when neither worse nor void."""
    kept = leerie._redrive_round_kept
    assert kept({"worse": False}, False) is True
    assert kept({"worse": True}, False) is False
    assert kept({"worse": False}, True) is False
    assert kept({"worse": True}, True) is False
