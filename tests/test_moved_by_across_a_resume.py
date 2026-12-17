"""Which step moved the run branch is a fact about the commit, never about
which call of the delivery re-drive is running (DESIGN §9 *Where it runs,
and what it starts from*; #994).

In #994 a kept re-drive round committed, the run stopped before the
re-decision of that commit, and the resume's `_run_delivery_redrive` set
`start_sha` to that commit (the commit its own call starts on). The
re-decision then recorded `moved_by: "a step before the delivery re-drive"`
for the re-drive's own work, beside an `introduced_by` naming the round that
wrote the new defect: the record contradicted itself and misattributed the
residual defect's cause.

Real path: `_run_final_conformance`, a first `_run_delivery_redrive` that
stops right after round 1 is kept (the judgment of round 1's commit, the last
step of its verdict since #1314, judges nothing; the first re-decision after
the verdict raises, the shape of a stop), then
the resume's real
`_run_delivery_redrive`. Real git, State and run repository; only
`claude_p` is stubbed (the harness of
`tests/test_redecided_defects_are_redriven.py`).
"""
from __future__ import annotations

import asyncio

from tests.test_defect_standing_from_shipped_tree import _reported
from tests.test_redecided_defects_are_redriven import (
    FILLER, GOOD_B, GOOD_N, LATE, NEW, _commit, _world)


class _Stopped(BaseException):
    """The run stopping between round 1's keep and its re-decision."""


def test_a_kept_rounds_commit_is_the_redrives_after_a_resume(
        leerie, tmp_path, monkeypatch):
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

    asyncio.run(leerie._run_final_conformance(w.dir, w.st, w.caps, m, e,
                                              unmet_required_items=[]))
    real = leerie._redecide_final_defects
    calls: list[int] = []

    async def stops_after_round_1(*a: object, **k: object) -> object:
        # Call 1 is the re-decision at the call's start. The one made in
        # round 1, on its commit — the verdict's last step (DESIGN §8 *A
        # defect the group's own lines introduce is judged, and given back,
        # in the round*), while the group is in flight — judges nothing
        # here, as a re-decision with nothing standing and no new finding
        # does: round 1 is kept on a commit no re-decision read. The next,
        # after round 1 is kept, is where the run stops.
        calls.append(1)
        rd = w.st.data.get("delivery_redrive") or {}
        if rd.get("in_flight"):
            return None
        if len(calls) > 1:
            raise _Stopped()
        return await real(*a, **k)
    monkeypatch.setattr(leerie, "_redecide_final_defects",
                        stops_after_round_1)
    try:
        asyncio.run(leerie._run_delivery_redrive(w.dir, w.st, w.caps, m, e))
    except _Stopped:
        pass
    else:
        raise AssertionError("the first call never reached its re-decision "
                             "after round 1")
    monkeypatch.setattr(leerie, "_redecide_final_defects", real)

    rec = w.st.data["delivery_redrive"]
    [r1] = rec["rounds"][0]["groups"]
    assert not r1.get("rolled_back") and r1["post_sha"] != r1["pre_sha"]
    assert not rec.get("done")
    # Stopped after the keep, not inside the verdict.
    assert not rec.get("in_flight")
    kept = r1["post_sha"]
    assert all(x.get("sha") != kept for x in
               w.st.data["conformance"].get("_redecisions") or [])

    # The resume.
    asyncio.run(leerie._run_delivery_redrive(w.dir, w.st, w.caps, m, e))
    rec = w.st.data["delivery_redrive"]
    # The premise: the resumed call starts on round 1's commit.
    assert rec["start_sha"] == kept
    new_key = leerie._solution_defect_key(_reported(NEW))
    [row] = [x for x in w.st.data["conformance"]["_redecisions"]
             if x.get("sha") == kept]
    assert row["why"] == "moved"
    assert row["moved_by"] == "the delivery re-drive"
    assert row["new_defects"] == [new_key]
    # The same row names the round that wrote it: the two now agree.
    assert row["introduced_by"] == {
        new_key: [{"round": 1, "group": 0, "keep_items": []}]}
