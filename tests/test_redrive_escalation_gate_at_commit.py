"""An escalated re-drive round's gate is read at its commit, before anything
of it is measured, and given back to its worker once (DESIGN §8 *A breach
the group's own commit made is decided, and given back, at once*; issue
#1092).

The gate's three parts — a weakened test, the schema scan, the AST script —
read only the round's diff. It ran last, after the round's merge checks, its
held-out sets, probes, the met items' read and its test runs: about 30
minutes in the reported run before its five seconds voided the round. Here
the real `_run_delivery_redrive` runs over real git; only `claude_p` (each
worker leaving a resumable transcript), the held-out evaluator and the
gate's own reading of a diff are stubbed.
"""
from __future__ import annotations

from tests.conftest import run_git_cwd_first_stdout as _git
from tests.test_delivery_redrive import World
from tests.test_redrive_commit_decided_breach import _driven, _spy_sets
from tests.test_round_worker_fixes_its_merge_checks import _resumable

HIDDEN = "export const a = 1; // FIXED DEFAULTED\n"
CLEAN = "export const a = 1; // FIXED\n"
WEAKENED = {"file": "src/a.test.ts", "why": ["fewer_expect 3->1"]}
SCHEMA = {"rule": "C1_default_read", "file": "src/a.ts", "field": "name",
          "line": "const n = row.name ?? '';"}


def _world(leerie, tmp_path, monkeypatch, *, ast_runs: bool = True
           ) -> tuple[World, list[tuple[str, str]]]:
    """A world whose only group is escalated (its member on its last round).
    The gate voids a commit whose `src/a.ts` says DEFAULTED; every read is
    logged, with every set measurement, in one ordered list."""
    w = World(leerie, tmp_path)
    w.install(monkeypatch)
    w.st.data["redrive_rounds"] = {"s1": 1}
    w.start = _git(w.staging, "rev-parse", "HEAD")
    monkeypatch.setattr(leerie, "_redrive_ast_available",
                        lambda *a, **k: True)
    events: list[tuple[str, str]] = []

    def gate(staging, base, head, **_kw):
        assert base == w.start
        events.append(("gate", head))
        bad = "DEFAULTED" in _git(staging, "show", f"{head}:src/a.ts")
        if not ast_runs:
            return {"void": True, "weakened": [], "schema": [], "ast": None}
        return {"void": bad, "weakened": [WEAKENED] if bad else [],
                "schema": [SCHEMA] if bad else [], "ast": []}
    monkeypatch.setattr(leerie, "_redrive_escalation_gate", gate)
    sets = _spy_sets(leerie, monkeypatch)

    inner = leerie._merge_check_gate

    async def merge_checks(st, caps, staging, pre_sha, **kw):
        events.append(("merge_checks", _git(staging, "rev-parse", "HEAD")))
        return await inner(st, caps, staging, pre_sha, **kw)
    monkeypatch.setattr(leerie, "_merge_check_gate", merge_checks)
    w.sets_seen = sets
    return w, events


def test_a_gate_the_re_ask_cannot_clear_rolls_back_with_nothing_measured(
        leerie, tmp_path, monkeypatch):
    w, events = _world(leerie, tmp_path, monkeypatch)
    w.edits = [lambda w: w.write(HIDDEN)]      # the re-ask changes nothing
    seen = _resumable(leerie, monkeypatch, w.st.run_dir)
    w.run()
    (g,) = _driven(w)
    voided = g["commit_breach_reasks"][0]["post_sha"]
    # The same worker, its session resumed, told what the gate found.
    assert [c["sid"] for c in seen] == ["delivery-redrive-r1-g0",
                                        "delivery-redrive-r1-g0-breach1"]
    assert seen[1]["resume"] == "S-delivery-redrive-r1-g0"
    note = seen[1]["prompt"]
    assert "  - `src/a.test.ts`: fewer_expect 3->1" in note
    assert ("  - `src/a.ts` (C1_default_read, `name`): "
            "const n = row.name ?? '';") in note
    assert f"as it was at the commit this round started from ({w.start[:12]})" \
        in note
    # Rolled back as the gate's void, at once.
    assert g["escalated"] and g["rolled_back"] is True
    assert g["gate"]["void"] is True and g["gate"]["schema"] == [SCHEMA]
    assert g["rollback_reason"].startswith("the escalation gate voided it: ")
    (rb,) = w.st.data["round_rollbacks"]
    assert rb["causes"] == ["test_gate_void"]
    # Nothing of the commit was measured: no set, no merge check; the gate
    # read the commit once.
    assert events == [("gate", voided)]
    assert [lbl for lbl, _sha in w.sets_seen if "r1g0" in lbl] == []
    assert _git(w.staging, "rev-parse", "HEAD") == w.start


