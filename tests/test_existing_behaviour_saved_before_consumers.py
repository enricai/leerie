"""The existing-behaviour record is saved before anything consumes it (DESIGN
§8 *The record is saved before anything consumes it*; issue #709).

`_check_existing_behaviour` measures the commit (B* pairs over every base form
the run changed: about 40 minutes on the run #709 reports), then hands the
record to workers — the cause classification and its questions, the
task-contradiction judges. Until #709 it wrote the record once, after all of
them, so a rate-limit pause during the judges left nothing on disk and the
resume measured the same commit again.

Real path: the real `_check_existing_behaviour` and `_base_form_regressions`
(real git, real pytest confined as a measurement is), the real
`_task_contradiction_verdict`. Only `claude_p` is stubbed, and the stop is the
real `RateLimitedExit` a rate-limited worker raises. A resume is the state on
disk read back, as a new orchestrator process reads it.
"""
from __future__ import annotations

import asyncio
import json

import pytest

from tests.test_task_contradiction_judge import (
    NO_STRIP_TESTS, REWRITTEN_500, RETRY_500, Judge, World, _answer)

CLIENT_CASE = ("tests/test_client.py :: "
               "tests.test_client.test_does_not_retry_a_500")
PARSE_CASE = "tests/test_parse.py :: tests.test_parse.test_strips_whitespace"


def _two_broken_cases(leerie, tmp_path) -> World:
    """A run whose tree breaks one pinned case in each of two test files."""
    w = World(leerie, tmp_path)
    w.commit({"client.py": RETRY_500, "tests/test_client.py": REWRITTEN_500,
              "parse.py": "def clean(s):\n    return s\n",
              "tests/test_parse.py": NO_STRIP_TESTS})
    return w


def _resume(w: World) -> dict:
    """What a resumed orchestrator starts from: the state on disk."""
    w.st.data = json.loads((w.st.run_dir / "state.json").read_text())
    return w.st.data


def _count_measurements(leerie, monkeypatch) -> list[str]:
    seen: list[str] = []
    real = leerie._base_form_regressions

    async def spy(st, caps, staging, before, **kw):
        seen.append(kw.get("label", ""))
        return await real(st, caps, staging, before, **kw)
    monkeypatch.setattr(leerie, "_base_form_regressions", spy)
    return seen


def _ids(rows) -> list[str]:
    return sorted(str(r["id"]) for r in rows or [])


def test_a_pause_during_the_judges_keeps_the_measurement(
        leerie, tmp_path, monkeypatch):
    """The judges' second call hits a rate limit. The record of the commit is
    on disk already, and the resume reuses it: no second measurement, and
    only the case with no verdict yet is judged."""
    w = _two_broken_cases(leerie, tmp_path)
    tree = asyncio.run(leerie._view_tree_sha(w.st, w.staging))
    measured = _count_measurements(leerie, monkeypatch)
    n = {"calls": 0}

    def paused_on_the_second(_prompt):
        n["calls"] += 1
        if n["calls"] == 2:
            return leerie.RateLimitedExit(None, "rate limited (test)")
        return _answer(exclusive=False)
    monkeypatch.setattr(leerie, "claude_p",
                        Judge(leerie, paused_on_the_second))
    with pytest.raises(leerie.RateLimitedExit):
        w.check()
    assert measured == ["existing-behaviour"]

    disk = _resume(w)
    rec = disk["existing_behaviour"]
    assert tree and rec["tree_sha"] == tree
    assert _ids(rec["changed"]) == [CLIENT_CASE, PARSE_CASE]
    first_after = rec["after"]
    assert [v["case"] for v in disk["task_contradiction_verdicts"]] == [
        CLIENT_CASE]

    judge = Judge(leerie, _answer(exclusive=False))
    monkeypatch.setattr(leerie, "claude_p", judge)
    rec = w.check()
    assert measured == ["existing-behaviour"]        # not measured again
    assert rec["after"] == first_after and rec["tree_sha"] == tree
    assert len(judge.calls) == 1                      # the unjudged case only
    assert "test_strips_whitespace" in judge.calls[0]["user_prompt"]
    assert "test_does_not_retry_a_500" not in judge.calls[0]["user_prompt"]
    assert _ids(rec["changed"]) == [CLIENT_CASE, PARSE_CASE]
    assert sorted(v["case"] for v in w.st.data["task_contradiction_verdicts"]
                  ) == [CLIENT_CASE, PARSE_CASE]


def test_a_pause_during_the_classification_resumes_it_on_the_saved_record(
        leerie, tmp_path, monkeypatch):
    """A stop inside the cause classification: the record is on disk marked
    `classify_pending`; the resume runs the classification on it, once, and
    never measures the commit again."""
    w = _two_broken_cases(leerie, tmp_path)
    tree = asyncio.run(leerie._view_tree_sha(w.st, w.staging))
    measured = _count_measurements(leerie, monkeypatch)
    classified: list[list[str]] = []
    real = leerie._base_form_classify

    async def classify(st, caps, staging, rec):
        classified.append(_ids(rec.get("changed")))
        if len(classified) == 1:
            raise leerie.RateLimitedExit(None, "rate limited (test)")
        await real(st, caps, staging, rec)
    monkeypatch.setattr(leerie, "_base_form_classify", classify)
    judge = Judge(leerie, _answer(exclusive=False))
    monkeypatch.setattr(leerie, "claude_p", judge)
    with pytest.raises(leerie.RateLimitedExit):
        w.check()
    assert judge.calls == []

    rec = _resume(w)["existing_behaviour"]
    assert rec["tree_sha"] == tree
    assert rec["classify_pending"] is True
    assert _ids(rec["changed"]) == [CLIENT_CASE, PARSE_CASE]

    rec = w.check()
    assert measured == ["existing-behaviour"]
    assert classified == [[CLIENT_CASE, PARSE_CASE]] * 2
    assert "classify_pending" not in rec
    assert len(judge.calls) == 2
    disk = _resume(w)["existing_behaviour"]
    assert "classify_pending" not in disk
    assert _ids(disk["changed"]) == [CLIENT_CASE, PARSE_CASE]

    # Done: a later call on the same commit classifies nothing again.
    w.check()
    assert len(classified) == 2 and measured == ["existing-behaviour"]
