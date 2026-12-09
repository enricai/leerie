"""A restored regression is the one progress that pays for a break (DESIGN §8
*Delivery re-drive* rule 4; #483).

One real run: three re-drive rounds each restored 31 confirmed regressions
of existing tests and broke one held-out case; each was rolled back as worse
and the run shipped all 31. The rule: a group that restores regressions
(`base_form_fixed`) is kept when every case it breaks, of any kind, counted
once, is strictly fewer than those it restored. Nothing else pays: a fixed set
case, held-back case or passing probe never offsets a break, so a group with
no restored regression is judged exactly as before (any break is worse), and
an existing test's confirmed regression is never traded for the task's own
cases.

The pure rule is driven through `_redrive_verdict`; the keep and the
roll-back through the real `_run_delivery_redrive` on the base-form World
(`tests/test_base_form_redrive.py`), with its held-out set restored.
"""
from __future__ import annotations

import asyncio
import json

import pytest

from tests.conftest import per_repo
from tests.conftest import run_git_cwd_first_stdout as _git
from tests.test_base_form_redrive import CASE_A, CASE_B, PIN, _world

DEF = "1:src/defect.test.ts"
CTL = "1:src/control.test.ts"


def _files(*keys: str, cases: dict | None = None) -> dict:
    return {k: {"set_index": 1,
                "kind": "control" if "control" in k else "defect",
                "failing_cases": list((cases or {}).get(k) or [])}
            for k in keys}


# --- the pure rule ----------------------------------------------------------

def test_without_a_restored_regression_any_break_is_worse_as_before(leerie):
    # Fixes one set file, breaks a control: worse (main's rule unchanged).
    v = leerie._redrive_verdict(_files(DEF), _files(CTL), [])
    assert v["worse"] and v["restored"] == 0 and v["broken"] == 1
    # A confirmed new test failure alone is worse.
    assert leerie._redrive_verdict({}, {}, ["t::x"])["worse"]
    # A base-form change alone is worse.
    assert leerie._redrive_verdict({}, {}, [], base_form_broke=["c"])["worse"]


def test_set_case_restores_never_pay_for_a_confirmed_regression(leerie):
    """The false-done probe of the last verdict: three set cases fixed, two
    existing tests confirmed newly failing (or two base-form breaks). Kept
    there; rolled back here, as on main."""
    before = _files(DEF, cases={DEF: ["a", "b", "c"]})
    v = leerie._redrive_verdict(before, {}, ["t::x", "t::y"])
    assert len(v["fixed_cases"]) == 3 and v["worse"]
    v = leerie._redrive_verdict(before, {}, [], base_form_broke=["p", "q"])
    assert v["worse"]
    # Nor does a held-back fix pay for a break.
    held = _files("2:src/held.test.ts", cases={"2:src/held.test.ts": ["h"]})
    v = leerie._redrive_verdict({}, {}, ["t::x"], held=held, held_after={})
    assert v["held_fixed_cases"] and v["worse"]


def test_restored_regressions_pay_for_strictly_fewer_breaks(leerie):
    # The measured shape: 31 restored, one held-out (set) case broken: kept.
    restored = [f"r{i}" for i in range(31)]
    one = _files(DEF, cases={DEF: ["c1"]})
    v = leerie._redrive_verdict({}, one, [], restored=restored)
    assert (v["restored"], v["broken"], v["worse"]) == (31, 1, False)
    # Equal is not fewer.
    v = leerie._redrive_verdict({}, one, ["t::x"], restored=["r0", "r1"])
    assert (v["restored"], v["broken"], v["worse"]) == (2, 2, True)
    # A restored regression pays for a confirmed one too, when strictly more.
    v = leerie._redrive_verdict({}, {}, ["t::x"], restored=["r0", "r1"])
    assert not v["worse"]


def test_each_case_is_counted_once(leerie):
    # A control file whose cases are broken cases is one break per case,
    # not one more for the file; an id named in two lists is one break.
    after = _files(CTL, cases={CTL: ["k1"]})
    before = _files(CTL, cases={CTL: []})
    del before[CTL]
    v = leerie._redrive_verdict(before, after, ["t::x"],
                                base_form_broke=["t::x"],
                                restored=["r0", "r1", "r2"])
    assert v["broke_cases"] == [f"{CTL}::k1"] and v["ctl_new"] == [CTL]
    assert v["broken"] == 2 and not v["worse"]
    # Duplicate restores are one each.
    v = leerie._redrive_verdict({}, {}, ["t::x"], restored=["r0", "r0"])
    assert v["restored"] == 1 and v["worse"]


def test_a_held_back_control_break_is_worse_whatever_was_restored(leerie):
    held_after = _files("2:src/control.test.ts")
    v = leerie._redrive_verdict({}, {}, [], held={}, held_after=held_after,
                                restored=[f"r{i}" for i in range(10)])
    assert v["worse"]
    # A held-back round that restored regressions has not "fixed none".
    v = leerie._redrive_verdict({}, {}, [], held={}, held_after={},
                                restored=["r0"])
    assert not v["worse"]


# --- the real re-drive ------------------------------------------------------

def _restoring_world(leerie, tmp_path, monkeypatch):
    """The base-form World (cases A and B of an existing test fail in their
    base form until src/a.ts names PIN_A and PIN_B) with the held-out set
    back, so a round that writes BROKE breaks its control."""
    from tests.test_delivery_redrive import World
    (tmp_path / "sets").mkdir()
    sets = World(leerie, tmp_path / "sets").sets
    w = _world(leerie, tmp_path, monkeypatch, cases=(CASE_A, CASE_B))
    w.st.data["acceptance"] = {"validity_base": w.base, "sets": sets,
                               "gate": {}}
    w.st.save()
    # The control's runner names the case it broke, as a real report does:
    # a break with no per-case record is a whole file, which nothing pays.
    from tests.test_delivery_redrive import CONTROL
    inner = leerie._evaluate_acceptance_sets

    async def named(*a, **kw):
        out = await inner(*a, **kw)
        for r in out:
            if CONTROL in (r.get("failing_files") or []):
                r["failing_cases"] = {**(r.get("failing_cases") or {}),
                                      CONTROL: ["keeps the control"]}
        return out
    monkeypatch.setattr(leerie, "_evaluate_acceptance_sets", named)
    return w


def test_a_round_restoring_two_regressions_and_breaking_one_case_is_kept(
        leerie, tmp_path, monkeypatch):
    w = _restoring_world(leerie, tmp_path, monkeypatch)
    w.edits = [lambda w: w.write("export const a = 1; // PIN_A PIN_B BROKE\n")]
    w.run()
    g = w.st.data["delivery_redrive"]["rounds"][0]["groups"][0]
    assert sorted(g["base_form_fixed"]) == sorted([CASE_A, CASE_B])
    assert g["ctl_new"] and (g["restored"], g["broken"]) == (2, 1)
    assert not g["worse"] and not g.get("rolled_back"), g
    assert "PIN_A PIN_B" in w.a_text("HEAD")
    # The broken control is still open: never a false done.
    assert w.L._decide_outcome(w.st, any_commits=True) != "done"


