"""Tests for phase_provision_gate (DESIGN §8, §6½): the install-recipe gate
that runs an independent provision_judge, gates on a non-empty recipe_failures
array, dies on a failing lockfile-table step, and sends a failing step a
worker chose back to that worker (DESIGN §8 *A failing step goes back to
whatever chose it*).
"""
from __future__ import annotations

import asyncio
import inspect
import json

import pytest

from tests.source_calls import call_at, call_offsets


def _state(leerie, tmp_path, recipe, run_id="test-provision-gate-aaa"):
    leerie_root = tmp_path / ".leerie"
    (leerie_root / "runs" / run_id).mkdir(parents=True)
    st = leerie.State(leerie_root, run_id)
    st.data = {"task": "test", "worker_count": 0,
               "provision": {"recipe": recipe, "mise_versions": {}}}
    st.save()
    return st


def _caps(leerie):
    caps = dict(leerie.DEFAULT_CAPS)
    caps["judgment_check_rounds"] = 3
    return caps


MODELS = {"provision_judge": "opus"}
EFFORTS = {"provision_judge": "medium"}

_PIP_RECIPE = [{"kind": "install", "command": ["pip", "install", "-r",
                                               "requirements.txt"],
                "working_dir": ".", "timeout_s": 300}]


# === Tier 1: wiring ========================================================

class TestWiring:
    def test_invokes_provision_judge(self, leerie):
        src = inspect.getsource(leerie.phase_provision_gate)
        assert 'schema_key="provision_judge"' in src

    def test_uses_run_checked_loop(self, leerie):
        src = inspect.getsource(leerie.phase_provision_gate)
        assert call_offsets(src, "_run_checked_loop")

    def test_dies_on_failure(self, leerie):
        src = inspect.getsource(leerie.phase_provision_gate)
        assert call_offsets(src, "die")

    def test_called_after_provision_in_run_phases(self, leerie):
        src = inspect.getsource(leerie._run_phases)
        assert call_offsets(src, "phase_provision_gate")
        i_prov = call_at(src, "phase_provision")
        i_gate = call_at(src, "phase_provision_gate")
        assert i_prov < i_gate


# === Tier 2: behavioral ====================================================

def test_kind_none_recipe_cheap_skips(leerie, tmp_path, monkeypatch):
    st = _state(leerie, tmp_path,
                [{"kind": "none", "command": [], "working_dir": ".",
                  "timeout_s": 0}])

    async def fake_claude_p(**kwargs):
        pytest.fail("provision_judge must not run for a kind:none recipe")

    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    asyncio.run(leerie.phase_provision_gate(
        tmp_path, st, _caps(leerie), MODELS, EFFORTS))
    assert "provision_recipe_gate" not in st.data


def test_clean_recipe_passes(leerie, tmp_path, monkeypatch):
    st = _state(leerie, tmp_path, _PIP_RECIPE)

    async def fake_claude_p(**kwargs):
        return {"recipe_reviewed": True, "recipe_failures": [],
                "rationale": "runs fine"}

    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    asyncio.run(leerie.phase_provision_gate(
        tmp_path, st, _caps(leerie), MODELS, EFFORTS))
    assert st.data.get("provision_recipe_gate") is not None


def test_broken_recipe_dies(leerie, tmp_path, monkeypatch):
    """A concrete recipe failure die()s immediately (detect-and-die, no
    re-drive)."""
    st = _state(leerie, tmp_path, _PIP_RECIPE)

    async def fake_claude_p(**kwargs):
        return {"recipe_reviewed": True, "recipe_failures": [{
            "kind": "missing_break_system_packages",
            "command": "pip install -r requirements.txt",
            "concrete_reason": "externally-managed system Python fails",
            "fix": "add --break-system-packages",
        }], "rationale": "would fail"}

    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    with pytest.raises(SystemExit):
        asyncio.run(leerie.phase_provision_gate(
            tmp_path, st, _caps(leerie), MODELS, EFFORTS))


def test_vague_failure_does_not_gate(leerie, tmp_path, monkeypatch):
    """A failure missing concrete_reason is dropped and must NOT die."""
    st = _state(leerie, tmp_path, _PIP_RECIPE)

    async def fake_claude_p(**kwargs):
        return {"recipe_reviewed": True, "recipe_failures": [{
            "kind": "missing_break_system_packages",
            "command": "pip install",
            "concrete_reason": "",  # vague → dropped
            "fix": "x",
        }], "rationale": "hand-wave"}

    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    asyncio.run(leerie.phase_provision_gate(
        tmp_path, st, _caps(leerie), MODELS, EFFORTS))


