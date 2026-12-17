"""A solution defect in lines a kept re-drive group wrote to make a required
item's confirmed probe pass is handed with that item and its passing probe,
the probe runs in the fixer's self-check, and a fix of the defect that flips
the probe twice is a conflict (DESIGN §8 *Delivery re-drive* rule 1 *A
defect a kept fix wrote is handed with that fix*, rule 5; #1034).

Before this rule `introduced_by` carried only the defects the introducing
group cleared (`keep_fixed`). In #1034 a kept extra swing made item 5's
confirmed probe pass by loosening one comparison and cleared no defect; the
re-decision then found a new defect at exactly that comparison whose case
was the swing's change reversed. Its note named the swing with an empty
`keep_fixed`, no item 5 and no item 5 probe in the self-check, so the fixer
made the reverse edit, passing every file it was given; only the ratchet a
round later could find the flip, and the rollback's reprieve let the next
swing make the same edit again.
"""
from __future__ import annotations

import json
from pathlib import Path

from tests.source_calls import has_code
from tests.test_defect_standing_from_shipped_tree import _reported
from tests.test_introduced_defect_carries_its_fix import _entry
from tests.test_redecided_defects_are_redriven import (
    FILLER, GOOD_B, GOOD_N, LATE, NEW, _commit, _pass_and_redrive, _world)
from tests.test_redrive_selfcheck_out_of_tree import _fixture, _run

ITEM5 = "bind a varying array whenever steps declare a payloadField"


def _probe(tmp_path: Path, name: str, body: str) -> dict:
    """A confirmed watched sample of a saved probe file (`{sample, sha,
    since}`, as `_ratchet_watch` reads it), read from no held-out set."""
    d = tmp_path / f"probe-{name}"
    (d / "tests").mkdir(parents=True)
    (d / "tests" / f"test_{name}.py").write_text(body)
    return {"sample": {"confirmed": True, "case_id": f"test_{name}",
                       "lead_sets": [],
                       "probe_saved": {"dir": str(d),
                                       "file": f"tests/test_{name}.py"},
                       "case_name": f"test_{name}",
                       "assertion_quote": "assert add(2, 1) == 3",
                       "reason": "add subtracted"},
            "sha": "c0ffee", "since": "r6g0"}


def test_the_author_of_a_defects_lines_names_the_items_it_made_pass(
        leerie, tmp_path, monkeypatch):
    """#980's real flow (round 1's kept commit writes NEW's line), with
    round 1's probes reading item 0 `pass` and item 1 `fail`: blame on the
    real run repository names round 1, and its `keep_items` is [0] — the
    item whose probe it turned to pass, not the one still failing."""
    w, wk, m, e = _world(leerie, tmp_path, monkeypatch,
                         [LATE["quote"], FILLER, GOOD_N],
                         first_review=[dict(LATE)])

    def late_fix() -> None:
        if LATE["quote"] in (w.staging / "src/b.ts").read_text():
            _commit(w, "src/b.ts",
                    "\n".join([GOOD_B, FILLER, NEW["quote"]]) + "\n",
                    "s2: late fixed, n written")
    wk.fixes[LATE["explanation"]] = late_fix

    def new_fix() -> None:
        lines = (w.staging / "src/b.ts").read_text().splitlines()
        lines[2] = GOOD_N
        _commit(w, "src/b.ts", "\n".join(lines) + "\n", "s2: n")
    wk.fixes[NEW["explanation"]] = new_fix
    wk.reviews += [[dict(NEW)], [], [], []]
    _pass_and_redrive(leerie, w, m, e)

    rec = w.st.data["delivery_redrive"]
    new_key = leerie._solution_defect_key(_reported(NEW))
    r1 = rec["rounds"][0]["groups"][0]
    assert not r1.get("rolled_back")
    # The judgment's row of NEW, as the conformer reported it.
    row = _reported(NEW)
    assert rec["defects_introduced"][new_key][0]["round"] == 1
    r1["probes_after"] = {"0": "pass", "1": "fail"}
    got = leerie._redrive_defect_introduced_by(w.st, rec, row,
                                               r1["post_sha"])
    assert [(a["round"], a["group"], a["keep_items"]) for a in got] == [
        (1, 0, [0])]
    # A group whose probe still fails made no item hold.
    r1["probes_after"] = {"0": "fail"}
    got = leerie._redrive_defect_introduced_by(w.st, rec, row,
                                               r1["post_sha"])
    assert [a["keep_items"] for a in got] == [[]]