def test_a_round_restoring_one_regression_and_breaking_one_is_rolled_back(
        leerie, tmp_path, monkeypatch):
    w = _restoring_world(leerie, tmp_path, monkeypatch)
    start = _git(w.staging, "rev-parse", "HEAD")
    w.edits = [lambda w: w.write("export const a = 1; // PIN_A BROKE\n")]
    w.run()
    g = w.st.data["delivery_redrive"]["rounds"][0]["groups"][0]
    assert g["base_form_fixed"] == [CASE_A]
    assert (g["restored"], g["broken"]) == (1, 1)
    assert g["worse"] and g["rolled_back"]
    assert "restored 1 regression(s) of existing tests and broke 1 case(s)" \
        in g["rollback_reason"], g.get("rollback_reason")
    assert _git(w.staging, "rev-parse", "HEAD") == start


# --- a case is restored only when it was measured passing --------------------

def test_a_test_file_that_no_longer_loads_restores_nothing(leerie, tmp_path):
    """The independent check of #483's first fix: the base-form run of a file
    that fails to load reports one failure, `<file> :: (file failed to
    load)`, so none of its cases is "still failing" — and all of them were
    counted restored. Real git, real confined pytest, real B*."""
    from tests.test_unchanged_test_base_form import (LIB, World,
                                                     _broken_untouched,
                                                     _existing, _final_diff)
    w = World(leerie, tmp_path)
    _broken_untouched(w)
    _final_diff(w)
    _existing(w)
    notes = asyncio.run(leerie._redrive_base_form_notes(w.st, w.staging))
    assert notes and notes[0]["cases"]
    log = w.st.run_dir / "logs" / "rd.log"
    # The round removes `helper`: the base form's `from lib import helper`
    # no longer imports, so the file fails to load.
    w.commit({"lib.py": LIB.replace("def helper():\n    return 1\n", "")})
    assert asyncio.run(leerie._redrive_base_form_fixed(
        w.st, w.caps, w.staging, notes, label="g0", log_path=log)) == []
    # Putting `helper` back makes the case pass, measured: restored.
    w.commit({"lib.py": LIB})
    assert asyncio.run(leerie._redrive_base_form_fixed(
        w.st, w.caps, w.staging, notes, label="g1", log_path=log)) == \
        notes[0]["cases"]


@pytest.mark.parametrize("typed", ["resource_affected", "pre_existing",
                                   "unsettled"])
def test_a_case_b_star_did_not_settle_passing_is_not_restored(
        leerie, monkeypatch, typed):
    """B* left the case failing but not `new` (mixed evidence, the base also
    failing it, or the budget): absent from `changed`, absent from `passed`.
    Before, each such case counted restored."""
    case = "t.test.ts :: pins it"

    async def check(*a, **kw):
        return {"files": ["t.test.ts"], "changed": [], "unmeasured": [],
                "unsettled": [case] if typed == "unsettled" else [],
                "passed": [], "verdict": {typed: [case]}}
    monkeypatch.setattr(leerie, "_base_form_regressions", check)
    monkeypatch.setattr(leerie, "_diff_base", lambda st: "base")
    notes = [{"file": "t.test.ts", "cases": [case]}]
    got = asyncio.run(leerie._redrive_base_form_fixed(
        None, {}, None, notes, label="g", log_path=None))
    assert got == []
    # The same case measured passing is restored, once however many notes
    # name it.
    async def passing(*a, **kw):
        return {"files": ["t.test.ts"], "changed": [], "unmeasured": [],
                "unsettled": [], "passed": [case]}
    monkeypatch.setattr(leerie, "_base_form_regressions", passing)
    got = asyncio.run(leerie._redrive_base_form_fixed(
        None, {}, None, notes + notes, label="g", log_path=None))
    assert got == [case]


# --- a group kept with a break: merge checks, and the break handed on ------

def test_a_group_kept_with_a_break_still_runs_its_merge_checks(
        leerie, tmp_path, monkeypatch):
    """A kept repair keeps the merge checks green (DESIGN §8): a group that
    may be kept for its restored regressions is not rejected by its tests,
    so the merge checks run, and a red one rolls it back."""
    w = _restoring_world(leerie, tmp_path, monkeypatch)
    calls: list[tuple] = []

    async def ci(st, caps, staging, pre, post, *, label):
        calls.append((pre, post))
        return {"broke": [{"id": "lint", "name": "lint"}]}
    monkeypatch.setattr(leerie, "_ci_round_regressions", ci)
    monkeypatch.setattr(leerie, "_ci_broke_text",
                        lambda broke: ", ".join(b["id"] for b in broke))
    start = _git(w.staging, "rev-parse", "HEAD")
    w.edits = [lambda w: w.write("export const a = 1; // PIN_A PIN_B BROKE\n")]
    w.run()
    g = w.st.data["delivery_redrive"]["rounds"][0]["groups"][0]
    assert (g["restored"], g["broken"]) == (2, 1) and not g["worse"]
    assert calls, "the merge checks never ran on a group that could be kept"
    assert g["merge_checks_broke"] == ["lint"] and g["rolled_back"]
    assert _git(w.staging, "rev-parse", "HEAD") == start


def test_what_a_kept_group_broke_is_handed_on(leerie, tmp_path,
                                              monkeypatch):
    w = _restoring_world(leerie, tmp_path, monkeypatch)
    w.edits = [lambda w: w.write("export const a = 1; // PIN_A PIN_B BROKE\n")]
    w.run()
    rec = w.st.data["delivery_redrive"]
    g = rec["rounds"][0]["groups"][0]
    assert not g.get("rolled_back") and g["ctl_new"]
    keys = {n["key"] for n in rec["pending_controls"]}
    assert set(g["ctl_new"]) <= keys, (g["ctl_new"], keys)
    # Kept, so no contest is recorded for it and its record says kept.
    assert not rec.get("contested_probes")


def test_the_counts_reason_is_given_only_when_the_counts_decided(leerie):
    # A held-back control decided it: the counts were strictly fewer.
    ge = {"restored": 10, "broken": 1, "worse": True,
          "held_broke_cases": ["2:h::x"]}
    why = leerie._redrive_rollback_reason(ge)
    assert "not strictly fewer" not in why and "held-back" in why
    ge = {"restored": 2, "broken": 2, "worse": True}
    assert "restored 2 regression(s) of existing tests and broke 2 case(s), " \
        "not strictly fewer" in leerie._redrive_rollback_reason(ge)


CASE_C = "src/pinned.test.ts :: keeps C"
LOAD_FAIL = "src/pinned.test.ts :: (file failed to load)"


def _breaking_c_world(leerie, tmp_path, monkeypatch):
    """Base-form World where a round writing BREAK_C changes a third pinned
    case (C) from its base form: the round's own check (against its start)
    reports it, so a group restoring A and B and breaking C is kept with a
    base-form change — the shape the merge checks used to skip."""
    w = _world(leerie, tmp_path, monkeypatch, cases=(CASE_A, CASE_B))
    inner = leerie._base_form_regressions

    async def base_form(st, caps, staging, before, **kw):
        out = await inner(st, caps, staging, before, **kw)
        text = _git(staging, "show", "HEAD:src/a.ts")
        if kw.get("reach_of") and "BREAK_C" in text:
            out["changed"] = [*out["changed"], {
                "id": CASE_C, "file": "src/pinned.test.ts",
                "message": "expected 3 to be 4"}]
        if kw.get("reach_of") and "BREAK_LOAD" in text:
            out["changed"] = [*out["changed"], {
                "id": LOAD_FAIL, "file": "src/pinned.test.ts",
                "message": "SyntaxError: Unexpected token"}]
            # The runner's report records the suite as a load failure.
            out["load_error"] = [LOAD_FAIL]
        return out
    monkeypatch.setattr(leerie, "_base_form_regressions", base_form)
    return w


