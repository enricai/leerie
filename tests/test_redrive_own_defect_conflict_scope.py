"""A conflict stops exactly what it is between: the probe it named and the
lines it located (DESIGN §8 *A defect the group's own lines introduce is
judged, and given back, in the round*: *A conflict stops exactly what it is
between: the probe it named and the lines it located*; #1551, #1480).

Measured (a target repository, TypeScript, leerie 0.113.460): once a round's
transport fix of an item was declared in conflict with the defect its lines
wrote, the conflict's contest was the item's, so two probes of the item
confirmed later — failing on an authentication path whose fix lies in
another module — were never handed for the two rounds left, and the item
ended unmet on exactly them. The rule scopes the contest to the probe it
named and the defect's lines: a later probe failing elsewhere is driven; one
the runner says fails in those lines is not; no round may change those
lines; and a round whose fix of the item still writes its own defect is
rolled back (no second trade, #1480's class).

The end-to-end tests drive the real `_run_delivery_redrive` over
`tests/test_shown_probe_contest.py`'s World (a real git repository, a real
pytest run of the shown probe, the real re-check and ratchet), with the
own-defect contest an earlier round recorded already on the re-drive record.
Stubbed: the implementer (`claude_p`) and, in the no-second-trade test, the
in-round judgment's result (`_own_defect_judge`, a worker's verdict). The
pure tests drive `_failure_sites`, `_redrive_conflict_scope` and
`_redrive_conflict_lines_breach` over real git. Synthetic text.
"""
from __future__ import annotations

import json

from tests.conftest import register_worker_transcript
from tests.conftest import run_git_out as _git
from tests.test_shown_probe_contest import (  # noqa: F401  (fixture import)
    HONEST,
    World,
    _groups,
    _quiet_host,
)

# The conflicted defect: on the base's `conftest.py` first line, a file the
# item's fix (`calc.py`) never needs.
CONF_REL = "conftest.py"
CONF_LINE = "import sys, pathlib"
OTHER_PROBE_KEY = "falsifier:00000000deadbeef"


def _defect(head: str, **kw) -> dict:
    """The contest's defect row, as `_redrive_own_defect_contests` keeps it
    (`_residual_defect_row` plus `key`): typed lines, its code and the tree
    they are of."""
    return {"key": "solution-defect-conf", "kind": "bug",
            "where": f"{CONF_REL}:1", "file": CONF_REL, "line": 1,
            "line_end": 1, "quote": CONF_LINE, "lines_of": head,
            "concrete_case": "the path is put first, shadowing a module",
            "why_ships_a_defect": "no regressions", **kw}


def _contest(head: str, probe_key: str = OTHER_PROBE_KEY, **kw) -> dict:
    return {"item_index": 0, "kind": "own_defect",
            "probe_test_file": "falsify_probe/test_first_probe.py",
            "probe_key": probe_key, "defects": [_defect(head)], "tests": [],
            "round": 1, "group": 0, **kw}


class _Sessions:
    """The monkeypatch a World's `run` is given: the stub implementer it
    sets leaves the transcript a real worker does (a `session_id` event,
    registered), so a re-ask — a breach given back, an own defect handed
    back — resumes it (as `tests/test_round_worker_fixes_its_merge_checks.py`'s
    `_resumable`)."""

    def __init__(self, leerie, monkeypatch, w: World):
        self.L, self.mp, self.run_dir = leerie, monkeypatch, w.st.run_dir

    def setattr(self, obj, name, value, *a, **kw):
        if name == "claude_p":
            inner, L, run_dir = value, self.L, self.run_dir

            async def wrapped(**k):
                out = await inner(**k)
                path = L._worker_log_path(run_dir, k["sid"], k["schema_key"])
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps({"type": "result",
                                            "session_id": f"S-{k['sid']}"})
                                + "\n")
                register_worker_transcript(path)
                return out
            value = wrapped
        return self.mp.setattr(obj, name, value, *a, **kw)


def _seed(w: World, *contests: dict) -> None:
    w.st.data["delivery_redrive"] = {"contested_probes": list(contests)}
    w.st.save()


def _sample(w: World) -> dict:
    return w.st.data["delivery_gate"]["items"][0]["falsifier"]["samples"][0]


