"""What a re-drive round is told to change in a test the run added, it is
licensed to change, and nothing else (DESIGN §8 *No re-drive round changes a
test the run added*; #1550).

The audited run (leerie 0.113.460, a TypeScript run): a run-written case the
intent resolver had settled task-required rode four rounds as an open
control whose detail said "change this test case to what the item
requires". Each round's rewrite of it was a breach: `_redrive_located_ranges`
listed by hand the note shapes it licensed (a process item's `locations`, a
`run_test` decided `change_to_agree`), and a control note's `run_case` was not
one of them. The breach re-ask restored the file whole, and the run shipped
the case failing.

Real path: the real `_run_delivery_redrive` on a real git repository (the
process world of `tests/test_redrive_located_test_lines.py`), the open control
the real `_redrive_break_note` of a kept round seeded in
`delivery_redrive.pending_controls`, the group's real commit and the real
breach rule. Stubbed: `claude_p` and the item re-check. Synthetic text.

The guard: every note kind `_redrive_note` renders (read from its source) is
classified here, and for every note of it the builders produce, the lines the
rendered entry hands the round to change are exactly the lines the breach
check licenses.
"""
from __future__ import annotations

import ast
import inspect
import json
import os
from collections.abc import Callable

import pytest

from tests.test_delivery_redrive import World, _git
from tests.test_every_confirmed_finding_routed_or_typed import (
    NO_REGRESSIONS, _drives, _process_world, _recheck, _verdict)

ADDED = "src/c.added.test.ts"
TEST_TEXT = ("import { b } from './b';\n"
             "\n"
             "describe('b', () => {\n"
             "  it('is two', () => {\n"
             "    expect(b).toBe(2);\n"
             "  });\n"
             "\n"
             "  it('is still two', () => {\n"
             "    expect(b).toBe(2);\n"
             "  });\n"
             "});\n")
CID = f"{ADDED} :: b > is two"
# The case (lines 4-6) changed to agree with the item.
CASE_CHANGED = TEST_TEXT.replace("    expect(b).toBe(2);\n  });\n\n  it('is "
                                 "still",
                                 "    expect(b).toBeGreaterThan(1);\n  });\n\n"
                                 "  it('is still", 1)
# The case changed, and the file-level import (line 1, no case's) too.
CASE_AND_IMPORT = CASE_CHANGED.replace("import { b } from './b';",
                                       "import { b, c } from './b';", 1)
WORDS = f"{ADDED} (a test this run added)"
# The unmet item the group is driven for is located at the OTHER case's
# assertion (line 9): it routes the group to the file's writer, and licenses
# nothing of the case under control.
LOC9 = {"path": ADDED, "start_line": 9, "end_line": 9}
SETTLED = {"form": "run", "item_index": 0, "status": "exclusive",
           "probe_test_file": "src/b.probe.test.ts",
           "intent_qid": "intent-contradiction-x"}


def _control(leerie, decision: str | None) -> dict:
    """The open control a kept round leaves on CID: settled task-required
    (`settled`), licensed by the resolver (`yes`/`no`), or undecided."""
    keeps = (None if decision in (None, "settled") else
             {CID: {"case": CID, "file": ADDED, "form": "run", "rev": "r",
                    "base_cases": [], "defects": ["d"],
                    "intent_qid": "intent-run-case-x",
                    "intent_decision": decision}})
    settled = {CID: SETTLED} if decision == "settled" else {}
    return leerie._redrive_break_note(CID, settled, {CID: ADDED}, kept=True,
                                      keeps=keeps)


