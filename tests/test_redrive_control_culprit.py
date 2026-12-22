"""A held-out control regression is owned by the commit that made it (DESIGN
§8 *Delivery re-drive* rule 2, *A regression is owned by the commit that
made it*; #1431).

The audit behind #1431 (one repository, leerie 0.113.410): a held-back
control started three command-line scripts by path, so the import graph saw
no edge and the note fell to every subtask in plan order. The third group
committed nothing, its turn closed the note for the other six (rule 3 *A turn
is taken once*), and the subtask whose integrate merge rewrote the scripts'
usage text was never handed it. Measured on that run's history: 4 one-file
measurements over its 11 first-parent commits named that merge.

These drive the real bisection, the real culprit search over a real git
history, and the real `_run_delivery_redrive` over `test_delivery_redrive`'s
World. Only the held-out evaluation and the workers are stubbed: the
evaluation reads the committed `src/a.ts` / `src/b.ts` at the commit it is
asked about.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

from tests.conftest import run_git_out as _git
from tests.test_delivery_redrive import CONTROL, DEFECT, HELD, World


# === the bisection ==========================================================

def _bisect(leerie, commits, failing_from, unmeasured=()):
    asked: list[str] = []

    async def measure(c):
        asked.append(c)
        if c in unmeasured:
            return None
        return commits.index(c) >= failing_from
    got = asyncio.run(leerie._redrive_first_failing(commits, measure))
    return got, asked


def test_bisection_names_the_commit_that_turned_it(leerie):
    # The #1431 history: 11 first-parent commits, the fifth turned it.
    commits = [f"c{i:02d}" for i in range(11)]
    got, asked = _bisect(leerie, commits, 4)
    assert got == "c04"
    assert asked == ["c04", "c01", "c02", "c03"]
    # Never the head, which was measured failing; never the base.
    assert "c10" not in asked


def test_every_position_is_found(leerie):
    commits = [f"c{i}" for i in range(7)]
    for k in range(7):
        assert _bisect(leerie, commits, k)[0] == f"c{k}"
    # The first commit after the start broke it: the start itself, where
    # validation measured every control passing, is never measured again.
    got, asked = _bisect(leerie, commits, 0)
    assert got == "c0" and asked == ["c2", "c0"]


def test_a_step_with_no_verdict_names_no_owner(leerie):
    commits = [f"c{i}" for i in range(5)]
    got, asked = _bisect(leerie, commits, 3, unmeasured={"c2"})
    assert got is None and asked == ["c1", "c2"]
    assert asyncio.run(leerie._redrive_first_failing([], None)) is None


# === the culprit over a real history ========================================

def _evaluate(world, held_only: bool, seen: list):
    """Held-out evaluation at `rev`: a defect file fails until `src/a.ts`
    says FIXED (GENERAL for a held-back one); a control fails while
    `src/a.ts` or `src/b.ts` says BROKE (only in held-back sets 3+ when
    `held_only`)."""
    async def evaluate(st, caps, tree, sets, label, *, rev="HEAD",
                       confirm=True, reuse=True):
        a = _git(world.staging, "show", f"{rev}:src/a.ts")
        b = _git(world.staging, "show", f"{rev}:src/b.ts")
        out = []
        for s_ in sets:
            seen.append((s_["index"], list(s_["defect_files"]),
                         list(s_["control_files"]), rev))
            failing = []
            for rel in s_["defect_files"]:
                if rel == HELD and "GENERAL" not in a:
                    failing.append(rel)
                if rel == DEFECT and "FIXED" not in a:
                    failing.append(rel)
            if (CONTROL in s_["control_files"] and "BROKE" in a + b
                    and (s_["index"] >= 3 or not held_only)):
                failing.append(CONTROL)
            out.append({"index": s_["index"], "passed": not failing,
                        "unmeasured": False, "failing_files": failing})
        return out
    return evaluate


def _merges(w) -> dict[str, str]:
    return {sid: _git(w.staging, "rev-parse", f"HEAD~{n}")
            for sid, n in (("s2", 0), ("s1", 1))}


def test_the_culprit_is_the_merge_that_broke_the_control(
        leerie, tmp_path, monkeypatch):
    w = World(leerie, tmp_path, work={"s2": "// BROKE\n"})
    w.install(monkeypatch)
    seen: list = []
    monkeypatch.setattr(leerie, "_evaluate_acceptance_sets",
                        _evaluate(w, False, seen))
    m = _merges(w)
    assert _git(w.staging, "log", "-1", "--format=%s", m["s2"]) == \
        "leerie: integrate s2"
    base = w.st.data["acceptance"]["validity_base"]
    got = asyncio.run(leerie._redrive_culprit_files(
        w.staging, base, m["s2"], leerie._redrive_control_fails(
            w.st, w.caps, w.staging, w.sets[0], CONTROL), what="control"))
    # s2's merge, and the files it changed.
    assert got == ["src/b.ts"]
    # Only that control file was measured, on the one commit between.
    assert seen == [(1, [], [CONTROL], m["s1"])]
    assert leerie._redrive_commit_files(w.staging, m["s2"]) == ["src/b.ts"]
    assert leerie._redrive_commit_files(w.staging, m["s1"]) == ["src/a.ts"]


# === routing, end to end ====================================================

def _fix_b(w) -> None:
    (w.staging / "src" / "b.ts").write_text("export const b = 2;\n")
    _git(w.staging, "commit", "-qam", "restore b")


def test_a_held_back_control_driven_through_a_process_goes_to_its_culprit(
        leerie, tmp_path, monkeypatch):
    """The #1431 shape: the held-back control reaches the code through a
    child process (no import edge). s2's merge broke it; s1 is first in plan
    order. Before, the note went to s1 first, whose no-change turn closed it
    for s2, which was never handed it."""
    w = World(leerie, tmp_path, n_sets=4,
              work={"s1": "// FIXED GENERAL\n", "s2": "// BROKE\n"})
    w.caps["subtask_redrive_rounds"] = 6
    for s_ in w.sets:
        (Path(s_["dir"]) / CONTROL).write_text(
            "spawnSync('node', ['src/b.ts']);\n")
    w.install(monkeypatch)
    seen: list = []
    monkeypatch.setattr(leerie, "_evaluate_acceptance_sets",
                        _evaluate(w, True, seen))
    m = _merges(w)
    w.edits = [_fix_b]
    w.run()
    rec = w.st.data["delivery_redrive"]
    [rd] = rec["rounds"]
    assert rd["held_mode"] is True
    assert [g["members"] for g in rd["groups"]] == [["s2"]]
    assert len(w.calls) == 1
    assert w.calls[0]["prompt"].startswith("Execute subtask `s2`.")
    assert not rd["groups"][0].get("rolled_back")
    # The culprit was found by measuring the control alone, on s1's merge.
    assert {(i, tuple(d), tuple(c), rev) for i, d, c, rev in seen
            if not d} == {(3, (), (CONTROL,), m["s1"]),
                          (4, (), (CONTROL,), m["s1"])}
    assert [r["passed"] for r in
            w.st.data["acceptance"]["gate"]["final"]] == [True] * 4


def test_a_shown_control_goes_to_its_culprit_not_to_what_it_imports(
        leerie, tmp_path, monkeypatch):
    """The import graph and the measurement disagree: the control imports
    `./b` (s2's file), but s1's merge broke it. It goes to s1 alone, with
    the defect s1 owns, and s2 is no group."""
    w = World(leerie, tmp_path, work={"s1": "// BROKE\n"})
    w.install(monkeypatch)
    monkeypatch.setattr(leerie, "_evaluate_acceptance_sets",
                        _evaluate(w, False, []))
    w.edits = [lambda w: w.write("export const a = 1; // FIXED\n")]
    w.run()
    rec = w.st.data["delivery_redrive"]
    assert [g["members"] for g in rec["rounds"][0]["groups"]] == [["s1"]]
    p = w.calls[0]["prompt"]
    assert p.startswith("Execute subtask `s1`.") and CONTROL in p
    assert rec["done"]


def test_a_control_with_no_measured_culprit_goes_to_every_subtask(
        leerie, tmp_path, monkeypatch):
    """A bisection step with no verdict names no owner: the note goes where
    every unowned note goes (no defect claimers here: every subtask)."""
    w = World(leerie, tmp_path, n_sets=4,
              work={"s1": "// FIXED GENERAL\n", "s2": "// BROKE\n"})
    for s_ in w.sets:
        (Path(s_["dir"]) / CONTROL).write_text(
            "spawnSync('node', ['src/b.ts']);\n")
    w.install(monkeypatch)
    inner = _evaluate(w, True, [])

    async def evaluate(st, caps, tree, sets, label, **kw):
        if all(not s_["defect_files"] for s_ in sets):
            return [{"index": s_["index"], "passed": False,
                     "unmeasured": True, "failing_files": []} for s_ in sets]
        return await inner(st, caps, tree, sets, label, **kw)
    monkeypatch.setattr(leerie, "_evaluate_acceptance_sets", evaluate)
    w.edits = [_fix_b]
    w.run()
    rd = w.st.data["delivery_redrive"]["rounds"][0]
    assert [g["members"] for g in rd["groups"]] == [["s1"], ["s2"]]