def _unmet(w: World) -> list[int]:
    return [u["item_index"] for u in
            w.st.data["delivery_gate"]["unmet_final"]]


# --- the real re-drive path ----------------------------------------------------

def test_a_later_probe_failing_elsewhere_is_driven_and_converges(
        leerie, tmp_path, monkeypatch):
    """The issue's shape: item 0 is in an own-defect conflict recorded by an
    earlier round over another probe; its probe confirmed since fails on
    `calc.py`, which the conflicted lines (`conftest.py:1`) do not touch. It
    is handed to a group, with the conflicted defect on its note; the fix
    makes it pass, the group is kept and the item is met. The contest stays
    on record. On origin/main no group is handed it and the item ends
    unmet."""
    w = World(leerie, tmp_path, pinned=False)
    _seed(w, _contest(w.head))
    w.edits = [lambda w: w.commit({"calc.py": HONEST})]
    rec = w.run(monkeypatch)
    assert len(w.calls) == 1
    [g] = _groups(rec)
    assert g["probes_after"] == {"0": "pass"}
    assert not g.get("rolled_back")
    assert not g.get("conflict_lines_breach")
    prompt = w.calls[0]["prompt"]
    assert "IN CONFLICT:" in prompt and '"conflicted_defects"' in prompt
    # Shown as every prompt shows a defect row, placed on the group's start
    # (DESIGN §9 *A relocation field reaches no prompt*).
    shown = prompt[prompt.index('"conflicted_defects"'):]
    shown = shown[:shown.index("]") + 1]
    assert '"file": "conftest.py"' in shown and '"line": 1' in shown
    assert '"quote"' not in shown and '"lines_of"' not in shown
    assert w.head not in shown and CONF_LINE not in shown
    assert _unmet(w) == []
    assert [c["probe_key"] for c in rec["contested_probes"]] == [
        OTHER_PROBE_KEY]


def test_the_contests_own_probe_stays_stopped(leerie, tmp_path,
                                              monkeypatch):
    """The conflicted part stays stopped: the probe the contest named (the
    same evidence key) is handed to no group, and the item stays unmet."""
    w = World(leerie, tmp_path, pinned=False)
    key = leerie._redrive_probe_key(w.st.data["delivery_gate"]["items"][0])
    assert key.startswith("falsifier:") and key != OTHER_PROBE_KEY
    _seed(w, _contest(w.head, probe_key=key))
    w.edits = [lambda w: w.commit({"calc.py": HONEST})]
    rec = w.run(monkeypatch)
    assert w.calls == []
    assert _groups(rec) == []
    assert _unmet(w) == [0]


def test_a_later_probe_the_runner_places_in_the_conflicted_lines_stays_stopped(
        leerie, tmp_path, monkeypatch):
    """Mode 1 guard: a later probe whose failing run names, in the runner's
    own frames, a line inside the conflicted defect — placed on the commit
    it was confirmed on — is the conflicted part: never handed."""
    w = World(leerie, tmp_path, pinned=False)
    _sample(w).update(confirmed_sha=w.head,
                      failure_sites=[[CONF_REL, 1], ["calc.py", 2]])
    w.st.save()
    _seed(w, _contest(w.head))
    w.edits = [lambda w: w.commit({"calc.py": HONEST})]
    rec = w.run(monkeypatch)
    assert w.calls == []
    assert _groups(rec) == []
    assert _unmet(w) == [0]


def test_a_fix_that_changes_the_conflicted_lines_is_rolled_back(
        leerie, tmp_path, monkeypatch):
    """No round changes the conflicted lines: a handed later probe whose fix
    also rewrites `conftest.py:1` is given the breach back; its worker
    leaves it, so the round is rolled back before anything is measured, the
    line is as it was, and the item stays unmet."""
    w = World(leerie, tmp_path, pinned=False)
    _seed(w, _contest(w.head))
    w.edits = [lambda w: w.commit({
        "calc.py": HONEST,
        CONF_REL: (w.staging / CONF_REL).read_text().replace(
            CONF_LINE, "import pathlib, sys")})]
    rec = w.run(_Sessions(leerie, monkeypatch, w))
    g = _groups(rec)[0]
    assert g["conflict_lines_breach"] == [f"{CONF_REL}:1-1"]
    [asked] = g["commit_breach_reasks"]
    assert asked["breaches"]["conflict_lines_breach"] == [f"{CONF_REL}:1-1"]
    # The worker was given it back: the lines named, as at the round's start.
    [reask] = [c for c in w.calls[1:] if "declared conflict" in c["prompt"]]
    assert f"`{CONF_REL}:1-1`" in reask["prompt"]
    assert g["rolled_back"] is True
    assert "declared conflict" in g["rollback_reason"]
    assert _git(w.staging, "rev-parse", "HEAD") == w.head
    assert (w.staging / CONF_REL).read_text().startswith(CONF_LINE)
    assert _unmet(w) == [0]


