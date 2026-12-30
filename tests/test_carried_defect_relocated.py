"""A carried defect is reported where its code is on the tree the report is
of (DESIGN §9 *A carried defect is reported where its code is on the tree
the report is of*; #1481).

#1481: the outcome reason and the final conformance cited a solution defect
at `src/scripts/recon-generate.ts:32945-32950`, the lines of the commit it
was first found on. On the commit that shipped those lines held unrelated
code: the flagged code had moved about 115 lines. A carried defect kept its
first lines, and every report printed them.

The rule: a defect keeps `quote`, the code it was found at, and every report
of where it is finds that code on the tree it reports — at its typed lines,
else at its one place in its file — and says it moved or is gone when that
file does not hold it. Only the report re-locates: the defect's stored
lines, its identity and every decision about it are unchanged.

Real path, in `_run_phases` order: `_run_pr_review` (no findings), the final
conformance pass (`_run_final_conformance`, which records the defect it
leaves), a later commit, `_redecide_final_defects` on the tree that ships,
then `_residual_defects_reason` and `_decide_outcome`. Real git, State and
run repository; only `claude_p` is stubbed.
"""
from __future__ import annotations

import asyncio

from tests.test_defect_standing_from_shipped_tree import (
    _commit,
    _restamp,
    _section,
)
from tests.test_delivery_redrive import World
from tests.test_run_final_conformance import _clean_result

RUNNER = "src/b.ts"
DEFECT_LINE = "  return s[0]; // DEFECT_V1"
BEFORE = ("export function leadOf(s: string) {\n" + DEFECT_LINE + "\n}\n")
# The later step: 115 lines above the flagged code, which it leaves as is.
FILLER = "".join(f"export const pad{i} = {i};\n" for i in range(115))
MOVED = FILLER + BEFORE
# The later step rewrites the flagged code; the defect is still there.
REWRITTEN = ("export function leadOf(s: string) {\n"
             "  const first = s[0]; return first; // DEFECT_V2\n}\n")


def _defect(**loc) -> dict:
    return {"kind": "unhandled_input", "where": f"{RUNNER}:2",
            "concrete_case": "leadOf('') reads past the end",
            "why_ships_a_defect": "an empty step crashes the run",
            "fixed": False, "file": RUNNER, "line": 2, **loc}


class _Workers:
    """The pass reports the defect every round; the re-decision on the tree
    that ships answers it `holds`, quoting the code that still has it."""

    def __init__(self, leerie, monkeypatch, holds_quote: str):
        self.calls: list[dict] = []

        async def fake(**kw):
            sk, sid = kw.get("schema_key"), kw.get("sid") or ""
            self.calls.append({"schema_key": sk, "sid": sid,
                               "prompt": kw.get("user_prompt", "")})
            if sk == "pr_reviewer":
                return {"findings": []}
            if sk == "conformer" and sid == "final-conformer-shipped":
                return _clean_result(set_aside=[
                    {"finding_id": "defect-0",
                     "reason_kind": leerie.STANDING_DEFECT_HOLDS,
                     "quote": holds_quote}])
            if sk == "conformer":
                return _clean_result(solution_defects=[_defect()])
            raise AssertionError(f"unexpected worker {sk} {sid}")
        monkeypatch.setattr(leerie, "claude_p", fake)


def _run(leerie, tmp_path, monkeypatch, later: str, holds_quote: str):
    """The pass leaves the defect at RUNNER:2 on a tree where RUNNER holds
    BEFORE; a later step writes `later` to RUNNER; the re-decision runs."""
    w = World(leerie, tmp_path, n_sets=0)
    w.st.data["task"] = "make leadOf handle an empty step"
    w.st.data["answers"] = {"source_of_truth": "codebase"}
    w.st.save()
    w.install(monkeypatch)
    wk = _Workers(leerie, monkeypatch, holds_quote)
    models = {t: "sonnet" for t in leerie.WORKER_TYPES}
    efforts = {t: None for t in leerie.WORKER_TYPES}
    _commit(w, RUNNER, BEFORE, "s2: leadOf")
    assert asyncio.run(leerie._run_pr_review(
        w.dir, w.st, w.caps, models, efforts))["n_verified"] == 0
    _restamp(w)
    asyncio.run(leerie._run_final_conformance(w.dir, w.st, w.caps, models,
                                              efforts,
                                              unmet_required_items=[]))
    fin = w.st.data["conformance"]["_final"]
    _commit(w, RUNNER, later, "later step")
    _restamp(w)
    asyncio.run(leerie._redecide_final_defects(w.dir, w.st, w.caps, models,
                                               efforts))
    w.calls = wk.calls
    return w, fin, w.st.data["conformance"]["_shipped"]


