"""A re-drive group rolled back for making a met item unmet hands the next
round what found it unmet, not only the item's text (DESIGN §8 *A repair
that regresses met work is rolled back*, issue #841).

On 0.113.147 the ratchet's judge cited the exact constructs that broke two
met items, the round was rolled back, and the next round got only "Keep it
met: <item>" — it rebuilt the same constructs and the run ended
`unconverged`. The judge's unmet parts were dropped twice: the ratchet
record kept only met items' evidence, and the note carried the item alone.
"""
from __future__ import annotations

from tests.stub_helpers import _checklist_verdicts
from tests.test_delivery_redrive import World

ITEM = "a keeps its guard"
BROKEN = "export const a = 1; // FIXED no guard"
REQUIREMENT = "the guard on a stays; no fallback replaces it"
INVENTED = "export const a = fallback(a) ?? DEFAULT_A;"


def test_the_next_round_is_told_what_the_judge_found_unmet(
        leerie, tmp_path, monkeypatch):
    """Real path: real git, the real ratchet, a real checkout of the
    group's commit for the judge; only the workers are stubbed. The judge's
    unmet part cites the rolled-back commit's line (verified, kept) and an
    invented quote (no such text on that commit, dropped)."""
    items = [{"item": ITEM, "span": "S1", "verifiability": "tree"}]
    w = World(leerie, tmp_path, items=items)
    w.st.data["delivery_gate"]["items"] = [
        {"item_index": 0, "item": ITEM, "verdict": "met",
         "by": [], "judge": {"met_evidence": "src/a.ts guards"}}]
    w.st.save()
    w.install(monkeypatch)
    implementer = leerie.claude_p
    drives = {"n": 0}

    async def workers(**kw):
        if kw["schema_key"] == "implementer":
            drives["n"] += 1
            return await implementer(**kw)
        if kw["schema_key"] == "verifiability_classifier":
            return {"items": [{"item_index": 0, "verifiability": "in_tree",
                               "reason": "r"}]}
        if drives["n"] > 1:
            return {"verdicts": [{"item_index": 0, "met": True, "parts": [],
                                  "evidence": "e", "evidence_files": []}]}
        return _checklist_verdicts(
            kw["user_prompt"], lambda i: (False, [
                {"path": "src/a.ts", "line_start": 1, "line_end": 1,
                 "quote": BROKEN},
                {"path": "src/a.ts", "line_start": 1, "line_end": 1,
                 "quote": INVENTED}]),
            requirement=REQUIREMENT, evidence="the guard is gone",
            evidence_files=["src/a.ts"])
    monkeypatch.setattr(leerie, "claude_p", workers)
    w.edits = [lambda w: w.write(BROKEN + "\n"),
               lambda w: w.write("export const a = 1; // FIXED\n")]
    w.run()
    g1 = w.st.data["delivery_redrive"]["rounds"][0]["groups"][0]
    assert g1["ratchet_regressed"] == [0] and g1["rolled_back"] is True
    # The ratchet record keeps the confirmed item's reading, deduped across
    # its three unmet votes, the invented citation dropped.
    assert g1["ratchet"]["judge"]["unmet"] == {"0": {
        "parts": [{"requirement": REQUIREMENT, "kind": "static",
                   "cites": [{"path": "src/a.ts", "line_start": 1,
                              "line_end": 1, "quote": BROKEN}]}],
        "evidence": "the guard is gone"}}
    # The next round's prompt carries it: what to keep and what not to
    # rebuild, at its line.
    assert len(w.calls) == 2
    note = w.calls[1]["prompt"]
    assert '"test": "required item 0"' in note
    assert "Keep it met: " + ITEM in note
    assert "do not rebuild it" in note
    assert "- " + REQUIREMENT in note
    assert "src/a.ts:1-1: " + BROKEN in note
    assert INVENTED not in note


def _detail(leerie, rat: dict) -> str:
    return leerie._redrive_regression_note(2, ITEM, rat)["detail"]


HEAD = ("an earlier re-drive attempt made this required item, verified met "
        "before it, unmet again and was reverted. Keep it met: " + ITEM)


def test_judge_parts_render_bounded_with_their_cites(leerie):
    parts = [{"requirement": f"r{k}", "kind": "static",
              "cites": [{"path": "p.py", "line_start": k, "line_end": k + 1,
                         "quote": "q" * 400}]} for k in range(7)]
    note = leerie._redrive_regression_note(
        2, ITEM, {"judge": {"unmet": {"2": {"parts": parts,
                                            "evidence": "ignored"}}}})
    assert note["kind"] == "control_regression"
    assert note["key"] == "met-item-2" and note["test"] == "required item 2"
    lines = note["detail"].split("\n")
    assert lines[0] == HEAD
    assert lines[1] == ("What the ratchet's judge found unmet on that "
                        "attempt's commit — do not rebuild it:")
    # At most _REDRIVE_REGRESSION_PARTS_MAX parts, each quote cut at 300.
    assert lines[2:] == [x for k in range(5) for x in (
        f"- r{k}", f"  p.py:{k}-{k + 1}: " + "q" * 300)]
    assert "ignored" not in note["detail"]


def test_judge_with_no_parts_hands_on_its_evidence(leerie):
    assert _detail(leerie, {"judge": {"unmet": {"2": {
        "parts": [], "evidence": "the handler's no-connection path "
                                 "never completes"}}}}) == (
        HEAD + "\nIts evidence: the handler's no-connection path never "
               "completes")


def test_untouched_paths_route_names_the_changed_files(leerie):
    rat = {"untouched": [
        {"item_index": 1, "met": False, "files": ["other.py"]},
        {"item_index": 2, "met": False,
         "files": ["vendor/x.c", "vendor/y.c"]}]}
    assert _detail(leerie, rat) == (
        HEAD + "\nIts commit changed files under the paths this item keeps "
               "unchanged: vendor/x.c, vendor/y.c")


def test_passing_command_route_names_command_and_exit_code(leerie):
    # The command that failed is the last the item ran: the ones before it
    # passed, and none after it ran.
    rat = {"commands": [
        {"item_index": 2, "met": False,
         "runs": [{"command": "make lint", "rc": 0},
                  {"command": "make check", "rc": 3}]},
        {"item_index": 0, "met": False,
         "runs": [{"command": "make other", "rc": 9}]}]}
    assert _detail(leerie, rat) == (
        HEAD + "\nOn that attempt's commit `make check` exited 3.")


def test_a_route_that_found_nothing_for_the_item_adds_nothing(leerie):
    rat = {"judge": {"unmet": {"0": {"parts": [], "evidence": "x"}}},
           "untouched": [{"item_index": 2, "met": True, "files": []}],
           "commands": [{"item_index": 2, "met": True,
                         "runs": [{"command": "make check", "rc": 0}]}]}
    assert _detail(leerie, rat) == HEAD
