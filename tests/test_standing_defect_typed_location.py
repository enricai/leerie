"""A solution defect's location is typed, never read out of its words (DESIGN
§9 *A defect's location is typed, never read out of its words*; #770).

#770: a standing defect whose `where` named a symbol after its file
(`src/x/runner.ts leadOf`) was located by splitting `where` on `:`, so its
"file" was `src/x/runner.ts leadOf`, absent on every tree. The file-changed
exit compared two absent files as equal, and the defect stood through ten
re-drive rounds of edits to that very file. The conformer now reports the
file as its own field, `file`, and every mechanical check reads it.

Real path, in `_run_phases` order: `_run_pr_review` (no findings), the final
conformance pass (`_run_final_conformance`, which records the defect it
leaves), a later commit, `_redecide_final_defects` on the tree that ships.
Real git, State and run repository; only `claude_p` is stubbed.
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
LEAD = "export function leadOf(s: string) { return s[0]; } // LEAD_V1\n"


def _defect(where: str, **loc) -> dict:
    return {"kind": "unhandled_input", "where": where,
            "concrete_case": "leadOf('') reads past the end",
            "why_ships_a_defect": "an empty step crashes the run",
            "fixed": False, **loc}


class _Workers:
    """The pass reports `pass_defects` every round; the re-decision on the
    tree that ships is silent (it does not report the defect again)."""

    def __init__(self, leerie, monkeypatch, pass_defects: list[dict]):
        self.calls: list[dict] = []

        async def fake(**kw):
            sk, sid = kw.get("schema_key"), kw.get("sid") or ""
            self.calls.append({"schema_key": sk, "sid": sid,
                               "prompt": kw.get("user_prompt", "")})
            if sk == "pr_reviewer":
                return {"findings": []}
            if sk == "conformer" and sid == "final-conformer-shipped":
                return _clean_result()
            if sk == "conformer":
                return _clean_result(solution_defects=[
                    dict(d) for d in pass_defects])
            raise AssertionError(f"unexpected worker {sk} {sid}")
        monkeypatch.setattr(leerie, "claude_p", fake)


def _run(leerie, tmp_path, monkeypatch, pass_defects: list[dict],
         later: tuple[str, str]):
    """The pass leaves `pass_defects` on a tree where RUNNER holds LEAD; a
    later step commits `later` (path, text); the re-decision runs."""
    w = World(leerie, tmp_path, n_sets=0)
    w.st.data["task"] = "make leadOf handle an empty step"
    w.st.data["answers"] = {"source_of_truth": "codebase"}
    w.st.save()
    w.install(monkeypatch)
    wk = _Workers(leerie, monkeypatch, pass_defects)
    models = {t: "sonnet" for t in leerie.WORKER_TYPES}
    efforts = {t: None for t in leerie.WORKER_TYPES}
    _commit(w, RUNNER, LEAD, "s2: leadOf")
    assert asyncio.run(leerie._run_pr_review(
        w.dir, w.st, w.caps, models, efforts))["n_verified"] == 0
    _restamp(w)
    asyncio.run(leerie._run_final_conformance(w.dir, w.st, w.caps, models,
                                              efforts,
                                              unmet_required_items=[]))
    fin = w.st.data["conformance"]["_final"]
    _commit(w, later[0], later[1], "later step")
    _restamp(w)
    asyncio.run(leerie._redecide_final_defects(w.dir, w.st, w.caps, models,
                                               efforts))
    w.calls = wk.calls
    return w, fin, w.st.data["conformance"]["_shipped"]


FIXED = "export function leadOf(s: string) { return s[0] ?? ''; }\n"


def test_770_replay_a_symbol_location_leaves_once_its_file_changed(
        leerie, tmp_path, monkeypatch, capsys):
    """The issue's shape: `where` is `<file> <symbol>`. The pass records the
    typed `file`; a later step changes that file; the re-decision, shown the
    defect, does not report it again: it leaves, on the file's change."""
    d = _defect(f"{RUNNER} leadOf", file=RUNNER)
    w, fin, shipped = _run(leerie, tmp_path, monkeypatch, [d],
                           (RUNNER, FIXED))
    assert shipped["residual_defects"] == []
    # No line, so no quote: the log names its file, with its words labelled
    # as where it was found, never as a location (#1481).
    assert (f"defect-0 [unhandled_input] {RUNNER} (where it was found: "
            f"{RUNNER} leadOf) left — not "
            f"reported again, and {RUNNER} is not the file the pass found "
            "it in") in capsys.readouterr().out
    assert fin["residual_defects"] == [{
        "kind": "unhandled_input", "where": f"{RUNNER} leadOf",
        "concrete_case": "leadOf('') reads past the end",
        "why_ships_a_defect": "an empty step crashes the run",
        "file": RUNNER}]


