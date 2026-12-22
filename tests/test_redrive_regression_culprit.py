"""A regression is owned by the commit that made it (DESIGN §8 *Delivery
re-drive* rule 2, *A regression is owned by the commit that made it*; #1453).

A failing control, an existing test's case failing in its base form, and a
process item's confirmed probe all passed on the run's own start. #1431 made
the control's owner the run's commit that turned it, found by bisection; the
other two kept a guess. A base-form note was routed by `exercised: [file]`,
its own test file, which no subtask's diff ever holds (`_redrive_routable`),
so it always fell to the defect claimers, else every subtask in plan order —
where the first group's no-change turn closes it for the rest (rule 3 *A turn
is taken once*). A process item's probe was routed by the JS/TS import graph,
else to every subtask with a change.

The first test drives the real culprit search over a real git history with
a real pytest base-form run under B* (`_confirm_against_base`), confined as
a measurement is; the rest drive the real `_run_delivery_redrive` over
`test_delivery_redrive`'s World with only the measurement at a commit and
the workers stubbed.
"""
from __future__ import annotations

import asyncio

from tests.conftest import run_git_cwd_first_stdout as _git
from tests.test_existing_behaviour_base_form import CASES, LIB, SPENT
from tests.test_existing_behaviour_base_form import World as BaseFormWorld
from tests.test_existing_behaviour_base_form import _quiet  # noqa: F401

PIN = "tests/test_cases.py"


# === the real culprit of a base-form case ===================================

def test_the_commit_that_broke_a_pinned_case_is_found_by_measuring_it(
        leerie, tmp_path):
    """Three commits after the run's start: s1 changes `calc.py`, s2 changes
    `lib.py` so `spend()` returns 2 and drops the case pinning 5, s3 changes
    `calc.py` again. The base form of `tests/test_cases.py` fails on the head;
    measuring it alone on the commits between names s2's, whose files are
    `lib.py` — never the test file itself."""
    w = BaseFormWorld(leerie, tmp_path)
    w.commit({"calc.py": "def add(a, b):\n    return a + b\n"}, "s1")
    s2 = w.commit({"lib.py": SPENT,
                   PIN: CASES.split("\n\ndef test_spends")[0] + "\n"}, "s2")
    head = w.commit({"calc.py": "def add(a, b):\n    return b + a\n"}, "s3")
    rec = w.check()
    cases = sorted(r["id"] for r in rec["changed"])
    assert len(cases) == 1 and "test_spends_the_whole_budget" in cases[0]
    got = asyncio.run(leerie._redrive_culprit_files(
        w.staging, w.base, head, leerie._redrive_base_form_fails(
            w.st, w.caps, w.staging, PIN, cases), what="base form"))
    assert got == ["lib.py"]
    assert leerie._redrive_commit_files(w.staging, s2) == ["lib.py"]
    # The note goes to the subtask whose diff holds that file, alone.
    note = leerie._redrive_base_form_note(
        PIN, [{"id": c, "message": "m"} for c in cases], w.base)
    assert "exercised" not in note
    groups = leerie._redrive_route(
        [{**note, "exercised": got}],
        {"s1": ["calc.py"], "s2": ["lib.py"], "s3": ["calc.py", "x.py"]},
        fallback=[], pending=[])
    assert [g["members"] for g in groups] == [["s2"]]


# === the re-drive routes a base-form note to its culprit ====================

def _base_form_world(leerie, tmp_path, monkeypatch, measured: list,
                     verdict=None):
    """`test_base_form_redrive`'s World: one existing test file whose case
    fails in its base form until `src/a.ts` says PINNED. At a commit, the
    base form fails once `src/b.ts` carries s2's work (s2's merge broke it),
    unless `verdict` answers instead."""
    from tests.test_base_form_redrive import CASE_A, _world
    w = _world(leerie, tmp_path, monkeypatch)

    async def confirm(st, caps, *, base_sha, candidates, **kw):
        measured.append(base_sha)
        if verdict is not None:
            return verdict(candidates)
        broke = "work" in _git(w.staging, "show", f"{base_sha}:src/b.ts")
        return {"pre_existing" if broke else "new": list(candidates)}
    monkeypatch.setattr(leerie, "_confirm_against_base", confirm)
    real = leerie.resolve_blt
    monkeypatch.setattr(leerie, "resolve_blt",
                        lambda root: {**real(root), "test": "run-tests"})
    w.case = CASE_A
    return w