def test_the_next_fixer_is_handed_the_item_with_the_defect(
        leerie, tmp_path, monkeypatch):
    """The whole real flow: round 1's kept commit fixes LATE, writes NEW's
    line and makes item 0's probe pass (its probe measurement, which this
    harness has no runner for, stands in as round 1's `probes_after`). The
    judgment records round 1 as NEW's author with `keep_items` [0], and
    round 2's NEW entry carries item 0's words with a KEEP ITEMS paragraph.
    Item 0 has no watched probe here, so nothing is placed in a self-check
    (`keep_passing` empty)."""
    w, wk, m, e = _world(leerie, tmp_path, monkeypatch,
                         [LATE["quote"], FILLER, GOOD_N],
                         first_review=[dict(LATE)])
    w.st.data["required_items"] = [ITEM5]
    w.st.save()

    def late_fix() -> None:
        if LATE["quote"] in (w.staging / "src/b.ts").read_text():
            _commit(w, "src/b.ts",
                    "\n".join([GOOD_B, FILLER, NEW["quote"]]) + "\n",
                    "s2: late fixed, n written")
            # Round 1's entry is in the record before its worker runs; its
            # verdict writes `probes_after` only from a probe it measured.
            ge = w.st.data["delivery_redrive"]["rounds"][-1]["groups"][-1]
            ge["probes_after"] = {"0": "pass"}
    wk.fixes[LATE["explanation"]] = late_fix

    def new_fix() -> None:
        lines = (w.staging / "src/b.ts").read_text().splitlines()
        lines[2] = GOOD_N
        _commit(w, "src/b.ts", "\n".join(lines) + "\n", "s2: n")
    wk.fixes[NEW["explanation"]] = new_fix
    wk.reviews += [[dict(NEW)], [], [], []]
    _pass_and_redrive(leerie, w, m, e)

    rec = w.st.data["delivery_redrive"]
    new_key = leerie._solution_defect_key(_reported(NEW))
    r1 = rec["rounds"][0]["groups"][0]
    assert r1["probes_after"] == {"0": "pass"} and not r1.get("rolled_back")
    assert [a["keep_items"] for a in rec["defects_introduced"][new_key]] == [
        [0]]
    first_redecision = next(
        x for x in w.st.data["conformance"]["_redecisions"]
        if new_key in (x.get("new_defects") or []))
    assert first_redecision["introduced_by"] == {
        new_key: [{"round": 1, "group": 0, "keep_items": [0]}]}
    first, second = wk.redrives()
    assert "KEEP ITEMS:" not in first
    entry = _entry(second, NEW["explanation"])
    assert entry["keep_items"] == [{"item": ITEM5, "keep_passing": []}]
    assert second.index("INTRODUCED BY:") < second.index("KEEP ITEMS:")


def test_the_note_carries_the_items_words_and_passing_probe(leerie,
                                                           tmp_path):
    """The defect's note entry holds item 5's words and its watched,
    passing probe as a case to keep, and the KEEP ITEMS paragraph says the
    defect and the item are both required of those lines."""
    watched = {5: [_probe(tmp_path, "five", "def test_five():\n    pass\n")]}
    normalized = [{"item": f"item {i}"} for i in range(5)] + [{"item": ITEM5}]
    intro = [{"round": 6, "group": 0, "pre_sha": "461abac",
              "post_sha": "2ccc610", "keep_fixed": [], "keep_items": [5]}]
    keep = leerie._redrive_defect_keep_items(intro, watched, normalized,
                                             set(), None)
    assert keep == [{"item_index": 5, "item": ITEM5, "probes": [{
        "dir": str(tmp_path / "probe-five"), "file": "tests/test_five.py",
        "case_name": "test_five", "assertion_quote": "assert add(2, 1) == 3",
        "reason": "add subtracted", "passes_on": "c0ffee"}]}]
    note = {"kind": "solution_defect", "key": "solution-defect-7faefcb4",
            "defect_kind": "missing_guard", "where": "src/bind.ts:40",
            "file": "src/bind.ts", "concrete_case": "frozen whenever any "
            "payloadField existed", "why": "too loose",
            "introduced_by": intro, "keep_items": keep}
    text = leerie._redrive_note([note], rnd=7, merged=[], held_names=[],
                                defect_shape="", selfcheck=None)
    arr, _ = json.JSONDecoder().raw_decode(text[text.index("\n[") + 1:])
    [e] = arr
    assert e["keep_items"] == [{"item": ITEM5, "keep_passing": [{
        "test_file": "tests/test_five.py", "case": "test_five",
        "assertion": "assert add(2, 1) == 3", "passes_on": "c0ffee"}]}]
    # The paragraph comes after INTRODUCED BY and demands both, never one.
    assert text.index("INTRODUCED BY:") < text.index("KEEP ITEMS:")
    para = text[text.index("KEEP ITEMS:"):].split("\n\n", 1)[0]
    assert "are required of the same lines" in para
    assert "is no fix, and is rolled back" in para
    # No keep items: no paragraph.
    bare = {k: v for k, v in note.items() if k != "keep_items"}
    assert "KEEP ITEMS:" not in leerie._redrive_note(
        [bare], rnd=7, merged=[], held_names=[], defect_shape="",
        selfcheck=None)


