"""A process item located only at lines of a test the run added is handed to
a re-drive round only while a change that round may keep can close it
(#1409; DESIGN §8 *No re-drive round changes a test the run added*, *A
breach the group's own commit made is decided, and given back, at once*, *A
red check no kept change can close is handed once, then settled*).

Before the fix the located licence read `git diff -U0` line hunks, so a
formatter's re-wrap of an annotated cited line (hunks on the lines below it)
broke it; the breach re-ask asked for the whole file back, so the worker
undid its licensed change; the licence and the note kept the first
`_REDRIVE_LOCATIONS_MAX` locations; and nothing settled an item whose same
unchanged lines a round had already attempted, so it was charged round after
round.

The rules run on real git (and the real parser where the venv has it); the
run-path tests drive the real `_run_delivery_redrive` through the process
world of `tests/test_redrive_located_test_lines.py`. Stubbed: `claude_p` and
the item re-check. Synthetic text.
"""
from __future__ import annotations

import json

import pytest

from tests.conftest import HAS_TREESITTER, init_git_repo
from tests.test_delivery_redrive import World, _git
from tests.test_every_confirmed_finding_routed_or_typed import _recheck
from tests.test_redrive_located_test_lines import (
    ADDED, WORDS, _drives, _group, _world)

needs_parser = pytest.mark.skipif(not HAS_TREESITTER,
                                  reason="needs tree-sitter")

# Line 3 is cited; line 4..6 are the body a formatter re-indents when the
# annotated line 3 grows past its width and is broken.
BEFORE = ("import { b } from './b';\n"
          "\n"
          "const stub = vi.fn().mockImplementation((u: string) => {\n"
          "  if (u === 'x') { return b; }\n"
          "  return 2;\n"
          "});\n"
          "it('b', () => { expect(stub('x')).toBe(b); });\n")
REWRAPPED = ("import { b } from './b';\n"
             "\n"
             "const stub = vi\n"
             "  .fn()\n"
             "  .mockImplementation((u: string): number => {\n"
             "    if (u === 'x') { return b; }\n"
             "    return 2;\n"
             "  });\n"
             "it('b', () => { expect(stub('x')).toBe(b); });\n")
# The same, and the uncited assertion on line 7 weakened.
REWRAPPED_AND_WEAKENED = REWRAPPED.replace(
    "expect(stub('x')).toBe(b);", "expect(stub('x')).toBeDefined();")
CITE3 = {"path": ADDED, "start_line": 3, "end_line": 3}


def _repo(tmp_path, text: str = BEFORE):
    r = init_git_repo(tmp_path / "r")
    (r / "src").mkdir()
    (r / "src/a.ts").write_text("export const a = 1;\n")
    _git(r, "add", ".")
    _git(r, "commit", "-qm", "pre-run")
    (r / ADDED).write_text(text)
    _git(r, "add", ".")
    _git(r, "commit", "-qm", "t1 adds its test")
    return r


def _round(r, text: str) -> tuple[str, str]:
    pre = _git(r, "rev-parse", "HEAD")
    (r / ADDED).write_text(text)
    _git(r, "commit", "-qam", "round")
    return pre, _git(r, "rev-parse", "HEAD")


def _notes(locs: list[dict]) -> list[dict]:
    return [{"kind": "unmet_item", "process": True, "item_index": 0,
             "locations": locs, "evidence_keys": ["judge"]}]


# --- the licence reads tokens, not lines ------------------------------------

@needs_parser
def test_a_formatter_rewrap_of_a_cited_line_is_inside_the_licence(
        leerie, tmp_path):
    r = _repo(tmp_path)
    base = _git(r, "rev-list", "--max-parents=0", "HEAD")
    pre, post = _round(r, REWRAPPED)
    # The line hunks lie on lines 3-6: a line-grain licence of line 3 fails.
    assert leerie._redrive_located_test_spans(
        r, pre, post, _notes([CITE3])) == {ADDED: []}
    lic = leerie._redrive_located_test_licence(r, pre, post, _notes([CITE3]))
    assert lic == [ADDED]
    assert leerie._redrive_added_test_breach(r, base, pre, post,
                                             licensed=lic) == []


