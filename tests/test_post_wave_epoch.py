"""The whole-change post-wave steps of a run of several repositories
(IMPLEMENTATION §0.5 *Stage 3*, **The post-wave steps at N>1** and **Epoch
conversion**): the delivery gate, detection, the verdict's settle and
re-stamp, both PR reviews and the re-drive's orchestration record the
workspace epoch (`{alias: sha}`) and its trees (`{alias: tree}`), compare
with `_epoch_equal`; the re-drive runs once per repository, bound, so a group
drives, commits and rolls back in one repository.

Two real repositories, each with its own run repository and staging
worktree on the run branch (`tests/test_post_wave_per_repo.py`'s fixture).
Only workers (`claude_p`) and measurement processes are stubbed.
"""
from __future__ import annotations

import asyncio
import json
import sys
import traceback
from pathlib import Path

from tests.conftest import run_git_cwd_first_stdout as _git
from tests.test_post_wave_per_repo import (  # noqa: F401  (`ws` fixture)
    ALIASES, _Args, _clean_result, _record, _tip, _tree, ws)

ITEM = {"item": "each repository names its own site", "source_ref": "task"}


def _epoch(leerie, ws) -> dict[str, str]:
    return {a: _tip(leerie, ws, a) for a in ALIASES}


def _trees(leerie, ws) -> dict[str, str]:
    return {a: _tree(leerie, ws, a) for a in ALIASES}


def _commit(leerie, ws, alias: str, name: str) -> str:
    staging = leerie._staging_path(ws.run_dir, alias)
    (staging / name).write_text(f"{name}\n")
    _git(staging, "add", "-A")
    _git(staging, "-c", "user.email=t@t", "-c", "user.name=t", "commit",
         "-qm", name)
    # As after a worker: the run repository takes the commit.
    with leerie._bound_repo(alias):
        asyncio.run(leerie._take_after_worker(staging))
    return _tip(leerie, ws, alias)


def _judge_answer(user_prompt: str) -> dict:
    """A met verdict for every item the prompt lists, citing a line alpha's
    staging holds, by its repository."""
    head = user_prompt.index("REQUIRED ITEMS (")
    start = user_prompt.index("\n", head) + 1
    entries, _ = json.JSONDecoder().raw_decode(user_prompt, start)
    return {"verdicts": [{
        "item_index": e["item_index"], "met": True, "evidence": "named",
        "parts": [{"requirement": "named", "kind": "static",
                   "status": "met",
                   **({"checklist_index": e["checklist"][0][
                       "checklist_index"]} if e.get("checklist") else {}),
                   "cites": [{"repo": "alpha", "path": "alpha.py",
                              "line_start": 1, "line_end": 1,
                              "quote": "SITE = 'acmesite-alpha'"}]}]}
        for e in entries]}


class _Workers:
    """`claude_p` by schema: what each whole-change worker read and was
    asked, recorded."""

    def __init__(self, leerie):
        self.leerie = leerie
        self.calls: list[tuple[str, str]] = []

    async def __call__(self, **kw):
        key = kw["schema_key"]
        self.calls.append((key, str(kw["cwd"])))
        if key == "delivery_judge":
            return _judge_answer(kw["user_prompt"])
        if key == "delivery_enumerator":
            return {"sets": []}
        if key == "pr_reviewer":
            return {"findings": []}
        if key == "observability_judge":
            return {"items": []}
        return _clean_result()


def _base(leerie, ws) -> None:
    for a in ALIASES:
        base = _git(Path(ws.data["repos"][a]["root"]), "rev-parse", "main")
        ws.repo_set("base_sha", base, a)
        ws.repo_set("working_branch", "main", a)


def _models(leerie):
    return ({w: "sonnet" for w in leerie.WORKER_TYPES},
            {w: None for w in leerie.WORKER_TYPES})


# --- the block, driven through `_run_phases` -------------------------------

