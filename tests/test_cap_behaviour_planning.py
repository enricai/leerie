"""Behaviour of the planning and decomposition caps (DESIGN §13).

Each test drives the path that reads the cap, reaches it, and asserts the
outcome. Caps already executed by an older test are marked there instead:
`decompose_max_depth` and `decompose_noprogress_rounds` in
test_recursive_decompose.py, `forbidden_command_samples` in
test_forbidden_commands.py.
"""
from __future__ import annotations

import asyncio
import copy
import json

import pytest

from tests.test_defect_scope_audit import (
    AUDIT, EFFORTS as AUDIT_EFFORTS, MODELS as AUDIT_MODELS,
    _state as _audit_state)
from tests.test_multi_repo_planning import (  # noqa: F401  (fixtures)
    _plan, _planning_state, _sub, two_repos, work)
from tests.test_phase_classification_gate import (
    EFFORTS as GATE_EFFORTS, MODELS as GATE_MODELS,
    _minimal_state as _gate_state)


def _caps(leerie, **over):
    return {**leerie.DEFAULT_CAPS, **over}


def _run_planner(leerie, tmp_path, work, monkeypatch, caps, answer):
    """The real `phase_plan`; `answer(n)` is the n-th planner reply."""
    st = _planning_state(leerie, tmp_path, work)
    prompts: list[str] = []
    sids: list[str] = []

    async def worker(*_args, schema_key, user_prompt="", sid="", **_kw):
        if schema_key == "fit_judge":
            return {"score": 0.9}
        assert schema_key == "planner"
        prompts.append(user_prompt)
        sids.append(sid)
        return copy.deepcopy(answer(len(prompts)))

    monkeypatch.setattr(leerie, "claude_p", worker)
    try:
        plans = asyncio.run(leerie.phase_plan(
            st.data["task"], st, caps, {"planner": "sonnet"},
            {"planner": None}))
    finally:
        st.release_lock()
    return plans, prompts, sids


def _ready_plan():
    return _plan(_sub("feat-001", "alpha", "src/x.py"))


def _flagged(leerie, monkeypatch):
    """A planner check that never clears, with a new issue each round so
    the oscillation guard stays out of it."""
    seen: list[int] = []

    def check(*_a, **_k):
        seen.append(1)
        return [f"ISSUE_{len(seen)}: still wrong"]

    monkeypatch.setattr(leerie, "check_planner_output", check)


@pytest.mark.covers("cap:planner_check_rounds")
@pytest.mark.parametrize("rounds", [1, 2, 4])
def test_planner_rounds_are_spent_then_it_proceeds_with_warnings(
        leerie, tmp_path, work, monkeypatch, capsys, rounds):
    _flagged(leerie, monkeypatch)
    plans, prompts, _ = _run_planner(
        leerie, tmp_path, work, monkeypatch,
        _caps(leerie, planner_samples=1, planner_check_rounds=rounds),
        lambda n: _ready_plan())
    assert len(prompts) == rounds
    assert [s["id"] for s in plans[0]["subtasks"]] == ["feat-001"]
    assert f"ISSUE_{rounds}: still wrong" in capsys.readouterr().out


@pytest.mark.covers("cap:planner_samples")
@pytest.mark.parametrize("samples", [1, 3])
def test_planner_draws_that_many_samples_per_domain(
        leerie, tmp_path, work, monkeypatch, samples):
    plans, prompts, sids = _run_planner(
        leerie, tmp_path, work, monkeypatch,
        _caps(leerie, planner_samples=samples),
        lambda n: _ready_plan())
    category = "feature-implementation"
    expected = ([f"planner-{category}"] if samples == 1 else
                [f"planner-{category}-s{i}" for i in range(samples)])
    assert sorted(sids) == expected
    assert len(plans) == 1


