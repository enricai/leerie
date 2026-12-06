"""A located process note carries, per recipient group, only the locations
whose blame owner is in that group; none when no location has an owner there.

Notes are built from real `git blame` over a real staging repository
(`_redrive_location_owners` as the `location_owners` callable) and routed
through `_redrive_route`."""
from __future__ import annotations

from tests.test_process_item_typed_locations import _g

ITEM = "no change swallows errors"
SUBFILES = {"s1": ["svc/a.py"], "s2": ["svc/b.py"]}
CLAIMS = {0: {"kind": "process", "claimed_by": ["s1", "s2"]}}
A2 = {"path": "svc/a.py", "start_line": 2, "end_line": 2}   # s1's line
A3 = {"path": "svc/a.py", "start_line": 3, "end_line": 3}   # conformer's
# (the run's own change, #772: owned by s1, whose diff touches svc/a.py)
B2 = {"path": "svc/b.py", "start_line": 2, "end_line": 2}   # s2's line
A1 = {"path": "svc/a.py", "start_line": 1, "end_line": 1}   # pre-run


def _staging(tmp_path):
    from tests.conftest import init_git_repo
    r = init_git_repo(tmp_path / "st")
    (r / "svc").mkdir()
    for f in ("a", "b"):
        (r / f"svc/{f}.py").write_text("old\n")
    _g(r, "add", ".")
    _g(r, "commit", "-q", "-m", "pre-run")
    for sid, f in (("s1", "a"), ("s2", "b")):
        _g(r, "checkout", "-q", "-b", sid)
        (r / f"svc/{f}.py").write_text("old\nnew\n")
        _g(r, "commit", "-qam", f"{sid} work")
        _g(r, "checkout", "-q", "main")
        _g(r, "merge", "-q", "--no-ff", sid, "-m", f"leerie: integrate {sid}")
    (r / "svc/a.py").write_text("old\nnew\nfix\n")
    _g(r, "commit", "-qam", "conformer fix")
    return r


def _groups(leerie, r, locs, **kw):
    rows = kw.pop("rows", [])
    u = {"item_index": 0, "item": ITEM, "evidence": "e", "by": ["judge"],
         "locations": locs}
    if rows:
        u["by"] = ["judge", "falsifier"]
    notes, _ = leerie._redrive_item_notes(
        [u], CLAIMS, 1, rows, location_owners=lambda ls:
        leerie._redrive_location_owners(r, {}, SUBFILES, ls, _base(r)),
        **kw)
    return notes, leerie._redrive_route(notes, SUBFILES, fallback=[],
                                        pending=[])


def _probe(tmp_path, owners):
    (tmp_path / "p.py").write_text("x\n")
    row = {"item_index": 0, "verdict": "unmet", "by": ["falsifier"],
           "falsifier": {"samples": [{
               "confirmed": True, "lead_sets": [0],
               "probe_saved": {"dir": str(tmp_path), "file": "p.py"},
               "case_name": "c", "assertion_quote": "a", "reason": "r",
               "item_span_quote": "q"}]}}
    return {"rows": [row], "shown_idx": [0],
            "probe_owners": lambda p: owners}


def _base(r):
    return _g(r, "rev-list", "-1", "--grep=^pre-run$", "HEAD")


def _locs(g):
    return [n.get("locations") for n in g["notes"]]


def test_each_group_carries_only_its_own_owned_line(leerie, tmp_path):
    r = _staging(tmp_path)
    _, groups = _groups(leerie, r, [A1, A2, A3, B2])
    by = {tuple(g["members"]): g for g in groups}
    assert _locs(by[("s1",)]) == [[A2, A3]]
    assert _locs(by[("s2",)]) == [[B2]]


def test_no_owned_location_note_carries_none(leerie, tmp_path):
    r = _staging(tmp_path)
    notes, groups = _groups(leerie, r, [A1])
    assert notes == [] and groups == []
    # Handed to both groups by a probe's owners, no group carries a line.
    _, groups = _groups(leerie, r, [A1], **_probe(tmp_path, ["s1", "s2"]))
    assert {tuple(g["members"]) for g in groups} == {("s1",), ("s2",)}
    assert all(not any(_locs(g)) for g in groups)
    # The conformer's line reaches only its owner's group.
    _, groups = _groups(leerie, r, [A1, A3],
                        **_probe(tmp_path, ["s1", "s2"]))
    assert {tuple(g["members"]): _locs(g) for g in groups} == {
        ("s1",): [[A3]], ("s2",): [None]}


def test_probe_routed_note_with_unowned_judge_location_carries_none(
        leerie, tmp_path):
    r = _staging(tmp_path)
    _, groups = _groups(leerie, r, [A1], **_probe(tmp_path, ["s1"]))
    assert [g["members"] for g in groups] == [["s1"]]
    n = groups[0]["notes"][0]
    # The note reached s1 through the probe alone; the judge's line,
    # blamed to a pre-run commit, is owned by no one and is not shown.
    assert n["by"] == ["falsifier"] and n["claimed_by"] == ["s1"]
    assert n.get("locations", []) == [] and n.get("location_owners", []) == []


def test_two_subtasks_lines_in_one_file_split_by_writer(leerie, tmp_path):
    """Line ownership, not file ownership: s1 and s2 each wrote one line of
    the same file and a conformer a third; each group sees only its own,
    and the conformer's line, the run's own change (#772), goes to s1,
    whose production diff holds the file."""
    from tests.conftest import init_git_repo
    f = "svc/shared.py"
    r = init_git_repo(tmp_path / "r")
    (r / "svc").mkdir()
    (r / f).write_text("pre\n")
    _g(r, "add", ".")
    _g(r, "commit", "-q", "-m", "pre-run")
    text = "pre\n"
    for sid in ("s1", "s2"):
        _g(r, "checkout", "-q", "-b", f"sub-{sid}")
        text += f"{sid}line\n"
        (r / f).write_text(text)
        _g(r, "commit", "-qam", f"{sid} work")
        _g(r, "checkout", "-q", "main")
        _g(r, "merge", "-q", "--no-ff", f"sub-{sid}", "-m",
           f"leerie: integrate {sid}")
    (r / f).write_text(text + "fixline\n")
    _g(r, "commit", "-qam", "conformer fix")
    sub = {"s1": [f], "s2": ["svc/other.py"]}

    def loc(n):
        return {"path": f, "start_line": n, "end_line": n}
    u = {"item_index": 0, "item": ITEM, "evidence": "e", "by": ["judge"],
         "locations": [loc(2), loc(3), loc(4)]}
    notes, _ = leerie._redrive_item_notes(
        [u], CLAIMS, 1, [], location_owners=lambda ls:
        leerie._redrive_location_owners(r, {}, sub, ls, _base(r)))
    assert notes[0]["claimed_by"] == ["s1", "s2"]
    groups = leerie._redrive_route(notes, sub, fallback=[], pending=[])
    got = {tuple(g["members"]): _locs(g) for g in groups}
    assert got == {("s1",): [[loc(2), loc(4)]], ("s2",): [[loc(3)]]}
