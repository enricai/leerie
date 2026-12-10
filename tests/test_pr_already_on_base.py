"""#1084: what the PR says was delivered comes from the run's typed records.

A `done` run whose feature subtask the satisfied probe dropped as already met
on the base, and whose every required item final detection read `met` on the
tree that ships, opened a PR saying the task's main request "is not
implemented here": the `pr_writer` saw only the diff, which is silent about
work the base already had, and nothing code-owned in the body said otherwise.
DESIGN §6 *What the base already had is stated from the run's records*.
"""
from __future__ import annotations

import asyncio
import json

import pytest

from tests.conftest import _run
from tests.conftest import per_repo
from tests.conftest import relocate_into_run_repo
from tests.conftest import run_git_cwd_first_stdout as _git
from tests.test_filter_satisfied_subtasks import (
    _CAPS, _EFFORTS, _MODELS, _make_state, _patch_probe, _sub)

FEATURE_EVIDENCE = ("the mode is on the base: tests/mode.test pins each "
                    "behaviour, all pass")


def _dropped() -> dict:
    return {
        # The probe on the base, standing against the falsifier.
        "feat-002": {"reason": "already_satisfied",
                     "title": "Add the opt-in mode",
                     "evidence": FEATURE_EVIDENCE,
                     "checked": ["tests/mode.test"], "provides": []},
        # The base covers it under another artifact name.
        "test-003": {"reason": "equivalent_coverage",
                     "title": "Cover the opt-in mode",
                     "evidence": "covered by tests/mode_extra.test"},
        # A mid-run no-op the base carries, written before drops kept titles.
        "docs-004": {"reason": "satisfied_on_base",
                     "evidence": "the README already says so"},
        # Read on the run branch: a sibling delivered it. Not a base fact.
        "feat-005": {"reason": "satisfied_by_sibling",
                     "title": "Wire the mode", "evidence": "feat-001 did"},
        # Off-tree drop: not a statement about delivery at all.
        "feat-006": {"reasons": ["'x' resolves under inspect-dir 'y'"],
                     "files": ["x"], "provides": []},
    }


def _section(body: str) -> str:
    start = body.index("## Already on the base")
    nxt = body.find("\n## ", start + 1)
    return body[start:] if nxt == -1 else body[start:nxt]


def test_end_state_lists_what_the_base_already_had(leerie):
    body = leerie._format_pr_end_state_section(
        {"dropped_subtasks": _dropped()})
    sec = _section(body)
    assert sec.splitlines()[4:] == [
        "- `docs-004` (nothing to change: the base carries it): "
        "the README already says so",
        "- **Add the opt-in mode** (`feat-002`, found met on the base): "
        + FEATURE_EVIDENCE,
        "- **Cover the opt-in mode** (`test-003`, covered on the base under "
        "another name): covered by tests/mode_extra.test",
    ]
    # Run-branch reads and off-tree drops say nothing about the base.
    assert "feat-005" not in body and "feat-006" not in body


def test_no_base_drop_renders_no_section(leerie):
    state = {"dropped_subtasks": {k: v for k, v in _dropped().items()
                                  if k in ("feat-005", "feat-006")}}
    assert "## Already on the base" not in (
        leerie._format_pr_end_state_section(state))


def test_the_fallback_body_carries_it(leerie):
    body = leerie.compose_pr_body(
        {"task": "t", "dropped_subtasks": _dropped()}, "run-1")
    assert ("- **Add the opt-in mode** (`feat-002`, found met on the base): "
            + FEATURE_EVIDENCE) in _section(body)


def test_a_worker_copy_of_the_heading_is_stripped(leerie):
    body, stripped = leerie._strip_worker_risk_sections(
        "## Summary\n\nfix\n\n## Already on the base\n\n- invented\n")
    assert stripped and body == "## Summary\n\nfix"


# --- the real `_compose_pr_via_llm` path, on a real run repository --------

@pytest.fixture(autouse=True)
def _restore(leerie):
    saved = leerie.claude_p
    yield
    leerie.claude_p = saved


