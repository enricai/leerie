"""The post-wave steps of a run of several repositories (IMPLEMENTATION §0.5
*Stage 3*, **The post-wave steps at N>1**): each per-repository step runs
bound, in that repository's real staging, and keeps its record in that
repository's record (`_repo_record`); a whole-change reader reads every
repository's.

Two real repositories, each with its own run repository and staging
worktree on the run branch, as a run leaves them after the waves. Only
workers (`claude_p`) and measurement processes are stubbed.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from tests.conftest import (relocate_into_run_repo,
                            run_git_cwd_first_stdout)

ALIASES = ("alpha", "beta")
RUN_ID = "r-post-wave"
TOKEN = "acmesite"


def _user_repo(root: Path, alias: str) -> None:
    """`root` with `main` at a base commit and the run branch one commit
    ahead, adding a line that names the report's site token."""
    root.mkdir(parents=True)
    run_git_cwd_first_stdout(root, "init", "-q", "-b", "main")
    run_git_cwd_first_stdout(root, "config", "user.email", "t@t")
    run_git_cwd_first_stdout(root, "config", "user.name", "t")
    (root / "README.md").write_text(f"# {alias}\n")
    run_git_cwd_first_stdout(root, "add", "-A")
    run_git_cwd_first_stdout(root, "commit", "-qm", "base")
    run_git_cwd_first_stdout(root, "checkout", "-qb", f"leerie/runs/{RUN_ID}")
    (root / f"{alias}.py").write_text(f"SITE = '{TOKEN}-{alias}'\n")
    run_git_cwd_first_stdout(root, "add", "-A")
    run_git_cwd_first_stdout(root, "commit", "-qm", "wave-1")
    run_git_cwd_first_stdout(root, "checkout", "-q", "main")


@pytest.fixture
def ws(leerie, tmp_path, monkeypatch):
    monkeypatch.setenv("LEERIE_REPO_ALIASES", ",".join(ALIASES))
    monkeypatch.setenv("LEERIE_REPO_ALIAS", ALIASES[0])
    work = tmp_path / "work"
    for a in ALIASES:
        _user_repo(work / a, a)
    st = leerie.State(tmp_path / "state", RUN_ID, repo_root=work)
    st.data = {
        "task": "x", "answers": {"source_of_truth": "codebase"},
        "verbosity": "quiet",
        "repos": {a: {"root": str(work / a), "working_branch": "main"}
                  for a in ALIASES},
        "defect_scope": {"ground_truth": {"inline_examples": [
            {"literal": f"see {TOKEN}", "site_identifying": True,
             "site_tokens": [TOKEN]}]}},
    }
    st.save()
    (st.run_dir / "logs").mkdir(exist_ok=True)
    for a in ALIASES:
        with leerie._bound_repo(a):
            staging = leerie._staging_path(st.run_dir)
            staging.parent.mkdir(parents=True)
            run_git_cwd_first_stdout(work / a, "worktree", "add", "-q", str(staging),
                 f"leerie/runs/{RUN_ID}")
            relocate_into_run_repo(leerie, st)
    st.save()
    yield st
    st.release_lock()


def _tip(leerie, st, alias: str) -> str:
    return run_git_cwd_first_stdout(leerie._staging_path(st.run_dir, alias), "rev-parse", "HEAD")


def _tree(leerie, st, alias: str) -> str:
    return run_git_cwd_first_stdout(leerie._staging_path(st.run_dir, alias), "rev-parse",
                "HEAD^{tree}")


def _each(leerie, fn) -> None:
    """The post-wave block's shape for one per-repository step."""
    for a in ALIASES:
        with leerie._bound_repo(a):
            fn()


def _record(st, alias: str) -> dict:
    return st.data["repos"][alias]


# --- the delivery span ------------------------------------------------------

def test_delivery_span_opens_per_repository_at_its_own_tip(leerie, ws):
    def open_span():
        leerie._unsettle(ws, "delivery", leerie._run_repo_rev(
            ws, f"refs/heads/{leerie._compute_run_branch(ws.run_id)}"
                "^{commit}"), keep=True)
    _each(leerie, open_span)
    tips = {a: _tip(leerie, ws, a) for a in ALIASES}
    assert tips["alpha"] != tips["beta"]
    for a in ALIASES:
        assert _record(ws, a)["unsettled"] == {"delivery": tips[a]}
    assert "unsettled" not in ws.data