@pytest.mark.covers("cap:confidence_rounds")
def test_confidence_rounds_reaches_the_planner_and_implementer_prompts(
        leerie, tmp_path, work, monkeypatch):
    """Prompt-governed (DESIGN §13 *Worker-internal caps*): the value the
    worker is told is the whole effect."""
    caps = _caps(leerie, planner_samples=1, confidence_rounds=5)
    _, prompts, _ = _run_planner(leerie, tmp_path, work, monkeypatch, caps,
                                 lambda n: _ready_plan())
    ctx = prompts[0].split("CONTEXT:\n", 1)[1].split("\n\nDecompose", 1)[0]
    assert json.loads(ctx)["confidence_rounds"] == 5

    st = _planning_state(leerie, tmp_path / "impl", work)
    try:
        with leerie._bound_repo("alpha"):
            lines = leerie._implementer_base_prompt(
                "feat-001", st.run_dir, caps, st, cwd_line="cwd")
    finally:
        st.release_lock()
    [line] = [x for x in lines if x.startswith("CONFIDENCE_ROUNDS:")]
    assert line.startswith("CONFIDENCE_ROUNDS: 5 (")


@pytest.mark.covers("cap:judgment_check_rounds")
@pytest.mark.parametrize("rounds", [1, 3])
def test_classification_still_wrong_after_the_rounds_dies(
        leerie, tmp_path, monkeypatch, capsys, rounds):
    st = _gate_state(leerie, tmp_path)
    judged: list[int] = []
    redrives: list[int] = []

    async def judge(**_kw):
        judged.append(1)
        return {"categories_reviewed": ["documentation"],
                "miscategorizations": [{
                    "kind": "missing_category",
                    "category": leerie.CATEGORIES[len(judged) - 1],
                    "concrete_work_evidence": "ships a page",
                }], "rationale": "still misses"}

    async def reclassify(*_a, **_k):
        redrives.append(1)

    monkeypatch.setattr(leerie, "claude_p", judge)
    monkeypatch.setattr(leerie, "phase_classify", reclassify)
    with pytest.raises(SystemExit):
        asyncio.run(leerie.phase_classification_gate(
            "task", st, _caps(leerie, judgment_check_rounds=rounds), False,
            GATE_MODELS, GATE_EFFORTS))
    assert len(judged) == rounds
    assert len(redrives) == rounds - 1


def _run_audit(leerie, tmp_path, monkeypatch, need, answers):
    st = _audit_state(leerie, tmp_path)
    calls: list[int] = []

    async def auditor(**_kw):
        calls.append(1)
        return copy.deepcopy(answers[min(len(calls), len(answers)) - 1])

    monkeypatch.setattr(leerie, "claude_p", auditor)
    scope = asyncio.run(leerie.phase_defect_scope_audit(
        "fix the bug", st, _caps(leerie, applicability_samples=need),
        AUDIT_MODELS, AUDIT_EFFORTS))
    return scope, len(calls)


_NOT_APPLICABLE = {"applicable": False, "sites": []}


@pytest.mark.covers("cap:applicability_samples")
@pytest.mark.parametrize("need", [1, 2, 4])
def test_not_applicable_needs_that_many_agreeing_samples(
        leerie, tmp_path, monkeypatch, need):
    scope, calls = _run_audit(leerie, tmp_path, monkeypatch, need,
                              [_NOT_APPLICABLE])
    assert scope == {"applicable": False}
    assert calls == need


@pytest.mark.covers("cap:applicability_samples")
def test_the_last_sample_inside_the_count_can_overrule(
        leerie, tmp_path, monkeypatch):
    scope, calls = _run_audit(
        leerie, tmp_path, monkeypatch, 3,
        [_NOT_APPLICABLE, _NOT_APPLICABLE, AUDIT])
    assert calls == 3
    assert [s["symbol"] for s in scope["sites"]] == [
        "merge_candidates", "collect_pending_rows"]