def test_a_group_kept_with_a_base_form_break_runs_its_merge_checks(
        leerie, tmp_path, monkeypatch):
    w = _breaking_c_world(leerie, tmp_path, monkeypatch)
    calls: list[tuple] = []

    async def ci(st, caps, staging, pre, post, *, label):
        calls.append((pre, post))
        return {"broke": [{"id": "lint", "name": "lint"}]}
    monkeypatch.setattr(leerie, "_ci_round_regressions", ci)
    monkeypatch.setattr(leerie, "_ci_broke_text",
                        lambda broke: ", ".join(b["id"] for b in broke))
    start = _git(w.staging, "rev-parse", "HEAD")
    w.edits = [lambda w: w.write(
        "export const a = 1; // PIN_A PIN_B BREAK_C\n")]
    w.run()
    g = w.st.data["delivery_redrive"]["rounds"][0]["groups"][0]
    assert g["base_form_changed"] == [CASE_C], g
    assert (g["restored"], g["broken"]) == (2, 1) and not g["worse"]
    assert calls, "the merge checks never ran on a group that could be kept"
    assert g["merge_checks_broke"] == ["lint"] and g["rolled_back"], g
    assert _git(w.staging, "rev-parse", "HEAD") == start


def test_a_base_form_case_a_kept_group_broke_is_handed_on(
        leerie, tmp_path, monkeypatch):
    w = _breaking_c_world(leerie, tmp_path, monkeypatch)

    async def ci(*a, **kw):
        return {}
    monkeypatch.setattr(leerie, "_ci_round_regressions", ci)
    w.edits = [lambda w: w.write(
        "export const a = 1; // PIN_A PIN_B BREAK_C\n")]
    w.run()
    rec = w.st.data["delivery_redrive"]
    g = rec["rounds"][0]["groups"][0]
    assert g["base_form_changed"] == [CASE_C] and not g.get("rolled_back"), g
    assert "BREAK_C" in w.a_text("HEAD")
    # A pinned case it changed is base-form work again, with the base to
    # read from — never a bare control ID naming a case the run edited.
    assert not [n for n in rec["pending_controls"] if n["key"] == CASE_C]
    (note,) = [n for n in rec["base_form_open"]
               if n["key"] == "base-form:src/pinned.test.ts"]
    assert note["kind"] == "base_form_case" and note["cases"] == [CASE_C]
    assert note["base"] == w.L._diff_base(w.st) and note["messages"]
    # Still open, never a false done.
    assert w.L._decide_outcome(w.st, any_commits=True) != "done"


# --- a break that names a whole file is never paid for -----------------------

def test_a_whole_file_break_is_worse_whatever_was_restored(leerie):
    """A file that stops loading reports one id for every case it had
    passing; counted as one break, two restored regressions paid for a
    file of thirty passing cases (independent check of #483). Read from
    the runner's record (`load_error`), never from the id's shape."""
    load = "tests/test_x.py :: (file failed to load)"
    v = leerie._redrive_verdict({}, {}, [load], restored=["a", "b"],
                                load_errors=[load])
    assert v["worse"] and v["whole_file_broke"] == [load]
    # Go: a package that stopped building is the runner's `load_error` too.
    pkg = "example.com/calc :: (package failed to build)"
    v = leerie._redrive_verdict({}, {}, [pkg], restored=["a", "b"],
                                load_errors=[pkg])
    assert v["worse"] and v["whole_file_broke"] == [pkg]
    # A shown set file failing with no per-case record: its key alone.
    v = leerie._redrive_verdict({}, _files(DEF), [], restored=["a", "b"])
    assert v["worse"] and v["whole_file_broke"] == [DEF]
    # The same pinned file's load failure through the base-form channel.
    v = leerie._redrive_verdict({}, {}, [], restored=["a", "b"],
                                base_form_broke=[load], load_errors=[load])
    assert v["worse"] and v["whole_file_broke"] == [load]
    # A named case is a case: two restored still pay for one.
    v = leerie._redrive_verdict({}, {}, ["tests/test_x.py::test_a"],
                                restored=["a", "b"])
    assert not v["worse"] and not v["whole_file_broke"]
    # Named cases of a set file are cases too.
    v = leerie._redrive_verdict({}, _files(DEF, cases={DEF: ["c1"]}), [],
                                restored=["a", "b"])
    assert not v["worse"] and v["broke_cases"] == [f"{DEF}::c1"]
    why = leerie._redrive_rollback_reason(
        {"restored": 2, "broken": 1, "worse": True,
         "whole_file_broke": [load]})
    assert "1 test file(s) as a whole" in why
    assert "not strictly fewer" not in why


@pytest.mark.parametrize("case", [
    "tests::it_works",      # libtest: the test's own path, no file part
    "it_works",             # libtest, a top-level test
    "test_adds_two",        # minitest with no file in its report
])
def test_a_case_id_without_a_file_part_is_a_case(leerie, case):
    """The converse of the whole-file rule: libtest and minitest name a case
    with no `<file> :: ` part. Read by shape, it was a whole file, and no
    restore could pay for it."""
    v = leerie._redrive_verdict({}, {}, [case], restored=["a", "b"])
    assert not v["worse"] and not v["whole_file_broke"]
    assert (v["restored"], v["broken"]) == (2, 1)


def test_the_runner_record_marks_a_load_failure_in_every_runner(leerie):
    """The status a whole-file break is read from, as each runner's report
    gives it (`_runner_report_cases`): pytest's collection failure, a jest
    suite that never ran, a Go package that did not build — and a libtest
    case, which is a case."""
    junit = (b'<testsuite><testcase classname="" name="tests.test_x">'
             b'<error message="collection failure">E</error></testcase>'
             b'<testcase classname="tests.test_y" name="test_a" '
             b'file="tests/test_y.py"/></testsuite>')
    go = b"\n".join(json.dumps(e).encode() for e in [
        {"Action": "fail", "Package": "example.com/calc"},
        {"Action": "pass", "Package": "example.com/ok", "Test": "TestA"}])
    libtest = json.dumps({"type": "test", "event": "failed",
                          "name": "it_works"}).encode()
    def statuses(kind, data):
        return {c["id"]: c["status"]
                for c in leerie._runner_report_cases(kind, data, "/t")}
    assert statuses("junit", junit)[
        "tests/test_x.py :: (file failed to load)"] == "load_error"
    assert statuses("go-json", go)[
        "example.com/calc :: (package failed to build)"] == "load_error"
    assert statuses("libtest-json", libtest) == {"it_works": "failed"}