def test_a_base_form_note_goes_to_the_subtask_whose_merge_broke_it(
        leerie, tmp_path, monkeypatch):
    """s1 is first in plan order and changed nothing the case reaches; s2's
    merge broke it. Before, the note went to s1 first (its own test file
    names no subtask), and s1's turn closed it for s2."""
    measured: list = []
    w = _base_form_world(leerie, tmp_path, monkeypatch, measured)
    s1_merge = _git(w.staging, "rev-parse", "HEAD~1")
    w.edits = [lambda w: w.write("export const a = 1; // PINNED\n")]
    w.run()
    rd = w.st.data["delivery_redrive"]["rounds"][0]
    assert [g["members"] for g in rd["groups"]] == [["s2"]]
    assert w.calls[0]["prompt"].startswith("Execute subtask `s2`.")
    # Measured alone, on the one commit between the start and the head.
    assert measured == [s1_merge]


def test_a_base_form_note_with_no_measured_culprit_takes_the_fallback(
        leerie, tmp_path, monkeypatch):
    """A step with no verdict names no owner: the note goes where every
    unowned note goes — no defect claimers here, so every subtask."""
    measured: list = []
    w = _base_form_world(leerie, tmp_path, monkeypatch, measured,
                         verdict=lambda cands: {"no_verdict": list(cands)})
    w.edits = [lambda w: w.write("export const a = 1; // other\n"),
               lambda w: w.write("export const a = 1; // PINNED\n")]
    w.run()
    rd = w.st.data["delivery_redrive"]["rounds"][0]
    assert [g["members"] for g in rd["groups"]] == [["s1"], ["s2"]]


# === a process item's probe =================================================

def _probe_fails(leerie, monkeypatch, staging, verdict_at, seen):
    async def verdicts(st, caps, staging_, probes, label, *, rev):
        seen.append(rev)
        return {p_["item_index"]: verdict_at(rev) for p_ in probes}
    monkeypatch.setattr(leerie, "_redrive_probe_verdicts", verdicts)
    return leerie._redrive_probe_fails(
        None, {}, staging, 0, {"dir": "/p", "file": "p.test.ts"})


def _history(tmp_path):
    from tests.test_delivery_redrive import _repo
    repo, base = _repo(tmp_path)
    shas = []
    for i, rel in enumerate(("src/a.ts", "src/b.ts", "src/a.ts")):
        (repo / rel).write_text((repo / rel).read_text() + f"// {i}\n")
        _git(repo, "commit", "-qam", f"c{i}")
        shas.append(_git(repo, "rev-parse", "HEAD"))
    return repo, base, shas


def test_a_process_probe_is_owned_by_the_commit_that_turned_it(
        leerie, tmp_path, monkeypatch):
    repo, base, shas = _history(tmp_path)
    seen: list = []
    fails = _probe_fails(leerie, monkeypatch, repo,
                         lambda rev: "fail" if rev in shas[1:] else "pass",
                         seen)
    got = asyncio.run(leerie._redrive_culprit_files(
        repo, base, shas[-1], fails, what="probe", start_passes=False))
    assert got == ["src/b.ts"]
    # The start first, then the bisection.
    assert seen[0] == base
    subfiles = {"s1": ["src/a.ts"], "s2": ["src/b.ts"]}
    assert leerie._redrive_probe_owners(got, subfiles, {}) == ["s2"]


def test_a_probe_failing_on_the_start_names_no_commit(
        leerie, tmp_path, monkeypatch):
    """A process item's probe may assert what the start never had: no
    commit turned it, so it is owned the way the whole change is."""
    repo, base, shas = _history(tmp_path)
    seen: list = []
    fails = _probe_fails(leerie, monkeypatch, repo, lambda rev: "fail", seen)
    got = asyncio.run(leerie._redrive_culprit_files(
        repo, base, shas[-1], fails, what="probe", start_passes=False))
    assert got == [] and seen == [base]
    subfiles = {"s1": ["src/a.ts"], "s2": ["src/b.ts"], "s3": []}
    assert leerie._redrive_probe_owners(got, subfiles, {}) == ["s1", "s2"]