def _world(leerie, tmp_path, monkeypatch, decision: str | None) -> World:
    """s2's integrate merge adds the run's test file; item 0 is judged unmet
    at LOC9; CID's control is open."""
    w = _process_world(leerie, tmp_path, monkeypatch, unmet=[], rows=[],
                       item1_claim=False)
    _git(w.staging, "checkout", "-q", "-b", "sub-s2-test")
    (w.staging / ADDED).write_text(TEST_TEXT)
    _git(w.staging, "add", ADDED)
    _git(w.staging, "commit", "-qm", "s2 adds its test")
    _git(w.staging, "checkout", "-q", "leerie/runs/run-r")
    _git(w.staging, "merge", "-q", "--no-ff", "-m", "leerie: integrate s2",
         "sub-s2-test")
    head = _git(w.staging, "rev-parse", "HEAD")
    w.start = head
    w.st.data["delivery_gate"].update(
        final_sha=head,
        final_tree=_git(w.staging, "rev-parse", "HEAD^{tree}"),
        unmet_final=[{"item_index": 0, "item": NO_REGRESSIONS,
                      "evidence": "the other case's assertion is loose",
                      "by": ["judge"], "locations": [LOC9]}],
        items=[{"item_index": 0, "verdict": "unmet", "by": ["judge"]}])
    w.st.data.setdefault("delivery_redrive", {})["pending_controls"] = [
        _control(leerie, decision)]
    w.st.save()
    _recheck(monkeypatch, leerie, [{0: _verdict(None)}])
    return w


def _edit(text: str) -> Callable[[World], None]:
    def go(w: World) -> None:
        (w.staging / ADDED).write_text(text)
        _git(w.staging, "commit", "-qam", "change the case")
    return go


def _group(w: World) -> dict:
    return w.st.data["delivery_redrive"]["rounds"][0]["groups"][0]


def _entries(prompt: str) -> list[dict]:
    at = prompt.index("DELIVERY RE-DRIVE")
    work, _ = json.JSONDecoder().raw_decode(prompt,
                                            prompt.index("\n[", at) + 1)
    return work


@pytest.mark.parametrize("decision,want", [
    ("settled", "change_to_agree"), ("yes", "change_to_agree")])
def test_a_round_told_to_change_a_run_case_keeps_its_change(
        leerie, tmp_path, monkeypatch, decision, want):
    w = _world(leerie, tmp_path, monkeypatch, decision)
    w.edits = [_edit(CASE_CHANGED)]
    w.run()
    # Its change of the case's lines is no breach: no re-ask, the round is
    # kept and the change ships.
    g = _group(w)
    assert "commit_breach_reasks" not in g, g.get("commit_breach_reasks")
    assert g["added_test_breach"] == []
    assert g.get("test_closure_breach") in (None, [])
    assert not g.get("rolled_back"), g.get("rollback_reason")
    assert _git(w.staging, "show", f"HEAD:{ADDED}") == \
        CASE_CHANGED.rstrip("\n")
    # The round was shown the case's lines (4-6 at its start) with the
    # case's decision, and told those lines are the case to change.
    prompt = _drives(w)[0]["prompt"]
    [ctl] = [e for e in _entries(prompt)
             if e.get("kind") == "control_regression"]
    assert ctl["run_case"] == {"test_file": ADDED, "start_line": 4,
                               "end_line": 6, "case_decision": want}
    assert leerie._REDRIVE_LICENCE_CARVES["run_case"] in prompt
    # The kept control note is never changed.
    [kept] = w.st.data["delivery_redrive"]["pending_controls"]
    assert kept == _control(leerie, decision)


def test_a_kept_case_is_licensed_but_its_loosening_is_not_kept(
        leerie, tmp_path, monkeypatch):
    """A case decided `no` is handed its lines too, to change in form only;
    the same loosening (`toBe(2)` to `toBeGreaterThan(1)`) is within the
    licence's lines — no `added_test_breach` — but what the case asserts is
    held by the kept-case read (DESIGN §8 *A case the task keeps asserts,
    after a round, what it asserted before*; #1563), which this world,
    with no test runner, cannot prove: not kept, rolled back before any
    measurement, and the case ships as it was."""
    w = _world(leerie, tmp_path, monkeypatch, "no")
    w.edits = [_edit(CASE_CHANGED)]
    w.run()
    g = _group(w)
    prompt = _drives(w)[0]["prompt"]
    [ctl] = [e for e in _entries(prompt)
             if e.get("kind") == "control_regression"]
    assert ctl["run_case"] == {"test_file": ADDED, "start_line": 4,
                               "end_line": 6,
                               "case_decision": "keep_what_it_asserts"}
    assert leerie._REDRIVE_LICENCE_CARVES["run_case"] in prompt
    assert "added_test_breach" not in g
    assert g["kept_case_breach"]["void"] is True
    assert g["kept_case_breach"]["unmeasured"]["reason"] == \
        "no_scoped_tests_command"
    assert g["rolled_back"] is True
    assert _git(w.staging, "show", f"HEAD:{ADDED}") == TEST_TEXT.rstrip("\n")