def test_1481_replay_a_moved_defect_is_reported_at_its_lines_on_the_tree_that_ships(
        leerie, tmp_path, monkeypatch, capsys):
    """The issue's shape: the code the defect was found at moves 115 lines
    between the tree it was found on and the tree that ships, and the
    re-decision keeps the defect. The outcome names its new lines."""
    w, fin, shipped = _run(leerie, tmp_path, monkeypatch, MOVED,
                           DEFECT_LINE.strip())
    # The outcome names the lines its code is at on the tree that ships,
    # not the lines of the tree it was found on (line 2 is now `pad1`).
    reason = leerie._residual_defects_reason(w.st)
    assert f"{RUNNER}:2:" not in reason
    assert f"[unhandled_input] {RUNNER}:117: leadOf('')" in reason
    out = capsys.readouterr().out
    assert f"defect-0 [unhandled_input] {RUNNER}:117 stays" in out
    assert leerie._decide_outcome(w.st, any_commits=True) != "done"
    # The pass's record keeps the code it was found at, on its own tree.
    [found] = fin["residual_defects"]
    assert (found["line"], found["quote"]) == (2, DEFECT_LINE)
    assert (f"handed to the delivery re-drive: [unhandled_input] "
            f"{RUNNER}:2: ") in " ".join(fin["warnings"])
    # It stays on the tree that ships, its stored row and key unchanged.
    [row] = shipped["residual_defects"]
    assert (row["line"], row["quote"], row["where"]) == (
        2, DEFECT_LINE, f"{RUNNER}:2")
    assert (leerie._solution_defect_key(row)
            == leerie._solution_defect_key(found))


def test_a_defect_whose_code_is_gone_is_reported_moved_or_gone(
        leerie, tmp_path, monkeypatch):
    """The later step rewrites the code it was found at; the round still
    answers that the defect holds (in the rewritten code). The report names
    the file and says the code moved or is gone — never the old lines,
    which now hold other code — and the defect still decides the outcome."""
    w, _, shipped = _run(leerie, tmp_path, monkeypatch, REWRITTEN,
                         "const first = s[0]; return first; // DEFECT_V2")
    [row] = shipped["residual_defects"]
    assert row["line"] == 2
    reason = leerie._residual_defects_reason(w.st)
    assert (f"[unhandled_input] {RUNNER} (the code it was found at is not "
            "in it on this tree: moved or gone): leadOf('')") in reason
    assert f"{RUNNER}:2" not in reason
    assert leerie._decide_outcome(w.st, any_commits=True) != "done"


def test_the_round_is_shown_no_quote(leerie, tmp_path, monkeypatch):
    """The quote is the report's: the re-decision's note shows the standing
    defect as before, its typed location and words, no `quote`."""
    w, _, _ = _run(leerie, tmp_path, monkeypatch, MOVED, DEFECT_LINE.strip())
    [call] = [c for c in w.calls if c["sid"] == "final-conformer-shipped"]
    rows = _section(call["prompt"], "UNFIXED SOLUTION DEFECTS")
    assert [(r["defect_id"], r["file"], r["line"]) for r in rows] \
        == [("defect-0", RUNNER, 2)]
    assert all("quote" not in r for r in rows)


def test_quote_lines_at_its_lines_else_its_one_place(leerie):
    text = "a\nb\nTARGET\nc\nTARGET\n"
    # At its typed lines, wherever else it also is.
    assert leerie._defect_quote_lines(text, "TARGET", 5, 5) == (5, 5)
    # Not at them, and at several places: no line is named.
    assert leerie._defect_quote_lines(text, "TARGET", 1, 1) == "several"
    # Not at them, at one place: that place.
    assert leerie._defect_quote_lines("x\ny\nONLY\n", "ONLY", 1, 1) == (3, 3)
    # Absent: None.
    assert leerie._defect_quote_lines(text, "GONE", 3, 3) is None
    # A review's diff-marked quote is found by its code.
    assert leerie._defect_quote_lines("x\n  ONLY();\n", "+  ONLY();",
                                      None, None) == (2, 2)


