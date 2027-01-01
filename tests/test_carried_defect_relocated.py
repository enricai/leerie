"""A carried defect is reported where its code is on the tree the report is
of (DESIGN §9 *A carried defect is reported where its code is on the tree
the report is of*; #1481).

#1481: the outcome reason and the final conformance cited a solution defect
at `src/app/generator.ts:32945-32950`, the lines of the commit it
was first found on. On the commit that shipped those lines held unrelated
code: the flagged code had moved about 115 lines. A carried defect kept its
first lines, and every report printed them.

The rule: a report places a defect on the tree it reports by the one rule
every decision places it by (`_code_placed`, DESIGN §9 *A location is of one
tree; on another it is where its code is*; #1483): its lines carried from
`lines_of` through git's diff, narrowed to where its `quote` stands within
them — never another place where the same text stands. Placed, it is named
`file:a-b`; unplaced (its lines deleted, its file gone), its file and that
the code it was found at moved or is gone; with nothing to read, its file
alone. A report keeps the defect's `where` words, labelled as where it was
found, and no prompt shows `quote` or `lines_of`.

Real path, in `_run_phases` order: `_run_pr_review` (no findings), the final
conformance pass (`_run_final_conformance`, which records the defect it
leaves), a later commit, `_redecide_final_defects` on the tree that ships,
then `_residual_defects_reason` and `_decide_outcome`. Real git, State and
run repository; only `claude_p` is stubbed.
"""
from __future__ import annotations

import asyncio

from tests.test_defect_standing_from_shipped_tree import _commit, _restamp
from tests.test_delivery_redrive import World
from tests.test_run_final_conformance import _clean_result

RUNNER = "src/b.ts"
DEFECT_LINE = "  return s[0]; // DEFECT_V1"
BEFORE = ("export function leadOf(s: string) {\n" + DEFECT_LINE + "\n}\n")
# The later step: 115 lines above the flagged code, which it leaves as is.
FILLER = "".join(f"export const pad{i} = {i};\n" for i in range(115))
MOVED = FILLER + BEFORE
# The later step rewrites the flagged line in place; the defect is still
# there, on the line that replaced it.
REWRITTEN = ("export function leadOf(s: string) {\n"
             "  const first = s[0]; return first; // DEFECT_V2\n}\n")
# A tree whose flagged function is followed by code the later step keeps.
KEPT = "".join(f"export const keep{i} = {i};\n" for i in range(8))
# The later step deletes the flagged function, and a new function after the
# kept code holds the identical line once — unrelated code a text search
# would point at. Git keeps the longer kept run and deletes the function.
DELETED = KEPT + ("export function firstOf(s: string) {\n" + DEFECT_LINE
                  + "\n}\n")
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


def _run(leerie, tmp_path, monkeypatch, later: str, holds_quote: str,
         before: str = BEFORE):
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
    _commit(w, RUNNER, before, "s2: leadOf")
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
    assert f"{RUNNER}:2 " not in reason and f"{RUNNER}:2:" not in reason
    assert (f"[unhandled_input] {RUNNER}:117 (where it was found: {WHERE}): "
            "leadOf('')") in reason
    out = capsys.readouterr().out
    assert (f"defect-0 [unhandled_input] {RUNNER}:117 (where it was found: "
            f"{WHERE}) stays") in out
    assert leerie._decide_outcome(w.st, any_commits=True) != "done"
    # The pass's record keeps the code it was found at, and its own tree.
    [found] = fin["residual_defects"]
    assert (found["line"], found["quote"], found["lines_of"]) == (
        2, DEFECT_LINE, fin["tree_sha"])
    assert (f"handed to the delivery re-drive: [unhandled_input] "
            f"{RUNNER}:2 (where it was found: {WHERE}): ") in " ".join(
                fin["warnings"])
    [row] = shipped["residual_defects"]
    assert (leerie._solution_defect_key(row)
            == leerie._solution_defect_key(found))


