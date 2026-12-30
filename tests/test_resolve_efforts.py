"""Tests for resolve_efforts().

Per-worker precedence (highest first):
  1. --effort-<worker> CLI flag
  2. --effort CLI flag
  3. LEERIE_EFFORT_<WORKER> env var
  4. LEERIE_EFFORT env var
  5. effort_<worker> in leerie.toml
  6. effort in leerie.toml
  7. EFFORT_DEFAULT_PER_WORKER[<worker>] (judgment workers → "medium")
  8. EFFORT_DEFAULT (None — flag omitted from CLI invocation)

The judgment-workers-pinned, acting-workers-unset split was introduced
to reduce same-job subtask-count variance. Sampling stochasticity in
`claude -p` cannot be pinned (no --temperature / --seed); effort is the
strongest determinism dial available.
"""
from __future__ import annotations

import argparse

import pytest


WORKERS = ("classifier", "planner", "reconciler", "plan_overlap_judge",
           "satisfied_probe", "provision", "implementer", "integrator",
           "conformer")

# The expected default per worker, with no overrides. Judgment workers
# get "medium" (lowered from "high" post-Opus-5, see IMPLEMENTATION.md §2).
# implementer/conformer — the code-writing workers — are pinned to "low"
# (cost/latency, distinct from the judgment "medium"). satisfied_probe
# has no effort default and resolves to None.
DEFAULTS: dict[str, str | None] = {
    "classifier": "medium",
    "planner":    "medium",
    "reconciler": "medium",
    "plan_overlap_judge": "medium",
    "satisfied_probe": None,
    "provision":  "medium",
    "integrator": "medium",
    "implementer": "low",
    "conformer":  "low",
}


def ns(**overrides):
    """Build an argparse.Namespace with --effort and every --effort-<w>
    defaulted to None (the argparse default when the flag isn't passed)."""
    base = {"effort": None, **{f"effort_{w}": None for w in WORKERS}}
    base.update(overrides)
    return argparse.Namespace(**base)


@pytest.fixture
def repo_root(tmp_path, monkeypatch):
    """An empty repo-root with every LEERIE_EFFORT* env var unset."""
    monkeypatch.delenv("LEERIE_EFFORT", raising=False)
    for w in WORKERS:
        monkeypatch.delenv(f"LEERIE_EFFORT_{w.upper()}", raising=False)
    return tmp_path


def test_all_unset_defaults_per_worker(leerie, repo_root):
    """With no overrides, judgment workers default to 'medium' and the
    code-writing acting workers (implementer, conformer) are pinned to
    'low'. Pins both the global default (None) and the per-worker
    override table together."""
    efforts = leerie.resolve_efforts(repo_root, ns())
    worker_slice = {w: efforts[w] for w in WORKERS}
    assert worker_slice == DEFAULTS
    assert leerie.EFFORT_DEFAULT is None
    # Judgment workers default to medium; implementer/conformer to low.
    assert leerie.EFFORT_DEFAULT_PER_WORKER.get("planner") == "medium"
    assert leerie.EFFORT_DEFAULT_PER_WORKER.get("classifier") == "medium"
    assert leerie.EFFORT_DEFAULT_PER_WORKER.get("implementer") == "low"
    assert leerie.EFFORT_DEFAULT_PER_WORKER.get("conformer") == "low"


def test_global_env_applies_to_every_worker(leerie, repo_root, monkeypatch):
    """A global LEERIE_EFFORT overrides the per-worker defaults too, so
    acting workers get the global value rather than None."""
    monkeypatch.setenv("LEERIE_EFFORT", "max")
    efforts = leerie.resolve_efforts(repo_root, ns())
    assert {w: efforts[w] for w in WORKERS} == {w: "max" for w in WORKERS}


def test_per_worker_env_overrides_global_env(leerie, repo_root, monkeypatch):
    monkeypatch.setenv("LEERIE_EFFORT", "low")
    monkeypatch.setenv("LEERIE_EFFORT_PLANNER", "max")
    efforts = leerie.resolve_efforts(repo_root, ns())
    assert efforts["planner"] == "max"
    for w in WORKERS:
        if w != "planner":
            assert efforts[w] == "low"


def test_global_toml_applies_to_every_worker(leerie, repo_root):
    (repo_root / "leerie.toml").write_text("effort = high\n")
    efforts = leerie.resolve_efforts(repo_root, ns())
    assert {w: efforts[w] for w in WORKERS} == {w: "high" for w in WORKERS}


