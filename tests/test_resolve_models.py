"""Tests for resolve_models().

Per-worker precedence (highest first):
  1. --model-<worker> CLI flag
  2. --model CLI flag
  3. LEERIE_MODEL_<WORKER> env var
  4. LEERIE_MODEL env var
  5. model_<worker> in leerie.toml
  6. model in leerie.toml
  7. MODEL_DEFAULT_PER_WORKER[<worker>] (e.g. implementer → sonnet)
  8. MODEL_DEFAULT (sonnet)

Every worker — judgment (classifier, planner, reconciler,
plan_overlap_judge, provision, integrator, and the rest) and
implementation (implementer, conformer) alike — now defaults to sonnet.
This was previously split (judgment workers defaulted to opus), but that
split no longer applies — see DESIGN.md §"Opus-judgment, sonnet-workhorse
(historical)".
"""
from __future__ import annotations

import argparse

import pytest


WORKERS = ("classifier", "planner", "reconciler", "plan_overlap_judge",
           "satisfied_probe", "provision", "implementer", "integrator",
           "conformer", "fit_judge", "splitter", "adherence_judge",
           "classification_judge", "wiring_judge", "provision_judge",
           "task_coverage_judge", "artifact_registry", "integration_judge",
           "no_work_judge", "delivery_judge", "delivery_enumerator",
           "delivery_break_check", "defect_scope_auditor", "rebaser", "acceptance_writer",
           "set_auditor", "surrogate_fixer", "ci_checks", "ci_reading", "check_narrowing",
           "scope_judge",
           "pr_reviewer",
           "contract_extractor", "falsifier", "verifiability_classifier",
           "delivery_ratchet", "forbidden_command_extractor",
           "observability_judge", "contradiction_judge",
           "task_contradiction_judge", "intent_resolver",
           "plan_item_checker", "tool_discovery", "restatement_judge",
           "blt_discovery", "probe_tradeoff_judge", "probe_objection_judge")

# The expected default per worker, with no overrides. Every worker now
# defaults to sonnet — see the module docstring.
DEFAULTS = {
    "classifier": "sonnet",
    "planner":    "sonnet",
    "reconciler": "sonnet",
    "plan_overlap_judge": "sonnet",
    "satisfied_probe": "sonnet",
    "provision":  "sonnet",
    "integrator": "sonnet",
    "implementer": "sonnet",
    "conformer":  "sonnet",
    "fit_judge":  "sonnet",
    "splitter":   "sonnet",
    "adherence_judge": "sonnet",
    "classification_judge": "sonnet",
    "wiring_judge": "sonnet",
    "provision_judge": "sonnet",
    "task_coverage_judge": "sonnet",
    "artifact_registry": "sonnet",
    "integration_judge": "sonnet",
    "no_work_judge": "sonnet",
    "delivery_judge": "sonnet",
    # Lists the members of a set a judged item quantifies over (DESIGN §8
    # *An item is judged on its declared parts*): the MODEL_DEFAULT fallback.
    "delivery_enumerator": "sonnet",
    "delivery_break_check": "sonnet",
    "defect_scope_auditor": "sonnet",
    "rebaser": "sonnet",
    "acceptance_writer": "sonnet",
    # The held-out set audit and the surrogate witness (DESIGN §8 *A set
    # that keeps failing is audited, and rewritten once*): sonnet through
    # the MODEL_DEFAULT fallback.
    "set_auditor": "sonnet",
    "surrogate_fixer": "sonnet",
    # The repository's own merge checks (DESIGN §9 *The repository's own
    # merge checks run too*): sonnet through the MODEL_DEFAULT fallback.
    "ci_checks": "sonnet",
    # Reads a red merge-check run for the tool's own "left out" line (DESIGN
    # §9 *A check's diagnostics are compared only from a whole reading*):
    # MODEL_DEFAULT.
    "ci_reading": "sonnet",
    # Reads a change's diff for the changes that narrow a merge check
    # (DESIGN §8 *A merge check's coverage on the shipped tree is never
    # narrower than on the base*): MODEL_DEFAULT.
    "check_narrowing": "sonnet",
    # The report-bounded scope judge (DESIGN §8 *A task that points at a
    # report is bounded by the report's own scenarios*): MODEL_DEFAULT.
    "scope_judge": "sonnet",
    # The advisory whole-PR review: a documented opus exception
    # (DESIGN §12; bench N2f). The contract extractor falls through.
    "pr_reviewer": "opus",
    "contract_extractor": "sonnet",
    # The delivery falsifier (DESIGN §8 *Delivery detection*): MODEL_DEFAULT.
    "falsifier": "sonnet",
    # The delivery ratchet's two workers: MODEL_DEFAULT.
    "verifiability_classifier": "sonnet",
    "delivery_ratchet": "sonnet",
    # The forbidden-command extractor (DESIGN §9): MODEL_DEFAULT.
    "forbidden_command_extractor": "sonnet",
    # The observability judge (DESIGN §8 *A met is only what the run could
    # observe*): MODEL_DEFAULT.
    "observability_judge": "sonnet",
    # The contradiction judge (DESIGN §8 *Delivery re-drive* rule 4): the
    # second documented opus exception (DESIGN §12; lane B3).
    "contradiction_judge": "opus",
    # The task-contradiction judge (DESIGN §8 *Every broken pinned case is
    # judged against the task before anything restores it*): opus, as its
    # one wrong answer is the contradiction judge's (DESIGN §12).
    "task_contradiction_judge": "opus",
    # The intent-conflict workers (DESIGN §11 *Intent conflicts are settled
    # with evidence, else asked*): opus, as benched (B2, B1).
    "intent_resolver": "opus",
    "plan_item_checker": "opus",
    # Names the tools a repository's steps run (DESIGN §6½): the default.
    "tool_discovery": "sonnet",
    "blt_discovery": "sonnet",
    # Whether a row a re-decision would add is a standing defect (DESIGN §9
    # *Every row a re-decision adds is asked first*): the default.
    "restatement_judge": "sonnet",
    # Whether a confirmed falsifier probe pulls against a kept one (DESIGN
    # §8 *A new probe that pulls against a kept probe is a trade-off*): the
    # MODEL_DEFAULT fallback.
    "probe_tradeoff_judge": "sonnet",
    # Whether a probe a fixer objected to fails on the deviation its item
    # forbids (DESIGN §8 *A probe is evidence only while its failure shows
    # its deviation*): the MODEL_DEFAULT fallback.
    "probe_objection_judge": "sonnet",
}


