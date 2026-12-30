"""A carried defect is reported where its code is on the tree the report is
of (DESIGN §9 *A carried defect is reported where its code is on the tree
the report is of*; #1481).

#1481: the outcome reason and the final conformance cited a solution defect
at `src/scripts/recon-generate.ts:32945-32950`, the lines of the commit it
was first found on. On the commit that shipped those lines held unrelated
code: the flagged code had moved about 115 lines. A carried defect kept its
first lines, and every report printed them.

The rule: a defect keeps `quote`, the code it was found at, and
`quote_rev`, the tree it read it on; every report asks git where those lines
are on the tree it reports (its diff of the file from `quote_rev`), names
them there, and says the code moved or is gone when git changed or deleted
them — never another place where the same text stands. A report keeps the
defect's `where` words, labelled as where it was found. Only the report
re-locates: the defect's stored lines, its identity and every decision
about it are unchanged, and no prompt shows `quote` or `quote_rev`.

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
    _git,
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
# The later step deletes the flagged code, and another function now holds the
# identical line once — unrelated code a text search would point at.
DUPLICATED = ("export function leadOf(s: string) {\n"
              "  return s.length ? s[0] : '';\n}\n"
              "export function firstOf(s: string) {\n" + DEFECT_LINE + "\n}\n")
WHERE = f"{RUNNER} leadOf"


def _defect(**loc) -> dict:
    return {"kind": "unhandled_input", "where": WHERE,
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
    assert f"{RUNNER}:2" not in reason
    # Its lines on the tree that ships, and its own words, kept.
    assert (f"[unhandled_input] {RUNNER}:117 (where it was found: {WHERE}): "
            "leadOf('')") in reason
    out = capsys.readouterr().out
    assert (f"defect-0 [unhandled_input] {RUNNER}:117 (where it was found: "
            f"{WHERE}) stays") in out
    assert leerie._decide_outcome(w.st, any_commits=True) != "done"
    # The pass's record keeps the code it was found at, and the tree it
    # read it on: its own.
    [found] = fin["residual_defects"]
    assert (found["line"], found["quote"], found["quote_rev"]) == (
        2, DEFECT_LINE, fin["tree_sha"])
    assert (f"handed to the delivery re-drive: [unhandled_input] "
            f"{RUNNER}:2 (where it was found: {WHERE}): ") in " ".join(
                fin["warnings"])
    # It stays on the tree that ships, its stored row and key unchanged.
    [row] = shipped["residual_defects"]
    assert (row["line"], row["quote"], row["quote_rev"], row["where"]) == (
        2, DEFECT_LINE, fin["tree_sha"], WHERE)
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
            "in it on this tree: moved or gone) (where it was found: "
            f"{WHERE}): leadOf('')") in reason
    assert f"{RUNNER}:2" not in reason
    assert leerie._decide_outcome(w.st, any_commits=True) != "done"


def test_deleted_code_is_never_relocated_onto_identical_code(
        leerie, tmp_path, monkeypatch):
    """The later step deletes the code the defect was found at, and another
    function holds the identical line once. Git deleted the lines, so the
    report says the code moved or is gone — never `src/b.ts:5`, the
    unrelated function's line a text search finds — and the defect still
    decides the outcome."""
    w, _, shipped = _run(leerie, tmp_path, monkeypatch, DUPLICATED,
                         DEFECT_LINE.strip())
    [row] = shipped["residual_defects"]
    assert row["line"] == 2
    reason = leerie._residual_defects_reason(w.st)
    assert f"{RUNNER}:5" not in reason
    assert (f"[unhandled_input] {RUNNER} (the code it was found at is not "
            "in it on this tree: moved or gone) (where it was found: "
            f"{WHERE}): leadOf('')") in reason
    assert leerie._decide_outcome(w.st, any_commits=True) != "done"


def test_an_unreadable_tree_names_the_file_never_moved_or_gone(
        leerie, tmp_path, monkeypatch):
    """A tree the run's repository cannot read (a commit rebased away) says
    nothing of where the code is: the defect is named by its file and
    words, never as moved or gone, never by lines."""
    w, _, shipped = _run(leerie, tmp_path, monkeypatch, MOVED,
                         DEFECT_LINE.strip())
    [row] = shipped["residual_defects"]
    gone = "0" * 40
    assert leerie._defect_at(w.st, row, gone) == (
        f"{RUNNER} (where it was found: {WHERE})")
    assert leerie._defect_at(w.st, {**row, "quote_rev": gone},
                             leerie._shipping_commit(w.st)) == (
        f"{RUNNER} (where it was found: {WHERE})")


def test_the_outcome_names_a_conflicts_defect_on_the_tree_that_ships(
        leerie, tmp_path, monkeypatch):
    """A re-drive round's own-defect conflict is declared on the round's
    commit; the outcome — and so the PR's `## Unconverged` — names its
    defect where its code is on the tree that ships, from the conflict's
    rows, not the sentence written on that round's commit."""
    w, _, shipped = _run(leerie, tmp_path, monkeypatch, MOVED,
                         DEFECT_LINE.strip())
    [row] = shipped["residual_defects"]
    key = leerie._solution_defect_key(row)
    rec: dict = {"conflicts": [], "contested_probes": []}
    ge = {"group": 0, "probes_after": {"1": "pass"},
          "own_defect_reasks": [{"post_sha": "c1", "defects": [key]}],
          "defect_answers": {key: {"answer": "fixed"}}}
    vrec = {"round": 1, "group": 0, "pre_sha": "p1", "live": [
        {"kind": "unmet_item", "key": "item-1", "item_index": 1,
         "probe": {"file": "src/b.test.ts", "dir": str(tmp_path)}}]}
    # Declared on the round's commit, where the code was still at line 2.
    leerie._own_defect_settle(rec, ge, vrec, [row], {key: f"{RUNNER}:2"})
    [conflict] = rec["conflicts"]
    assert f"{RUNNER}:2 " in conflict["reason"]
    w.st.data["delivery_redrive"] = rec
    w.st.save()
    leerie._decide_outcome(w.st, any_commits=True)
    [said] = [r for r in w.st.data["outcome_reasons"]
              if r.startswith("the delivery re-drive declared a conflict")]
    assert (f"[unhandled_input] {RUNNER}:117 (where it was found: {WHERE}) "
            "after") in said
    assert f"{RUNNER}:2 " not in said
    # The contest it records names the defect by its code too.
    [contest] = rec["contested_probes"]
    ship = leerie._shipping_commit(w.st)
    assert (f"defect(s) [unhandled_input] {RUNNER}:117 (where it was found: "
            f"{WHERE}) that") in leerie._redrive_contest_text(
                contest, lambda d: leerie._defect_at(w.st, d, ship))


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
    row = leerie._residual_defect_row(leerie._defect_quote_rev(
        leerie._unsettled_set_aside_defect(
            shown["pr-0"],
            {"finding_id": "pr-0", "reason_kind": "larger_change"}), "c0"))
    assert (row["quote"], row["quote_rev"]) == ("return s[0];", "c0")
    bare = {k: v for k, v in row.items() if k not in ("quote", "quote_rev")}
    assert leerie._solution_defect_key(row) == leerie._solution_defect_key(
        bare)
    assert leerie._defect_identity(row) == leerie._defect_identity(bare)
    assert (leerie._standing_defect_finding(0, row)
            == leerie._standing_defect_finding(0, bare))
    assert leerie._defect_prompt_row(row) == leerie._residual_defect_row(bare)
    assert '"quote' not in leerie._restatement_prompt([row], {})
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
    assert (f"[unhandled_input] {RUNNER} (where it was found: {WHERE}) "
            "after") in unread
    assert f"{RUNNER}:2" not in named + unread