def test_per_worker_toml_overrides_global_toml(leerie, repo_root):
    (repo_root / "leerie.toml").write_text(
        "effort = low\neffort_integrator = max\n")
    efforts = leerie.resolve_efforts(repo_root, ns())
    assert efforts["integrator"] == "max"
    for w in WORKERS:
        if w != "integrator":
            assert efforts[w] == "low"


def test_env_beats_toml(leerie, repo_root, monkeypatch):
    (repo_root / "leerie.toml").write_text("effort = low\n")
    monkeypatch.setenv("LEERIE_EFFORT", "max")
    efforts = leerie.resolve_efforts(repo_root, ns())
    assert {w: efforts[w] for w in WORKERS} == {w: "max" for w in WORKERS}


def test_global_cli_beats_global_env_and_toml(leerie, repo_root, monkeypatch):
    (repo_root / "leerie.toml").write_text("effort = low\n")
    monkeypatch.setenv("LEERIE_EFFORT", "low")
    efforts = leerie.resolve_efforts(repo_root, ns(effort="max"))
    assert {w: efforts[w] for w in WORKERS} == {w: "max" for w in WORKERS}


def test_per_worker_cli_beats_everything(leerie, repo_root, monkeypatch):
    (repo_root / "leerie.toml").write_text(
        "effort = low\neffort_planner = low\n")
    monkeypatch.setenv("LEERIE_EFFORT", "low")
    monkeypatch.setenv("LEERIE_EFFORT_PLANNER", "low")
    efforts = leerie.resolve_efforts(repo_root,
                                   ns(effort="low", effort_planner="max"))
    assert efforts["planner"] == "max"
    for w in WORKERS:
        if w != "planner":
            assert efforts[w] == "low"


def test_full_precedence_per_worker(leerie, repo_root, monkeypatch):
    # Per-worker CLI > global CLI > per-worker env > global env >
    # per-worker TOML > global TOML > per-worker default > EFFORT_DEFAULT.
    # Exercise one rung at a time on the planner (which has a per-worker
    # default of "medium"). Implementer also has a per-worker default
    # now ("low") — both are rung 7, so no rung-8 EFFORT_DEFAULT fallback
    # is exercised for either here (see test_all_unset_defaults_per_worker
    # for the rung-8 None case, still true for satisfied_probe).
    cfg = repo_root / "leerie.toml"

    # rung 7 (per-worker default → "medium" for planner, "low" for implementer)
    assert leerie.resolve_efforts(repo_root, ns())["planner"] == "medium"
    assert leerie.resolve_efforts(repo_root, ns())["implementer"] == "low"

    # rung 6: global TOML beats default
    cfg.write_text("effort = low\n")
    assert leerie.resolve_efforts(repo_root, ns())["planner"] == "low"
    assert leerie.resolve_efforts(repo_root, ns())["implementer"] == "low"

    # rung 5: per-worker TOML beats global TOML
    cfg.write_text("effort = low\neffort_planner = medium\n")
    assert leerie.resolve_efforts(repo_root, ns())["planner"] == "medium"

    # rung 4: global env beats both TOML rungs
    monkeypatch.setenv("LEERIE_EFFORT", "max")
    assert leerie.resolve_efforts(repo_root, ns())["planner"] == "max"

    # rung 3: per-worker env beats global env
    monkeypatch.setenv("LEERIE_EFFORT_PLANNER", "low")
    assert leerie.resolve_efforts(repo_root, ns())["planner"] == "low"

    # rung 2: global CLI beats env (per-worker CLI still unset)
    assert leerie.resolve_efforts(repo_root, ns(effort="xhigh"))["planner"] == "xhigh"

    # rung 1: per-worker CLI beats global CLI
    assert leerie.resolve_efforts(
        repo_root, ns(effort="xhigh", effort_planner="max"))["planner"] == "max"


def test_bad_global_env_dies(leerie, repo_root, monkeypatch, capsys):
    monkeypatch.setenv("LEERIE_EFFORT", "extreme")
    with pytest.raises(SystemExit) as exc:
        leerie.resolve_efforts(repo_root, ns())
    assert exc.value.code != 0
    err = capsys.readouterr().err
    assert "LEERIE_EFFORT" in err
    assert "extreme" in err
    assert "is not one of" in err