# --- the site-token check ---------------------------------------------------

def test_site_tokens_are_read_per_repository_and_shown_with_it(leerie, ws):
    _each(leerie, lambda: leerie._warn_site_token_leaks(ws, ws.run_dir))
    for a in ALIASES:
        hits = _record(ws, a)["site_token_warnings"]
        assert [(h["token"], h["file"]) for h in hits] == [(TOKEN, f"{a}.py")]
    assert "site_token_warnings" not in ws.data
    shown = sorted(h["file"] for h in leerie._site_token_hits_of(ws.data))
    assert shown == ["alpha:alpha.py", "beta:beta.py"]


# --- final conformance ------------------------------------------------------

def _clean_result() -> dict:
    axis = {"ran": True, "passed": True, "command": "true", "summary": ""}
    return {"subtask_id": "_final", "rules_files_read": [],
            "rule_violations_fixed": [], "rule_violations_residual": [],
            "docs_updates": [], "tests_updates": [],
            "build": dict(axis), "lint": dict(axis), "tests": dict(axis),
            "summary": "nothing to do",
            "production_evidence": {"exercised": True, "how": "true",
                                    "observed": "ok"}}


def test_final_conformance_routes_items_and_records_per_repository(
        leerie, ws, monkeypatch):
    # Item 0 is claimed by alpha's subtask, item 1 by beta's; item 2 by none.
    (ws.run_dir / "plan.json").write_text(json.dumps({"subtasks": {
        "s-a": {"id": "s-a", "repo": "alpha",
                "claims": {"items": [{"item_index": 0}]}},
        "s-b": {"id": "s-b", "repo": "beta",
                "claims": {"items": [{"item_index": 1}]}}}}))
    ws.data["required_items"] = [{"item": f"item {i}"} for i in range(3)]
    unmet = [{"item_index": i, "evidence": f"unmet-evidence-{i}"}
             for i in range(3)]
    prompts: dict[str, str] = {}

    async def claude_p(**kw):
        prompts[leerie._repo_alias()] = kw["user_prompt"]
        assert Path(kw["cwd"]) == leerie._staging_path(ws.run_dir).resolve()
        return _clean_result()

    async def measure(tree, axes, st, caps, **kw):
        return {ax: {"ran": True, "passed": True, "measured": True,
                     "command": "true", "summary": ""}
                for ax in ("build", "lint", "tests")}

    async def no_new_failures(*a, **k):
        return None
    monkeypatch.setattr(leerie, "claude_p", claude_p)
    monkeypatch.setattr(leerie, "_measure_axes", measure)
    monkeypatch.setattr(leerie, "_confirm_final_test_failures",
                        no_new_failures)
    caps = dict(leerie.DEFAULT_CAPS)
    models = {w: "sonnet" for w in leerie.WORKER_TYPES}
    efforts = {w: None for w in leerie.WORKER_TYPES}

    async def run():
        for a in ALIASES:
            with leerie._bound_repo(a):
                await leerie._run_final_conformance(
                    ws.run_dir, ws, caps, models, efforts,
                    unmet_required_items=leerie._unmet_items_of_repo(
                        ws.run_dir, unmet, a))
    asyncio.run(run())

    assert "unmet-evidence-0" in prompts["alpha"]
    assert "unmet-evidence-1" not in prompts["alpha"]
    assert "unmet-evidence-1" in prompts["beta"]
    assert "unmet-evidence-0" not in prompts["beta"]
    assert all("unmet-evidence-2" in p for p in prompts.values())
    # Each repository's trees differ, so a record measured on another
    # repository's staging cannot pass for this one's.
    assert len({_tree(leerie, ws, a) for a in ALIASES}) == len(ALIASES)
    for a in ALIASES:
        fin = _record(ws, a)["conformance"]["_final"]
        assert fin["tree_sha"] == _tree(leerie, ws, a)
    assert "conformance" not in ws.data