def test_the_block_records_the_workspace_epoch_and_swallows_nothing(
        leerie, ws, monkeypatch):
    """The real post-wave block at two repositories, its whole-change steps
    real: every whole-change record names both repositories' real staging
    commits and trees, and no advisory guard swallowed anything."""
    ws.data.update({"waves": [["s-a"]], "completed_waves": 1,
                    "current_phase": "phase 5: conformance",
                    "worker_count": 1, "subtask_status": {"s-a": "complete"},
                    "required_items": [dict(ITEM)]})
    _base(leerie, ws)
    for a in ALIASES:
        _record(ws, a)["test_id_diff"] = {"tree_sha": "0" * 40, "new": []}
    ws.save()
    logged: list[str] = []
    swallowed: list[str] = []

    def log(msg, *a, **k):
        logged.append(str(msg))
        # Inside an advisory `except`: what it swallowed, for the report.
        if sys.exc_info()[0] is not None:
            swallowed.append(traceback.format_exc())
    monkeypatch.setattr(leerie, "log", log)

    async def nothing(*a, **k):
        return None
    for name in ("phase_execute", "preflight", "_ensure_toolchain_installed",
                 "_select_active_oauth_token", "_run_acceptance_gate"):
        monkeypatch.setattr(leerie, name, nothing)
    monkeypatch.setattr(leerie, "_enforce_and_record_cgroup_containment",
                        lambda *a, **k: None)
    workers = _Workers(leerie)
    monkeypatch.setattr(leerie, "claude_p", workers)

    async def measure(tree, axes, st, caps, **kw):
        return {ax: {"ran": True, "passed": True, "measured": True,
                     "command": "true", "summary": ""} for ax in axes}

    async def regressions(st, caps, staging, base, **kw):
        return {"changed": [], "unsupported": [], "unmeasured": [],
                "after": _git(Path(staging), "rev-parse", "HEAD")}
    monkeypatch.setattr(leerie, "_measure_axes", measure)
    monkeypatch.setattr(leerie, "_confirm_final_test_failures", nothing)
    monkeypatch.setattr(leerie, "_base_form_regressions", regressions)
    seen: dict = {}

    async def finalize(leerie_dir, st, **kw):
        seen.update(json.loads(json.dumps(st.data)))
    monkeypatch.setattr(leerie, "phase_finalize", finalize)
    models, efforts = _models(leerie)

    asyncio.run(leerie._run_phases(
        _Args(), dict(leerie.DEFAULT_CAPS), ws.run_dir, ws, "codebase",
        "quiet", models, efforts))

    assert seen, "the block never reached phase_finalize"
    assert not [ln for ln in logged if "RepoUnbound" in ln], swallowed
    assert not [ln for ln in logged if " raised " in ln], swallowed
    epoch, trees = _epoch(leerie, ws), _trees(leerie, ws)
    assert epoch["alpha"] != epoch["beta"]
    dg = seen["delivery_gate"]
    assert dg["judged_before"]["sha"] == epoch
    assert dg["judged_before"]["tree"] == trees
    assert dg["final_sha"] == epoch
    assert dg["final_tree"] == trees
    assert [r["verdict"] for r in dg["items"]] == ["met"]
    # Detection reused the gate's verdict of the same epoch: one judge pass.
    judges = [c for c in workers.calls if c[0] == "delivery_judge"]
    assert len(judges) == 1
    # The judge read the workspace checkout: both repositories' commits.
    assert Path(judges[0][1]).parent.name == leerie.WORKSPACE_CHECKOUTS_NAME
    review = seen["pr_review"]
    assert review["head"] == epoch
    assert review["base"] == {a: seen["repos"][a]["base_sha"]
                              for a in ALIASES}
    # The re-drive ran once per repository, each record its own, started
    # at the workspace epoch (nothing was left to drive).
    for a in ALIASES:
        assert seen["repos"][a]["delivery_redrive"]["done"] is True
        assert seen["repos"][a]["delivery_redrive"]["start_sha"] == epoch
    assert "delivery_redrive" not in seen


# --- a verdict of an epoch -------------------------------------------------

def _detection_state(leerie, ws) -> None:
    ws.data["required_items"] = [dict(ITEM)]
    _base(leerie, ws)
    ws.save()