def test_bad_per_worker_env_dies(leerie, repo_root, monkeypatch, capsys):
    monkeypatch.setenv("LEERIE_EFFORT_INTEGRATOR", "ludicrous")
    with pytest.raises(SystemExit) as exc:
        leerie.resolve_efforts(repo_root, ns())
    assert exc.value.code != 0
    err = capsys.readouterr().err
    assert "LEERIE_EFFORT_INTEGRATOR" in err
    assert "ludicrous" in err


def test_bad_global_toml_dies(leerie, repo_root, capsys):
    (repo_root / "leerie.toml").write_text("effort = bogus\n")
    with pytest.raises(SystemExit) as exc:
        leerie.resolve_efforts(repo_root, ns())
    assert exc.value.code != 0
    err = capsys.readouterr().err
    assert "leerie.toml" in err
    assert "bogus" in err
    assert "is not one of" in err


def test_bad_per_worker_toml_dies(leerie, repo_root, capsys):
    (repo_root / "leerie.toml").write_text("effort_classifier = nope\n")
    with pytest.raises(SystemExit) as exc:
        leerie.resolve_efforts(repo_root, ns())
    assert exc.value.code != 0
    err = capsys.readouterr().err
    assert "effort_classifier" in err
    assert "nope" in err


def test_empty_env_treated_as_unset(leerie, repo_root, monkeypatch):
    """Empty / whitespace-only env vars fall through as if unset, so the
    per-worker default table (DEFAULTS) wins — not "" for all. Pins that
    the strip-then-falsy check in resolve_efforts hasn't been replaced
    with a default-value substitution."""
    monkeypatch.setenv("LEERIE_EFFORT", "")
    monkeypatch.setenv("LEERIE_EFFORT_PLANNER", "   ")
    efforts = leerie.resolve_efforts(repo_root, ns())
    assert {w: efforts[w] for w in WORKERS} == DEFAULTS


def test_every_value_accepted_in_global_env(leerie, repo_root, monkeypatch):
    for level in leerie.EFFORT_VALUES:
        monkeypatch.setenv("LEERIE_EFFORT", level)
        efforts = leerie.resolve_efforts(repo_root, ns())
        assert {w: efforts[w] for w in WORKERS} == {w: level for w in WORKERS}


def test_post_run_workers_resolved(leerie, repo_root, monkeypatch):
    """Judge and heal are not in WORKER_TYPES so they don't get per-worker
    --effort-<W> flags, but they still honor the global LEERIE_EFFORT. With
    no global override they fall through to None (no per-worker default)."""
    # Default: no override → None
    efforts = leerie.resolve_efforts(repo_root, ns())
    assert efforts["judge"] is None
    assert efforts["heal"] is None

    # Global env propagates to post-run workers
    monkeypatch.setenv("LEERIE_EFFORT", "max")
    efforts = leerie.resolve_efforts(repo_root, ns())
    assert efforts["judge"] == "max"
    assert efforts["heal"] == "max"