@needs_parser
def test_a_token_changed_outside_the_cited_lines_is_named_by_its_line(
        leerie, tmp_path):
    r = _repo(tmp_path)
    base = _git(r, "rev-list", "--max-parents=0", "HEAD")
    pre, post = _round(r, REWRAPPED_AND_WEAKENED)
    assert leerie._redrive_located_test_spans(
        r, pre, post, _notes([CITE3])) == {ADDED: [(7, 7)]}
    assert leerie._redrive_located_test_licence(
        r, pre, post, _notes([CITE3])) == []
    found = leerie._redrive_commit_breaches_at(
        r, base, r, pre, post, _notes([CITE3]), None, [], {})
    assert found["added_test_breach"] == [WORDS]
    assert found["located_spans"] == {
        ADDED: {"cited": [[3, 3]], "outside": [[7, 7]]}}


def test_the_line_grain_reading_holds_where_nothing_parses(leerie, tmp_path,
                                                           monkeypatch):
    """No grammar for the file: the same licence, read on line hunks."""
    monkeypatch.setattr(leerie, "_layout_leaves", lambda path, src: None)
    r = _repo(tmp_path)
    pre, post = _round(r, BEFORE.replace("(u: string) =>",
                                         "(u: string): number =>"))
    assert leerie._redrive_located_test_spans(
        r, pre, post, _notes([CITE3])) == {ADDED: []}
    pre, post = _round(r, (r / ADDED).read_text().replace("return 2;",
                                                          "return 3;"))
    assert leerie._redrive_located_test_spans(
        r, pre, post, _notes([CITE3])) == {ADDED: [(5, 5)]}


@needs_parser
def test_a_token_spanning_lines_changed_on_its_cited_line_is_licensed(
        leerie, tmp_path):
    """The token reading never licenses less than the line reading: a block
    comment spanning lines 2-4, changed only on cited line 3, is licensed;
    changed on uncited line 2, it is not."""
    text = ("const a = 1;\n"
            "/* the first line\n"
            "   the cited line\n"
            "   the last line */\n"
            "const b = 2;\n")
    cite = [{"path": ADDED, "start_line": 3, "end_line": 3}]
    r = _repo(tmp_path, text)
    pre, post = _round(r, text.replace("the cited line", "the cited words"))
    assert leerie._redrive_located_test_spans(
        r, pre, post, _notes(cite)) == {ADDED: []}
    pre, post = _round(r, (r / ADDED).read_text().replace(
        "the first line", "the first words"))
    assert leerie._redrive_located_test_spans(
        r, pre, post, _notes(cite)) == {ADDED: [(2, 4)]}


def test_every_location_handed_is_licensed_and_shown(leerie, tmp_path):
    many = [{"path": ADDED, "start_line": k, "end_line": k}
            for k in range(1, 16)]
    text = "".join(f"const v{k} = {k};\n" for k in range(1, 16))
    r = _repo(tmp_path, text)
    pre, post = _round(r, text.replace("const v15 = 15;",
                                       "const v15: number = 15;"))
    # The fifteenth cite licenses its line: no cap narrows the licence.
    assert leerie._redrive_located_test_licence(
        r, pre, post, _notes(many)) == [ADDED]
    note = leerie._redrive_note(
        [{"kind": "unmet_item", "item": "typed", "evidence": "e",
          "process": True, "locations": many}],
        rnd=1, merged=[], held_names=[], defect_shape="", selfcheck=None)
    at = note.index("DELIVERY RE-DRIVE")
    work, _ = json.JSONDecoder().raw_decode(note, note.index("\n[", at) + 1)
    assert [x["start_line"] for x in work[0]["locations"]] == list(
        range(1, 16))


def test_the_note_says_the_located_lines_are_the_groups_share(leerie):
    note = leerie._redrive_note(
        [{"kind": "unmet_item", "item": "typed", "evidence": "both files",
          "process": True, "locations": [CITE3]}],
        rnd=1, merged=[], held_names=[], defect_shape="", selfcheck=None)
    assert ("Its `locations` are your share of the item: lines its "
            "`evidence` describes that they do not cite, in that file or "
            "another, are another worker's") in note