def test_an_item_in_conflict_gets_no_second_trade(leerie, tmp_path,
                                                  monkeypatch):
    """#1480's class: the later probe's fix leaves its own defect at other
    lines, and its worker, given it back, answers `fixed` and changes
    nothing. The round is not kept beside the first conflict: it is rolled
    back (`item_in_conflict`), no conflict pair is recorded for a defect no
    kept tree carries, and the probe it was handed is contested too."""
    w = World(leerie, tmp_path, pinned=False)
    _seed(w, _contest(w.head))
    new = {"kind": "bug", "where": "calc.py:2", "file": "calc.py",
           "line": 2, "line_end": 2,
           "concrete_case": "a negative argument is summed as positive",
           "why_ships_a_defect": "no regressions"}
    nkey = leerie._solution_defect_key(new)

    async def judged(leerie_dir, st, caps, models, efforts, staging, rec,
                     vrec, head):
        return {"own": [dict(new)], "reported": [nkey], "at": {}}
    monkeypatch.setattr(leerie, "_own_defect_judge", judged)
    w.edits = [lambda w: w.commit({"calc.py": HONEST})]
    rec = w.run(_Sessions(leerie, monkeypatch, w))
    # Given its own defect back once, in the round; it answered `fixed`.
    assert len(w.calls) == 2 and nkey in w.calls[1]["prompt"]
    g = _groups(rec)[0]
    assert g["probes_after"] == {"0": "pass"}
    assert g["item_conflict_retrade"] == {"items": [0], "defects": [nkey]}
    assert g["rolled_back"] is True
    assert "no second trade" in g["rollback_reason"]
    assert _git(w.staging, "rev-parse", "HEAD") == w.head
    assert [c for c in rec.get("conflicts") or []
            if c.get("own_defect")] == []
    key = leerie._redrive_probe_key(w.st.data["delivery_gate"]["items"][0])
    assert [(c["probe_key"], [d["key"] for d in c["defects"]])
            for c in rec["contested_probes"]] == [
        (OTHER_PROBE_KEY, ["solution-defect-conf"]), (key, [nkey])]
    assert _unmet(w) == [0]


# --- the rule's parts, over real git ---------------------------------------------

def test_failure_sites_read_the_runners_own_paths(leerie):
    paths = {"src/a.ts", "src/b/c.ts", "lib/x.py"}
    msgs = ["Error: boom\n    at f (file:///w/tree-1/src/a.ts:18:7)\n"
            "    at g (/w/tree-1/src/b/c.ts:3:1)\n"
            "    at h (/w/node_modules/dep/index.js:9:2)",
            'lib/x.py:40: AssertionError\n  File "/w/t/lib/x.py", line 41',
            "src/a.ts:18 again"]
    assert leerie._failure_sites(msgs, paths) == [
        ["lib/x.py", 40], ["src/a.ts", 18], ["src/b/c.ts", 3]]
    assert leerie._failure_sites(["no frame here"], paths) == []


def _repo(tmp_path, text: str) -> tuple[list[str], str]:
    r = tmp_path / "r"
    r.mkdir()
    _git(r, "init", "-q", "-b", "main")
    _git(r, "config", "user.email", "t@x")
    _git(r, "config", "user.name", "t")
    (r / "m.py").write_text(text)
    _git(r, "add", "-A")
    _git(r, "commit", "-qm", "c")
    return ["-C", str(r)], _git(r, "rev-parse", "HEAD")


def _commit(git: list[str], rel: str, text: str) -> str:
    root = git[1]
    with open(f"{root}/{rel}", "w") as f:
        f.write(text)
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "c")
    return _git(root, "rev-parse", "HEAD")