def test_a_gate_the_re_ask_clears_keeps_the_round_measured_once(
        leerie, tmp_path, monkeypatch):
    w, events = _world(leerie, tmp_path, monkeypatch)
    w.edits = [lambda w: w.write(HIDDEN), lambda w: w.write(CLEAN)]
    seen = _resumable(leerie, monkeypatch, w.st.run_dir)
    w.run()
    (g,) = _driven(w)
    assert len(seen) == 2
    (asked,) = g["commit_breach_reasks"]
    head = _git(w.staging, "rev-parse", "HEAD")
    assert not g.get("rolled_back"), g.get("rollback_reason")
    assert head == g["post_sha"] != asked["post_sha"]
    assert _git(w.staging, "show", "HEAD:src/a.ts") == CLEAN.rstrip("\n")
    # Each commit's gate read once, both before anything was measured; the
    # verdict took the drive's read of the commit it measured.
    assert [e for e in events if e[0] == "gate"] == [
        ("gate", asked["post_sha"]), ("gate", head)]
    assert events[:2] == [("gate", asked["post_sha"]), ("gate", head)]
    assert g["gate"] == {"void": False, "weakened": [], "schema": [],
                         "ast": []}
    # The voided commit was never measured; the kept one was.
    assert [lbl for lbl, sha in w.sets_seen if sha == asked["post_sha"]] == []
    assert ("redrive-r1g0", head) in w.sets_seen


def test_a_gate_that_could_not_run_asks_nothing_and_measures_nothing(
        leerie, tmp_path, monkeypatch):
    w, events = _world(leerie, tmp_path, monkeypatch, ast_runs=False)
    w.edits = [lambda w: w.write(CLEAN)]
    seen = _resumable(leerie, monkeypatch, w.st.run_dir)
    w.run()
    (g,) = _driven(w)
    # Nothing the worker could undo: no re-ask.
    assert [c["sid"] for c in seen] == ["delivery-redrive-r1-g0"]
    assert not g.get("commit_breach_reasks")
    assert g["rolled_back"] is True and g["gate"]["ast"] is None
    assert g["rollback_reason"] == (
        "the escalation gate voided it (its check could not run)")
    assert [e[0] for e in events] == ["gate"]
    assert [lbl for lbl, _sha in w.sets_seen if "r1g0" in lbl] == []
    assert _git(w.staging, "rev-parse", "HEAD") == w.start


def test_the_gate_part_names_every_finding_the_worker_can_undo(leerie):
    d1 = {"rule": "D1_guard_removed", "file": "src/b.ts", "fn": "load",
          "cond": "!row", "base": "if (!row) throw new NotFound();"}
    d3 = {"rule": "D3_guard_error_swallowed", "file": "src/c.ts",
          "cls": "NotFound", "fn": "get", "text": "catch (e) { return; }"}
    gate = {"void": True, "weakened": [WEAKENED], "schema": [SCHEMA],
            "ast": [d1, d3]}
    note = leerie._commit_breach_reask_note({"gate": gate},
                                            "0123456789abcdef")
    assert note == leerie.COMMIT_BREACH_REASK_NOTE.format(
        parts=leerie.ESCALATION_GATE_PART.format(
            base="0123456789ab", findings="\n".join([
                "  - `src/a.test.ts`: fewer_expect 3->1",
                "  - `src/a.ts` (C1_default_read, `name`): "
                "const n = row.name ?? '';",
                "  - `src/b.ts` (D1_guard_removed): "
                "if (!row) throw new NotFound();",
                "  - `src/c.ts` (D3_guard_error_swallowed): "
                "catch (e) { return; }"])))
    # An AST script that could not run is nothing to give back.
    assert leerie._commit_breach_parts(
        {"gate": {"void": True, "weakened": [], "schema": [], "ast": None}},
        "0123456789abcdef") == ""
