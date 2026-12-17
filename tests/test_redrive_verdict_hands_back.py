"""A round's own result is given back to its worker, in the round, and the
costliest check of its commit is the verdict's last step (DESIGN §8 *A
round's worker sees the existing test cases its commit broke*, *A defect the
group's own lines introduce is judged, and given back, in the round*; §6 *A
delivery re-drive group whose drive is on record is continued*; #1314).

Measured on a target repository's runs: the whole-suite judgment of a
round's own defects ran on 16 commits its verdict then rolled back (8.3 of
18.5 judged hours), and 7 of 11 rounds rolled back were rolled back for
existing test cases their commit broke that no one ever showed the worker.

The real re-drive loop, verdict, hand-back, continuation and resume over a
real git run repository (`tests/test_redecided_defects_are_redriven.py`'s
world): the worker, the reviews and which cases a commit breaks (a line
naming BREAK1 breaks CASE, BREAK2 OTHER) are scripted. Synthetic text.
"""
from __future__ import annotations

import asyncio

import pytest

from tests.conftest import run_git_cwd_first_stdout as _git
from tests.test_defect_standing_from_shipped_tree import _reported
from tests.test_redecided_defects_are_redriven import (
    FILLER, GOOD_B, GOOD_N, LATE, NEW, _commit, _pass_and_redrive, _world)
from tests.test_round_charge_pause import _pause_like_main
from tests.test_round_worker_fixes_its_merge_checks import _resumable

CASE = "src/pinned.test.ts :: keeps b"
OTHER = "src/pinned.test.ts :: keeps c"


def _setup(leerie, tmp_path, monkeypatch, *, third: str, on_broken=None,
           new_fix=None, reviews=None):
    """LATE's fix writes `third` as b.ts's third line. A line naming BREAK
    breaks CASE (BREAK2: OTHER) in the base-form check of the round."""
    w, wk, m, e = _world(leerie, tmp_path, monkeypatch,
                         [LATE["quote"], FILLER, GOOD_N],
                         first_review=[dict(LATE)])
    w.caps["subtask_redrive_rounds"] = 1
    w.st.data["redrive_rounds"] = {"s2": 0}
    w.st.save()
    events: list[tuple[str, str]] = []

    def put(line: str) -> None:
        lines = (w.staging / "src/b.ts").read_text().splitlines()
        lines[2] = line
        _commit(w, "src/b.ts", "\n".join(lines) + "\n", "s2: " + line[:20])

    def late_fix() -> None:
        if LATE["quote"] in (w.staging / "src/b.ts").read_text():
            _commit(w, "src/b.ts", "\n".join([GOOD_B, FILLER, third]) + "\n",
                    "s2: late fixed")
    wk.fixes[LATE["explanation"]] = late_fix
    if on_broken:
        wk.fixes["Your commit broke the test case(s) below"] = (
            lambda: on_broken(put, events))
    if new_fix:
        wk.fixes[NEW["explanation"]] = lambda: new_fix(put, events)
    wk.reviews += (reviews or []) + [[] for _ in range(8)]
    real = leerie._base_form_regressions

    async def base_form(st, caps, staging, before, **kw):
        out = await real(st, caps, staging, before, **kw)
        text = _git(staging, "show", "HEAD:src/b.ts")
        if kw.get("reach_of"):
            for mark, case in (("BREAK1", CASE), ("BREAK2", OTHER)):
                if mark in text:
                    out["changed"] = [*out["changed"], {
                        "id": case, "file": "src/pinned.test.ts",
                        "message": "AssertionError: expected 3 to be 4"}]
            events.append(("checked", _git(staging, "rev-parse", "HEAD")))
        return out
    monkeypatch.setattr(leerie, "_base_form_regressions", base_form)
    redecide = leerie._redecide_every_repository

    async def judge(*a, **kw):
        if (w.st.data["delivery_redrive"] or {}).get("in_flight"):
            events.append(("judged", _git(w.staging, "rev-parse", "HEAD")))
        return await redecide(*a, **kw)
    monkeypatch.setattr(leerie, "_redecide_every_repository", judge)
    seen = _resumable(leerie, monkeypatch, w.st.run_dir)
    return w, wk, m, e, seen, events


