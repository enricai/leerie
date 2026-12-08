"""#855: a re-drive group's self-check lives until the group's last re-ask,
and every re-ask runs with the session its first call was given (DESIGN §8
*A worker leaves its tree clean*, *Bounded*).

Root cause: `_run_delivery_redrive` removed the group's self-check
(`_selfcheck_cleanup`) as soon as `_redrive_drive` returned, and
`_clean_tree_reasker` resumed the same session with none of that call's
`claude_p` keywords — no self-check `bin/` on its `PATH`, no self-check or
notes grant, no database. The re-asked worker, told by its transcript to
use `leerie-selfcheck`, found it gone and measured the tests by hand — for
53 minutes in one round, until its wall-clock ceiling in the other —
spending the re-drive budget.

Driven on the real path: the whole `_run_delivery_redrive` (workers and the
evaluation stubbed, as `World` does) with the real `_clean_tree_reasker`
and the real `_clean_tree_gate`. The first test stands in for
`_merge_check_gate` with one that re-asks once through the reasker it is
handed, to see the self-check right after that re-ask returns; the last runs
the real gate over real check scripts and real B* reruns (the harness of
tests/test_round_worker_fixes_its_merge_checks.py, with a shown set).
"""
from __future__ import annotations

import asyncio
import os
from pathlib import Path

from tests.conftest import run_git_cwd_first_stdout as _git
from tests.test_delivery_redrive import World
from tests.test_kept_rounds_keep_merge_checks_green import (
    CHECKS, GREEN, ITEMS, RED, UNMET, _ci_recs, _quiet_ci)
from tests.test_round_worker_fixes_its_merge_checks import _resumable

LABEL = "delivery-redrive-r1-g0"
SESSION_KEYS = ("env_extra", "selfcheck_dir", "notes_id", "db", "db_key")


def _world(leerie, tmp_path, monkeypatch):
    w = World(leerie, tmp_path)
    w.install(monkeypatch)
    seen = _recording(leerie, monkeypatch)
    monkeypatch.setattr(leerie, "_log_session_id", lambda _p: "sess-1")
    return w, seen


def _recording(leerie, monkeypatch) -> list[dict]:
    """Wrap the stubbed `claude_p`, recording per call its sid, resumed
    session, session keywords, the first `PATH` entry and whether the
    self-check wrapper is there at that moment."""
    worker = leerie.claude_p
    seen: list[dict] = []

    async def spawn(**kw):
        path = (kw.get("env_extra") or {}).get("PATH", "")
        bin_dir = Path(path.split(os.pathsep)[0]) if path else None
        seen.append({
            "sid": kw["sid"], "resume": kw.get("resume_session"),
            "session": {k: kw.get(k) for k in SESSION_KEYS},
            "bin": str(bin_dir) if bin_dir else None,
            "wrapper": bool(bin_dir
                            and (bin_dir / "leerie-selfcheck").is_file())})
        return await worker(**kw)
    monkeypatch.setattr(leerie, "claude_p", spawn)
    return seen


def test_the_merge_check_reask_runs_with_the_self_check_it_was_told_of(
        leerie, tmp_path, monkeypatch):
    w, seen = _world(leerie, tmp_path, monkeypatch)
    sc_dir = w.st.run_dir / "selfcheck" / LABEL
    wrapper = sc_dir / "bin" / "leerie-selfcheck"
    after_reask: list[bool] = []

    async def gate(st, caps, tree, pre, *, label, reask):
        await reask("the lint check your commit broke: fix it", "checks")
        # Still there once the re-ask returns: cleanup waits for the gate.
        after_reask.append(wrapper.is_file())
        return {}, [{"post_sha": "x", "broke": ["lint"]}]
    monkeypatch.setattr(leerie, "_merge_check_gate", gate)
    w.edits = [lambda w: w.write("export const a = 1; // FIXED\n")]
    w.run()

    first, again = seen
    assert (first["sid"], first["resume"]) == (LABEL, None)
    assert (again["sid"], again["resume"]) == (f"{LABEL}-checks1", "sess-1")
    # The tool the first call was told of is there, first on the re-ask's
    # PATH, under the same grant.
    assert first["wrapper"] and again["wrapper"]
    assert again["bin"] == first["bin"] == str(sc_dir / "bin")
    assert again["session"]["selfcheck_dir"] == str(sc_dir)
    # The whole session is the first call's: notes, database and its key.
    assert again["session"] == first["session"]
    assert again["session"]["notes_id"] == "s1"
    assert (again["session"]["db"], again["session"]["db_key"]) == (
        True, LABEL)
    assert after_reask == [True]
    # Removed after the group's last re-ask, and the re-ask is on record.
    assert not sc_dir.exists()
    g = w.st.data["delivery_redrive"]["rounds"][0]["groups"][0]
    assert g["merge_check_reasks"] == [{"post_sha": "x", "broke": ["lint"]}]


