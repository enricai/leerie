"""A process item violated at located lines of a run-written test file
reaches the subtask whose commits wrote those lines, and that subtask may
change those lines, and only those (#685; DESIGN §8 *Delivery re-drive*
rule 2, *No re-drive round changes a test the run added*).

Before the fix `_redrive_location_owners` dropped every test-file location
before blame, so a whole-change constraint judged unmet at lines a test
subtask wrote was recorded `no_code_target` ("names no code a subtask
changed", false), and no re-drive worker was handed it. And had one been,
the run-added test rule rolled back any round that touched the file, so the
item could never converge.

The run-path tests drive the real `_run_delivery_redrive` on a real git
repository (the `World` of `tests/test_delivery_redrive.py`, through
`tests/test_every_confirmed_finding_routed_or_typed.py`'s process world):
routing, the real blame, the group's real commit, the real breach rule.
Stubbed: `claude_p` and the item re-check. Synthetic text.
"""
from __future__ import annotations

import json

from tests.conftest import init_git_repo
from tests.test_delivery_redrive import World, _git
from tests.test_every_confirmed_finding_routed_or_typed import (
    NO_REGRESSIONS, _drives, _process_world, _recheck, _verdict)

ADDED = "src/c.added.test.ts"
TEST_TEXT = ("import { b } from './b';\n"
             "it('b is two', function () { expect(b).toBe(2); });\n"
             "it('b is still two', () => { expect(b).toBe(2); });\n")
# The constraint fixed at the cited line (line 2) only.
FIXED_LINE = TEST_TEXT.replace("function () {", "(): void => {", 1)
# The cited line fixed, and an uncited assertion (line 3) rewritten too.
FIXED_AND_MORE = FIXED_LINE.replace(
    "() => { expect(b).toBe(2); }", "() => { expect(b).toBeDefined(); }")
WORDS = f"{ADDED} (a test this run added)"
LOC2 = {"path": ADDED, "start_line": 2, "end_line": 2}
CARVE = ("but where a kind=unmet_item entry with `process` true has "
         "`locations` citing lines of such a file, those lines are the code "
         "at fault")


def _world(leerie, tmp_path, monkeypatch, loc=LOC2) -> World:
    """s2's newest integrate merge adds the run's test file; item 0 (both
    subtasks claim it `process`) is judged unmet at `loc`."""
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
                      "evidence": "the test's function lacks a return type",
                      "by": ["judge"], "locations": [loc]}],
        items=[{"item_index": 0, "verdict": "unmet", "by": ["judge"]}])
    w.st.save()
    _recheck(monkeypatch, leerie, [{0: _verdict(None)}])
    return w


def _edit(text: str):
    def go(w: World) -> None:
        (w.staging / ADDED).write_text(text)
        _git(w.staging, "commit", "-qam", "fix the cited line")
    return go


def _group(w: World) -> dict:
    return w.st.data["delivery_redrive"]["rounds"][0]["groups"][0]


def test_the_located_test_line_reaches_its_writer_who_may_fix_it(
        leerie, tmp_path, monkeypatch):
    w = _world(leerie, tmp_path, monkeypatch)
    w.edits = [_edit(FIXED_LINE)]
    w.run()
    rec = w.st.data["delivery_redrive"]
    # Routed by blame to s2, whose integrate merge wrote line 2 (s1 claimed
    # the constraint too; its diff is src/a.ts).
    assert [c["sid"] for c in _drives(w)] == ["delivery-redrive-r1-g0"]
    prompt = _drives(w)[0]["prompt"]
    assert prompt.startswith("Execute subtask `s2`.")
    at = prompt.index("DELIVERY RE-DRIVE")
    work, _ = json.JSONDecoder().raw_decode(prompt,
                                            prompt.index("\n[", at) + 1)
    assert [(x["item"], x["locations"]) for x in work] == [
        (NO_REGRESSIONS, [LOC2])]
    assert CARVE in prompt
    # The round changed only the cited line, so it is no breach and is kept.
    g = _group(w)
    assert g["added_test_breach"] == []
    assert not g.get("rolled_back"), g.get("rollback_reason")
    assert _git(w.staging, "rev-parse", "HEAD") == g["post_sha"] != w.start
    assert _git(w.staging, "show", f"HEAD:{ADDED}") == FIXED_LINE.rstrip("\n")
    assert rec["items_driven"] == [0]
    assert "unrouted_items" not in rec