def ns(**overrides):
    """Build an argparse.Namespace with --model and every --model-<w>
    defaulted to None (the argparse default when the flag isn't passed)."""
    base = {"model": None, **{f"model_{w}": None for w in WORKERS}}
    base.update(overrides)
    return argparse.Namespace(**base)


@pytest.fixture
def repo_root(tmp_path, monkeypatch):
    """An empty repo-root with every LEERIE_MODEL* env var unset."""
    monkeypatch.delenv("LEERIE_MODEL", raising=False)
    for w in WORKERS:
        monkeypatch.delenv(f"LEERIE_MODEL_{w.upper()}", raising=False)
    return tmp_path


def test_all_unset_defaults_per_worker(leerie, repo_root):
    """With no overrides, every worker defaults to sonnet. Pins both the
    global default and the per-worker override table together.

    resolve_models() also resolves the post-run skill workers (judge, heal);
    we check only the WORKER_TYPES slice here so this test doesn't need
    updating when additional post-run workers are added."""
    models = leerie.resolve_models(repo_root, ns())
    worker_slice = {w: models[w] for w in WORKERS}
    assert worker_slice == DEFAULTS
    assert leerie.MODEL_DEFAULT == "sonnet"
    # implementer and heal are explicit per-worker entries (matching the
    # global default today). judge is absent from MODEL_DEFAULT_PER_WORKER
    # so it resolves to sonnet via the MODEL_DEFAULT fallback (see
    # resolve_models()'s dedicated judge_cli/judge_env/... chain below).
    assert leerie.MODEL_DEFAULT_PER_WORKER.get("implementer") == "sonnet"
    assert leerie.MODEL_DEFAULT_PER_WORKER.get("judge") is None
    assert leerie.MODEL_DEFAULT_PER_WORKER.get("heal") == "sonnet"


def test_judge_worker_resolves_to_sonnet(leerie, repo_root):
    """The post-run judge worker is absent from MODEL_DEFAULT_PER_WORKER
    and resolves to sonnet via the global MODEL_DEFAULT fallback, same as
    every other worker."""
    models = leerie.resolve_models(repo_root, ns())
    assert models["judge"] == "sonnet"


def test_global_env_applies_to_every_worker(leerie, repo_root, monkeypatch):
    monkeypatch.setenv("LEERIE_MODEL", "opus")
    models = leerie.resolve_models(repo_root, ns())
    assert {w: models[w] for w in WORKERS} == {w: "opus" for w in WORKERS}


