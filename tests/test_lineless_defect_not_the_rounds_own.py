"""A defect present and unchanged on a re-drive round's start is never that
round's own, with or without lines — a whole-file match is never enough —
so it is never paired with what that round happened to be handed (DESIGN §8
*Delivery re-drive* rule 1 *A commit range wrote what its net change
wrote*; *A defect the group's own lines introduce is judged, and given
back, in the round*: *A repeat is a conflict*; #1598).

Measured (a target repository, TypeScript, leerie 0.113.492): a defect row
kept its file and no lines; a round whose net change was one hunk about
4,000 lines away was charged with it because its net change touched the
file, handed it back, and recorded a conflict between it and the keep-both
case the round was handed — though an earlier round wrote its lines and
they stood unchanged on the round's start.

Real path, in `_run_phases` order: `_run_final_conformance`, then
`_run_delivery_redrive` with the real in-round judgment, own-defect
attribution, hand-back and settle inside it. Real git, State and run
repository; only `claude_p` is stubbed
(`tests/test_redecided_defects_are_redriven.py`'s harness), with one more
scripted defect reported with a file and no line. Synthetic text.
"""
from __future__ import annotations

from pathlib import Path

from tests.test_defect_standing_from_shipped_tree import _reported
from tests.test_redecided_defects_are_redriven import (
    FILLER, GOOD_B, GOOD_N, LATE, _commit, _pass_and_redrive, _world)
from tests.test_round_worker_fixes_its_merge_checks import _resumable

# A defect about line 3's range check — code the round never touches —
# reported with its file and no line.
OLD = {"kind": "unhandled_path", "where": "src/b.ts range check",
       "file": "src/b.ts", "concrete_case": "a negative n is accepted",
       "actionable": True, "fixed": False,
       "why_ships_a_defect": "n below zero passes the range check"}
# A line-less defect in a file the round's commit creates.
MADE = {"kind": "unhandled_path", "where": "src/c.ts helper",
        "file": "src/c.ts", "concrete_case": "the helper ignores its input",
        "actionable": True, "fixed": False,
        "why_ships_a_defect": "every caller gets the same value"}
HELPER = "export const c = () => 0;\n"


def _run(leerie, tmp_path, monkeypatch, *, creates: bool = False):
    """s2 owns b.ts with ONE re-drive round, handed LATE. The round's one
    commit fixes LATE's line (1) only — and, with `creates`, adds
    `src/c.ts`. The conformer reports OLD (file b.ts, no line) on every
    tree the round's fix is in — never before, so the judgment before the
    round does not hold its key — and MADE while `src/c.ts` exists. A
    re-drive worker shown either answers it `fixed` and commits nothing."""
    w, wk, m, e = _world(leerie, tmp_path, monkeypatch,
                         [LATE["quote"], FILLER, GOOD_N],
                         first_review=[dict(LATE)])
    w.caps["subtask_redrive_rounds"] = 1
    w.st.data["redrive_rounds"] = {"s2": 0}
    w.st.save()

    def late_fix() -> None:
        if LATE["quote"] in (w.staging / "src/b.ts").read_text():
            if creates:
                (w.staging / "src/c.ts").write_text(HELPER)
            _commit(w, "src/b.ts", "\n".join([GOOD_B, FILLER, GOOD_N])
                    + "\n", "s2: late fixed")
    wk.fixes[LATE["explanation"]] = late_fix
    inner = leerie.claude_p
    keys = {leerie._solution_defect_key(d): d for d in (OLD, MADE)}

    async def fake(**kw):
        sk, sid = kw.get("schema_key"), kw.get("sid") or ""
        prompt = kw.get("user_prompt", "")
        out = await inner(**kw)
        tree = Path(kw.get("cwd") or ".")
        if sk == "conformer" and GOOD_B in (tree / "src/b.ts").read_text():
            out["solution_defects"] = [
                *out["solution_defects"], dict(OLD),
                *([dict(MADE)] if (tree / "src/c.ts").exists() else [])]
        if sid.startswith("delivery-redrive"):
            out["defect_answers"] = [
                *(out.get("defect_answers") or []),
                *({"defect_key": k, "answer": "fixed"}
                  for k, d in keys.items() if d["concrete_case"] in prompt)]
        return out
    monkeypatch.setattr(leerie, "claude_p", fake)
    wk.reviews += [[] for _ in range(8)]
    seen = _resumable(leerie, monkeypatch, w.st.run_dir)
    _pass_and_redrive(leerie, w, m, e)
    rec = w.st.data["delivery_redrive"]
    [g] = [g for r in rec["rounds"] if r["round"] == 1 for g in r["groups"]
           if g["group"] == 0]
    return w, rec, g, seen