# --- the breach re-ask keeps the licensed change -----------------------------

def test_the_breach_reask_names_only_the_lines_outside_the_licence(leerie):
    other = "src/d.added.test.ts"
    parts = leerie._commit_breach_parts({
        "added_test_breach": [WORDS, other + leerie._ADDED_TEST_WORDS],
        "located_spans": {ADDED: {"cited": [[3, 3], [9, 10]],
                                  "outside": [[7, 7], [12, 14]]}}},
        "a" * 40)
    assert (f"  - `{ADDED}`: put back line(s) 7, 12-14; keep the cited "
            "line(s) 3, 9-10") in parts
    assert "Keep your change to the cited lines." in parts
    # The cited file is never asked back whole; the uncited one still is.
    assert f"  - `{ADDED}`\n" not in parts
    assert f"  - `{other}`\n" in parts
    assert "Put each file back exactly as it was" in parts
    assert parts.index("Keep your change") < parts.index(
        "Put each file back exactly")


def test_a_reask_with_no_cited_file_asks_the_whole_file_back(leerie):
    parts = leerie._commit_breach_parts({"added_test_breach": [WORDS]},
                                        "a" * 40)
    assert f"  - `{ADDED}`\n" in parts
    assert "Keep your change to the cited lines." not in parts


# --- a located item settles once its unchanged lines were attempted ---------

def test_units_are_the_cited_lines_bytes(leerie, tmp_path):
    r = _repo(tmp_path)
    head = _git(r, "rev-parse", "HEAD")
    n = _notes([CITE3])[0]
    units = leerie._redrive_located_units(r, head, n)
    assert list(units.values()) == [ADDED]
    # Unrelated lines changing leave the unit as it was; the cited line
    # changing makes a new one.
    _pre, other = _round(r, BEFORE.replace("return 2;", "return 3;"))
    assert leerie._redrive_located_units(r, other, n) == units
    _pre, changed = _round(r, BEFORE.replace("(u: string) =>",
                                             "(u: string): number =>"))
    assert set(leerie._redrive_located_units(r, changed, n)) != set(units)
    # No line numbers, or lines past the blob: no unit, never settled.
    assert leerie._redrive_located_units(
        r, head, _notes([{"path": ADDED}])[0]) == {}
    assert leerie._redrive_located_units(r, head, _notes(
        [{"path": ADDED, "start_line": 99, "end_line": 99}])[0]) == {}


def test_settled_only_when_every_unit_was_attempted_in_a_run_added_test(
        leerie, tmp_path):
    r = _repo(tmp_path)
    base = _git(r, "rev-list", "--max-parents=0", "HEAD")
    head = _git(r, "rev-parse", "HEAD")
    units = leerie._redrive_located_units(r, head, _notes([CITE3])[0])
    assert leerie._redrive_unclosable_files(
        r, base, head, units, list(units)) == [ADDED]
    assert leerie._redrive_unclosable_files(r, base, head, units, []) == []
    # A location in production code: a change to the code may close it.
    prod = leerie._redrive_located_units(r, head, _notes(
        [CITE3, {"path": "src/a.ts", "start_line": 1}])[0])
    assert leerie._redrive_unclosable_files(
        r, base, head, prod, list(prod)) == []
    assert leerie._redrive_unclosable_files(r, base, head, {}, []) == []


def test_a_note_carrying_a_probe_is_never_settled(leerie, tmp_path):
    """A shown probe may be closed by a change to the code, so its item is
    not settled on its located lines alone."""
    r = _repo(tmp_path)
    base = _git(r, "rev-list", "--max-parents=0", "HEAD")
    head = _git(r, "rev-parse", "HEAD")
    n = {**_notes([CITE3])[0],
         "probe": {"file": "probe.test.ts", "case_name": "c"}}
    assert leerie._redrive_located_units(r, head, n) == {}
    plain = leerie._redrive_located_units(r, head, _notes([CITE3])[0])
    assert leerie._redrive_unclosable_files(
        r, base, head, leerie._redrive_located_units(r, head, n),
        list(plain)) == []