def test_a_round_that_makes_a_pinned_file_unloadable_is_rolled_back(
        leerie, tmp_path, monkeypatch):
    w = _breaking_c_world(leerie, tmp_path, monkeypatch)
    start = _git(w.staging, "rev-parse", "HEAD")
    w.edits = [lambda w: w.write(
        "export const a = 1; // PIN_A PIN_B BREAK_LOAD\n")]
    w.run()
    g = w.st.data["delivery_redrive"]["rounds"][0]["groups"][0]
    assert g["restored"] == 2 and g["base_form_changed"] == [LOAD_FAIL]
    assert g["whole_file_broke"] == [LOAD_FAIL] and g["worse"], g
    assert g["rolled_back"] and "as a whole" in g["rollback_reason"]
    assert _git(w.staging, "rev-parse", "HEAD") == start


# --- a case is restored only when it failed on the group's start -------------

def test_a_case_an_earlier_change_restored_is_not_this_groups(
        leerie, tmp_path, monkeypatch):
    """The independent check's false keep: an earlier kept change already
    made the base-form cases pass (its own base-form run gave no verdict on
    them), and the next group, handed them, broke a control. It was
    credited with 2 restored and kept; main rolls it back. A case is
    restored only when it was measured failing on the group's start."""
    w = _restoring_world(leerie, tmp_path, monkeypatch)
    inner = leerie._base_form_regressions

    async def base_form(st, caps, staging, before, **kw):
        out = await inner(st, caps, staging, before, **kw)
        if kw.get("label") == "redrive-r1g0-base-form":
            # B* ran out of budget on round 1's commit: no verdict on A, B.
            out = {**out, "passed": [], "changed": [],
                   "unsettled": [CASE_A, CASE_B]}
        return out
    monkeypatch.setattr(leerie, "_base_form_regressions", base_form)
    # Round 1 fixes the set's defect and, unmeasured, restores A and B.
    # Round 2, the base-form escalation, keeps them and breaks the control.
    w.edits = [lambda w: w.write("export const a = 1; // FIXED PIN_A PIN_B\n"),
               lambda w: w.write(
                   "export const a = 1; // FIXED PIN_A PIN_B BROKE\n")]
    w.run()
    groups = [g for r in w.st.data["delivery_redrive"]["rounds"]
              for g in r["groups"] if not g.get("skipped")]
    g1, g2 = groups
    assert not g1.get("rolled_back") and g1["base_form_fixed"] == []
    assert g2["ctl_new"], g2
    assert g2["base_form_fixed"] == [] and g2["restored"] == 0, g2
    assert g2["worse"] and g2["rolled_back"], g2
    assert "BROKE" not in w.a_text("HEAD")
    assert "PIN_A PIN_B" in w.a_text("HEAD")


def test_a_case_measured_failing_on_the_start_is_restored(leerie):
    """`_redrive_base_form_failing_at`, the start's half of the rule: only a
    case the start measured failing, in a file it measured, and not left
    unsettled there."""
    f = leerie._redrive_base_form_failing_at
    m = {"files": ["t.py"], "failing": ["t.py::a", "t.py::b"],
         "unknown": ["t.py::b"]}
    assert f(m, "t.py", "t.py::a")
    assert not f(m, "t.py", "t.py::b")          # unsettled on the start
    assert not f(m, "t.py", "t.py::c")          # passed on the start
    assert not f(m, "u.py", "t.py::a")          # its file not measured
    rec: dict = {}
    for i in range(6):
        leerie._redrive_base_form_remember(rec, {"sha": f"s{i}",
                                                 "files": ["t.py"]})
    assert len(rec["base_form_measured"]) == \
        leerie._REDRIVE_BASE_FORM_MEASURED_MAX
    assert leerie._redrive_base_form_recall(rec, "s5", ["t.py"])
    assert leerie._redrive_base_form_recall(rec, "s5", ["u.py"]) is None
    assert leerie._redrive_base_form_recall(rec, "s0", ["t.py"]) is None


# --- every base-form case a kept group breaks is handed on -------------------

PIN_C = "src/a.test.ts :: keeps the floor"
Q1 = "src/q.test.ts :: q one"
Q2 = "src/q.test.ts :: q two"
_MARKS = {CASE_A: "PIN_A", CASE_B: "PIN_B", PIN_C: "PIN_C",
          Q1: "Q_ONE", Q2: "Q_TWO"}


def _marked_world(leerie, tmp_path, monkeypatch, cases):
    """The base-form World with `cases` across their files: a case fails in
    its base form until `src/a.ts` names its marker, or while it names
    `BREAK_<marker>`; the round's own check (against its start) reports the
    cases its commit breaks that way, as `base_form_changed`."""
    w = _world(leerie, tmp_path, monkeypatch, cases=(CASE_A,))
    files = sorted({c.split(" :: ")[0] for c in cases})

    def fails(c: str, text: str) -> bool:
        return _MARKS[c] not in text or f"BREAK_{_MARKS[c]}" in text

    async def base_form(st, caps, staging, before, **kw):
        text = _git(staging, "show", "HEAD:src/a.ts")
        bad = ([c for c in cases if f"BREAK_{_MARKS[c]}" in text]
               if kw.get("reach_of") else
               [c for c in cases if fails(c, text)])
        return {"files": files, "unmeasured": [], "unsettled": [],
                "passed": [c for c in cases if not fails(c, text)],
                "load_error": [],
                "changed": [{"id": c, "file": c.split(" :: ")[0],
                             "message": "expected 2 to be 5"} for c in bad]}
    monkeypatch.setattr(leerie, "_base_form_regressions", base_form)
    tree = asyncio.run(leerie._view_tree_sha(w.st, w.staging))
    w.st.data["existing_behaviour"] = {
        "tree_sha": tree, "base": w.base, "files": files,
        "changed": [{"id": c, "file": c.split(" :: ")[0],
                     "message": "expected 2 to be 5"} for c in cases]}
    w.st.save()
    return w


def _drives(w) -> list[dict]:
    return [g for r in w.st.data["delivery_redrive"]["rounds"]
            for g in r["groups"] if not g.get("skipped")]


def test_a_fixed_case_a_kept_group_breaks_again_is_driven_again(
        leerie, tmp_path, monkeypatch):
    """The independent check: a case an earlier attempt had fixed, broken
    again by a later kept group, was lost — the file's note filtered it out
    as fixed. It is base-form work again, within its file's budget."""
    w = _marked_world(leerie, tmp_path, monkeypatch,
                      (CASE_A, CASE_B, Q1, Q2))
    w.edits = [
        # Fixes A and B: kept.
        lambda w: w.write("export const a = 1; // PIN_A PIN_B\n"),
        # The q escalation restores Q1 and Q2 and breaks A again: kept.
        lambda w: w.write(
            "export const a = 1; // PIN_A PIN_B Q_ONE Q_TWO BREAK_PIN_A\n"),
        # A, handed on again, is restored.
        lambda w: w.write("export const a = 1; // PIN_A PIN_B Q_ONE Q_TWO\n")]
    w.run()
    g1, g2, g3 = _drives(w)
    assert sorted(g1["base_form_fixed"]) == [CASE_A, CASE_B]
    assert g2["base_form_changed"] == [CASE_A] and not g2.get("rolled_back")
    assert (g2["restored"], g2["broken"]) == (2, 1)
    assert g3["base_form_fixed"] == [CASE_A] and not g3.get("rolled_back"), g3
    d = w.st.data["delivery_redrive"]["base_form_driven"][f"base-form:{PIN}"]
    assert [a["cases"] for a in d["attempts"]] == [[CASE_A, CASE_B],
                                                   [CASE_A]]
    assert not d.get("reopened")
    assert "BREAK" not in w.a_text("HEAD")