def test_a_verdict_is_kept_while_no_repository_moved(leerie, ws, monkeypatch):
    _detection_state(leerie, ws)
    epoch = _epoch(leerie, ws)
    ws.data["delivery_gate"] = {"unmet_final": [], "items": [],
                                "final_sha": dict(epoch),
                                "final_tree": _trees(leerie, ws)}
    workers = _Workers(leerie)
    monkeypatch.setattr(leerie, "claude_p", workers)
    models, efforts = _models(leerie)
    asyncio.run(leerie._run_delivery_detection(
        ws.run_dir, ws, dict(leerie.DEFAULT_CAPS), models, efforts))
    assert workers.calls == []
    assert ws.data["delivery_gate"]["final_sha"] == epoch


def test_a_verdict_is_dropped_when_one_repository_moved(
        leerie, ws, monkeypatch):
    _detection_state(leerie, ws)
    before = _epoch(leerie, ws)
    ws.data["delivery_gate"] = {"unmet_final": [], "items": [],
                                "final_sha": dict(before),
                                "final_tree": _trees(leerie, ws)}
    moved = _commit(leerie, ws, "beta", "later.txt")
    assert moved != before["beta"]
    assert not leerie._epoch_equal(before, leerie._workspace_epoch_sync(ws))
    workers = _Workers(leerie)
    monkeypatch.setattr(leerie, "claude_p", workers)
    models, efforts = _models(leerie)
    asyncio.run(leerie._run_delivery_detection(
        ws.run_dir, ws, dict(leerie.DEFAULT_CAPS), models, efforts))
    assert [c[0] for c in workers.calls].count("delivery_judge") == 1
    dg = ws.data["delivery_gate"]
    assert dg["final_sha"] == {"alpha": before["alpha"], "beta": moved}
    assert dg["final_tree"] == _trees(leerie, ws)


# --- the re-drive -----------------------------------------------------------

def test_the_redrive_runs_bound_in_each_repositorys_staging(
        leerie, ws, monkeypatch):
    """Every pass, so every group, drives in one repository's staging."""
    seen: list[tuple[str, Path]] = []

    async def one_pass(leerie_dir, st, caps, models, efforts):
        seen.append((leerie._repo_alias(),
                     leerie._staging_path(leerie_dir)))
    monkeypatch.setattr(leerie, "_run_delivery_redrive", one_pass)
    asyncio.run(leerie._redrive_every_repository(
        ws.run_dir, ws, {}, {}, {}))
    assert seen == [(a, leerie._staging_path(ws.run_dir, a))
                    for a in ALIASES]



def test_an_interrupted_group_is_undone_in_its_own_repository(
        leerie, ws, monkeypatch):
    start = _epoch(leerie, ws)
    _commit(leerie, ws, "beta", "half-done.txt")
    _record(ws, "beta")["delivery_redrive"] = {
        "in_flight": {"pre_sha": start["beta"], "round": 0, "group": 0}}
    ws.save()
    logged: list[str] = []
    monkeypatch.setattr(leerie, "log", lambda msg, *a, **k: logged.append(
        str(msg)))
    assert asyncio.run(leerie._resolve_in_flight_redrive(
        ws.run_dir, ws, {}, {}, {}))
    assert _epoch(leerie, ws) == start
    assert "in_flight" not in _record(ws, "beta")["delivery_redrive"]
    assert "delivery_redrive" not in _record(ws, "alpha")
    assert "delivery_redrive" not in ws.data
    assert not [ln for ln in logged if "RepoUnbound" in ln]


# --- the stored forms at one repository ------------------------------------

def test_one_repository_keeps_the_bare_sha(leerie, monkeypatch):
    monkeypatch.setenv("LEERIE_REPO_ALIASES", "app")
    monkeypatch.setenv("LEERIE_REPO_ALIAS", "app")
    assert leerie._epoch_store({"app": "abc"}) == "abc"
    assert leerie._epoch_store({}) == ""
    assert leerie._epoch_text("abcdef0123456789") == "abcdef012345"
    assert leerie._epoch_complete("abc")
    assert not leerie._epoch_complete("")