def _group(w) -> dict:
    return w.st.data["delivery_redrive"]["rounds"][0]["groups"][0]


def _judged(events):
    return [s for k, s in events if k == "judged"]


def test_a_round_a_check_rejects_is_never_judged(leerie, tmp_path,
                                                 monkeypatch):
    """The commit breaks CASE: the round is shown it once, in its own
    session, leaves it broken and is rolled back — never judged."""
    w, wk, m, e, seen, ev = _setup(leerie, tmp_path, monkeypatch,
                                   third="export const n = 0; // BREAK1")
    start = _git(w.staging, "rev-parse", "HEAD")
    _pass_and_redrive(leerie, w, m, e)
    g = _group(w)
    assert g["rolled_back"] and g["base_form_changed"] == [CASE]
    assert _judged(ev) == []
    [asked] = g["broken_case_reasks"]
    assert asked == {"post_sha": g["post_sha"], "cases": [CASE]}
    [back] = [c for c in seen
              if c["sid"].startswith("delivery-redrive-r1-g0-broken")]
    assert back["resume"] == "S-delivery-redrive-r1-g0"
    assert CASE in back["prompt"]
    assert "expected 3 to be 4" in back["prompt"]
    assert _git(w.staging, "rev-parse", "HEAD") == start


def test_a_broken_case_is_repaired_in_the_round(leerie, tmp_path,
                                                monkeypatch):
    """Shown CASE, the worker repairs it: the round is kept on the repair's
    commit, judged there and only there."""
    def fix(put, ev):
        put(GOOD_N)
    w, wk, m, e, seen, ev = _setup(
        leerie, tmp_path, monkeypatch, on_broken=fix,
        third="export const n = 0; // BREAK1")
    _pass_and_redrive(leerie, w, m, e)
    g = _group(w)
    head = _git(w.staging, "rev-parse", "HEAD")
    assert not g.get("rolled_back"), g.get("rollback_reason")
    assert g["post_sha"] == head and not g.get("base_form_changed")
    assert _judged(ev) == [head]
    assert g["judged_in_round"]["sha"] == head
    assert w.st.data["redrive_rounds"] == {"s2": 1}


def test_each_case_is_shown_once_and_another_break_is_shown_too(
        leerie, tmp_path, monkeypatch):
    """A repair that breaks another case is shown that one too; a case
    shown once is never shown again, so the round ends rolled back."""
    turn = iter(["export const n = 0; // BREAK2",
                 "export const n = 0; // BREAK1"])
    w, wk, m, e, seen, ev = _setup(
        leerie, tmp_path, monkeypatch,
        on_broken=lambda put, ev: put(next(turn)),
        third="export const n = 0; // BREAK1")
    _pass_and_redrive(leerie, w, m, e)
    g = _group(w)
    assert [a["cases"] for a in g["broken_case_reasks"]] == [[CASE], [OTHER]]
    assert g["rolled_back"] and _judged(ev) == []


@pytest.mark.covers("cap:broken_case_reasks")
def test_the_hand_backs_stop_at_the_cap(leerie, tmp_path, monkeypatch):
    """With `broken_case_reasks` at 1, a repair that breaks another case is
    never shown it: the round is rolled back after its one hand-back."""
    w, wk, m, e, seen, ev = _setup(
        leerie, tmp_path, monkeypatch,
        on_broken=lambda put, ev: put("export const n = 0; // BREAK2"),
        third="export const n = 0; // BREAK1")
    w.caps["broken_case_reasks"] = 1
    _pass_and_redrive(leerie, w, m, e)
    g = _group(w)
    assert [a["cases"] for a in g["broken_case_reasks"]] == [[CASE]]
    assert g["rolled_back"] and g["base_form_changed"] == [OTHER]
    assert _judged(ev) == []