def test_a_break_past_its_files_budget_is_what_the_outcome_reads(
        leerie, tmp_path, monkeypatch):
    """A kept group's base-form break of a case whose two attempts are then
    spent is driven no more: it stays a change of the tree, which the
    existing-behaviour check of the tree that ships records, and the run is
    not done on it. The budget is the case's (#1009): CASE_A, fixed by the
    first attempt and broken again by the second, which did not carry it,
    gets its own second attempt, on opus; that one fixes nothing."""
    w = _marked_world(leerie, tmp_path, monkeypatch, (CASE_A, CASE_B, PIN_C))
    w.edits = [lambda w: w.write("export const a = 1; // PIN_A\n"),
               lambda w: w.write(
                   "export const a = 1; // PIN_A PIN_B PIN_C BREAK_PIN_A\n")]
    w.run()
    g1, g2, g3 = _drives(w)
    assert g1["base_form_fixed"] == [CASE_A]
    assert sorted(g2["base_form_fixed"]) == sorted([CASE_B, PIN_C])
    assert g2["base_form_changed"] == [CASE_A] and not g2.get("rolled_back")
    rec = w.st.data["delivery_redrive"]
    d = rec["base_form_driven"][f"base-form:{PIN}"]
    assert [(sorted(a["cases"]), a["escalation"])
            for a in d["attempts"]][1:] == [
        (sorted([CASE_B, PIN_C]), True), ([CASE_A], True)]
    assert d["attempts"][2]["fixed"] == [] and not g3.get("base_form_fixed")
    assert d["reopened"] == [CASE_A]
    assert leerie._redrive_base_form_open(rec) == []
    # Phase 5's last measurement before the outcome.

    async def no_classify(*a, **kw):
        return None
    monkeypatch.setattr(leerie, "_base_form_classify", no_classify)
    asyncio.run(leerie._check_existing_behaviour(w.dir, w.st, w.caps, {}, {}))
    assert [r["id"] for r in w.st.data["existing_behaviour"]["changed"]] == [
        CASE_A]
    assert leerie._decide_outcome(w.st, any_commits=True) != "done"
    assert any("existing_behaviour_changed" in r and CASE_A in r
               for r in w.st.data["outcome_reasons"])


# --- a group that may be kept is measured as a kept one -----------------------

def _reporting_world(leerie, tmp_path, monkeypatch, kind: str,
                     report_of):
    """The restoring World whose repository tests report through the real
    `kind` parser (`_runner_report_cases`): `report_of(text)` is the
    report's bytes for staging's committed `src/a.ts`. B* confirms every
    candidate against the group's start (its base side is the process
    boundary here)."""
    w = _restoring_world(leerie, tmp_path, monkeypatch)

    async def ids(st, caps, staging, label, **_kw):
        data = report_of(_git(staging, "show", "HEAD:src/a.ts"))
        cases = leerie._runner_report_cases(kind, data, str(staging)) or []
        failing = leerie._runner_report_failing_ids(kind, data, str(staging))
        if failing is None:
            return None
        return {"ids": sorted(failing), "files": failing,
                "command": "run the tests", "messages": {},
                "load_error": sorted(c["id"] for c in cases
                                     if c["status"] == "load_error")}

    async def confirm(st, caps, *, candidates, **kw):
        return {"new": list(candidates), "pre_existing": [],
                "no_verdict": [], "resource_affected": [],
                "budget_short_unsettled": [], "sized_out": []}
    monkeypatch.setattr(leerie, "_redrive_test_ids", ids)
    monkeypatch.setattr(leerie, "_confirm_against_base", confirm)
    return w


def _go_report(text: str) -> bytes:
    events = [{"Action": "pass", "Package": "example.com/calc",
               "Test": "TestAdd"}]
    if "STOP_BUILD" in text:
        events = [{"Action": "fail", "Package": "example.com/calc"}]
    return b"\n".join(json.dumps(e).encode() for e in events)


def _libtest_report(text: str) -> bytes:
    event = "failed" if "BREAK_RUST" in text else "ok"
    return json.dumps({"type": "test", "event": event,
                       "name": "it_works"}).encode()


def test_a_go_package_that_stops_building_is_never_paid_for(
        leerie, tmp_path, monkeypatch):
    """The independent check: `go test -json` reports a package that does
    not build as one id, `<pkg> :: (package failed to build)`, status
    `load_error`; counted as one case, two restores kept the group. Every
    test of the package is broken: the group rolls back."""
    w = _reporting_world(leerie, tmp_path, monkeypatch, "go-json", _go_report)
    start = _git(w.staging, "rev-parse", "HEAD")
    w.edits = [lambda w: w.write(
        "export const a = 1; // PIN_A PIN_B STOP_BUILD\n")]
    w.run()
    g = _drives(w)[0]
    pkg = "example.com/calc :: (package failed to build)"
    assert g["new_failures"] == [pkg] and g["restored"] == 2, g
    assert g["whole_file_broke"] == [pkg] and g["worse"], g
    assert g["rolled_back"] and "as a whole" in g["rollback_reason"]
    assert _git(w.staging, "rev-parse", "HEAD") == start


def test_a_libtest_case_is_a_case_two_restores_pay_for(
        leerie, tmp_path, monkeypatch):
    """The converse: libtest names a case `it_works`, no `::`. Read by
    shape it was a whole file, and no restore could keep the group."""
    w = _reporting_world(leerie, tmp_path, monkeypatch, "libtest-json",
                         _libtest_report)
    w.edits = [lambda w: w.write(
        "export const a = 1; // PIN_A PIN_B BREAK_RUST\n")]
    w.run()
    g = _drives(w)[0]
    assert g["new_failures"] == ["it_works"], g
    assert (g["restored"], g["broken"]) == (2, 1)
    assert not g["whole_file_broke"] and not g.get("rolled_back"), g
    keys = {n["key"] for n in w.st.data["delivery_redrive"]["pending_controls"]}
    assert "it_works" in keys


def test_a_restoring_group_is_not_stopped_at_its_near_tests(
        leerie, tmp_path, monkeypatch):
    """A round's near stage rejects a round on a near test and leaves its
    closure unrun; a group whose restores may keep it is measured whole."""
    w = _restoring_world(leerie, tmp_path, monkeypatch)
    near: list = []

    async def near_rejection(*a, **kw):
        near.append(kw.get("label"))
        return {"new": ["near::one", "near::two"], "pre_existing": [],
                "no_verdict": [], "resource_affected": [],
                "unmeasured": False, "near_stage": {"files": 1, "of": 9}}
    monkeypatch.setattr(leerie, "_near_rejection", near_rejection)
    w.edits = [lambda w: w.write("export const a = 1; // PIN_A PIN_B\n")]
    w.run()
    g = _drives(w)[0]
    assert near == [], near
    assert g["restored"] == 2 and not g.get("new_failures")
    assert not g.get("rolled_back"), g


