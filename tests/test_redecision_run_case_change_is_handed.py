"""A re-decision's change to a run-written test case that is an open control
is handed on with that case's decision, never dropped because no defect key
names it (DESIGN §8 *Delivery re-drive* rule 8 *A re-decision's change to a
run-written case is handed with that case's decision*; #1006).

The audited run (#998, point 5): the shipping-tree re-decision's conformer
rewrote a case the run wrote, one a kept re-drive round had left failing, to
agree with the regression, and reported no defect for it.
`_redrive_redecision_changes` hands a re-decision's change on only by
solution-defect key, so nothing carried that change: it was dropped by
accident.

Real path: `_run_final_conformance`, then `_run_delivery_redrive` with the
real re-decision inside it, over real git, State and run repository; only
`claude_p` is stubbed. The open control is the real `_redrive_break_note` of
a kept round, seeded in `delivery_redrive.pending_controls` as a kept round
leaves it. The re-decision's conformer rewrites that test case and reports
an unrelated defect, whose key is not the case's.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from tests.test_defect_standing_from_shipped_tree import (
    NEW, _commit, _reported, _restamp)
from tests.test_redecided_defects_are_redriven import (
    FILLER, GOOD_B, GOOD_N, _edit_line, _pass_and_redrive, _world)
from tests.test_run_final_conformance import _clean_result

TEST_FILE = "src/b.test.ts"
CID = f"{TEST_FILE} :: run > rejects when no input is read"
OTHER = f"{TEST_FILE} :: run > reads one input"
TEST_TEXT = (
    'describe("run", () => {\n'
    '  it("rejects when no input is read", async () => {\n'
    '    await expect(run([])).rejects.toThrow("all-unread");\n'
    '  });\n'
    '  it("reads one input", async () => {\n'
    '    expect(await run(["a"])).toBe(1);\n'
    '  });\n'
    '});\n')
# The re-decision's rewrite of CID to agree with the regression, and of the
# other case, which no open control names.
REWRITE_CID = ('rejects.toThrow("all-unread")',
               "resolves.toBeUndefined()")
REWRITE_OTHER = ("toBe(1)", "toBe(2)")

LICENCES = {
    None: "undecided",
    "yes": "change_to_agree",
    "no": "keep_what_it_asserts",
    # Settled task-required by a contradiction verdict whose intent
    # question answered yes (`_redrive_task_required_detail`).
    "settled": "change_to_agree",
}
SETTLED = {"form": "run", "item_index": 0, "status": "exclusive",
           "probe_test_file": "src/b.probe.test.ts",
           "intent_qid": "intent-contradiction-x"}


def _controls(prompt: str) -> list[dict]:
    """The control_regression entries of a re-drive note, as rendered."""
    out = []
    dec = json.JSONDecoder()
    i = prompt.find('"kind": "control_regression"')
    while i != -1:
        obj, end = dec.raw_decode(prompt, prompt.rfind("{", 0, i))
        out.append(obj)
        i = prompt.find('"kind": "control_regression"', end)
    return out


def _drive(leerie, tmp_path, monkeypatch, *, decision: str | None,
           rewrite: tuple[str, str]):
    w, wk, m, e = _world(leerie, tmp_path, monkeypatch,
                         [GOOD_B, FILLER, GOOD_N], first_review=[])
    _commit(w, TEST_FILE, TEST_TEXT, "s1: run test")
    _commit(w, "src/b.ts", "\n".join([GOOD_B, FILLER, NEW["quote"]])
            + "\n// later step\n", "later step")
    # The later step writes NEW's line, so the review of the moved tree is
    # the first to read it (DESIGN §9 *A review made again on a later tree
    # judges only code that changed*; #1148).
    _restamp(w)
    # The open control a kept round left: the real break note of a case the
    # run wrote, with its licence when the resolver answered one.
    keeps = (None if decision in (None, "settled") else
             {CID: {"case": CID, "file": TEST_FILE, "form": "run",
                    "rev": "r", "base_cases": [], "defects": ["d"],
                    "intent_qid": "intent-run-case-x",
                    "intent_decision": decision}})
    settled = {CID: SETTLED} if decision == "settled" else {}
    control = leerie._redrive_break_note(CID, settled, {CID: TEST_FILE},
                                         kept=True, keeps=keeps)
    w.st.data.setdefault("delivery_redrive", {})["pending_controls"] = [
        control]
    w.st.save()
    wk.reviews += [[dict(NEW)], []]
    inner = leerie.claude_p
    handed: list[list[dict]] = []
    reads: list[subprocess.CompletedProcess] = []
    redecided = [0]

    async def fake(**kw):
        sid = kw.get("sid") or ""
        if sid == "final-conformer-shipped":
            redecided[0] += 1
            if redecided[0] == 1:
                # The round rewrites a run-written test case and reports
                # only the unrelated defect NEW.
                p = Path(kw["cwd"]) / TEST_FILE
                p.write_text(p.read_text().replace(*rewrite))
            text = (Path(kw["cwd"]) / "src/b.ts").read_text()
            return _clean_result(solution_defects=[
                {**_reported(NEW), "fixed": False}]
                if NEW["quote"] in text else [])
        if sid.startswith("delivery-redrive"):
            got = [en for en in _controls(kw["user_prompt"])
                   if en.get("test") == CID]
            handed.append(got)
            for en in got:
                for c in en.get("redecision_changes") or []:
                    reads.append(subprocess.run(
                        c["read_it"].split(), cwd=kw["cwd"],
                        capture_output=True, text=True))
        return await inner(**kw)
    monkeypatch.setattr(leerie, "claude_p", fake)
    wk.fixes[NEW["explanation"]] = _edit_line(w, 2, GOOD_N, "s2: n in range")
    _pass_and_redrive(leerie, w, m, e)
    return w, wk, control, handed, reads


@pytest.mark.parametrize("decision", [None, "yes", "no", "settled"])
def test_a_redecisions_change_to_an_open_run_case_is_handed_with_its_decision(
        leerie, tmp_path, monkeypatch, decision):
    w, wk, control, handed, reads = _drive(
        leerie, tmp_path, monkeypatch, decision=decision,
        rewrite=REWRITE_CID)
    first = w.st.data["conformance"]["_redecisions"][0]
    ch = first["change"]
    # The re-decision reported no defect of the case: the one key it holds
    # is the unrelated defect's, and it reported nothing fixed.
    assert first["residual"] == [leerie._solution_defect_key(_reported(NEW))]
    assert ch["fixed"] == []
    # The control rides with that change and the case's decision.
    want = LICENCES[decision]
    [entry] = handed[0]
    assert entry["redecision_changes"] == [{
        "read_it": f"git diff {ch['pre_sha']} {ch['commit']}",
        "case_decision": want,
        "contradicts_decision": want == "keep_what_it_asserts"}]
    prompt = wk.redrives()[0]
    assert "RE-DECISION CHANGE TO A RUN-WRITTEN CASE:" in prompt
    # The fixer can read it in its own tree, and it is the case's rewrite.
    assert reads[0].returncode == 0, reads[0].stderr
    assert f"-    await expect(run([])).{REWRITE_CID[0]};" in reads[0].stdout
    assert f"+    await expect(run([])).{REWRITE_CID[1]};" in reads[0].stdout
    # The group records it; the kept control note is unchanged.
    [ge] = [g for r in w.st.data["delivery_redrive"]["rounds"]
            for g in r.get("groups") or [] if g.get("pre_sha")][:1]
    assert ge["redecision_changes"] == [ch["commit"]]
    [kept] = [n for n in w.st.data["delivery_redrive"]["pending_controls"]
              if n["key"] == CID]
    assert kept == control
    assert "redecision_changes" not in kept
    # It never ships.
    assert REWRITE_CID[1] not in (w.staging / TEST_FILE).read_text()


def test_a_change_to_another_case_of_the_file_is_not_handed_with_it(
        leerie, tmp_path, monkeypatch):
    """The change altered the file, but not the open case: it is not that
    case's change."""
    w, wk, _control, handed, reads = _drive(
        leerie, tmp_path, monkeypatch, decision="yes",
        rewrite=REWRITE_OTHER)
    ch = w.st.data["conformance"]["_redecisions"][0]["change"]
    diff = subprocess.run(
        ["git", "--git-dir", str(leerie._run_repo(w.st)), "diff",
         ch["pre_sha"], ch["commit"], "--", TEST_FILE],
        capture_output=True, text=True)
    assert f"+    expect(await run([\"a\"])).{REWRITE_OTHER[1]};" in diff.stdout
    [entry] = handed[0]
    assert "redecision_changes" not in entry
    assert reads == []
    assert ("RE-DECISION CHANGE TO A RUN-WRITTEN CASE:"
            not in wk.redrives()[0])


def test_the_break_note_names_the_run_case_and_its_decision(leerie):
    """Every run-written case's note carries its file and its decision: the
    yes that settled it task-required, else its licence; a base test's
    carries none, settled or not."""
    lic = {"file": TEST_FILE, "intent_qid": "q-no", "intent_decision": "no"}
    files = {CID: TEST_FILE}
    note = leerie._redrive_break_note
    assert note(CID, {}, files, kept=True)["run_case"] == {"file": TEST_FILE}
    assert note(CID, {}, files, kept=True, keeps={CID: lic})["run_case"] == {
        "file": TEST_FILE, "intent_qid": "q-no", "intent_decision": "no"}
    assert note(CID, {CID: SETTLED}, files, kept=False)["run_case"] == {
        "file": TEST_FILE, "intent_qid": "intent-contradiction-x",
        "intent_decision": "yes"}
    base = {k: v for k, v in SETTLED.items() if k != "form"}
    assert "run_case" not in note(OTHER, {OTHER: base}, files, kept=True)
    assert "run_case" not in note(OTHER, {}, files, kept=True)