def test_a_kept_case_s_form_change_is_read_once_and_kept(
        leerie, tmp_path, monkeypatch):
    """A form change of the `no` case, which the kept-case read finds keeps
    what it asserts: read once, on the group's commit, at the drive — its
    read is the verdict's `kept_case` step there, never measured again —
    and the round is kept with the change (DESIGN §8 *A case the task keeps
    asserts, after a round, what it asserted before*; #1563)."""
    w = _world(leerie, tmp_path, monkeypatch, "no")
    reads: list[tuple[dict, str]] = []

    async def read(st, caps, staging, pre_sha, head, kept, **kw):
        reads.append((dict(kept), head))
        return {"void": False, "changed": [], "lost": []}
    monkeypatch.setattr(leerie, "_redrive_kept_case_read", read)
    form = TEST_TEXT.replace("    expect(b).toBe(2);\n  });\n\n  it('is "
                             "still", "    expect(b).toBe(1 + 1);\n  });\n\n"
                             "  it('is still", 1)
    w.edits = [_edit(form)]
    w.run()
    g = _group(w)
    assert not g.get("rolled_back"), g.get("rollback_reason")
    assert "kept_case_breach" not in g
    assert g["added_test_breach"] == []
    assert reads == [({CID: (ADDED, False)}, g["post_sha"])]
    assert _git(w.staging, "show", f"HEAD:{ADDED}") == form.rstrip("\n")


def test_a_change_outside_the_case_is_still_a_breach(
        leerie, tmp_path, monkeypatch):
    """The licence is the case's lines: a file-level line no note cites is
    still the run's test, and the re-ask names it alone."""
    w = _world(leerie, tmp_path, monkeypatch, "yes")
    w.edits = [_edit(CASE_AND_IMPORT)]
    w.run()
    g = _group(w)
    [ask] = g["commit_breach_reasks"]
    assert ask["breaches"]["added_test_breach"] == [WORDS]
    assert ask["breaches"]["located_spans"] == {
        ADDED: {"cited": [[4, 6], [9, 9]], "outside": [[1, 1]]}}
    assert g["added_test_breach"] == [WORDS]
    assert g.get("rolled_back") is True
    assert _git(w.staging, "show", f"HEAD:{ADDED}") == TEST_TEXT.rstrip("\n")


def test_an_undecided_run_case_licenses_nothing(leerie, tmp_path,
                                                monkeypatch):
    """A case whose note tells the round nothing to change (undecided: do
    not special-case its values) is not licensed: the breach check is not
    weakened for what was not handed."""
    w = _world(leerie, tmp_path, monkeypatch, None)
    w.edits = [_edit(CASE_CHANGED)]
    w.run()
    prompt = _drives(w)[0]["prompt"]
    [ctl] = [e for e in _entries(prompt)
             if e.get("kind") == "control_regression"]
    assert "run_case" not in ctl
    assert leerie._REDRIVE_LICENCE_CARVES["run_case"] not in prompt
    g = _group(w)
    assert g["added_test_breach"] == [WORDS]
    assert g.get("rolled_back") is True
    assert _git(w.staging, "show", f"HEAD:{ADDED}") == TEST_TEXT.rstrip("\n")


def test_run_case_lines_are_the_case_block_at_the_sha(leerie, tmp_path):
    """`_redrive_run_case_lines` reads the case where the file declares it
    at the given commit, and nothing for an undecided or absent case."""
    repo = tmp_path / "r"
    repo.mkdir()
    _git(repo, "init", "-q")
    (repo / "src").mkdir()
    (repo / ADDED).write_text(TEST_TEXT)
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm",
         "t")
    sha = _git(repo, "rev-parse", "HEAD")
    lines = leerie._redrive_run_case_lines
    assert lines(repo, sha, _control(leerie, "yes")) == {
        "decision": "change_to_agree", "start_line": 4, "end_line": 6}
    assert lines(repo, sha, _control(leerie, "no")) == {
        "decision": "keep_what_it_asserts", "start_line": 4, "end_line": 6}
    assert lines(repo, sha, _control(leerie, None)) is None
    gone = {**_control(leerie, "yes"), "key": f"{ADDED} :: b > is nine"}
    assert lines(repo, sha, gone) is None