def test_a_defect_rewritten_in_place_is_reported_on_the_line_that_replaced_it(
        leerie, tmp_path, monkeypatch):
    """The later step rewrites the flagged line in place; the round answers
    that the defect holds, quoting the rewritten line. Git carries the line
    onto the one that replaced it: the report names that line — never
    "moved or gone", which would read as fixed code — and the defect still
    decides the outcome."""
    w, _, shipped = _run(leerie, tmp_path, monkeypatch, REWRITTEN,
                         "const first = s[0]; return first; // DEFECT_V2")
    assert len(shipped["residual_defects"]) == 1
    reason = leerie._residual_defects_reason(w.st)
    assert (f"[unhandled_input] {RUNNER}:2 (where it was found: {WHERE}): "
            "leadOf('')") in reason
    assert "moved or gone" not in reason
    assert leerie._decide_outcome(w.st, any_commits=True) != "done"


def test_deleted_code_is_never_relocated_onto_identical_code(
        leerie, tmp_path, monkeypatch):
    """The later step deletes the function the defect was found in, and
    another function holds the identical line once. Git deleted the lines,
    so the report says the code moved or is gone — never `src/b.ts:10`, the
    unrelated function's line a text search finds — and the defect still
    decides the outcome (the round answers it holds there)."""
    w, _, shipped = _run(leerie, tmp_path, monkeypatch, DELETED,
                         DEFECT_LINE.strip(), before=BEFORE + KEPT)
    assert len(shipped["residual_defects"]) == 1
    reason = leerie._residual_defects_reason(w.st)
    assert f"{RUNNER}:10" not in reason
    assert (f"[unhandled_input] {RUNNER} (the code it was found at is not "
            "in it on this tree: moved or gone) (where it was found: "
            f"{WHERE}): leadOf('')") in reason
    assert leerie._decide_outcome(w.st, any_commits=True) != "done"


def test_an_unreadable_tree_names_the_file_never_moved_or_gone(
        leerie, tmp_path, monkeypatch):
    """A tree the run's repository cannot read says nothing of where the
    code is: the defect is named by its file and words, never as moved or
    gone, never by lines."""
    w, _, shipped = _run(leerie, tmp_path, monkeypatch, MOVED,
                         DEFECT_LINE.strip())
    [row] = shipped["residual_defects"]
    gone = "0" * 40
    assert leerie._defect_at(w.st, row, gone) == (
        f"{RUNNER} (where it was found: {WHERE})")
    assert leerie._defect_at(w.st, {**row, "lines_of": gone},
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
    leerie._own_defect_settle(rec, ge, vrec, [row], {key: f"{RUNNER}:2"},
                              rewritten=(), located={})
    [conflict] = rec["conflicts"]
    assert f"{RUNNER}:2 " in conflict["reason"]
    assert conflict["handed"] == ["item-1"]
    w.st.data["delivery_redrive"] = rec
    w.st.save()
    leerie._decide_outcome(w.st, any_commits=True)
    [said] = [r for r in w.st.data["outcome_reasons"]
              if r.startswith("the delivery re-drive declared a conflict")]
    assert (f"[unhandled_input] {RUNNER}:117 (where it was found: {WHERE}) "
            "after") in said
    assert f"{RUNNER}:2 " not in said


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
    # A conflict recorded before it kept its rows says what it said.
    assert leerie._redrive_conflict_text(None, {"reason": "r"}, "x") == "r"


def test_no_tree_read_names_the_file_never_moved_or_gone(leerie, tmp_path):
    """With no commit to read, nothing says the code left: the defect is
    named by its file, without lines; one with no file by its words."""
    st = leerie.State(tmp_path / "state", "run-r", repo_root=tmp_path)
    assert leerie._defect_at(st, _defect(quote=DEFECT_LINE,
                                         lines_of="c0"), "") == (
        f"{RUNNER} (where it was found: {WHERE})")
    assert leerie._defect_at(
        st, {"kind": "k", "where": "required item 0", "file": ""},
        "") == "required item 0"
