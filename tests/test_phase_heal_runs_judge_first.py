"""`--phase heal` on a run with no judge `INDEX.json` runs the judge first (#520).

The heal arm of `main()` called `phase_judge(phase_run_dir, judge_out_dir,
caps, st, models)` without the required `efforts`, so the entry raised
`TypeError: phase_judge() missing 1 required positional argument: 'efforts'`
on every run that had not been judged yet — the heal path could not start.
`tests/test_phase_single_state.py`'s heal test seeds an `INDEX.json`, which
skips that call, so nothing executed it. The class is guarded repo-wide by
`tests/test_call_arity.py`; this file is the real-path proof.

The real `main()` is driven, with the real confinement entry, lock, State and
`phase_judge`; only the worker boundary (`claude_p`) is stubbed, returning the
judge's schema-valid verdict.
"""
from __future__ import annotations

import json
import sys

from tests.test_main_exception_arms import repo  # noqa: F401  (fixture)


def _seed(leerie, repo, run_id: str):
    run_dir = repo / ".leerie" / "runs" / run_id
    (run_dir / "subtasks").mkdir(parents=True)
    (run_dir / "state.json").write_text(json.dumps(
        {"task": "a trivial task", "run_layout": leerie.RUN_LAYOUT_VERSION}))
    (run_dir / "calls.ndjson").write_text(json.dumps(
        {"call_id": "c1", "call_type": "planner", "system_prompt": "s",
         "user_prompt": "u", "response_content": "{}"}) + "\n")
    return run_dir


def _stub_workers(leerie, monkeypatch) -> list[dict]:
    spawns: list[dict] = []

    async def claude_p(*a, **kw):
        spawns.append(kw)
        assert kw["schema_key"] == "judge", kw["schema_key"]
        return {"passed": True,
                "dimensions": {"schema_ok": True, "factual_ok": True,
                               "hallucination_ok": True},
                "rationale": "ok", "suggested_fixes": []}
    monkeypatch.setattr(leerie, "claude_p", claude_p)
    return spawns


def test_phase_heal_without_an_index_judges_first(leerie, monkeypatch, repo,
                                                   capsys):
    run_dir = _seed(leerie, repo, "heal-unjudged")
    index = run_dir / leerie.JUDGE_DIR_DEFAULT / "INDEX.json"
    assert not index.exists()
    spawns = _stub_workers(leerie, monkeypatch)
    # A non-default effort, so the judge receiving it proves the entry's
    # `efforts` reached `phase_judge` rather than some default.
    assert leerie.EFFORT_DEFAULT_PER_WORKER.get("judge") != "high"
    monkeypatch.setattr(sys, "argv", [
        "leerie", "--phase", "heal", "--run-id", "heal-unjudged",
        "--effort", "high"])

    assert leerie.main() is None

    # The judge ran, once, on the one captured call, with this entry's effort.
    assert len(spawns) == 1
    assert spawns[0]["effort"] == "high"
    assert spawns[0]["sid"] == "judge-planner-c1"
    # Its verdict is indexed, and heal read that index: all passing, so it
    # reports nothing to heal instead of crashing before the judge.
    assert json.loads(index.read_text()) == [
        {"call_id": "c1", "call_type": "planner", "passed": True}]
    out = capsys.readouterr()
    log = out.out + out.err
    assert "no judge INDEX.json found; running judge first" in log
    assert "no failing captures in judge index; nothing to heal" in log