def _lines_of(leerie, tmp_path, text: str, key: str) -> dict | None:
    """`_redrive_run_case_lines` of a decided control on `key`, over `text`
    committed as ADDED in a fresh repository."""
    repo = tmp_path / "r"
    repo.mkdir()
    _git(repo, "init", "-q")
    (repo / "src").mkdir()
    (repo / ADDED).write_text(text)
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm",
         "t")
    note = {**_control(leerie, "yes"), "key": key}
    return leerie._redrive_run_case_lines(
        repo, _git(repo, "rev-parse", "HEAD"), note)


ONE_LINERS = ("describe('b', () => {\n"
              "  it('is one', () => expect(b).toBe(1));\n"
              "  it('is two', () => expect(b).toBe(2));\n"
              "  it('is three', () => expect(b).toBe(3));\n"
              "});\n")


def test_a_one_line_case_licenses_its_own_line_not_its_siblings(
        leerie, tmp_path):
    """The case's own lines, never the statement it sits in: a one-line
    case among one-line siblings licenses only its line (its block as
    `_case_block` reads it for identity is the whole describe)."""
    assert leerie._case_block(ONE_LINERS.splitlines(), 2) == \
        ONE_LINERS.splitlines()
    assert _lines_of(leerie, tmp_path, ONE_LINERS, f"{ADDED} :: b > is two") \
        == {"decision": "change_to_agree", "start_line": 3, "end_line": 3}


def test_a_case_found_on_several_lines_licenses_nothing(leerie, tmp_path):
    twice = ONE_LINERS.replace("is three", "is two")
    assert _lines_of(leerie, tmp_path, twice, f"{ADDED} :: b > is two") \
        is None


def test_a_renamed_case_never_licenses_another_case_its_tail_is_in(
        leerie, tmp_path):
    """`was two` is declared nowhere; its tail `two` sits in another case's
    title, which is not the case the note names."""
    assert _lines_of(leerie, tmp_path, ONE_LINERS, f"{ADDED} :: b > was two") \
        is None


# --- the guard -------------------------------------------------------------

def _rendered_kinds(leerie) -> set[str]:
    """Every note kind `_redrive_note` renders an entry for, read from its
    source: the string constants it compares a note's kind with."""
    tree = ast.parse(inspect.getsource(leerie._redrive_note))
    kinds: set[str] = set()
    for n in ast.walk(tree):
        if not isinstance(n, ast.Compare):
            continue
        left = n.left
        is_kind = ((isinstance(left, ast.Name) and left.id == "k")
                   or (isinstance(left, ast.Subscript)
                       and isinstance(left.slice, ast.Constant)
                       and left.slice.value == "kind"))
        if is_kind:
            kinds |= {s.value for c in n.comparators for s in ast.walk(c)
                      if isinstance(s, ast.Constant)
                      and isinstance(s.value, str)}
    return kinds


def _break_notes(leerie) -> list[dict]:
    """Every control note `_redrive_break_note` builds for a case of a test
    the run wrote — settled, licensed yes/no, undecided; kept or not — each
    with its lines attached as a group's start attaches them."""
    out = []
    for decision in ("settled", "yes", "no", None):
        for kept in (True, False):
            n = leerie._redrive_break_note(
                CID, {CID: SETTLED} if decision == "settled" else {},
                {CID: ADDED}, kept=kept,
                keeps=(None if decision in (None, "settled") else
                       {CID: {"case": CID, "file": ADDED, "form": "run",
                              "rev": "r", "base_cases": [], "defects": [],
                              "intent_qid": "q",
                              "intent_decision": decision}}))
            dec = leerie._RUN_CASE_DECISIONS.get(
                n["run_case"].get("intent_decision"))
            if dec:
                n = {**n, "run_case": {**n["run_case"], "decision": dec,
                                       "start_line": 4, "end_line": 6}}
            out.append(n)
    # A base test's control: no run_case.
    out.append(leerie._redrive_break_note("t.test.ts :: x", {}, {},
                                          kept=False))
    return out


