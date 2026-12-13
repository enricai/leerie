"""The bulleted DESIGN §12 checks that had no executing test of one side.

Most of the nine bullets are covered by `covers("check:...")` marks on the
tests that already execute them; this file holds only the missing halves.
"""
from __future__ import annotations

import asyncio
import json

import pytest


def _subtask(sid: str, **kw) -> dict:
    return {"id": sid, "title": sid, "intent": "i",
            "success_criteria_seed": "s", "repo": "app",
            "files_likely_touched": [], "depends_on": [], "requires": [],
            "provides": [], "size": "small", **kw}


# --- wave order --------------------------------------------------------- #

@pytest.mark.covers(
    "check:the-scheduler-does-not-trust-a-planner-s-ordering-it-computes")
def test_an_order_that_already_respects_the_graph_is_kept(leerie):
    plans = [{"domain": "d", "status": "ready", "subtasks": [
        _subtask("a-001"), _subtask("a-002"),
        _subtask("a-003", depends_on=["a-001"])]}]

    _subtasks, waves = leerie._schedule(plans)

    assert waves == [["a-001", "a-002"], ["a-003"]]


# --- schema validation, through the real claude_p ----------------------- #

_VALID = {
    "categories": ["testing"], "questions": [],
    "source_of_truth": "codebase",
    "span_dispositions": [], "section_roles": [], "required_items": [],
    "confidence": {"classification": 9.5, "basis": "b",
                   "falsifiers_tested": [], "contradictions_reconciled": [],
                   "gap_to_close": {}},
}


def _call_claude_p(leerie, tmp_path, monkeypatch, payload):
    """Run the real `claude_p` over a stand-in CLI that, like the real one,
    emits `structured_output` only for output matching `--json-schema`."""
    jsonschema = pytest.importorskip("jsonschema")
    argvs: list[list[str]] = []

    async def fake_invoke(cmd, *args, **kwargs):
        argvs.append(cmd)
        schema = json.loads(cmd[cmd.index("--json-schema") + 1])
        ok = jsonschema.Draft7Validator(schema).is_valid(payload)
        return {"type": "result", "subtype": "success", "is_error": False,
                "terminal_reason": "completed", "num_turns": 1,
                "result": json.dumps(payload),
                "structured_output": payload if ok else None, "usage": {}}

    monkeypatch.setattr(leerie, "_invoke", fake_invoke)
    st = leerie.State(tmp_path / ".leerie", "schema-run-aaa111")
    st.run_dir.mkdir(parents=True, exist_ok=True)
    st.data = {"worker_count": 0, "verbosity": "quiet",
               "telemetry": {"calls": 0, "cost_usd": 0.0,
                             "input_tokens": 0, "output_tokens": 0}}
    st.save()
    # A judgment worker is refused the checkout itself as its cwd.
    worktree = tmp_path / "planning"
    worktree.mkdir()

    def call():
        return asyncio.run(leerie.claude_p(
            user_prompt="u", system_prompt="s", schema_key="classifier",
            cwd=str(worktree), allowed_tools="Read", max_turns=5,
            autonomous=False, caps=dict(leerie.DEFAULT_CAPS), st=st,
            model="sonnet", sid="classifier"))

    return call, argvs


@pytest.mark.covers(
    "check:every-worker-result-is-schema-validated-before-it-is-acted-on")
def test_schema_invalid_output_is_never_returned(
        leerie, tmp_path, monkeypatch):
    invalid = {k: v for k, v in _VALID.items() if k != "categories"}
    call, argvs = _call_claude_p(leerie, tmp_path, monkeypatch, invalid)

    with pytest.raises(leerie.WorkerError):
        call()
    assert len(argvs) == 2


@pytest.mark.covers(
    "check:every-worker-result-is-schema-validated-before-it-is-acted-on")
def test_schema_valid_output_is_returned_as_is(leerie, tmp_path, monkeypatch):
    call, argvs = _call_claude_p(leerie, tmp_path, monkeypatch, _VALID)

    assert call() == _VALID
    assert len(argvs) == 1


# --- reconciler cycle gate ---------------------------------------------- #

@pytest.mark.covers(
    "check:the-orchestrator-does-not-trust-the-reconciler-to-verify-its")
def test_an_acyclic_reconciliation_is_not_respawned(
        leerie, tmp_path, monkeypatch):
    plans = [{"domain": "d", "status": "ready", "subtasks": [
        _subtask("a-001", provides=["server"],
                 requires=[{"tag": "runtime-libs", "extent": "in_plan"}],
                 files_likely_touched=["a.py"]),
        _subtask("a-002", provides=["runtime-deps"],
                 files_likely_touched=["b.py"])]}]
    calls = []

    async def fake_claude_p(**kwargs):
        calls.append(kwargs)
        return {"renames": [{"sid": "a-001", "from": "runtime-libs",
                             "to": "runtime-deps"}],
                "tag_ops": [], "added_provides": [], "added_subtasks": [],
                "dependency_edges": [], "merged_subtasks": [],
                "confidence": {"reconciliation": 9.5, "basis": "b",
                               "falsifiers_tested": [],
                               "contradictions_reconciled": [],
                               "gap_to_close": {}}}

    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    st = leerie.State(tmp_path / ".leerie", "example-run-aaa111")
    st.run_dir.mkdir(parents=True, exist_ok=True)
    st.data = {"task": "t", "worker_count": 0}
    st.save()

    result = asyncio.run(leerie.phase_reconcile(
        plans, "t", st, dict(leerie.DEFAULT_CAPS),
        {"reconciler": "sonnet"}, {"reconciler": None}))

    assert len(calls) == 1
    assert leerie._schedule(result)[1] == [["a-002"], ["a-001"]]


# --- a self-score gates nothing ---------------------------------------- #

def _scored_plan(score: float, files: list[str]) -> dict:
    return {"domain": "testing", "status": "ready",
            "subtasks": [_subtask("test-001", files_likely_touched=files)],
            "confidence": {"task_understanding": score,
                           "decomposition_quality": score, "basis": "b",
                           "falsifiers_tested": [],
                           "contradictions_reconciled": [],
                           "gap_to_close": {}}}


@pytest.mark.covers(
    "check:the-orchestrator-does-not-trust-a-worker-s-confidence-score-at")
def test_a_self_score_neither_raises_nor_clears_a_structural_issue(
        leerie, tmp_path):
    """DESIGN §12 (with §8 *Self-graded confidence is advisory*): the
    structural checks decide, and the plan's own score changes nothing. A
    clean plan scored 2.0 is not re-asked; a plan naming a path that does
    not exist gets the same issue whether it scores itself 2.0 or 10.0."""
    (tmp_path / "src").mkdir()
    clean, phantom = ["src/new.py"], ["nowhere/new.py"]

    for score in (2.0, 10.0):
        assert leerie.check_planner_output(
            _scored_plan(score, clean), tmp_path, "testing") == []
    low, high = (leerie.check_planner_output(
        _scored_plan(score, phantom), tmp_path, "testing")
        for score in (2.0, 10.0))
    assert low == high == [
        "PHANTOM_PATH: test-001 lists 'nowhere/new.py' in "
        "files_likely_touched but no ancestor directory exists under the "
        "repo root"]
