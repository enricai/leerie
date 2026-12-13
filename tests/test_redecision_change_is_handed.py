"""What the final conformance's re-decision changes in its checkout is kept
and handed to the next fixer of its defects (DESIGN §9 *The final
conformance's verdict is of the tree that ships*; §8 *Delivery re-drive*
rule 8 *A re-decision's own change is handed on*; #964).

The audited run: the re-decision's conformer, asked to "make and commit any
fixes", fixed a regression structurally; its checkout was removed with the
change unread, the re-drive group handed that defect got the defect's words
only and wrote a word-list band-aid the delivery judge failed, and a second
round arrived ~75 minutes later where the discarded change had been.

Real path: `_run_final_conformance`, then `_run_delivery_redrive` with the
real re-decision inside it, over real git, State and run repository; only
`claude_p` is stubbed. The re-decision's conformer edits its checkout and
reports the defect fixed; the re-drive implementer runs the `read_it`
command it is handed in its own tree.
"""
from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path

from tests.test_defect_standing_from_shipped_tree import (
    NEW, _commit, _reported, _restamp, restatement_reply)
from tests.test_redecided_defects_are_redriven import (
    FILLER, GOOD_B, GOOD_N, _edit_line, _pass_and_redrive, _world)
from tests.test_run_final_conformance import _clean_result

REDECIDED = "export const n = 0; // the re-decision's own fix"


def _entries(prompt: str) -> list[dict]:
    """The solution-defect entries of a re-drive note, as rendered."""
    out = []
    dec = json.JSONDecoder()
    i = prompt.find('"kind": "solution_defect"')
    while i != -1:
        obj, end = dec.raw_decode(prompt, prompt.rfind("{", 0, i))
        out.append(obj)
        i = prompt.find('"kind": "solution_defect"', end)
    return out


def _drive(leerie, tmp_path, monkeypatch, *, changes: bool,
           unreadable: bool = False):
    if unreadable:
        # git cannot say what the checkout holds.
        monkeypatch.setattr(leerie, "_commit_checkout_change",
                            lambda *a, **k: None)
    w, wk, m, e = _world(leerie, tmp_path, monkeypatch,
                         [GOOD_B, FILLER, GOOD_N], first_review=[])
    _commit(w, "src/b.ts", "\n".join([GOOD_B, FILLER, NEW["quote"]])
            + "\n// later step\n", "later step")
    # The later step writes NEW's line, so the review of the moved tree is
    # the first to read it (DESIGN §9 *A review made again on a later tree
    # judges only code that changed*; #1148).
    _restamp(w)
    wk.reviews += [[dict(NEW)], []]
    inner = leerie.claude_p
    read: list[subprocess.CompletedProcess] = []
    handed: list[list[dict]] = []

    async def fake(**kw):
        sid = kw.get("sid") or ""
        if sid == "final-conformer-shipped":
            text = (Path(kw["cwd"]) / "src/b.ts").read_text()
            if NEW["quote"] not in text:
                return _clean_result(solution_defects=[])
            if changes:
                (Path(kw["cwd"]) / "src/b.ts").write_text(
                    text.replace(NEW["quote"], REDECIDED))
            return _clean_result(solution_defects=[
                {**_reported(NEW), "fixed": changes}])
        if sid.startswith("delivery-redrive"):
            got = [c for en in _entries(kw["user_prompt"])
                   for c in en.get("redecision_changes") or []]
            handed.append(got)
            for c in got:
                read.append(subprocess.run(
                    c["read_it"].split(), cwd=kw["cwd"],
                    capture_output=True, text=True))
        return await inner(**kw)
    monkeypatch.setattr(leerie, "claude_p", fake)
    wk.fixes[NEW["explanation"]] = _edit_line(w, 2, GOOD_N, "s2: n in range")
    _pass_and_redrive(leerie, w, m, e)
    return w, wk, read, handed