def test_a_restoring_group_with_a_new_failure_still_runs_discovery(
        leerie, tmp_path, monkeypatch):
    """Discovery repeats are skipped for a round already rejected; one that
    restores may keep is not, so a flaky break it causes is still counted."""
    w = _reporting_world(leerie, tmp_path, monkeypatch, "libtest-json",
                         _libtest_report)
    seen: list = []

    async def discovery(st, caps, staging, cmd, pre_sha, **kw):
        seen.append(kw.get("label"))
        return {"failed_ids": ["tests::flaky"], "id_files": {},
                "fail_counts": {"tests::flaky": 1}, "repeats_run": 1,
                "_runs": [{"ids": ["tests::flaky"], "load_error": []}]}
    monkeypatch.setattr(leerie, "_intermittent_discovery", discovery)
    w.edits = [lambda w: w.write(
        "export const a = 1; // PIN_A PIN_B BREAK_RUST\n")]
    w.run()
    g = _drives(w)[0]
    assert seen, "discovery never ran on a group its restores may keep"
    assert sorted(g["new_failures"]) == ["it_works", "tests::flaky"], g
    assert (g["restored"], g["broken"]) == (2, 2) and g["rolled_back"], g


# --- the real path: real git, real confined pytest, real B* -------------------

BUGGY = "def add(a, b):\n    return a - b\n"
HONEST = "def add(a, b):\n    return a + b\n"
UTIL = ("def helper():\n    return 1\n\n\n"
        "def scale(x):\n    return x\n")
UTIL_RUN = UTIL.replace("return x\n", "return x * 10\n")
UTIL_NO_HELPER = "def scale(x):\n    return x\n"
SCALE_REL = "tests/test_scale.py"
SCALE = ("from util import scale\n\n\n"
         "def test_scale_of_one():\n    assert scale(1) == 1\n\n\n"
         "def test_scale_of_two():\n    assert scale(2) == 2\n")
SCALE_RUN = SCALE.replace("== 1", "== 10").replace("== 2\n", "== 20\n")
PIN_REL = "tests/test_pin.py"
PIN_SRC = ("from calc import add\n\n\n"
           "def test_add_of_equal_numbers_is_zero():\n"
           "    assert add(2, 2) == 0\n")
HELPER_REL = "tests/test_helper.py"
HELPER_SRC = ("from util import helper\n\n\n"
              "def test_helper_is_one():\n    assert helper() == 1\n")
ITEM = "add(2, 3) returns 5, the sum of its arguments"
PROBE_REL = "falsify_probe/test_add_probe.py"
PROBE_SRC = ("from calc import add\n\n\n"
             "def test_add_returns_the_sum():\n"
             "    assert add(2, 3) == 5\n")


@pytest.fixture
def _quiet_b_star(leerie, monkeypatch):
    # B*'s gate reads the host's PSI; pin it quiet so a loaded host cannot
    # stretch these tests by the gate's wait.
    monkeypatch.setattr(leerie, "_host_cpu_psi", lambda *a, **k: 0.0)
    leerie._DEPS_INSTALLED.clear()
    yield
    leerie._DEPS_INSTALLED.clear()


class RealWorld:
    """A base whose `calc.add` subtracts, pinned by `tests/test_pin.py`
    (`add(2, 2) == 0`), with `util.scale` pinned by `tests/test_scale.py`
    and `util.helper` by `tests/test_helper.py`. The run's one subtask
    `s1` made `scale` multiply by ten and changed `tests/test_scale.py` to
    match, so its two base-form cases fail on staging: the run's confirmed
    regressions, measured by the real base-form check. Required item 0 is
    unmet on a confirmed falsifier probe, `add(2, 3) == 5`."""

    def __init__(self, leerie, tmp_path):
        self.L = leerie
        repo = tmp_path / "repo"
        (repo / "tests").mkdir(parents=True)
        _git(repo, "init", "-q", "-b", "main")
        _git(repo, "config", "user.email", "t@x")
        _git(repo, "config", "user.name", "t")
        for rel, text in (("calc.py", BUGGY), ("util.py", UTIL),
                          (SCALE_REL, SCALE), (PIN_REL, PIN_SRC),
                          (HELPER_REL, HELPER_SRC)):
            (repo / rel).write_text(text)
        (repo / "conftest.py").write_text(
            "import sys, pathlib\n"
            "sys.path.insert(0, str(pathlib.Path(__file__).parent))\n")
        (repo / ".leerie").mkdir()
        (repo / ".leerie" / "config.toml").write_text(
            'test_scoped = "python3 -m pytest -q -p no:cacheprovider '
            '{test_files}"\n'
            'test = "python3 -m pytest -q -p no:cacheprovider tests"\n')
        (repo / ".gitignore").write_text("__pycache__/\n.leerie/\n")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-qm", "base")
        base = _git(repo, "rev-parse", "HEAD")
        _git(repo, "checkout", "-q", "-b", "sub-s1", base)
        (repo / "util.py").write_text(UTIL_RUN)
        (repo / SCALE_REL).write_text(SCALE_RUN)
        (repo / "calc.py").write_text(BUGGY + "# s1 work\n")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-qm", "s1 work")
        _git(repo, "checkout", "-q", "main")
        _git(repo, "merge", "-q", "--no-ff", "-m", "leerie: integrate s1",
             "sub-s1")
        head = _git(repo, "rev-parse", "HEAD")
        st = leerie.State(tmp_path / "state", "run-q", repo_root=repo)
        self.st = st
        (st.run_dir / "logs").mkdir(parents=True, exist_ok=True)
        probe_dir = st.run_dir / "acceptance" / "probes" / "i0"
        (probe_dir / PROBE_REL).parent.mkdir(parents=True)
        (probe_dir / PROBE_REL).write_text(PROBE_SRC)
        evidence = (f"a falsifier probe of the item's words \"{ITEM}\" "
                    "fails under B* on the final tree")
        row = {"item_index": 0, "verdict": "unmet", "by": ["falsifier"],
               "falsifier": {"item_index": 0, "confirmed": True, "samples": [
                   {"sample": 0, "confirmed": True, "lead_sets": [],
                    "item_span_quote": ITEM,
                    "case_name": "test_add_returns_the_sum",
                    "assertion_quote": "    assert add(2, 3) == 5",
                    "reason": "add subtracts",
                    "probe_saved": {"dir": str(probe_dir),
                                    "file": PROBE_REL}}]}}
        plan = {"subtasks": {"s1": {
            "id": "s1", "title": "Fix add", "intent": "make add sum",
            "change_kind": "fix",
            "files_likely_touched": ["calc.py", "util.py", SCALE_REL],
            "claims": {"sites": [], "items": [
                {"item_index": 0, "kind": "deliverable"}]}}}}
        (st.run_dir / "plan.json").write_text(json.dumps(plan))
        st.data = {
            "task": "make add return the sum of its arguments",
            "verbosity": "quiet",
            **per_repo(working_branch="main", base_sha=base),
            "worker_count": 0,
            "repo_state_before_planning": {"head": base},
            "subtask_status": {"s1": "complete"},
            "required_items": [{"item": ITEM, "span": "S1",
                                "verifiability": "tree"}],
            "delivery_gate": {
                "unmet_final": [{"item_index": 0, "item": ITEM,
                                 "evidence": evidence, "by": ["falsifier"],
                                 "evidence_by": {"falsifier": evidence}}],
                "items": [row], "final_sha": head},
            "acceptance": {"validity_base": base, "sets": [], "gate": {}}}
        st.save()
        leerie._ensure_run_repo(st)
        run_repo = leerie._run_repo_path(st.run_dir)
        _git(run_repo, "fetch", "-q", str(repo), f"+{head}:refs/leerie/t")
        self.staging = leerie._staging_path(st.run_dir)
        self.staging.parent.mkdir(parents=True, exist_ok=True)
        _git(run_repo, "worktree", "add", "-q", "-B",
             leerie._compute_run_branch(st.run_id), str(self.staging), head)
        _git(self.staging, "config", "user.email", "t@x")
        _git(self.staging, "config", "user.name", "t")
        st.data["delivery_gate"]["final_tree"] = _git(
            self.staging, "rev-parse", "HEAD^{tree}")
        # The run's confirmed regressions, as phase 5 measures them before
        # the re-drive: the real base-form check of the tree it starts from.
        rec = asyncio.run(leerie._base_form_regressions(
            st, self.caps(), self.staging, base, label="existing-behaviour",
            log_path=st.run_dir / "logs" / "eb.log"))
        rec["tree_sha"] = asyncio.run(leerie._view_tree_sha(st, self.staging))
        st.data["existing_behaviour"] = rec
        st.save()
        self.head = head
        self.calls: list[dict] = []
        self.edits: list = []

    def caps(self) -> dict:
        caps = dict(self.L.DEFAULT_CAPS)
        caps.update(worker_timeout_sec=120, confirm_pairs=2,
                    confirm_intermittent_repeats=0, max_parallel=1,
                    subtask_redrive_rounds=1)
        return caps

    def commit(self, files: dict[str, str], msg: str = "fix") -> None:
        for rel, text in files.items():
            (self.staging / rel).write_text(text)
        _git(self.staging, "add", "-A")
        _git(self.staging, "commit", "-qm", msg)

    def run(self, monkeypatch) -> dict:
        world = self

        async def fake_claude_p(**kw):
            assert kw["schema_key"] == "implementer", kw["schema_key"]
            world.calls.append({"prompt": kw["user_prompt"]})
            edit = world.edits.pop(0) if world.edits else None
            if edit:
                edit(world)
            return {"status": "complete", "summary": "done"}
        monkeypatch.setattr(self.L, "claude_p", fake_claude_p)
        asyncio.run(self.L._run_delivery_redrive(
            self.st.run_dir, self.st, self.caps(),
            {"implementer": "sonnet"}, {"implementer": "low"}))
        return self.st.data["delivery_redrive"]