M = "a = 1\nb = 2\nbad = 3\nc = 4\nd = 5\n"
BAD = {"key": "k", "kind": "bug", "where": "m.py:3", "file": "m.py",
       "line": 3, "line_end": 3, "quote": "bad = 3"}


def _row(key_dir, sites, sha) -> dict:
    return {"falsifier": {"samples": [{
        "confirmed": True, "failure_sites": sites, "confirmed_sha": sha,
        "probe_saved": {"dir": str(key_dir), "file": "p.py"}}]}}


def test_the_scope_places_the_defect_where_its_code_is(leerie, tmp_path):
    """A site inside the defect's lines stops the probe, a site outside does
    not; the defect is placed on the commit the probe ran on by its code, so
    after lines are added above it the moved line stops and its old number
    does not (#1483's relocation)."""
    git, c1 = _repo(tmp_path, M)
    rows = [{**BAD, "lines_of": c1}]
    contest = {"kind": "own_defect", "probe_key": "falsifier:other",
               "probe_test_file": "x.py", "defects": rows}
    scope = leerie._redrive_conflict_scope
    assert scope(git, [contest], _row(tmp_path, [["m.py", 3]], c1)) == (
        True, rows)
    assert scope(git, [contest], _row(tmp_path, [["m.py", 4]], c1)) == (
        False, rows)
    assert scope(git, [contest], _row(tmp_path, [["n.py", 3]], c1)) == (
        False, rows)
    assert scope(git, [contest], _row(tmp_path, [], c1)) == (False, rows)
    c2 = _commit(git, "m.py", "z = 0\ny = 0\n" + M)
    assert scope(git, [contest], _row(tmp_path, [["m.py", 5]], c2))[0]
    assert not scope(git, [contest], _row(tmp_path, [["m.py", 3]], c2))[0]


def test_the_scope_stops_the_named_probe_and_a_contest_with_no_lines(
        leerie, tmp_path):
    git, c1 = _repo(tmp_path, M)
    (tmp_path / "p.py").write_text("def test_x(): assert 0\n")
    row = _row(tmp_path, [], c1)
    key = leerie._redrive_probe_key(row)
    rows = [{**BAD, "lines_of": c1}]
    named = {"kind": "own_defect", "probe_key": key, "defects": rows}
    assert leerie._redrive_conflict_scope(git, [named], row) == (True, rows)
    # A contest recorded before `probe_key`: its probe by file.
    old = {"kind": "own_defect", "probe_test_file": "p.py", "defects": rows}
    assert leerie._redrive_conflict_scope(git, [old], row)[0] is True
    # No located defect: nothing to scope to, so the whole item.
    bare = {"kind": "own_defect", "probe_key": "falsifier:o",
            "defects": [{"key": "k", "where": "m.py:3"}]}
    assert leerie._redrive_conflict_scope(git, [bare], row) == (True, [])


def test_the_breach_is_a_change_to_the_conflicted_lines(leerie, tmp_path):
    git, c1 = _repo(tmp_path, M)
    note = {"kind": "unmet_item", "conflicted": [{**BAD, "lines_of": c1}]}
    root = git[1]
    breach = leerie._redrive_conflict_lines_breach
    # A change elsewhere in the same file: none.
    c2 = _commit(git, "m.py", M.replace("d = 5", "d = 6"))
    assert breach(root, c1, c2, [note]) == []
    # Its line changed: the breach, in the round start's numbers.
    c3 = _commit(git, "m.py", M.replace("bad = 3", "bad = 30"))
    assert breach(root, c1, c3, [note]) == ["m.py:3-3"]
    # Its line deleted.
    c4 = _commit(git, "m.py", M.replace("bad = 3\n", ""))
    assert breach(root, c1, c4, [note]) == ["m.py:3-3"]
    # Lines added above it move it, and change none of it.
    c5 = _commit(git, "m.py", "z = 0\n" + M)
    assert breach(root, c1, c5, [note]) == []
    # A cause path is its whole file: any change to it.
    whole = {"kind": "unmet_item", "conflicted": [
        {**BAD, "lines_of": c1, "cause_paths": ["m.py"]}]}
    assert breach(root, c1, c2, [whole]) == ["m.py"]
    # No note carries a conflict: nothing read.
    assert breach(root, c1, c3, [{"kind": "unmet_item"}]) == []