def test_a_round_that_also_changes_uncited_lines_is_rolled_back(
        leerie, tmp_path, monkeypatch):
    w = _world(leerie, tmp_path, monkeypatch)
    w.edits = [_edit(FIXED_AND_MORE)]
    w.run()
    g = _group(w)
    assert g["added_test_breach"] == [WORDS]
    assert g.get("rolled_back") is True
    assert g["rollback_reason"] == (
        "it changed or deleted a test this run added, which no re-drive "
        f"round may: {WORDS}")
    assert _git(w.staging, "show", f"HEAD:{ADDED}") == TEST_TEXT.rstrip("\n")


def test_a_comment_only_fix_at_the_cited_line_is_not_put_back(
        leerie, tmp_path, monkeypatch):
    """A constraint whose fix is a comment (a required doc comment): the
    runner agrees the change is comments alone, which would have the round's
    comments put back over its commit, undoing the fix while keeping the
    round. The cited lines are the code at fault, so the change stays.
    Stubbed at the runner boundary: `_comment_only_verdicts` reports the
    runner's agreement; the restore itself is real."""
    w = _world(leerie, tmp_path, monkeypatch)

    async def agreed(st, caps, staging, pre_sha, post_sha, **kw):
        return {ADDED: True}
    monkeypatch.setattr(leerie, "_comment_only_verdicts", agreed)
    documented = TEST_TEXT.replace(
        "toBe(2); });\n", "toBe(2); }); // returns nothing\n", 1)
    w.edits = [_edit(documented)]
    w.run()
    g = _group(w)
    assert not g.get("rolled_back"), g.get("rollback_reason")
    assert g["added_test_breach"] == []
    assert "comments_restored" not in g
    assert _git(w.staging, "rev-parse", "HEAD") == g["post_sha"] != w.start
    assert _git(w.staging, "show", f"HEAD:{ADDED}") == documented.rstrip("\n")


def test_a_pre_run_line_still_reaches_no_one(leerie, tmp_path, monkeypatch):
    # Line 1 of src/a.ts predates the run: no subtask wrote it.
    w = _world(leerie, tmp_path, monkeypatch,
               loc={"path": "src/a.ts", "start_line": 1, "end_line": 1})
    w.run()
    rec = w.st.data["delivery_redrive"]
    assert w.calls == []
    assert [(u["item_index"], u["reason"]) for u in rec["unrouted_items"]] \
        == [(0, "no_code_target")]


# --- the rules on their own, real git ----------------------------------------

def _repo(tmp_path):
    r = init_git_repo(tmp_path / "r")
    (r / "src").mkdir()
    (r / "src/old.test.ts").write_text("pre\n")
    (r / "node_modules/p").mkdir(parents=True)
    (r / "node_modules/p/i.test.js").write_text("pre\n")
    _git(r, "add", ".")
    _git(r, "commit", "-qm", "pre-run")
    _git(r, "checkout", "-q", "-b", "sub")
    (r / ADDED).write_text(TEST_TEXT)
    (r / "node_modules/p/i.test.js").write_text("pre\nnew\n")
    _git(r, "add", ".")
    _git(r, "commit", "-qm", "t1 work")
    _git(r, "checkout", "-q", "main")
    _git(r, "merge", "-q", "--no-ff", "sub", "-m", "leerie: integrate t1")
    (r / ADDED).write_text(TEST_TEXT + "// conformer\n")
    _git(r, "commit", "-qam", "conformer")
    return r