def test_a_symbol_location_whose_file_is_unchanged_stays(
        leerie, tmp_path, monkeypatch):
    """The same defect, its file untouched by the later step: silence alone
    never removes it (DESIGN §9)."""
    d = _defect(f"{RUNNER} leadOf / parseStep", file=RUNNER)
    _, _, shipped = _run(leerie, tmp_path, monkeypatch, [d],
                         ("src/c.ts", "export const c = 1;\n"))
    assert [(r["where"], r["file"]) for r in shipped["residual_defects"]] \
        == [(f"{RUNNER} leadOf / parseStep", RUNNER)]


def test_the_typed_file_decides_not_the_words(leerie, tmp_path, monkeypatch):
    """`where` and `file` disagree: `where` names a file the later step does
    not touch, `file` the one it changes. Only a check that reads `file`
    sees the change."""
    d = _defect("src/a.ts:3", file=RUNNER, line=1)
    _, fin, shipped = _run(leerie, tmp_path, monkeypatch, [d],
                           (RUNNER, FIXED))
    assert shipped["residual_defects"] == []
    assert [(r["file"], r.get("line")) for r in fin["residual_defects"]] \
        == [(RUNNER, 1)]


def test_the_note_shows_the_round_the_typed_location(
        leerie, tmp_path, monkeypatch):
    """The re-decision's round is shown each standing defect with its typed
    location, and a defect it leaves stays with that location intact."""
    d = _defect(f"{RUNNER} leadOf", file=RUNNER, line=1)
    w, _, shipped = _run(leerie, tmp_path, monkeypatch, [d],
                         ("src/c.ts", "export const c = 1;\n"))
    [call] = [c for c in w.calls if c["sid"] == "final-conformer-shipped"]
    rows = _section(call["prompt"], "UNFIXED SOLUTION DEFECTS")
    assert [(r["defect_id"], r["where"], r["file"], r["line"])
            for r in rows] == [("defect-0", f"{RUNNER} leadOf", RUNNER, 1)]
    assert [(r["file"], r["line"]) for r in shipped["residual_defects"]] \
        == [(RUNNER, 1)]


def test_routing_reads_the_typed_file(leerie):
    files = ["src/a.ts", RUNNER]
    assert leerie._solution_defect_file(
        _defect(f"{RUNNER} leadOf", file=RUNNER), files) == RUNNER
    assert leerie._solution_defect_file(
        _defect(f"./{RUNNER}:4", file=f"./{RUNNER}"), files) == RUNNER
    # The words name a file of the run; the typed field names none of them.
    assert leerie._solution_defect_file(
        _defect("src/a.ts:3", file="src/z.ts"), files) is None


def test_a_defect_built_from_a_review_finding_carries_its_location(leerie,
                                                                   tmp_path):
    """A set-aside a review finding is about becomes a defect with that
    finding's `path` and lines as its typed location."""
    st = leerie.State(tmp_path / "state", "run-r", repo_root=tmp_path)
    st.data["required_items"] = ["leadOf handles an empty step"]
    st.data["pr_review"] = {"findings": [{
        "item_id": "0", "item_id_norm": "0", "item_known": True,
        "kind": "bug", "path": f"./{RUNNER}", "line_start": 7,
        "line_end": 9, "quote": "return s[0];", "verified": True,
        "explanation": "an empty step reads past the end"}]}
    # The finding's quote is in its file on the tree the round reads.
    shown = leerie._set_aside_findings(
        st, [], None,
        lambda p: "  return s[0];\n" if p == RUNNER else None)
    f = shown["pr-0"]
    assert (f["file"], f["line"], f["line_end"]) == (RUNNER, 7, 9)
    row = leerie._unsettled_set_aside_defect(
        f, {"finding_id": "pr-0", "reason_kind": "larger_change"})
    assert (row["file"], row["line"], row["line_end"]) == (RUNNER, 7, 9)
    assert leerie._defect_location(leerie._residual_defect_row(row)) \
        == (RUNNER, 7, 9)


def test_the_conformer_must_name_the_file(leerie, tmp_path):
    """The schema requires `file`, and a result without one, or with a line
    that is not a line number, is rejected."""
    items = leerie.SCHEMAS["conformer"]["properties"]["solution_defects"][
        "items"]
    assert "file" in items["required"]
    assert items["properties"]["file"] == {"type": "string", "minLength": 1}
    ok = _clean_result(solution_defects=[_defect("src/b.ts leadOf",
                                                 file=RUNNER)])
    assert leerie._validate_conformance_result(ok, str(tmp_path),
                                               deleted=frozenset()) is None
    bad = _clean_result(solution_defects=[_defect("src/b.ts leadOf",
                                                  file=" ")])
    assert leerie._validate_conformance_result(bad, str(tmp_path),
                                               deleted=frozenset()) \
        == "solution_defects[0] has empty 'file'"
    zero = _clean_result(solution_defects=[_defect("src/b.ts leadOf",
                                                   file=RUNNER, line=0)])
    assert leerie._validate_conformance_result(zero, str(tmp_path),
                                               deleted=frozenset()) \
        == "solution_defects[0] has 'line' that is not a line number"
    assert items["properties"]["line"] == {"type": "integer"}