def _resume(leerie, w, m, e, tmp_path):
    _pause_like_main(leerie, w, "rate_limit")
    w.st.release_lock()
    w.st = leerie.State(tmp_path / "state", "run-r", repo_root=w.repo)
    assert w.st.load()
    asyncio.run(leerie._run_delivery_redrive(w.dir, w.st, w.caps, m, e))


@pytest.mark.parametrize("kind", ["broken", "defect"])
def test_a_hand_back_cut_off_is_continued_with_its_note(
        leerie, tmp_path, monkeypatch, kind):
    """The stopped process took the session along: the group is continued by
    a fresh one, on the repair's commit, with the hand-back's note."""
    cut = {"n": 0}

    def fix(put, ev):
        cut["n"] += 1
        if cut["n"] == 1:
            put(GOOD_N)
            raise leerie.RateLimitedExit(None, "rate limited")
    broken = kind == "broken"
    w, wk, m, e, seen, ev = _setup(
        leerie, tmp_path, monkeypatch,
        third="export const n = 0; // BREAK1" if broken else NEW["quote"],
        on_broken=fix if broken else None,
        new_fix=None if broken else fix,
        reviews=[] if broken else [[dict(NEW)]])
    with pytest.raises(leerie.RateLimitedExit):
        _pass_and_redrive(leerie, w, m, e)
    repaired = _git(w.staging, "rev-parse", "HEAD")
    _resume(leerie, w, m, e, tmp_path)
    g = _group(w)
    last = [c for c in seen if c["sid"].startswith("delivery-redrive")][-1]
    assert last["sid"] == "delivery-redrive-r1-g0-cont1"
    assert last["resume"] is None
    assert (CASE if broken else NEW["explanation"]) in last["prompt"]
    assert not g.get("rolled_back"), g.get("rollback_reason")
    assert g["post_sha"] == repaired == _git(w.staging, "rev-parse", "HEAD")
    assert len(g["broken_case_reasks" if broken
                 else "own_defect_reasks"]) == 1
    assert not w.st.data["delivery_redrive"].get("conflicts")


def test_a_verdict_resumed_hands_back_to_a_fresh_session(
        leerie, tmp_path, monkeypatch, capsys):
    """Stopped in the judgment, after the drive: the session is gone when
    the resumed verdict finds the own defect, and its worker is shown it all
    the same — by the finish itself, which records the stop as a
    continuation does (DESIGN §6; #1329: the finish raised for want of it,
    and its hand-back was continued as a second resume that recorded the
    pause as a process end)."""
    w, wk, m, e, seen, ev = _setup(
        leerie, tmp_path, monkeypatch, third=NEW["quote"],
        new_fix=lambda put, ev: put(GOOD_N), reviews=[[dict(NEW)]])
    real, n = leerie._redecide_every_repository, {"n": 0}

    async def cut(*a, **kw):
        got = await real(*a, **kw)
        if (w.st.data["delivery_redrive"] or {}).get("in_flight"):
            n["n"] += 1
            if n["n"] == 1:
                raise leerie.RateLimitedExit(None, "rate limited")
        return got
    monkeypatch.setattr(leerie, "_redecide_every_repository", cut)
    with pytest.raises(leerie.RateLimitedExit):
        _pass_and_redrive(leerie, w, m, e)
    capsys.readouterr()
    _resume(leerie, w, m, e, tmp_path)
    out = capsys.readouterr()
    g = _group(w)
    assert g["continued"] == ["rate_limit"]
    assert "finishing its verdict raised" not in out.out + out.err
    assert "its drive is on record" not in out.out + out.err
    [reask] = g["own_defect_reasks"]
    key = leerie._solution_defect_key(_reported(NEW))
    assert reask["defects"] == [key]
    assert reask["answers"] == {key: {"answer": "fixed"}}
    last = [c for c in seen if c["sid"].startswith("delivery-redrive")][-1]
    assert last["sid"] == "delivery-redrive-r1-g0-cont1"
    assert last["resume"] is None and NEW["explanation"] in last["prompt"]
    assert GOOD_N in (w.staging / "src/b.ts").read_text()
    assert g["post_sha"] == _git(w.staging, "rev-parse", "HEAD")