def test_only_an_attempt_under_the_licence_hands_the_lines(leerie):
    n = {**_notes([CITE3])[0], "kind": "unmet_item", "item_index": 0,
         "by": ["judge"]}
    keys = leerie._redrive_answer_keys(n)
    assert keys
    assert leerie._redrive_located_attempts({}, [n]) == [n]
    assert leerie._redrive_located_attempts(
        {"rolled_back": True, "added_test_breach": [WORDS]}, [n]) == [n]
    # Rolled back for anything else, or left untried: no attempt.
    assert leerie._redrive_located_attempts(
        {"rolled_back": True, "zero_progress": True}, [n]) == []
    assert leerie._redrive_located_attempts(
        {"untried": {"items": keys}}, [n]) == []


# --- on the real path ---------------------------------------------------------

TEST_TEXT2 = ("import { b } from './b';\n"
              "it('b is two', function () { expect(b).toBe(2); });\n"
              "it('b is still two', () => {\n"
              "  expect(b).toBe(2);\n"
              "});\n")
# The cited line 2 annotated, and the formatter's re-indent of lines 3-5.
FIXED_REWRAP = ("import { b } from './b';\n"
                "it('b is two', (): void => {\n"
                "  expect(b).toBe(2);\n"
                "});\n"
                "it('b is still two', () => {\n"
                "    expect(b).toBe(2);\n"
                "});\n")


@needs_parser
def test_a_round_fixing_the_cited_line_with_a_rewrap_is_kept(
        leerie, tmp_path, monkeypatch):
    import tests.test_redrive_located_test_lines as lines_mod
    monkeypatch.setattr(lines_mod, "TEST_TEXT", TEST_TEXT2)
    w = _world(leerie, tmp_path, monkeypatch)

    def edit(w_: World) -> None:
        (w_.staging / ADDED).write_text(FIXED_REWRAP)
        _git(w_.staging, "commit", "-qam", "type the cited line")
    w.edits = [edit]
    w.run()
    g = _group(w)
    assert g["added_test_breach"] == []
    assert not g.get("rolled_back"), g.get("rollback_reason")
    assert _git(w.staging, "show", f"HEAD:{ADDED}") == FIXED_REWRAP.rstrip(
        "\n")


def test_an_item_whose_attempted_lines_read_unmet_again_is_settled(
        leerie, tmp_path, monkeypatch):
    """Round 1's group breaks the licence (it rewrites an uncited assertion)
    and keeps it past the re-ask: rolled back. Round 2 would hand the same
    unchanged line to the same writer: it is settled instead, recorded once,
    and the outcome names it; the item stays unmet."""
    w = _world(leerie, tmp_path, monkeypatch)
    w.caps["subtask_redrive_rounds"] = 3
    _recheck(monkeypatch, leerie, [{0: {
        "unmet": True, "by": ["judge"],
        "evidence": "the test's function lacks a return type",
        "evidence_by": {"judge": "the test's function lacks a return type"},
        "locations": [{"path": ADDED, "start_line": 2, "end_line": 2}]}}])
    weakened = (w.staging / ADDED).read_text().replace(
        "() => { expect(b).toBe(2); }", "() => { expect(b).toBeDefined(); }")

    def edit(w_: World) -> None:
        (w_.staging / ADDED).write_text(weakened)
        _git(w_.staging, "commit", "-qam", "touch the uncited case")
    w.edits = [edit]
    w.run()
    rec = w.st.data["delivery_redrive"]
    g0 = rec["rounds"][0]["groups"][0]
    assert g0.get("rolled_back") is True
    assert g0["added_test_breach"] == [WORDS]
    assert len(rec["located_handed"]) == 1
    # Never handed again: one drive and its one breach re-ask.
    assert len([c for c in _drives(w)
                if not c["sid"].endswith("-breach1")]) == 1, [
        c["sid"] for c in _drives(w)]
    settled = rec["item_unclosable"]["0"]
    assert (settled["reason"], settled["files"]) == (
        "locations_only_in_run_added_tests", [ADDED])
    later = [ge for rd in rec["rounds"][1:] for ge in rd["groups"]]
    assert any(ge.get("items_settled") == [0] for ge in later), later