SCALE_CASES = sorted(f"{SCALE_REL} :: tests.test_scale.{n}"
                     for n in ("test_scale_of_one", "test_scale_of_two"))


def test_the_real_world_has_two_confirmed_regressions(leerie, tmp_path,
                                                       _quiet_b_star):
    w = RealWorld(leerie, tmp_path)
    eb = w.st.data["existing_behaviour"]
    assert sorted(r["id"] for r in eb["changed"]) == SCALE_CASES, eb
    notes = asyncio.run(leerie._redrive_base_form_notes(w.st, w.staging))
    assert [n["file"] for n in notes] == [SCALE_REL]


def test_a_kept_group_that_breaks_a_pinned_case_is_no_contest(
        leerie, tmp_path, monkeypatch, _quiet_b_star, capsys):
    """The contest rule with a probe in the World: the group makes the
    falsifier probe pass and breaks the case `tests/test_pin.py` pins — a
    measured conflict — while restoring the run's two regressions of
    `tests/test_scale.py`. Two restored pay for one break, so the group is
    kept: no contest is recorded, its `probe_conflict` is dropped, and the
    log says it was kept, not rolled back."""
    w = RealWorld(leerie, tmp_path)
    w.edits = [lambda w: w.commit({"calc.py": HONEST, "util.py": UTIL,
                                   SCALE_REL: SCALE})]
    rec = w.run(monkeypatch)
    g = _drives(w)[0]
    assert g["probes_after"] == {"0": "pass"}, g
    assert sorted(g["base_form_fixed"]) == SCALE_CASES, g
    assert any("test_add_of_equal_numbers_is_zero" in x
               for x in g["new_failures"]), g
    assert (g["restored"], g["broken"]) == (2, 1) and not g["worse"], g
    assert not g.get("rolled_back"), g
    assert rec["contested_probes"] == []
    assert "probe_conflict" not in g
    out = capsys.readouterr()
    text = out.out + out.err
    assert "r1 g0: kept — it restored 2 regression(s)" in text
    assert "contested" not in text
    assert _git(w.staging, "show", "HEAD:calc.py") == HONEST.rstrip("\n")
    # The broken pin is handed on, and the run is not done on it.
    assert any("test_add_of_equal_numbers_is_zero" in n["key"]
               for n in rec["pending_controls"])
    assert leerie._decide_outcome(w.st, any_commits=True) != "done"


def test_an_untouched_file_that_stops_loading_is_never_paid_for(
        leerie, tmp_path, monkeypatch, _quiet_b_star):
    """`tests/test_helper.py`, which the group never touched, stops loading
    (the group removed `util.helper`): pytest reports one id for it, status
    `load_error`. Against two restored regressions it is not one break but
    the whole file: the group rolls back."""
    w = RealWorld(leerie, tmp_path)
    w.edits = [lambda w: w.commit({"util.py": UTIL_NO_HELPER,
                                   SCALE_REL: SCALE})]
    w.run(monkeypatch)
    g = _drives(w)[0]
    load = f"{HELPER_REL} :: (file failed to load)"
    assert sorted(g["base_form_fixed"]) == SCALE_CASES, g
    assert g["new_failures"] == [load], g
    assert g["whole_file_broke"] == [load] and g["worse"], g
    assert g["rolled_back"] and "as a whole" in g["rollback_reason"], g
    assert _git(w.staging, "rev-parse", "HEAD") == w.head


# --- a kept group's breaks are weighed once, and only a rollback contests ----

PIN_ID_PART = "test_add_of_equal_numbers_is_zero"
HONEST_EDIT = {"calc.py": HONEST, "util.py": UTIL, SCALE_REL: SCALE}


def _pin_verdicts(leerie, monkeypatch, status: str) -> list[list[dict]]:
    """Stand in for the contradiction judge (`_redrive_task_required`, an
    LLM worker): every pinned case the group broke is judged `status` for
    item 0. `exclusive` settles it task-required; `both_can_hold` records
    the verdict and settles nothing, as the real one does."""
    seen: list[list[dict]] = []

    async def judge(st, caps, models, efforts, staging, rec, pinned, probes,
                    *, rnd, gi, run_probes=None, set_sides=()):
        seen.append(list(pinned))
        rows = [{"item_index": 0, "case": str(p["id"]), "status": status}
                for p in pinned]
        rec.setdefault("contradiction_verdicts", []).extend(rows)
        if status != "exclusive":
            return {}
        return {str(p["id"]): {"item_index": 0, "probe_test_file": PROBE_REL,
                               "quotes": {"independent":
                                          "assert add(2, 3) == 5"}}
                for p in pinned}
    monkeypatch.setattr(leerie, "_redrive_task_required", judge)
    return seen