def test_judge_crash_degrades(leerie, tmp_path, monkeypatch):
    st = _state(leerie, tmp_path, _PIP_RECIPE)

    async def fake_claude_p(**kwargs):
        raise leerie.WorkerError("crash")

    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    asyncio.run(leerie.phase_provision_gate(
        tmp_path, st, _caps(leerie), MODELS, EFFORTS))


# === A failing step goes back to whatever chose it (#908) ==================

_TABLE_BASE = [{"kind": "install", "command": ["pnpm", "install"],
                "working_dir": ".", "timeout_s": 600}]
_GENERATE = {"kind": "install", "command": ["pnpm", "run", "db:generate"],
             "working_dir": "."}
_PUSH = {"kind": "install", "command": ["pnpm", "run", "db:push"],
         "working_dir": "."}


def _table_state(leerie, tmp_path, blt_install):
    st = _state(leerie, tmp_path, _TABLE_BASE + blt_install)
    st.data["provision"].update({"source": "table",
                                 "blt_install": blt_install})
    st.save()
    return st


def _push_failure(step):
    return {"kind": "wrong_image_assumption", "step": step,
            "command": "pnpm run db:push",
            "concrete_reason": "prisma db push needs a database server the "
                               "image does not have",
            "fix": "Drop `pnpm run db:push`; db:generate builds the client."}


def test_failing_chosen_step_goes_back_to_blt_discovery(
        leerie, tmp_path, monkeypatch):
    """The issue's run B: the table's base plus two install steps
    blt_discovery chose, one of which the judge finds would fail. The step
    goes back to blt_discovery with the judge's reason; its new answer drops
    it, the rebuilt recipe keeps the table's base, and the gate passes."""
    st = _table_state(leerie, tmp_path, [_GENERATE, _PUSH])
    judged: list[list] = []
    blt_asks: list[dict] = []

    async def fake_claude_p(**kw):
        judged.append(list(st.data["provision"]["recipe"]))
        if len(judged) == 1:
            return {"recipe_reviewed": True,
                    "recipe_failures": [_push_failure(2)],
                    "rationale": "db:push would fail"}
        return {"recipe_reviewed": True, "recipe_failures": [],
                "rationale": "runs"}

    async def fake_discover_blt(st_, caps, models, efforts, repo_root,
                                recipe, feedback=""):
        blt_asks.append({"recipe": list(recipe), "feedback": feedback,
                         # Dropped while re-detecting, and saved so: a run
                         # killed here resumes into a full phase_provision.
                         "recorded": "recipe" in json.loads(
                             (st_.run_dir / "state.json").read_text()
                         ).get("provision", {})})
        st_.data["provision"]["blt_install"] = [_GENERATE]
        return [_GENERATE]

    async def no_detection(*a, **k):
        pytest.fail("a table base is kept, never re-detected")

    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    monkeypatch.setattr(leerie, "_discover_blt", fake_discover_blt)
    monkeypatch.setattr(leerie, "_detect_base_recipe", no_detection)
    asyncio.run(leerie.phase_provision_gate(
        tmp_path, st, _caps(leerie), MODELS, EFFORTS))

    assert len(blt_asks) == 1
    assert blt_asks[0]["recipe"] == _TABLE_BASE
    assert blt_asks[0]["recorded"] is False
    assert "pnpm run db:push" in blt_asks[0]["feedback"]
    assert "needs a database server" in blt_asks[0]["feedback"]
    assert judged == [_TABLE_BASE + [_GENERATE, _PUSH],
                      _TABLE_BASE + [_GENERATE]]
    assert st.data["provision"]["recipe"] == _TABLE_BASE + [_GENERATE]
    assert st.data["provision"]["gate"] == "passed"


def test_failing_table_step_dies_without_a_re_ask(
        leerie, tmp_path, monkeypatch):
    """A lockfile-table step comes out the same on every run: its failure
    is fatal on the round that finds it, and nothing is re-asked."""
    st = _table_state(leerie, tmp_path, [_GENERATE])
    calls: list[str] = []

    async def fake_claude_p(**kw):
        calls.append(kw["schema_key"])
        return {"recipe_reviewed": True, "recipe_failures": [{
            **_push_failure(0), "command": "pnpm install"}],
            "rationale": "x"}

    async def never(*a, **k):
        pytest.fail("a table step's failure re-asks no worker")

    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    monkeypatch.setattr(leerie, "_detect_provision_recipe", never)
    with pytest.raises(SystemExit):
        asyncio.run(leerie.phase_provision_gate(
            tmp_path, st, _caps(leerie), MODELS, EFFORTS))
    assert calls == ["provision_judge"]
    assert "gate" not in st.data["provision"]