def test_blame_owns_a_test_files_lines_like_any_others(leerie, tmp_path):
    r = _repo(tmp_path)
    base = _git(r, "rev-list", "-1", "--grep=^pre-run$", "HEAD")
    own = lambda loc: leerie._redrive_location_owners(  # noqa: E731
        r, {}, {"s1": [], "t1": []}, [loc], base)
    assert own({"path": ADDED, "start_line": 2, "end_line": 3}) == ["t1"]
    # The conformer's line is the run's own (#772): no routed subtask's
    # production diff holds the test file, so every routed subtask owns it.
    assert own({"path": ADDED, "start_line": 4}) == ["s1", "t1"]
    # A pre-run test line, a vendored line written by t1, and a test
    # location naming no line: no one's.
    assert own({"path": "src/old.test.ts", "start_line": 1}) == []
    assert own({"path": "node_modules/p/i.test.js", "start_line": 2}) == []
    assert own({"path": ADDED}) == []


def _licence(leerie, r, pre, post, locs, process=True):
    notes = [{"kind": "unmet_item", "process": process, "locations": locs}]
    return leerie._redrive_located_test_licence(r, pre, post, notes)


def _round(r, text: str | None) -> tuple[str, str]:
    pre = _git(r, "rev-parse", "HEAD")
    if text is None:
        _git(r, "rm", "-q", ADDED)
    else:
        (r / ADDED).write_text(text)
        _git(r, "add", ADDED)
    _git(r, "commit", "-qm", "round")
    return pre, _git(r, "rev-parse", "HEAD")


def test_the_licence_is_the_cited_lines_only(leerie, tmp_path):
    r = _repo(tmp_path)
    base = _git(r, "rev-list", "--max-parents=0", "HEAD")
    pre, post = _round(r, FIXED_LINE + "// conformer\n")
    lic = _licence(leerie, r, pre, post, [LOC2])
    assert lic == [ADDED]
    assert leerie._redrive_added_test_breach(r, base, pre, post,
                                             licensed=lic) == []
    # Not a process note, or no line numbers: no licence.
    assert _licence(leerie, r, pre, post, [LOC2], process=False) == []
    assert _licence(leerie, r, pre, post, [{"path": ADDED}]) == []
    # A cite of line 3 does not license a change to line 2.
    assert _licence(leerie, r, pre, post, [
        {"path": ADDED, "start_line": 3, "end_line": 3}]) == []
    assert leerie._redrive_added_test_breach(r, base, pre, post) == [WORDS]


def test_an_insertion_beside_the_cited_lines_is_licensed(leerie, tmp_path):
    r = _repo(tmp_path)
    lines = TEST_TEXT.splitlines(keepends=True)
    pre, post = _round(r, lines[0] + "// typed\n" + "".join(lines[1:])
                       + "// conformer\n")
    assert _licence(leerie, r, pre, post, [LOC2]) == [ADDED]
    pre, post = _round(r, "// far away\n" + (r / ADDED).read_text())
    assert _licence(leerie, r, pre, post, [
        {"path": ADDED, "start_line": 4, "end_line": 4}]) == []


def test_a_change_beyond_the_cited_lines_or_a_deletion_is_no_licence(
        leerie, tmp_path):
    r = _repo(tmp_path)
    base = _git(r, "rev-list", "--max-parents=0", "HEAD")
    pre, post = _round(r, FIXED_AND_MORE + "// conformer\n")
    assert _licence(leerie, r, pre, post, [LOC2]) == []
    assert leerie._redrive_added_test_breach(
        r, base, pre, post, licensed=_licence(leerie, r, pre, post,
                                              [LOC2])) == [WORDS]
    pre, post = _round(r, None)
    assert _licence(leerie, r, pre, post, [LOC2]) == []


def test_the_note_names_the_carve_out_only_for_a_located_process_item(
        leerie):
    def note(n):
        return leerie._redrive_note([n], rnd=1, merged=[],
                                    held_names=[], defect_shape="",
                                    selfcheck=None)
    base = {"kind": "unmet_item", "item": NO_REGRESSIONS, "evidence": "e"}
    assert CARVE in note({**base, "process": True, "locations": [LOC2]})
    assert CARVE not in note({**base, "process": True})
    assert CARVE not in note({**base, "locations": [LOC2]})