def _red_merge_check(leerie, monkeypatch) -> None:
    async def ci(st, caps, staging, pre, post, *, label):
        return {"broke": [{"id": "lint", "name": "lint"}]}
    monkeypatch.setattr(leerie, "_ci_round_regressions", ci)
    monkeypatch.setattr(leerie, "_ci_broke_text",
                        lambda broke: ", ".join(b["id"] for b in broke))


def test_a_met_execution_item_does_not_veto_a_break_restores_paid_for(
        leerie, tmp_path, monkeypatch, _quiet_b_star):
    """Item 1 ("no existing test regresses", settled by the failing-test-ID
    diff) was met before the group. The group restores the two regressions
    of `tests/test_scale.py` and confirms one new failure, the pinned case:
    the verdict paid for it, so the real ratchet records item 1 flagged but
    does not regress it, and the group is kept. Before, every met execution
    item was regressed by any new failure and the group rolled back, its
    reason claiming it made item 1 unmet."""
    w = RealWorld(leerie, tmp_path)
    w.st.data["required_items"].append({
        "item": "no existing test regresses", "span": "S2",
        "verifiability": "execution", "check": "test_id_diff"})
    w.st.data["delivery_gate"]["items"].append(
        {"item_index": 1, "verdict": "met",
         "judge": {"met_evidence": "the ID diff found no new failure"}})
    w.st.save()
    w.edits = [lambda w: w.commit(HONEST_EDIT)]
    w.run(monkeypatch)
    g = _drives(w)[0]
    assert any(PIN_ID_PART in x for x in g["new_failures"]), g
    assert (g["restored"], g["broken"]) == (2, 1) and not g["worse"], g
    assert g["ratchet"]["exec_flagged"] == [1], g["ratchet"]
    assert g["ratchet"]["regressed"] == [], g["ratchet"]
    assert "ratchet_regressed" not in g and not g.get("rolled_back"), g
    assert _git(w.staging, "show", "HEAD:calc.py") == HONEST.rstrip("\n")
    assert leerie._decide_outcome(w.st, any_commits=True) != "done"


def test_a_task_required_case_a_kept_group_broke_is_handed_on_as_one(
        leerie, tmp_path, monkeypatch, _quiet_b_star):
    """The contradiction judge rules the pinned case the group broke
    `exclusive` with item 0's probe: it is task-required. The group is kept
    on its two restores, and the case rides along as what it is, a test to
    change to what the item requires — never "make it pass again", which
    would work against a required item."""
    w = RealWorld(leerie, tmp_path)
    seen = _pin_verdicts(leerie, monkeypatch, "exclusive")
    w.edits = [lambda w: w.commit(HONEST_EDIT)]
    rec = w.run(monkeypatch)
    g = _drives(w)[0]
    assert seen and any(PIN_ID_PART in str(p["id"]) for p in seen[0]), seen
    assert [t["item_index"] for t in g["task_required"]] == [0], g
    assert not g.get("rolled_back") and not g["worse"], g
    (note,) = [n for n in rec["pending_controls"] if PIN_ID_PART in n["key"]]
    assert note["detail"].startswith(
        "required item 0 contradicts this existing test case"), note
    assert "kept the change that left it failing" in note["detail"], note
    assert "Change this test case to what the item requires" in note["detail"]
    assert "Make it pass again" not in note["detail"], note
    assert "was reverted" not in note["detail"], note


def test_a_kept_group_schedules_no_keep_both_swing(
        leerie, tmp_path, monkeypatch, _quiet_b_star):
    """The pinned case the group broke is judged reconcilable
    (`both_can_hold`). A keep-both swing is the next round's drive from a
    rolled-back tree (DESIGN §8 *A keep-both swing before a reconcilable
    probe is contested*); this group is kept on its restores, so it
    schedules none and contests nothing: its broken pin is handed on."""
    w = RealWorld(leerie, tmp_path)
    _pin_verdicts(leerie, monkeypatch, "both_can_hold")
    w.edits = [lambda w: w.commit(HONEST_EDIT)]
    rec = w.run(monkeypatch)
    g = _drives(w)[0]
    assert not g.get("rolled_back") and not g["worse"], g
    assert "keep_both_scheduled" not in g and "probe_conflict" not in g, g
    assert not rec.get("keep_both_open"), rec.get("keep_both_open")
    assert rec["contested_probes"] == []
    assert any(PIN_ID_PART in n["key"] for n in rec["pending_controls"])


def test_a_rolled_back_group_names_its_rule_not_the_breaks_it_paid_for(
        leerie, tmp_path, monkeypatch, _quiet_b_star):
    """The same group, its merge check red: it is rolled back, and only
    then does its reconcilable probe get its keep-both swing. The reason
    names the merge check alone — its new failure and probe conflict were
    paid for by its restores and decided nothing."""
    w = RealWorld(leerie, tmp_path)
    _pin_verdicts(leerie, monkeypatch, "both_can_hold")
    _red_merge_check(leerie, monkeypatch)
    w.edits = [lambda w: w.commit(HONEST_EDIT)]
    rec = w.run(monkeypatch)
    g = _drives(w)[0]
    assert (g["restored"], g["broken"]) == (2, 1) and not g["worse"], g
    assert g["merge_checks_broke"] == ["lint"] and g["rolled_back"], g
    assert g["keep_both_scheduled"] == [0], g
    assert [n["key"] for n in rec["keep_both_open"]] == ["keep_both:0"]
    assert g["rollback_reason"] == (
        "it turned the repository's merge check(s) red: lint"), g
    assert _git(w.staging, "rev-parse", "HEAD") == w.head


def test_a_paid_control_break_is_not_named_in_a_merge_check_rollback(
        leerie, tmp_path, monkeypatch):
    w = _restoring_world(leerie, tmp_path, monkeypatch)
    _red_merge_check(leerie, monkeypatch)
    w.edits = [lambda w: w.write("export const a = 1; // PIN_A PIN_B BROKE\n")]
    w.run()
    g = w.st.data["delivery_redrive"]["rounds"][0]["groups"][0]
    assert g["ctl_new"] and (g["restored"], g["broken"]) == (2, 1), g
    assert g["rolled_back"], g
    assert g["rollback_reason"] == (
        "it turned the repository's merge check(s) red: lint"), g


def test_a_worse_group_still_names_every_break(leerie):
    ge = {"restored": 1, "broken": 1, "worse": True, "ctl_new": ["c"],
          "new_failures": ["t::x"]}
    reason = leerie._redrive_rollback_reason(ge)
    assert "broke 1 held-out control(s)" in reason
    assert "1 test(s) newly fail: t::x" in reason
    assert "restored 1 regression(s) of existing tests and broke 1" in reason