def _guard_notes(leerie) -> dict[str, list[dict]]:
    """Notes of every kind `_redrive_note` renders, with every licence
    field each can carry."""
    rt = {d: {"file": ADDED, "start_line": 9, "end_line": 9, "decision": d}
          for d in leerie._RUN_CASE_DECISIONS.values()}
    return {
        "control_regression": _break_notes(leerie) + [
            {"kind": "control_regression", "key": "f", "file": ADDED,
             "failing_cases": ["x"]}],
        "unmet_item": [
            {"kind": "unmet_item", "key": "i0", "item_index": 0,
             "item": "x", "evidence": "e", "process": p,
             "locations": [LOC9], **({"run_test": r} if r else {})}
            for p in (True, False) for r in (None, *rt.values())],
        "solution_defect": [
            {"kind": "solution_defect", "key": "d", "where": "w",
             "file": "src/b.ts", **({"run_test": r} if r else {})}
            for r in (None, *rt.values())],
        "defect": [{"kind": "defect", "key": "k", "file": ADDED,
                    "failing_cases": ["x"]}],
        "base_form_case": [{"kind": "base_form_case", "key": "b",
                            "file": "src/b.test.ts", "cases": ["c"]}],
        "keep_both_case": [{"kind": "keep_both_case", "key": "kb",
                            "item_index": 0}],
        "ci_check": [{"kind": "ci_check", "key": "ci", "name": "lint",
                      "diagnostics": [f"{ADDED}\tx"]}],
    }


def _handed(entry: dict) -> set[tuple[str, int, int]]:
    """The test lines a rendered entry hands its round to change, read from
    its typed fields alone."""
    out = set()
    rc = entry.get("run_case")
    if isinstance(rc, dict) and rc.get("case_decision"):
        out.add((rc["test_file"], rc["start_line"], rc["end_line"]))
    rt = entry.get("run_test")
    if isinstance(rt, dict) and rt.get("decision") == "change_to_agree":
        out.add((rt["test_file"], rt["start_line"], rt["end_line"]))
    if entry.get("kind") == "unmet_item" and entry.get("process"):
        out |= {(x["path"], x["start_line"], x["end_line"])
                for x in entry.get("locations") or []}
    return out


def test_every_note_the_handout_hands_out_is_licensed_as_handed(leerie):
    notes = _guard_notes(leerie)
    # Every kind the handout renders is classified here: a new kind fails
    # until its licence is read.
    assert _rendered_kinds(leerie) == set(notes)
    for kind, group in notes.items():
        for n in group:
            licensed = {(os.path.normpath(p), s, e)
                        for p, rs in leerie._redrive_located_ranges(
                            [n]).items() for s, e in rs}
            lic = leerie._redrive_note_licensed_lines(n)
            # The handout's carve-outs are the licence's sources.
            assert leerie._redrive_licence_sources([n]) == [
                k for k in leerie._REDRIVE_LICENCE_CARVES
                if k in {x["source"] for x in lic}], (kind, n)
            note = leerie._redrive_note(
                [n], rnd=1, merged=[], held_names=[], defect_shape="",
                selfcheck=None)
            for src in leerie._REDRIVE_LICENCE_CARVES:
                assert ((leerie._REDRIVE_LICENCE_CARVES[src] in note)
                        == (src in leerie._redrive_licence_sources([n]))), \
                    (kind, src, n)
            # What the rendered entry hands out to change is what the
            # breach check licenses, and nothing else.
            entries = [e for e in _entries(note) if e.get("kind") == kind]
            handed = set().union(*map(_handed, entries)) if entries else set()
            assert handed == licensed, (kind, n, handed, licensed)
    # Every source of licence is exercised by some note above.
    assert {x["source"] for g in notes.values() for n in g
            for x in leerie._redrive_note_licensed_lines(n)} == set(
        leerie._REDRIVE_LICENCE_CARVES)