def test_no_tree_read_names_the_file_never_moved_or_gone(leerie, tmp_path):
    """With no commit to read (`_shipping_commit` unreadable), nothing says
    the code left: the defect is named by its file, without lines."""
    st = leerie.State(tmp_path / "state", "run-r", repo_root=tmp_path)
    assert leerie._defect_at(st, _defect(quote=DEFECT_LINE,
                                         quote_rev="c0"), "") == (
        f"{RUNNER} (where it was found: {WHERE})")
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
    # The tree a member's quote was read on goes with it.
    got = leerie._fill_group_anchors(lead, [{**m, "quote_rev": "c0"}])
    assert (got["quote"], got["quote_rev"]) == ("return s[0];", "c0")
    own = leerie._fill_group_anchors(_defect(), [m])
    assert (own["file"], own["line"], "quote" in own) == (RUNNER, 2, False)


def test_git_carries_the_lines_with_their_context_or_says_none(
        leerie, tmp_path, monkeypatch):
    """`_lines_through` on real git: lines git carries unchanged with the
    line on each side of them are named where they now are; a change to
    them or next to them, lines added inside them, or the file gone, is
    None — the code is not there as it was found."""
    w, _, _ = _run(leerie, tmp_path, monkeypatch, MOVED, DEFECT_LINE.strip())

    def at(text: str) -> str:
        _commit(w, RUNNER, text, "variant")
        return _git(w.staging, "rev-parse", "HEAD")

    base = at(BEFORE + "export function other() {\n  return 1;\n}\n")
    after = BEFORE + "export function other() {\n  return 1;\n}\n"
    cases = {
        # Lines added far above: carried, 115 lower.
        "above": (FILLER + after, (117, 117)),
        # An unrelated function deleted below its context: carried as is.
        "far below": (BEFORE, (2, 2)),
        # Its own line rewritten: gone.
        "rewritten": (REWRITTEN, None),
        # Deleted, with the identical line in other code: not relocated.
        "duplicated": (DUPLICATED, None),
        # A line added right after it: its context changed.
        "next to it": (BEFORE.replace(DEFECT_LINE, DEFECT_LINE + "\n  // x"),
                       None),
    }
    for name, (text, want) in cases.items():
        rev = at(text)
        assert leerie._lines_through(w.st, base, rev, RUNNER, 2, 2) == want, \
            name
    _git(w.staging, "rm", "-q", RUNNER)
    _git(w.staging, "-c", "user.email=t@t", "-c", "user.name=t", "commit",
         "-qm", "gone")
    gone = _git(w.staging, "rev-parse", "HEAD")
    assert leerie._lines_through(w.st, base, gone, RUNNER, 2, 2) is None
    assert leerie._lines_through(w.st, "0" * 40, gone, RUNNER, 2,
                                 2) == "unread"


def test_a_set_aside_refused_on_the_shipped_record_keeps_its_tree(
        leerie, tmp_path):
    """An operator's `yes` to a set-aside the shipping-tree re-decision left
    open puts the refused row on that record: it keeps its finding's quote
    and the record's commit as the tree that quote was read on."""
    st = leerie.State(tmp_path / "state", "run-r", repo_root=tmp_path)
    finding = {"finding_id": "pr-0", "kind": "bug", "item": 0,
               "where": f"{RUNNER}:2", "file": RUNNER, "line": 2,
               "quote": DEFECT_LINE, "text": "an empty step reads past it"}
    st.data["intent_questions"] = {"q-0": {
        "source": "set_aside", "question": "q",
        "context": {"finding": finding, "shipping_tree": True}}}
    st.data["answers"] = {"q-0": "yes"}
    rec = {"sha": "c9", "residual_defects": [], "open_set_asides": [
        {"qid": "q-0", "finding": finding, "row": None, "restated": [],
         "same_as": []}]}
    leerie._apply_shipped_set_aside_answers_to(st, rec)
    [row] = rec["residual_defects"]
    assert (row["kind"], row["quote"], row["quote_rev"]) == (
        "set_aside_refused", DEFECT_LINE, "c9")