def test_a_finding_row_keeps_its_quote_and_nothing_else_changes(
        leerie, tmp_path):
    """A row built from a shown finding keeps that finding's quote; the
    finding its set-aside question names, its key and the prompts' rows are
    what they were without it."""
    st = leerie.State(tmp_path / "state", "run-r", repo_root=tmp_path)
    st.data["required_items"] = ["leadOf handles an empty step"]
    st.data["pr_review"] = {"findings": [{
        "item_id": "0", "item_id_norm": "0", "item_known": True,
        "kind": "bug", "path": RUNNER, "line_start": 7, "line_end": 9,
        "quote": "return s[0];", "verified": True,
        "explanation": "an empty step reads past the end"}]}
    shown = leerie._set_aside_findings(
        st, [], None, lambda p: "  return s[0];\n" if p == RUNNER else None)
    row = leerie._residual_defect_row(leerie._unsettled_set_aside_defect(
        shown["pr-0"], {"finding_id": "pr-0", "reason_kind": "larger_change"}))
    assert row["quote"] == "return s[0];"
    bare = {k: v for k, v in row.items() if k != "quote"}
    assert leerie._solution_defect_key(row) == leerie._solution_defect_key(
        bare)
    assert leerie._defect_identity(row) == leerie._defect_identity(bare)
    assert (leerie._standing_defect_finding(0, row)
            == leerie._standing_defect_finding(0, bare))
    assert leerie._defect_prompt_row(row) == leerie._residual_defect_row(bare)
    assert '"quote"' not in leerie._restatement_prompt([row], {})
    assert '"quote"' not in leerie._format_final_defects_note([row])


def test_a_conflict_names_each_defect_on_the_rounds_commit(leerie):
    """The re-drive's conflict reason names a defect as the round's commit
    has it (`at`), and without lines when no tree was read for it."""
    d = _defect(quote=DEFECT_LINE)
    key = leerie._solution_defect_key(d)
    named = leerie._own_defect_conflict_reason(
        1, 0, [d], ["item-1"], {key: f"{RUNNER}:117"})
    assert f"[unhandled_input] {RUNNER}:117 after" in named
    unread = leerie._own_defect_conflict_reason(1, 0, [d], ["item-1"])
    assert f"[unhandled_input] {RUNNER} after" in unread
    assert f"{RUNNER}:2" not in named + unread


def test_no_tree_read_names_the_file_never_moved_or_gone(leerie, tmp_path):
    """With no commit to read (`_shipping_commit` unreadable), nothing says
    the code left: the defect is named by its file, without lines."""
    st = leerie.State(tmp_path / "state", "run-r", repo_root=tmp_path)
    assert leerie._defect_at(st, _defect(quote=DEFECT_LINE), "") == RUNNER
    assert leerie._defect_at(
        st, {"kind": "k", "where": "required item 0", "file": ""},
        "") == "required item 0"


def test_a_group_row_takes_a_members_quote_with_its_lines(leerie):
    """A group's one row with no file takes a member's file and lines, and
    the code that member was found at with them, so a report finds it by
    that code, never by the text another tree has at those lines. A row with
    its own file keeps its own location and takes no quote."""
    findings = {"prs-0": {"finding_id": "prs-0", "kind": "bug", "item": 0,
                          "where": f"{RUNNER}:7-9", "file": RUNNER,
                          "line": 7, "line_end": 9, "quote": "return s[0];",
                          "text": "an empty step reads past the end"}}
    [m] = leerie._group_members(["prs-0"], {}, findings)
    assert (m["file"], m["line"], m["line_end"], m["quote"]) == (
        RUNNER, 7, 9, "return s[0];")
    lead = {"kind": "set_aside_refused", "where": "required item 0",
            "file": "", "item": 0, "quote": "",
            "concrete_case": "item 0 unmet", "why_ships_a_defect": "w"}
    got = leerie._fill_group_anchors(lead, [m])
    assert (got["file"], got["line"], got["line_end"], got["quote"]) == (
        RUNNER, 7, 9, "return s[0];")
    own = leerie._fill_group_anchors(_defect(), [m])
    assert (own["file"], own["line"], "quote" in own) == (RUNNER, 2, False)