# --- the failing-test-ID diff ----------------------------------------------

def test_test_id_diff_refresh_keeps_each_repositorys_record(leerie, ws):
    stale = "0" * 40
    for a in ALIASES:
        _record(ws, a)["test_id_diff"] = {"tree_sha": stale, "new": []}

    async def run():
        for a in ALIASES:
            with leerie._bound_repo(a):
                await leerie._refresh_shipping_test_id_diff(
                    ws.run_dir, ws, dict(leerie.DEFAULT_CAPS),
                    label="test-id-diff-final")
    asyncio.run(run())

    for a in ALIASES:
        tree = _tree(leerie, ws, a)
        assert _record(ws, a)["test_id_diff"]["stale_for_tree"] == tree
        assert _record(ws, a)["shipping_tests_gap"]["tree_sha"] == tree
    assert "test_id_diff" not in ws.data
    gaps = [e for e in ws.data.get("needs_human_verification") or []
            if e.get("source") == leerie.FINAL_DIFF_GAP_SOURCE]
    # One repository's refresh never replaces the other's gap.
    assert sorted(e["repo"] for e in gaps) == list(ALIASES)


def test_test_outcome_reads_every_repository_on_its_own_tree(leerie, ws):
    trees = {a: _tree(leerie, ws, a) for a in ALIASES}
    for a in ALIASES:
        _record(ws, a)["test_id_diff"] = {
            "tree_sha": trees[a], "candidates": [], "new": []}
    assert leerie._test_outcome_verdict(ws, trees)["verdict"] == "met"
    _record(ws, "beta")["test_id_diff"]["new"] = ["t::x"]
    v = leerie._test_outcome_verdict(ws, trees)
    assert (v["verdict"], v["new"]) == ("unmet", ["beta:t::x"])
    _record(ws, "beta")["test_id_diff"]["new"] = []
    # One repository's diff of another tree is no verdict of the change.
    v = leerie._test_outcome_verdict(ws, {**trees, "alpha": "1" * 40})
    assert v["verdict"] == "unknown" and v["reason"].startswith("alpha: ")


# --- existing behaviour -----------------------------------------------------

def test_existing_behaviour_is_recorded_per_repository(
        leerie, ws, monkeypatch):
    async def regressions(st, caps, staging, base, **kw):
        # What the base-form check measured: this staging, this base.
        return {"changed": [], "unsupported": [],
                "unmeasured": [f"{Path(staging).name}:{base}"],
                "after": run_git_cwd_first_stdout(Path(staging), "rev-parse", "HEAD")}
    monkeypatch.setattr(leerie, "_base_form_regressions", regressions)

    async def run():
        for a in ALIASES:
            with leerie._bound_repo(a):
                await leerie._check_existing_behaviour(
                    ws.run_dir, ws, dict(leerie.DEFAULT_CAPS), {}, {})
    asyncio.run(run())

    for a in ALIASES:
        rec = _record(ws, a)["existing_behaviour"]
        assert rec["tree_sha"] == _tree(leerie, ws, a)
        assert rec["after"] == _tip(leerie, ws, a)
        assert rec["unmeasured"] == [f"staging:{_record(ws, a)['base_sha']}"]
    assert "existing_behaviour" not in ws.data
    gaps = [e for e in ws.data.get("needs_human_verification") or []
            if e.get("source") == leerie.BASE_FORM_GAP_SOURCE]
    assert sorted(e["repo"] for e in gaps) == list(ALIASES)


# --- CI parity --------------------------------------------------------------

def test_ci_parity_unmet_reads_every_repository(leerie, ws):
    _record(ws, "alpha")["ci_parity"] = {"final": {"unmet": [{"id": "lint"}]}}
    _record(ws, "beta")["ci_parity"] = {"final": {"unmet": [{"id": "lint"},
                                                            {"id": "e2e"}]}}
    got = leerie._ci_parity_unmet(ws)
    assert [(u["repo"], u["id"]) for u in got] == [
        ("alpha", "lint"), ("beta", "lint"), ("beta", "e2e")]
    # The stored entries are as at one repository.
    assert "repo" not in _record(ws, "alpha")["ci_parity"]["final"]["unmet"][0]