def test_the_clean_tree_reask_runs_with_the_self_check_too(
        leerie, tmp_path, monkeypatch):
    """The I1 re-ask is the same worker as well; the real merge-check gate
    (no gating checks in this run) asks nothing."""
    w, seen = _world(leerie, tmp_path, monkeypatch)
    sc_dir = w.st.run_dir / "selfcheck" / LABEL

    def leave_scratch(w):
        w.write("export const a = 1; // FIXED\n")
        (w.staging / "scratch.txt").write_text("notes\n")

    def tidy(w):
        (w.staging / "scratch.txt").unlink()
    w.edits = [leave_scratch, tidy]
    w.run()

    first, again = seen
    assert (again["sid"], again["resume"]) == (f"{LABEL}-clean1", "sess-1")
    assert again["wrapper"] and again["bin"] == str(sc_dir / "bin")
    assert again["session"] == first["session"]
    assert not sc_dir.exists()
    g = w.st.data["delivery_redrive"]["rounds"][0]["groups"][0]
    assert "unclean_tree" not in g and not g.get("rolled_back")


def test_a_real_red_merge_check_reask_still_has_its_self_check(
        leerie, tmp_path, monkeypatch):
    """The issue's shape on the real gate: a group handed a shown set (so it
    has a self-check) whose first commit turns the repository's typecheck
    red under the real `_merge_check_gate` (real check scripts, real B*
    reruns); the worker's `-checks1` re-ask resumes its own session with
    the self-check still there, first on its PATH, under the first call's
    session, and fixes the check; the self-check goes after the group."""
    real_final = leerie._run_ci_parity_final
    w = World(leerie, tmp_path, items=ITEMS, unmet=UNMET,
              claims={"s1": [{"item_index": 0, "kind": "deliverable"}]})
    w.install(monkeypatch)
    monkeypatch.setattr(leerie, "_run_ci_parity_final", real_final)
    _quiet_ci(leerie, monkeypatch, w.caps)
    script = tmp_path / "checks.py"
    script.write_text(CHECKS)
    w.st.data["ci_parity"] = {"baseline_done": True, "base_sha": w.base,
                              "checks": _ci_recs(script, "src/a.ts")}
    w.st.save()
    assert asyncio.run(leerie._run_ci_parity_final(w.dir, w.st, w.caps)) == []

    async def met(*a, **k):
        return [], 1, None
    monkeypatch.setattr(leerie, "_delivery_judge_unmet", met)
    monkeypatch.setattr(leerie, "_delivery_record", lambda *a, **k: "")
    monkeypatch.setattr(leerie, "_delivery_typed_evidence",
                        lambda *a, **k: ([], {}))

    async def no_falsifier(st, caps, models, efforts, staging, out):
        return out
    monkeypatch.setattr(leerie, "_redrive_falsify_met", no_falsifier)
    # The shown set passes once src/a.ts says FIXED (`World`'s evaluation);
    # the typecheck is red while it holds RED's unguarded index.
    w.edits = [lambda w: w.write(RED + "// FIXED\n", "fix: the set's case"),
               lambda w: w.write(GREEN + "// FIXED\n", "fix: the typecheck")]
    seen = _recording(leerie, monkeypatch)
    _resumable(leerie, monkeypatch, w.st.run_dir)
    w.run()

    sc_dir = w.st.run_dir / "selfcheck" / LABEL
    first, again = seen
    assert (first["sid"], again["sid"]) == (LABEL, f"{LABEL}-checks1")
    assert again["resume"] == f"S-{LABEL}"
    assert first["wrapper"] and again["wrapper"]
    assert again["bin"] == first["bin"] == str(sc_dir / "bin")
    assert again["session"] == first["session"]
    assert (again["session"]["notes_id"], again["session"]["db_key"]) == (
        "s1", LABEL)
    g = w.st.data["delivery_redrive"]["rounds"][0]["groups"][0]
    (asked,) = g["merge_check_reasks"]
    assert "typecheck" in asked["broke"]
    assert not g.get("rolled_back")
    assert "parseInt(mapped[1] ??" in _git(w.staging, "show", "HEAD:src/a.ts")
    assert not sc_dir.exists()