def test_judgment_workers_pinned_set(leerie):
    """Pins the exact key set of EFFORT_DEFAULT_PER_WORKER, and which
    workers get 'medium' vs 'low'. Adding a worker to either set — or a
    stray unrelated key — should be a deliberate decision, not a silent
    drift."""
    judgment_workers = {
        "classifier", "planner", "reconciler", "plan_overlap_judge",
        "provision", "integrator", "pr_writer", "dep_capture",
        "fit_judge", "splitter", "adherence_judge",
        # Independent adversarial verifiers (DESIGN §8) — each is itself the
        # authoritative gate replacing a self-graded confidence axis, so each
        # runs on the judgment tier at the same `medium` post-Opus-5 default.
        "classification_judge", "wiring_judge", "provision_judge",
        "task_coverage_judge", "integration_judge",
        # Confirms the classifier's likely_already_satisfied claim on the
        # converged-gate path (DESIGN §8 *The healthy-path consumer*).
        "no_work_judge",
        # Verifies the integrated staging tree against required_items at
        # finalize (DESIGN §8 *The delivery gate*).
        "delivery_judge",
        # Lists the members of a set a judged item quantifies over before
        # the delivery judge reads it (DESIGN §8 *An item is judged on its
        # declared parts*), at the judge's own tier.
        "delivery_enumerator",
        "delivery_break_check",
        # Pre-planning defect-shape site enumeration on defect-fix tasks
        # (DESIGN §5 *Defect-scope audit*).
        "defect_scope_auditor",
        # Pre-planning canonical-vocabulary worker (DESIGN §5 *Artifact-registry
        # worker*) — a judgment worker (decides tag/path per artifact).
        "artifact_registry",
        # Finalize-time rebase-onto-base worker (DESIGN §6 *Finalization*
        # "Rebase-onto-base before push") — judgment-adjacent (decides
        # abort-vs-resolve per conflict), mirrors integrator's medium tier.
        "rebaser",
        # Held-out acceptance test writer (DESIGN §8 *Held-out acceptance
        # tests*) — measured at medium (40/40 page verdicts correct).
        "acceptance_writer",
        # The held-out set audit and the surrogate witness (DESIGN §8 *A
        # set that keeps failing is audited, and rewritten once*), both
        # benched at medium (Q6).
        "set_auditor",
        "surrogate_fixer",
        # Enumerates the repository's own merge checks (DESIGN §9), benched
        # at medium (N6).
        "ci_checks",
        # Reads a red merge-check run for the tool's own "left out" line
        # (DESIGN §9), measured at medium (#1337).
        "ci_reading",
        # Reads a round's diff for the changes that narrow a merge check
        # (DESIGN §8, #1485): a judgment, at the reproducibility dial.
        "check_narrowing",
        # The report-bounded scope judge (DESIGN §8), benched at medium (P2).
        "scope_judge",
        # Types a worker-flagged contract (DESIGN §8 *Typed evidence for
        # the delivery judge*), benched at medium.
        "contract_extractor",
        # The delivery falsifier (DESIGN §8 *Delivery detection*), benched
        # at medium (Q2 F+).
        "falsifier",
        # The delivery ratchet's classifier and judge (DESIGN §8 *A repair
        # that regresses met work is rolled back*), benched at medium (Q4).
        "verifiability_classifier",
        "delivery_ratchet",
        # Re-draws the forbidden-command extraction (DESIGN §9 *A command
        # the task forbids*): the judgment tier's medium.
        "forbidden_command_extractor",
        # Types how the run can observe each item's parts (DESIGN §8 *A met
        # is only what the run could observe*), benched at medium (RT).
        "observability_judge",
        # Names the tools a repository's steps run (DESIGN §6½ *The tools a
        # repository needs are read from it*), benched at medium (LG2).
        "tool_discovery",
        # Reads how a repository builds, lints and tests itself (DESIGN
        # §6½), benched at medium (LG2).
        "blt_discovery",
        # Whether a row a re-decision would add is a standing defect
        # (DESIGN §9 *Every row a re-decision adds is asked first*): the
        # judgment tier's medium.
        "restatement_judge",
        # Whether a confirmed falsifier probe pulls against a kept one
        # (DESIGN §8 *A new probe that pulls against a kept probe is a
        # trade-off*), benched at medium.
        "probe_tradeoff_judge",
        # Whether a probe a fixer objected to fails on the deviation its
        # item forbids (DESIGN §8 *A probe is evidence only while its
        # failure shows its deviation*), benched at medium (#1047).
        "probe_objection_judge",
    }
    # implementer/conformer — the code-writing workers — are pinned to
    # 'low' (cost/latency), distinct from the judgment workers' 'medium'
    # (determinism/reproducibility). A deliberate override of the prior
    # "bounded by the DESIGN §8 evidence gate" unset default.
    acting_workers = {"implementer", "conformer"}
    # The advisory whole-PR review runs at high, as benched (bench N2f);
    # the contradiction judge too (lane B3, opus high), and the
    # task-contradiction judge with it; and the intent-conflict workers
    # (B1, B2).
    high_workers = {"pr_reviewer", "contradiction_judge",
                    "task_contradiction_judge", "intent_resolver",
                    "plan_item_checker"}

    assert set(leerie.EFFORT_DEFAULT_PER_WORKER) == (
        judgment_workers | acting_workers | high_workers)
    for w in high_workers:
        assert leerie.EFFORT_DEFAULT_PER_WORKER[w] == "high"
    for w in judgment_workers:
        assert leerie.EFFORT_DEFAULT_PER_WORKER[w] == "medium"
    for w in acting_workers:
        assert leerie.EFFORT_DEFAULT_PER_WORKER[w] == "low"


def test_effort_values_set(leerie):
    """Pins the supported levels exposed by `claude -p --effort`. If the
    CLI adds a level (or drops one), this test fails and the caller is
    forced to revisit EFFORT_VALUES rather than silently accepting it."""
    assert leerie.EFFORT_VALUES == ("low", "medium", "high", "xhigh", "max")