# --- the whole-change readers of the moved records -------------------------

def test_set_aside_answers_go_to_the_asking_repository(leerie, ws):
    for a in ALIASES:
        _record(ws, a)["conformance"] = {"_final": {"residual_defects": []}}
    finding = {"finding_id": "unmet-0", "kind": "unmet_required_item",
               "item": 0, "where": "required item 0", "file": "",
               "quote": "", "text": "t"}
    ws.data["intent_questions"] = {
        "intent-finding-beta-unmet-0": {
            "qid": "intent-finding-beta-unmet-0", "source": "set_aside",
            "context": {"finding": finding, "repo": "beta"}}}
    ws.data["answers"]["intent-finding-beta-unmet-0"] = "yes"
    asyncio.run(leerie._apply_set_aside_answers(ws, {}, {}, {}))
    assert _record(ws, "alpha")["conformance"]["_final"][
        "residual_defects"] == []
    assert len(_record(ws, "beta")["conformance"]["_final"][
        "residual_defects"]) == 1


def test_results_digest_reads_every_repositorys_final_axes(leerie, ws):
    for a in ALIASES:
        _record(ws, a)["conformance"] = {"_final": {
            "tree_sha": _tree(leerie, ws, a),
            "result": {"tests": {"command": f"test-{a}", "passed": True}}}}
    own = leerie._orchestrator_results_digest(
        ws, leerie._staging_path(ws.run_dir, "alpha"))
    assert "[orchestrator final-tree tests (alpha)] $ test-alpha" in own
    assert "[orchestrator final-tree tests (beta)] $ test-beta" in own



def test_results_digest_reads_each_repositorys_held_out_results_on_its_head(
        leerie, ws, tmp_path):
    """#1478 at several repositories: a set measured on its repository's own
    staging HEAD — by a re-drive round, the gate's verdict still of another
    commit — is on the record under that repository, looked up with it
    bound; a result of the other repository's HEAD is not its verdict."""
    for a in ALIASES:
        acc_dir = tmp_path / f"acc-{a}"
        (acc_dir / "acc").mkdir(parents=True)
        (acc_dir / "acc" / "test_d.py").write_text(f"# {a}\n")
        set1 = {"index": 1, "valid": True, "dir": str(acc_dir),
                "defect_files": ["acc/test_d.py"], "control_files": [],
                "support_files": []}
        _record(ws, a)["acceptance"] = {"sets": [set1], "gate": {
            "final_sha": "0" * 40, "final": [{"index": 1, "passed": False,
                                              "failing_files": [
                                                  "acc/test_d.py"]}]}}
    with leerie._bound_repo("beta"):
        set_b = _record(ws, "beta")["acceptance"]["sets"][0]
        leerie._heldout_result_put(ws, set_b, {
            "index": 1, "passed": True, "failing_files": [],
            "sha": _tip(leerie, ws, "beta")})
    with leerie._bound_repo("alpha"):
        set_a = _record(ws, "alpha")["acceptance"]["sets"][0]
        leerie._heldout_result_put(ws, set_a, {
            "index": 1, "passed": True, "failing_files": [],
            "sha": _tip(leerie, ws, "beta")})
    own = leerie._orchestrator_results_digest(
        ws, leerie._staging_path(ws.run_dir, "alpha"))
    assert [ln for ln in own.splitlines() if "held-out" in ln] == [
        "[orchestrator held-out acceptance set beta/1] result on the final "
        "tree: passed"]

def test_one_repository_keeps_every_record_flat(leerie, tmp_path,
                                                monkeypatch):
    monkeypatch.setenv("LEERIE_REPO_ALIASES", "app")
    monkeypatch.setenv("LEERIE_REPO_ALIAS", "app")
    data = {"ci_parity": {"final": {"unmet": [{"id": "lint"}]}},
            "site_token_warnings": [{"token": "t", "file": "a.py"}]}
    assert leerie._ci_parity_unmet_from(data) == [{"id": "lint"}]
    assert leerie._site_token_hits_of(data) == [{"token": "t",
                                                 "file": "a.py"}]
    assert leerie._repo_holders(data) == [(None, data)]