def test_per_worker_env_overrides_global_env(leerie, repo_root, monkeypatch):
    monkeypatch.setenv("LEERIE_MODEL", "haiku")
    monkeypatch.setenv("LEERIE_MODEL_IMPLEMENTER", "opus")
    models = leerie.resolve_models(repo_root, ns())
    assert models["implementer"] == "opus"
    for w in WORKERS:
        if w != "implementer":
            assert models[w] == "haiku"


def test_global_toml_applies_to_every_worker(leerie, repo_root):
    (repo_root / "leerie.toml").write_text("model = opus\n")
    models = leerie.resolve_models(repo_root, ns())
    assert {w: models[w] for w in WORKERS} == {w: "opus" for w in WORKERS}


def test_per_worker_toml_overrides_global_toml(leerie, repo_root):
    (repo_root / "leerie.toml").write_text(
        "model = opus\nmodel_integrator = haiku\n")
    models = leerie.resolve_models(repo_root, ns())
    assert models["integrator"] == "haiku"
    for w in WORKERS:
        if w != "integrator":
            assert models[w] == "opus"


def test_env_beats_toml(leerie, repo_root, monkeypatch):
    (repo_root / "leerie.toml").write_text("model = haiku\n")
    monkeypatch.setenv("LEERIE_MODEL", "opus")
    models = leerie.resolve_models(repo_root, ns())
    assert {w: models[w] for w in WORKERS} == {w: "opus" for w in WORKERS}


def test_global_cli_beats_global_env_and_toml(leerie, repo_root, monkeypatch):
    (repo_root / "leerie.toml").write_text("model = haiku\n")
    monkeypatch.setenv("LEERIE_MODEL", "haiku")
    models = leerie.resolve_models(repo_root, ns(model="opus"))
    assert {w: models[w] for w in WORKERS} == {w: "opus" for w in WORKERS}


def test_per_worker_cli_beats_everything(leerie, repo_root, monkeypatch):
    (repo_root / "leerie.toml").write_text(
        "model = haiku\nmodel_planner = haiku\n")
    monkeypatch.setenv("LEERIE_MODEL", "haiku")
    monkeypatch.setenv("LEERIE_MODEL_PLANNER", "haiku")
    models = leerie.resolve_models(repo_root,
                                     ns(model="haiku", model_planner="opus"))
    assert models["planner"] == "opus"
    for w in WORKERS:
        if w != "planner":
            assert models[w] == "haiku"


def test_full_precedence_per_worker(leerie, repo_root, monkeypatch):
    # Per-worker CLI > global CLI > per-worker env > global env >
    # per-worker TOML > global TOML > per-worker default > MODEL_DEFAULT
    # — exercise one rung at a time on the same worker (planner).
    cfg = repo_root / "leerie.toml"

    # rung 8 (MODEL_DEFAULT, planner has no per-worker override → sonnet)
    assert leerie.resolve_models(repo_root, ns())["planner"] == "sonnet"

    # rung 6: global TOML beats default
    cfg.write_text("model = haiku\n")
    assert leerie.resolve_models(repo_root, ns())["planner"] == "haiku"

    # rung 5: per-worker TOML beats global TOML
    cfg.write_text("model = haiku\nmodel_planner = sonnet\n")
    assert leerie.resolve_models(repo_root, ns())["planner"] == "sonnet"

    # rung 4: global env beats both TOML rungs
    monkeypatch.setenv("LEERIE_MODEL", "opus")
    assert leerie.resolve_models(repo_root, ns())["planner"] == "opus"

    # rung 3: per-worker env beats global env
    monkeypatch.setenv("LEERIE_MODEL_PLANNER", "haiku")
    assert leerie.resolve_models(repo_root, ns())["planner"] == "haiku"

    # rung 2: global CLI beats env (per-worker CLI still unset)
    assert leerie.resolve_models(repo_root, ns(model="sonnet"))["planner"] == "sonnet"

    # rung 1: per-worker CLI beats global CLI
    assert leerie.resolve_models(
        repo_root, ns(model="sonnet", model_planner="opus"))["planner"] == "opus"


def test_bad_global_env_dies(leerie, repo_root, monkeypatch, capsys):
    monkeypatch.setenv("LEERIE_MODEL", "gpt5")
    with pytest.raises(SystemExit) as exc:
        leerie.resolve_models(repo_root, ns())
    assert exc.value.code != 0
    err = capsys.readouterr().err
    assert "LEERIE_MODEL" in err
    assert "gpt5" in err
    assert "is not one of" in err