@pytest.mark.covers("cap:repo_map_tokens")
@pytest.mark.parametrize("repos", [1, 2])
def test_repo_map_is_cut_to_the_token_budget(leerie, monkeypatch, repos):
    """The planner's ranked subgraph fits the cap, shared equally between
    repositories."""
    repo_map = {"files": {f"src/module_{i:03}.py": [f"symbol_{i:03}_{j}"
                                                    for j in range(5)]
                          for i in range(200)},
                "refs": {}}
    maps = {f"repo{i}": repo_map for i in range(repos)}
    sizes = {}
    for budget in (100, 400):
        monkeypatch.setitem(leerie.DEFAULT_CAPS, "repo_map_tokens", budget)
        text = leerie._planning_repo_map_text(maps, {})
        listed = [ln for ln in text.splitlines() if "module_" in ln]
        assert listed
        # Labels are added after the cut, so measure without them.
        for alias in maps:
            text = text.replace(f"{alias}:", "")
        assert leerie._count_tokens_approx(text) <= budget + repos
        sizes[budget] = len(listed)
    assert sizes[100] < sizes[400] < 200 * repos


def _decompose(leerie, monkeypatch, tmp_path, caps, parent, score):
    st = _decompose_state(leerie, tmp_path)
    split: list[int] = []

    async def worker(*_a, schema_key, sid="", **_k):
        if schema_key == "fit_judge":
            return {"score": score if sid.endswith("-d0") else 1.0}
        assert schema_key == "splitter"
        split.append(1)
        return {"children": [{"id": "p-1", "title": "c",
                              "success_criteria_seed": "c",
                              "files_likely_touched": ["a.py"]}]}

    monkeypatch.setattr(leerie, "claude_p", worker)
    leaves = asyncio.run(leerie._recursive_decompose(
        parent, 0, st, caps, {}, {}, tmp_path))
    return leaves, len(split)


def _decompose_state(leerie, tmp_path):
    st = leerie.State(tmp_path / "state", "r1")
    st.run_dir.mkdir(parents=True, exist_ok=True)
    st.data = {"worker_count": 0}
    return st


@pytest.mark.covers("cap:decompose_fit_threshold")
@pytest.mark.parametrize("threshold, score, splits", [
    (0.70, 0.70, 0), (0.70, 0.69, 1), (0.50, 0.69, 0), (0.90, 0.85, 1),
])
def test_a_score_under_the_threshold_is_split(
        leerie, tmp_path, monkeypatch, threshold, score, splits):
    parent = {"id": "p", "title": "t", "success_criteria_seed": "c",
              "files_likely_touched": ["a.py"]}
    leaves, n = _decompose(
        leerie, monkeypatch, tmp_path,
        _caps(leerie, decompose_fit_threshold=threshold), parent, score)
    assert n == splits
    assert [x["id"] for x in leaves] == (["p-1"] if splits else ["p"])


@pytest.mark.covers("cap:subfile_split_max_span")
@pytest.mark.parametrize("span", [300, 700])
def test_a_file_over_the_span_cap_is_tiled_within_it(leerie, tmp_path, span):
    (tmp_path / "big.txt").write_text("line\n" * 1500)
    subtask = {"id": "feat-001", "title": "t", "success_criteria_seed": "c",
               "files_likely_touched": ["big.txt"], "change_shape": "sweep",
               "independent_sites": True, "sweep_sites": ["line"]}
    st = _decompose_state(leerie, tmp_path)

    async def run():
        return await leerie._recursive_decompose(
            {**subtask, "owned_region": {"file": "big.txt", "start": 1,
                                         "end": 1500}},
            0, st, _caps(leerie, subfile_split_max_span=span), {}, {},
            tmp_path)

    leaves = asyncio.run(run())
    spans = sorted((x["owned_region"]["start"], x["owned_region"]["end"])
                   for x in leaves)
    assert all(end - start + 1 <= span for start, end in spans)
    assert [n for s, e in spans for n in range(s, e + 1)] == list(
        range(1, 1501))
    assert len(leaves) == -(-1500 // span)
    assert st.data["worker_count"] == 0