# --- the block itself, driven through `_run_phases` -------------------------

class _Args:
    resume = True
    task = None
    answers = None

    def __getattr__(self, name):
        return False


# The whole-change steps (each once over the whole change), and the held-out
# gate's own per-repository loop: none of them is under test here.
_WHOLE_CHANGE = (
    "_extract_contract_literals", "_run_delivery_prejudge", "_run_pr_review",
    "_run_delivery_recheck", "_run_acceptance_gate",
    "_run_delivery_detection", "_acceptance_item_flips",
    "_run_delivery_redrive", "_settle_delivery_verdict",
    "_run_shipping_pr_review", "_resolve_in_flight_redrive")


def test_the_block_runs_every_per_repository_step_bound(
        leerie, ws, monkeypatch):
    """The real post-wave block at two repositories: each per-repository
    step writes its own repository's record, and no advisory guard of the
    block swallowed an unbound access."""
    ws.data.update({"waves": [["s-a"]], "completed_waves": 1,
                    "current_phase": "phase 5: conformance",
                    "worker_count": 1, "subtask_status": {"s-a": "complete"}})
    for a in ALIASES:
        _record(ws, a)["test_id_diff"] = {"tree_sha": "0" * 40, "new": []}
    ws.save()
    logged: list[str] = []
    monkeypatch.setattr(leerie, "log", lambda msg, *a, **k: logged.append(
        str(msg)))

    async def nothing(*a, **k):
        return None

    async def prejudge(*a, **k):
        return []
    for name in _WHOLE_CHANGE:
        monkeypatch.setattr(leerie, name, nothing)
    monkeypatch.setattr(leerie, "_run_delivery_prejudge", prejudge)
    for name in ("phase_execute", "preflight", "_ensure_toolchain_installed",
                 "_select_active_oauth_token"):
        monkeypatch.setattr(leerie, name, nothing)
    monkeypatch.setattr(leerie, "_enforce_and_record_cgroup_containment",
                        lambda *a, **k: None)

    async def claude_p(**kw):
        return _clean_result()

    async def measure(tree, axes, st, caps, **kw):
        return {ax: {"ran": True, "passed": True, "measured": True,
                     "command": "true", "summary": ""} for ax in axes}

    async def regressions(st, caps, staging, base, **kw):
        return {"changed": [], "unsupported": [], "unmeasured": [],
                "after": run_git_cwd_first_stdout(Path(staging), "rev-parse", "HEAD")}
    monkeypatch.setattr(leerie, "claude_p", claude_p)
    monkeypatch.setattr(leerie, "_measure_axes", measure)
    monkeypatch.setattr(leerie, "_confirm_final_test_failures", nothing)
    monkeypatch.setattr(leerie, "_base_form_regressions", regressions)
    seen: dict = {}

    async def finalize(leerie_dir, st, **kw):
        seen.update(json.loads(json.dumps(st.data)))
    monkeypatch.setattr(leerie, "phase_finalize", finalize)

    asyncio.run(leerie._run_phases(
        _Args(), dict(leerie.DEFAULT_CAPS), ws.run_dir, ws, "codebase",
        "quiet", {w: "sonnet" for w in leerie.WORKER_TYPES},
        {w: None for w in leerie.WORKER_TYPES}))

    assert seen, "the block never reached phase_finalize"
    for a in ALIASES:
        rec = seen["repos"][a]
        assert [h["file"] for h in rec["site_token_warnings"]] == [f"{a}.py"]
        assert rec["conformance"]["_final"]["tree_sha"] == _tree(leerie, ws, a)
        assert rec["test_id_diff"]["stale_for_tree"] == _tree(leerie, ws, a)
        assert rec["existing_behaviour"]["tree_sha"] == _tree(leerie, ws, a)
    for key in ("site_token_warnings", "conformance", "test_id_diff",
                "existing_behaviour"):
        assert key not in seen
    # Every step is bound, the in-flight re-drive's call sites included:
    # each repository's interrupted group is resolved in its own staging.
    assert [ln for ln in logged if "RepoUnbound" in ln] == []
    assert not [ln for ln in logged if " raised " in ln]