def test_the_redecisions_change_is_kept_and_handed_to_the_fixer(
        leerie, tmp_path, monkeypatch):
    w, wk, read, handed = _drive(leerie, tmp_path, monkeypatch,
                                 changes=True)
    key = leerie._solution_defect_key(_reported(NEW))
    first = w.st.data["conformance"]["_redecisions"][0]
    ch = first["change"]
    # Of the tree it judged, kept in the run's repository, with its fix.
    assert ch["pre_sha"] == first["sha"]
    assert ch["fixed"] == [key]
    assert key in first["residual"]
    diff = subprocess.run(
        ["git", "--git-dir", str(leerie._run_repo(w.st)), "diff",
         ch["pre_sha"], ch["commit"]], capture_output=True, text=True)
    assert diff.returncode == 0
    assert f"-{NEW['quote']}" in diff.stdout
    assert f"+{REDECIDED}" in diff.stdout
    # The fixer handed the defect gets that change, and can read it in its
    # own tree.
    assert handed[0] == [{"read_it": f"git diff {ch['pre_sha']} "
                                     f"{ch['commit']}",
                          "reported_fixed": True}]
    assert "RE-DECISION CHANGE:" in wk.redrives()[0]
    assert read[0].returncode == 0, read[0].stderr
    assert f"+{REDECIDED}" in read[0].stdout
    # The group records what it was handed.
    [ge] = [g for r in w.st.data["delivery_redrive"]["rounds"]
            for g in r.get("groups") or [] if g.get("pre_sha")][:1]
    assert ge["redecision_changes"] == [ch["commit"]]
    # It never ships: the tree the re-drive left holds the group's fix.
    assert REDECIDED not in (w.staging / "src/b.ts").read_text()
    assert GOOD_N in (w.staging / "src/b.ts").read_text()


def test_a_fix_reported_in_other_words_counts_for_the_standing_defect(
        leerie, tmp_path, monkeypatch):
    """The pass leaves NEW standing; a later step moves the tree; the
    re-decision's round fixes it but reports it in its own words, and the
    restatement judge names the standing defect for that row (#789). The
    row is the standing defect's, so its change is reported fixing that
    defect's key, the one the re-drive hands."""
    w, wk, m, e = _world(leerie, tmp_path, monkeypatch,
                         [GOOD_B, FILLER, NEW["quote"]],
                         first_review=[dict(NEW)])
    inner = leerie.claude_p
    handed: list[list[dict]] = []
    reworded = {**_reported(NEW), "fixed": True,
                "concrete_case": "n starts one below the range"}

    async def fake(**kw):
        sid, sk = kw.get("sid") or "", kw.get("schema_key")
        if sid == "final-conformer-shipped":
            p = Path(kw["cwd"]) / "src/b.ts"
            text = p.read_text()
            if NEW["quote"] not in text:
                return _clean_result(solution_defects=[])
            p.write_text(text.replace(NEW["quote"], REDECIDED))
            return _clean_result(solution_defects=[reworded])
        if sk == "restatement_judge":
            return restatement_reply(kw["user_prompt"],
                                     {"reported-0": "defect-0"})
        if sid.startswith("delivery-redrive"):
            handed.append([c for en in _entries(kw["user_prompt"])
                           for c in en.get("redecision_changes") or []])
        return await inner(**kw)
    monkeypatch.setattr(leerie, "claude_p", fake)
    wk.fixes[NEW["explanation"]] = _edit_line(w, 2, GOOD_N, "s2: n in range")
    asyncio.run(leerie._run_final_conformance(w.dir, w.st, w.caps, m, e,
                                              unmet_required_items=[]))
    [standing] = w.st.data["conformance"]["_final"]["residual_defects"]
    _commit(w, "src/c.ts", "export const c = 1;\n", "later step")
    _restamp(w)
    wk.reviews += [[], []]
    asyncio.run(leerie._run_delivery_redrive(w.dir, w.st, w.caps, m, e))
    key = leerie._solution_defect_key(standing)
    first = w.st.data["conformance"]["_redecisions"][0]
    assert first["why"] == "moved"
    assert first["residual"] == [key]
    assert first["change"]["fixed"] == [key]
    assert handed[0] == [{"read_it": f"git diff {first['change']['pre_sha']} "
                                     f"{first['change']['commit']}",
                          "reported_fixed": True}]


def test_a_round_that_changes_nothing_hands_nothing(
        leerie, tmp_path, monkeypatch):
    w, wk, read, handed = _drive(leerie, tmp_path, monkeypatch,
                                 changes=False)
    first = w.st.data["conformance"]["_redecisions"][0]
    assert first["change"] is None
    # It read its checkout and found nothing: no lost change is counted.
    assert "change_unread" not in first
    assert handed[0] == []
    assert "RE-DECISION CHANGE:" not in wk.redrives()[0]
    [ge] = [g for r in w.st.data["delivery_redrive"]["rounds"]
            for g in r.get("groups") or [] if g.get("pre_sha")][:1]
    assert "redecision_changes" not in ge


def test_a_change_that_could_not_be_read_is_counted_not_taken_for_none(
        leerie, tmp_path, monkeypatch):
    w, wk, read, handed = _drive(leerie, tmp_path, monkeypatch,
                                 changes=True, unreadable=True)
    first = w.st.data["conformance"]["_redecisions"][0]
    assert first["change"] is None
    assert first["change_unread"] is True
    assert handed[0] == []
    assert "RE-DECISION CHANGE:" not in wk.redrives()[0]