def test_the_kept_items_probe_runs_in_the_fixers_self_check(leerie,
                                                           tmp_path):
    """The real self-check command, given the keep probe as a control: on
    the tree the obvious fix leaves (the item's behaviour undone) it fails
    on that probe; with the item kept it passes. The probe reads no
    `probes_after`: it is not among the self-check's probes."""
    repo, st, _sets = _fixture(tmp_path)
    w5 = _probe(tmp_path, "five",
                "from calc import add\n\n"
                "def test_five():\n    assert add(2, 1) == 3\n")
    note = {"kind": "solution_defect", "key": "k", "keep_items": [{
        "item_index": 5, "item": ITEM5,
        "probes": [{"dir": w5["sample"]["probe_saved"]["dir"],
                    "file": "tests/test_five.py", "case_name": "test_five",
                    "assertion_quote": "", "reason": "",
                    "passes_on": "c0ffee"}]}]}
    sets = leerie._redrive_keep_probe_sets([note], [])
    assert sets == [{"index": "keep-i5-0", "item_index": 5,
                     "dir": w5["sample"]["probe_saved"]["dir"],
                     "defect_files": [], "control_files": [
                         "tests/test_five.py"], "support_files": []}]
    # A file the group's own probe already places is not placed twice.
    assert leerie._redrive_keep_probe_sets(
        [note], ["tests/test_five.py"]) == []
    sc = leerie._selfcheck_prepare(st, dict(leerie.DEFAULT_CAPS), repo, [],
                                   "delivery-redrive-r7-g0", probes=sets)
    assert sc["probes"] == {}
    cfg = json.loads(Path(sc["dir"], "config.json").read_text())
    assert cfg["run_files"] == ["tests/test_five.py"]
    # The fixture's calc subtracts: the item's behaviour undone.
    r = _run(sc["command"], cwd=repo)
    assert r.returncode == 1 and "1 failed" in r.stdout, r.stdout
    (repo / "calc.py").write_text("def add(a, b):\n    return a + b\n")
    r = _run(sc["command"], cwd=repo)
    assert r.returncode == 0 and "1 passed" in r.stdout, r.stdout


def test_a_defect_fix_that_flips_its_items_probe_twice_is_a_conflict(
        leerie, tmp_path):
    """The defect against item 5's flipped probe is a trade pair; the first
    meeting records it, the second is a rule 5 conflict naming both, and
    the defect is then not driven again (`_redrive_conflicted`)."""
    w5 = _probe(tmp_path, "five", "def test_five():\n    pass\n")
    other = _probe(tmp_path, "six", "def test_six():\n    pass\n")
    live = [{"kind": "solution_defect", "key": "sd-7f",
             "introduced_by": [{"round": 6, "group": 0,
                                "keep_items": [5]}]},
            {"kind": "solution_defect", "key": "sd-other"},
            {"kind": "unmet_item", "item_index": 6}]
    keeps = leerie._redrive_defect_keeps(live)
    assert keeps == {"sd-7f": [5]}
    pk = leerie._redrive_probe_key({"falsifier": {"samples": [
        w5["sample"]]}})
    assert pk.startswith("falsifier:")
    met = leerie._redrive_defect_probe_pairs(
        keeps, {5: [w5["sample"]], 6: [other["sample"]]})
    # Item 6's flip is no trade of this defect: its lines carry item 5 only.
    assert met == [{"defect_key": "sd-7f", "item_index": 5,
                    "probe_key": pk, "case_id": "test_five"}]
    rec: dict = {"conflicts": []}
    trade: set = set()
    assert leerie._redrive_defect_conflicts(rec, met, trade, rnd=7) == set()
    assert rec["trade_pairs"] == [["sd-7f", f"5:{pk}"]]
    assert rec["conflicts"] == []
    assert leerie._redrive_defect_conflicts(rec, met, trade, rnd=9) == {
        "sd-7f"}
    [c] = rec["conflicts"]
    assert c["pairs"] == [["sd-7f", f"5:{pk}"]] and c["round"] == 9
    assert "solution defect sd-7f" in c["reason"]
    assert "required item 5's confirmed probe case test_five" in c["reason"]
    assert c["reason"] in [x["reason"] for x in leerie._redrive_conflicts(rec)]
    assert leerie._redrive_conflicted(rec) == {"sd-7f"}
    # A third meeting adds no second conflict.
    assert leerie._redrive_defect_conflicts(rec, met, trade, rnd=10) == set()
    assert len(rec["conflicts"]) == 1


def test_the_drive_and_rollback_paths_wire_the_rule(leerie):
    """The group's drive records its defects' keep items and builds the
    keep sets into its self-check and fingerprints; its own rollback and a
    flip rollback pair the defect with the flipped probe; a conflicted
    defect gets no reprieve and is not offered again."""
    import inspect
    src = inspect.getsource(leerie._run_delivery_redrive)
    assert 'ge["handed_defect_keeps"] = defect_keeps' in src
    assert "for s_ in [*shown, *probe_sets, *keep_sets]" in src
    assert "shown, [*probe_sets, *keep_sets],\n" in src
    assert "key in rec[\"defects_driven\"] or key in conflicted" in src
    assert 'ge_.get("handed_defect_keeps") or {}, flipped_by)' in src
    verdict = inspect.getsource(leerie._redrive_group_verdict)
    assert has_code(verdict, """dvp = _redrive_defect_probe_pairs(
        _redrive_defect_keeps(live),
        _ratchet_flipped_samples(rat, _ratchet_watch(st)))""")
    assert ('if n.get("key") not in conflicted_defects],') in verdict