def test_bad_per_worker_env_dies(leerie, repo_root, monkeypatch, capsys):
    monkeypatch.setenv("LEERIE_MODEL_INTEGRATOR", "claude2")
    with pytest.raises(SystemExit) as exc:
        leerie.resolve_models(repo_root, ns())
    assert exc.value.code != 0
    err = capsys.readouterr().err
    assert "LEERIE_MODEL_INTEGRATOR" in err
    assert "claude2" in err


def test_bad_global_toml_dies(leerie, repo_root, capsys):
    (repo_root / "leerie.toml").write_text("model = bogus\n")
    with pytest.raises(SystemExit) as exc:
        leerie.resolve_models(repo_root, ns())
    assert exc.value.code != 0
    err = capsys.readouterr().err
    assert "leerie.toml" in err
    assert "bogus" in err
    assert "is not one of" in err


def test_bad_per_worker_toml_dies(leerie, repo_root, capsys):
    (repo_root / "leerie.toml").write_text("model_classifier = nope\n")
    with pytest.raises(SystemExit) as exc:
        leerie.resolve_models(repo_root, ns())
    assert exc.value.code != 0
    err = capsys.readouterr().err
    assert "model_classifier" in err
    assert "nope" in err


def test_empty_env_treated_as_unset(leerie, repo_root, monkeypatch):
    """Empty / whitespace-only env vars fall through as if unset, so the
    per-worker default table (DEFAULTS) wins — not "sonnet for all".
    Pins that the strip-then-falsy check in resolve_models hasn't been
    replaced with a default-value substitution."""
    monkeypatch.setenv("LEERIE_MODEL", "")
    monkeypatch.setenv("LEERIE_MODEL_PLANNER", "   ")
    models = leerie.resolve_models(repo_root, ns())
    # Check only the WORKER_TYPES slice; post-run skill workers (judge, heal)
    # also appear in the returned dict but are not part of DEFAULTS.
    assert {w: models[w] for w in WORKERS} == DEFAULTS


def test_every_alias_accepted_in_global_env(leerie, repo_root, monkeypatch):
    for alias in leerie.MODEL_VALUES:
        monkeypatch.setenv("LEERIE_MODEL", alias)
        models = leerie.resolve_models(repo_root, ns())
        assert {w: models[w] for w in WORKERS} == {w: alias for w in WORKERS}


def test_worker_types_match_expected_set(leerie):
    # If a new worker type is added to the orchestrator, this test
    # catches that the test suite needs to extend WORKERS too.
    assert set(leerie.WORKER_TYPES) == set(WORKERS)


# ---------------------------------------------------------------------------
# judge / heal dedicated model chains
#
# judge and heal are post-run skill workers, not in WORKER_TYPES, so they
# don't go through the WORKERS loop above (test_judge_worker_resolves_to_sonnet
# pins only their zero-override default). Before this section,
# resolve_models()'s dedicated judge_cli/judge_env/judge_file and
# heal_cli/heal_env/heal_file chains (the
# `models["judge"] = (judge_cli or judge_env or global_cli or ...)` and
# `models["heal"] = (heal_cli or heal_env or global_cli or ...)` blocks) were
# exercised nowhere in the suite -- neither "judge_model"/"heal_model" (the
# CLI attrs) nor MODEL_JUDGE_ENV/LEERIE_MODEL_HEAL appear anywhere else under
# tests/. Mirrors test_resolve_pr_writer_model.py's pattern, since judge and
# heal share its exact precedence shape (dedicated CLI/env both sit ABOVE the
# global CLI rung, unlike the WORKER_TYPES loop where per-worker env sits
# below global CLI).
# ---------------------------------------------------------------------------

@pytest.fixture
def judge_heal_repo_root(tmp_path, monkeypatch):
    monkeypatch.delenv("LEERIE_MODEL", raising=False)
    monkeypatch.delenv("LEERIE_MODEL_JUDGE", raising=False)
    monkeypatch.delenv("LEERIE_MODEL_HEAL", raising=False)
    return tmp_path


def test_judge_dedicated_env_wins_over_global_env(
        leerie, judge_heal_repo_root, monkeypatch):
    monkeypatch.setenv("LEERIE_MODEL", "haiku")
    monkeypatch.setenv("LEERIE_MODEL_JUDGE", "opus")
    models = leerie.resolve_models(judge_heal_repo_root, ns())
    assert models["judge"] == "opus"


def test_judge_dedicated_toml_wins_over_global_toml(
        leerie, judge_heal_repo_root):
    (judge_heal_repo_root / "leerie.toml").write_text(
        "model = opus\nmodel_judge = haiku\n")
    models = leerie.resolve_models(judge_heal_repo_root, ns())
    assert models["judge"] == "haiku"