def test_chosen_step_still_failing_dies_after_the_rounds(
        leerie, tmp_path, monkeypatch):
    """A worker that keeps choosing a failing step (a new failure each
    round, so no early repeat stop) is re-asked judgment_check_rounds - 1
    times and the run dies on the last judge round."""
    st = _table_state(leerie, tmp_path, [_PUSH])
    judge_rounds: list[int] = []
    asks: list[str] = []

    async def fake_claude_p(**kw):
        judge_rounds.append(len(judge_rounds))
        return {"recipe_reviewed": True, "recipe_failures": [{
            **_push_failure(1),
            "command": f"pnpm run db:push --try {len(judge_rounds)}"}],
            "rationale": "x"}

    async def fake_discover_blt(st_, caps, models, efforts, repo_root,
                                recipe, feedback=""):
        asks.append(feedback)
        st_.data["provision"]["blt_install"] = [_PUSH]
        return [_PUSH]

    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    monkeypatch.setattr(leerie, "_discover_blt", fake_discover_blt)
    with pytest.raises(SystemExit):
        asyncio.run(leerie.phase_provision_gate(
            tmp_path, st, _caps(leerie), MODELS, EFFORTS))
    assert judge_rounds == [0, 1, 2]
    assert len(asks) == 2
    assert "gate" not in st.data["provision"]


def test_failing_provision_worker_step_goes_back_to_provision(
        leerie, tmp_path, monkeypatch):
    """When the table abstained, the whole base is the provision worker's:
    a failing base step goes back to it, told the judge's reason."""
    st = _state(leerie, tmp_path, list(_PIP_RECIPE))
    st.data["provision"].update({"source": "llm", "blt_install": []})
    st.save()
    fixed = [{**_PIP_RECIPE[0], "command": [
        "pip", "install", "--break-system-packages", "-r",
        "requirements.txt"]}]
    told: list[str] = []

    async def fake_claude_p(**kw):
        if kw["schema_key"] == "provision":
            told.append(kw["user_prompt"])
            return {"recipe": fixed}
        if st.data["provision"]["recipe"] == fixed:
            return {"recipe_reviewed": True, "recipe_failures": [],
                    "rationale": "runs"}
        return {"recipe_reviewed": True, "recipe_failures": [{
            "kind": "missing_break_system_packages", "step": 0,
            "command": "pip install -r requirements.txt",
            "concrete_reason": "externally-managed system Python fails",
            "fix": "add --break-system-packages"}], "rationale": "x"}

    async def fake_discover_blt(st_, caps, models, efforts, repo_root,
                                recipe, feedback=""):
        st_.data["provision"]["blt_install"] = []
        return []

    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    monkeypatch.setattr(leerie, "_discover_blt", fake_discover_blt)
    monkeypatch.setattr(leerie, "_detect_recipe_from_lockfiles",
                        lambda r: [])
    monkeypatch.setattr(leerie, "_gather_provision_fixtures", lambda r: {})
    monkeypatch.setattr(leerie, "_format_provision_user_prompt",
                        lambda f, t: "detect the recipe")
    monkeypatch.setattr(leerie, "check_provision_output", lambda r, p: [])
    monkeypatch.setattr(leerie, "_recipe_program_issues",
                        lambda *a, **k: [])
    asyncio.run(leerie.phase_provision_gate(
        tmp_path, st, _caps(leerie), MODELS, EFFORTS))
    assert len(told) == 1
    assert "externally-managed system Python fails" in told[0]
    assert st.data["provision"]["recipe"] == fixed
    assert st.data["provision"]["source"] == "llm"
    assert st.data["provision"]["gate"] == "passed"


@pytest.mark.parametrize("step,origin", [
    (0, "table"), (1, "table"), (2, "blt_discovery"), (3, "blt_discovery"),
    (None, "table"), (4, "unknown"), (-1, "unknown")])
def test_recipe_step_origin(leerie, step, origin):
    prov = {"source": "table", "recipe": [{}, {}, {}, {}],
            "blt_install": [{}, {}]}
    assert leerie._recipe_step_origin(prov, step) == origin


def test_recipe_step_origin_llm_base_and_unrecorded_source(leerie):
    prov = {"source": "llm", "recipe": [{}, {}], "blt_install": [{}]}
    assert [leerie._recipe_step_origin(prov, s) for s in (0, 1, None)] == [
        "llm", "blt_discovery", "llm"]
    assert leerie._recipe_step_origin({"recipe": [{}]}, 0) == "unknown"