def test_the_round_is_named_among_the_writers(leerie, tmp_path, monkeypatch):
    """The group in flight, judged in its round, is a writer of its own
    defect — once, though both its drive and its kept record name it."""
    made = []
    real = leerie._redrive_defect_introduced_by

    def spy(*a):
        got = real(*a)
        made.append(got)
        return got
    monkeypatch.setattr(leerie, "_redrive_defect_introduced_by", spy)
    w, wk, m, e, seen, ev = _setup(
        leerie, tmp_path, monkeypatch, third=NEW["quote"],
        new_fix=lambda put, ev: put(GOOD_N), reviews=[[dict(NEW)]])
    _pass_and_redrive(leerie, w, m, e)
    assert any(x.get("in_round") and (x["round"], x["group"]) == (1, 0)
               for got in made for x in got), made
    assert all(len({(x["round"], x["group"]) for x in got}) == len(got)
               for got in made), made


def test_a_hand_back_that_moves_nothing_is_judged_once(leerie, tmp_path,
                                                       monkeypatch):
    """Shown its own defect, the worker answers and commits nothing: the
    verdict reads the commit's recorded judgment, never a second one, and
    an attempt it still reports is a conflict for a person."""
    w, wk, m, e, seen, ev = _setup(
        leerie, tmp_path, monkeypatch, third=NEW["quote"],
        new_fix=lambda put, ev: None, reviews=[[dict(NEW)]])
    _pass_and_redrive(leerie, w, m, e)
    g = _group(w)
    key = leerie._solution_defect_key(_reported(NEW))
    [reask] = g["own_defect_reasks"]
    assert reask["defects"] == [key] and reask["post_sha"] == g["post_sha"]
    assert len(_judged(ev)) == 1
    [c] = w.st.data["delivery_redrive"]["conflicts"]
    assert c["own_defect"] is True and [p_[0] for p_ in c["pairs"]] == [key]


def test_a_licensed_follow_up_is_no_breach_of_a_later_commit(
        leerie, tmp_path):
    """The run-test follow-up changed a run-written test it was licensed to;
    a hand-back's commit after it is read with that licence. A test file it
    was not licensed to change is still a breach."""
    from tests.conftest import init_git_repo
    r = init_git_repo(tmp_path / "r")
    g = lambda *a: _git(r, *a)  # noqa: E731

    def commit(rel, text):
        (r / rel).write_text(text)
        g("add", "-A")
        g("commit", "-qm", rel)
        return g("rev-parse", "HEAD")
    base = g("rev-parse", "HEAD")
    commit("run_a.test.ts", "it('a', () => {})\n")
    pre = commit("run_b.test.ts", "it('b', () => {})\n")
    own = commit("code.ts", "export const a = 1;\n")
    followed = commit("run_a.test.ts", "it('a2', () => { one() })\n")
    change = {"files": ["run_a.test.ts"], "from_sha": own,
              "post_sha": followed}
    last = commit("code.ts", "export const a = 2;\n")

    def read(sha, change):
        return leerie._redrive_commit_breaches_at(
            r, base, r, pre, sha, [], ["*.test.ts"], [], {}, change)
    assert list(read(last, None)) == ["added_test_breach"]
    assert read(last, change) == {}
    worse = commit("run_b.test.ts", "it('b2', () => { two() })\n")
    [why] = read(worse, change)["added_test_breach"]
    assert "run_b.test.ts" in why