def test_judge_dedicated_env_wins_over_global_cli(
        leerie, judge_heal_repo_root, monkeypatch):
    # Pins the actual shipped precedence: judge_env sits ABOVE global_cli,
    # unlike the per-worker WORKER_TYPES loop.
    monkeypatch.setenv("LEERIE_MODEL_JUDGE", "opus")
    models = leerie.resolve_models(judge_heal_repo_root, ns(model="sonnet"))
    assert models["judge"] == "opus"


def test_judge_dedicated_cli_beats_everything(
        leerie, judge_heal_repo_root, monkeypatch):
    (judge_heal_repo_root / "leerie.toml").write_text(
        "model = haiku\nmodel_judge = haiku\n")
    monkeypatch.setenv("LEERIE_MODEL", "haiku")
    monkeypatch.setenv("LEERIE_MODEL_JUDGE", "haiku")
    models = leerie.resolve_models(
        judge_heal_repo_root, ns(model="haiku", judge_model="opus"))
    assert models["judge"] == "opus"


def test_bad_judge_dedicated_env_dies(
        leerie, judge_heal_repo_root, monkeypatch, capsys):
    monkeypatch.setenv("LEERIE_MODEL_JUDGE", "gpt5")
    with pytest.raises(SystemExit) as exc:
        leerie.resolve_models(judge_heal_repo_root, ns())
    assert exc.value.code != 0
    err = capsys.readouterr().err
    assert "LEERIE_MODEL_JUDGE" in err
    assert "gpt5" in err


def test_bad_judge_dedicated_toml_dies(leerie, judge_heal_repo_root, capsys):
    (judge_heal_repo_root / "leerie.toml").write_text("model_judge = bogus\n")
    with pytest.raises(SystemExit) as exc:
        leerie.resolve_models(judge_heal_repo_root, ns())
    assert exc.value.code != 0
    err = capsys.readouterr().err
    assert "model_judge" in err
    assert "bogus" in err


def test_heal_worker_resolves_to_sonnet_default(leerie, judge_heal_repo_root):
    models = leerie.resolve_models(judge_heal_repo_root, ns())
    assert models["heal"] == "sonnet"
    assert leerie.MODEL_DEFAULT_PER_WORKER.get("heal") == "sonnet"


def test_heal_dedicated_env_wins_over_global_env(
        leerie, judge_heal_repo_root, monkeypatch):
    monkeypatch.setenv("LEERIE_MODEL", "haiku")
    monkeypatch.setenv("LEERIE_MODEL_HEAL", "opus")
    models = leerie.resolve_models(judge_heal_repo_root, ns())
    assert models["heal"] == "opus"


def test_heal_dedicated_toml_wins_over_global_toml(
        leerie, judge_heal_repo_root):
    (judge_heal_repo_root / "leerie.toml").write_text(
        "model = opus\nmodel_heal = haiku\n")
    models = leerie.resolve_models(judge_heal_repo_root, ns())
    assert models["heal"] == "haiku"


def test_heal_dedicated_cli_beats_everything(
        leerie, judge_heal_repo_root, monkeypatch):
    (judge_heal_repo_root / "leerie.toml").write_text(
        "model = haiku\nmodel_heal = haiku\n")
    monkeypatch.setenv("LEERIE_MODEL", "haiku")
    monkeypatch.setenv("LEERIE_MODEL_HEAL", "haiku")
    models = leerie.resolve_models(
        judge_heal_repo_root, ns(model="haiku", heal_model="opus"))
    assert models["heal"] == "opus"


def test_bad_heal_dedicated_env_dies(
        leerie, judge_heal_repo_root, monkeypatch, capsys):
    monkeypatch.setenv("LEERIE_MODEL_HEAL", "gpt5")
    with pytest.raises(SystemExit) as exc:
        leerie.resolve_models(judge_heal_repo_root, ns())
    assert exc.value.code != 0
    err = capsys.readouterr().err
    assert "LEERIE_MODEL_HEAL" in err
    assert "gpt5" in err


def test_bad_heal_dedicated_toml_dies(leerie, judge_heal_repo_root, capsys):
    (judge_heal_repo_root / "leerie.toml").write_text("model_heal = bogus\n")
    with pytest.raises(SystemExit) as exc:
        leerie.resolve_models(judge_heal_repo_root, ns())
    assert exc.value.code != 0
    err = capsys.readouterr().err
    assert "model_heal" in err
    assert "bogus" in err