@pytest.fixture
def env(leerie, tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@t")
    _git(repo, "config", "user.name", "t")
    (repo / "log.txt").write_text("fallback chosen: no mode\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    run_id = "a1084a1084a1"
    branch = f"leerie/runs/{run_id}"
    _git(repo, "checkout", "-q", "-b", branch)
    (repo / "log.txt").write_text("fallback chosen: real reasons\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "bugfix-001: state the real reasons")
    _git(repo, "checkout", "-q", "main")
    leerie_root = repo / ".leerie"
    run_dir = leerie_root / "runs" / run_id
    for d in ("subtasks", "logs"):
        (run_dir / d).mkdir(parents=True, exist_ok=True)
    st = leerie.State(leerie_root, run_id)
    st.data = {"task": "add the mode; fix the log label",
               "answers": {"source_of_truth": "codebase"},
               "required_items": [{"item": "an opt-in mode exists"},
                                  {"item": "the log states the real reasons"},
                                  {"item": "the mode is documented"}],
               "dropped_subtasks": _dropped(),
               **per_repo(working_branch="main")}
    st.save()
    relocate_into_run_repo(leerie, st)
    shipping = leerie._shipping_trees(st)
    assert shipping, "the run branch's tree could not be read"
    st.data["delivery_gate"] = {
        "final_sha": "f" * 40, "final_tree": shipping,
        "items": [
            {"item_index": 0, "verdict": "met", "by": []},
            {"item_index": 1, "verdict": "met", "by": []},
            # Re-checked on an earlier tree than the one that ships.
            {"item_index": 2, "verdict": "unmet", "by": ["judge"],
             "redrive_recheck": {"sha": "e" * 40, "tree": "d" * 40}}]}
    st.save()
    return {"leerie": leerie, "st": st, "run_dir": run_dir,
            "caps": dict(leerie.DEFAULT_CAPS)}


def _compose(env, worker_body: str) -> dict:
    c = env["leerie"]
    seen: list[dict] = []

    async def _writer(**kw):
        seen.append(json.loads(kw["user_prompt"]))
        return {"title": "t", "body": worker_body}

    c.claude_p = _writer
    asyncio.run(c._compose_pr_via_llm(env["st"], env["caps"], {}, {}, None))
    assert len(seen) == 1, "the pr_writer worker was not run"
    run_json = json.loads((env["run_dir"] / "run.json").read_text())
    return {"payload": seen[0], "body": run_json["pr_body"]}


def test_the_writer_is_told_each_items_verdict_and_what_the_base_had(env):
    got = _compose(env, "## Summary\n\nfix the label")
    p = got["payload"]
    assert p["required_items"] == [
        {"item_index": 0, "item": "an opt-in mode exists",
         "verdict": "met", "read_on_shipping_tree": True},
        {"item_index": 1, "item": "the log states the real reasons",
         "verdict": "met", "read_on_shipping_tree": True},
        {"item_index": 2, "item": "the mode is documented",
         "verdict": "unmet", "read_on_shipping_tree": False}]
    assert [(e["id"], e["reason"]) for e in p["already_on_base"]] == [
        ("docs-004", "satisfied_on_base"),
        ("feat-002", "already_satisfied"),
        ("test-003", "equivalent_coverage")]
    assert p["already_on_base"][1]["evidence"] == FEATURE_EVIDENCE


def test_the_shipped_body_states_it_whatever_the_writer_wrote(env):
    # The writer's own copy of the section is removed; the code's stands.
    got = _compose(env, "## Summary\n\nfix the label\n\n"
                        "## Already on the base\n\n- nothing\n")
    body = got["body"]
    assert body.count("## Already on the base") == 1
    assert "- nothing" not in body
    assert ("- **Add the opt-in mode** (`feat-002`, found met on the base): "
            + FEATURE_EVIDENCE) in _section(body)


# --- the drop record keeps the title the PR names the work by --------------

def test_a_satisfied_drop_keeps_its_subtasks_title(leerie, tmp_path,
                                                   monkeypatch):
    st = _make_state(leerie, tmp_path / "run")
    plans = [{"domain": "feature-implementation", "status": "ready",
              "subtasks": [_sub("feat-002", title="Add the opt-in mode"),
                           _sub("bugfix-001", title="Fix the label")]}]
    _patch_probe(leerie, monkeypatch, {
        "feat-002": {"satisfied": True, "evidence": FEATURE_EVIDENCE,
                     "checked": ["tests/mode.test"]}})
    _run(leerie._filter_satisfied_subtasks(
        plans, tmp_path, st, _CAPS, _MODELS, _EFFORTS))
    assert [s["id"] for s in plans[0]["subtasks"]] == ["bugfix-001"]
    assert st.data["dropped_subtasks"]["feat-002"]["title"] == (
        "Add the opt-in mode")
    assert leerie._pr_already_on_base(st.data) == [
        {"id": "feat-002", "title": "Add the opt-in mode",
         "reason": "already_satisfied", "evidence": FEATURE_EVIDENCE}]