def test_a_lineless_defect_present_on_the_rounds_start_is_not_its_own(
        leerie, tmp_path, monkeypatch):
    """OLD stood unchanged on the round's start; the round's net change is
    line 1 of OLD's file. It is not the round's own: never handed back in
    the round, no conflict — none paired with LATE, the note the round was
    handed — and no judgment records the round among its writers. On main
    it was the round's own, handed back, then a conflict [OLD, LATE]."""
    w, rec, g, seen = _run(leerie, tmp_path, monkeypatch)
    old_key = leerie._solution_defect_key(OLD)
    late_key = leerie._solution_defect_key(_reported(LATE))
    assert not g.get("rolled_back"), g.get("rollback_reason")
    # The in-round judgment reported it, on the round's kept commit.
    assert old_key in g["judged_in_round"]["reported"]
    assert g["judged_in_round"]["sha"] == g["post_sha"]
    assert not any(old_key in o["keys"] for o in g.get("own_defects") or [])
    assert not g.get("own_defect_reasks")
    assert not any(OLD["concrete_case"] in c["prompt"] for c in seen
                   if c["sid"].startswith("delivery-redrive-r1-g0-defect"))
    assert rec.get("conflicts") in (None, []), rec.get("conflicts")
    assert not any(p[1] == late_key for c in rec.get("conflicts") or []
                   for p in c.get("pairs") or [])
    assert old_key not in leerie._redrive_conflicted(rec)
    assert (rec.get("defects_introduced") or {}).get(old_key) is None
    # It is driven as any defect the round's lines do not carry: the next
    # round's worker is handed it.
    assert old_key in rec["defects_handed"]
    assert any(OLD["concrete_case"] in c["prompt"] for c in seen
               if c["sid"].startswith("delivery-redrive-r2-g0"))
    # The round kept its own fix: LATE's line.
    assert (w.staging / "src/b.ts").read_text().splitlines()[0] == GOOD_B


def test_a_lineless_defect_in_a_file_the_round_made_is_its_own(
        leerie, tmp_path, monkeypatch):
    """The other side: MADE is in `src/c.ts`, a file the round's commit
    created — every line of it is the round's net change, so MADE is the
    round's own and handed back in the round, while OLD, beside it, is
    still not."""
    w, rec, g, seen = _run(leerie, tmp_path, monkeypatch, creates=True)
    made_key = leerie._solution_defect_key(MADE)
    old_key = leerie._solution_defect_key(OLD)
    assert g["own_defects"][0]["keys"] == [made_key]
    assert g["own_defect_reasks"][0]["defects"] == [made_key]
    assert all(old_key not in o["keys"] for o in g["own_defects"])
    backs = [c for c in seen
             if c["sid"].startswith("delivery-redrive-r1-g0-defect")]
    assert backs and MADE["concrete_case"] in backs[0]["prompt"]
    assert OLD["concrete_case"] not in backs[0]["prompt"]
    assert [(a["round"], a["group"]) for a in
            rec["defects_introduced"][made_key]] == [(1, 0)]
    assert old_key not in (rec.get("defects_introduced") or {})
