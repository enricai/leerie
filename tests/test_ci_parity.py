"""CI parity (DESIGN §9 *The repository's own merge checks run too*, plan
row N6).

The `ci_checks` worker only types; code checks provenance, selects, and
decides by execution what gates. The pure helpers are tested on values; the
two halves (`_capture_ci_parity_baseline`, `_run_ci_parity_final`) are
driven for real against a git repo with real child processes — only the
worker (`claude_p`), the broker (`_cgroup_create` → None, so commands run
uncontained) and the host-pressure gate are stubbed.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from tests.conftest import (_run, ci_parity_baseline_to_end,
                            measured_tmp_files, relocate_into_run_repo)
from tests.conftest import run_git_out  # noqa: E402
from tests.test_confined_network import (  # noqa: F401
    _allow_loopback, needs_isolation, proxy)

WORKFLOW = """\
name: ci
on:
  pull_request:
  push:
    branches: [main]
jobs:
  checks:
    runs-on: ubuntu-latest
    steps:
      - run: python3 lint.py src
      - run: python3 lint.py src --strict
      - run: python3 build.py
      - run: python3 flaky.py
      - run: python3 deploy.py
      - run: python3 -m pytest
      - run: python3 db.py
        env:
          DATABASE_URL: postgresql://ci@localhost:5432/ci
      - run: sh -c prisma db push
"""

# Green only against the database this run handed it: the check stands for
# a database-backed CI step (DESIGN §8 *Prisma repositories get a real
# database*).
# A toy linter with fixed output: an error line per `ERROR` marker (exit 1),
# and, under --strict, a warning line per `WARN` marker (exit 1 when any).
LINT = r'''
import pathlib, sys
strict = "--strict" in sys.argv
stricter = pathlib.Path("STRICTER").exists()
rc = 0
for p in sorted(pathlib.Path(sys.argv[1]).rglob("*.txt")):
    for n, line in enumerate(p.read_text().splitlines(), 1):
        if "ERROR" in line:
            print(f"{p}:{n}:1 lint/error something is broken"); rc = 1
        if strict and ("WARN" in line or (stricter and "fine" in line)):
            print(f"{p}:{n}:3 lint/style {line.strip()}"); rc = 1
sys.exit(rc)
'''
BUILD = "import sys, pathlib; sys.exit(1 if pathlib.Path('BROKEN').exists() else 0)\n"
# Fails once per marker file, then passes: a flaky check.
FLAKY = r'''
import pathlib, sys
m = pathlib.Path(sys.argv[0]).resolve().parent / ".flaky_ran"
if pathlib.Path("FLAKE").exists() and not m.exists():
    m.write_text("x"); sys.exit(1)
sys.exit(0)
'''


def _check(cid, argv, kind="lint", trigger=("pull_request",), requires=(),
           strict=(), cov=None, env=(), prints_all=True,
           strict_prints_all=True):
    return {"id": cid, "kind": kind, "argv": list(argv), "cwd": ".",
            "env": [{"name": n, "value": v} for n, v in env],
            "prerequisites": [], "trigger": list(trigger),
            "path_filters": [], "requires": list(requires),
            "strict_argv": list(strict),
            "prints_all": prints_all,
            "strict_prints_all": bool(strict) and strict_prints_all,
            "source": {"file": ".github/workflows/ci.yml", "job": "checks",
                       "step": cid},
            "coverage": cov or {"summary_path": "", "config_file": "",
                                "thresholds": []},
            "notes": ""}


def _sh(argv, cwd):
    subprocess.run(argv, cwd=str(cwd), capture_output=True, check=True)


_git = run_git_out


@pytest.fixture
def env(leerie, tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    _sh(["git", "init", "-q", "-b", "main"], cwd=repo)
    _sh(["git", "config", "user.email", "t@t"], cwd=repo)
    _sh(["git", "config", "user.name", "t"], cwd=repo)
    (repo / ".github" / "workflows").mkdir(parents=True)
    (repo / ".github" / "workflows" / "ci.yml").write_text(WORKFLOW)
    (repo / "lint.py").write_text(LINT)
    (repo / "build.py").write_text(BUILD)
    (repo / "flaky.py").write_text(FLAKY)
    (repo / "src").mkdir()
    (repo / "src" / "a.txt").write_text("fine\n")
    (repo / "src" / "old.txt").write_text("WARN legacy\n")
    (repo / ".gitignore").write_text(".leerie/\n.flaky_ran\n")
    _sh(["git", "add", "-A"], cwd=repo)
    _sh(["git", "commit", "-q", "-m", "base"], cwd=repo)
    run_id = "ci-001-abcdef"
    leerie_root = repo / ".leerie"
    run_dir = leerie_root / "runs" / run_id
    (run_dir / "logs").mkdir(parents=True)
    staging = leerie._staging_path(run_dir)
    _sh(["git", "worktree", "add", "-q", "-b", f"leerie/runs/{run_id}",
          str(staging), "main"], cwd=repo)
    st = leerie.State(leerie_root, run_id)
    st.data = {"task": "x"}
    st.repo_root = repo
    st.save()
    # The run's own repository (DESIGN §6 *The run's own repository*): the
    # CI base and final worktrees are added there.
    relocate_into_run_repo(leerie, st)
    caps = dict(leerie.DEFAULT_CAPS)
    caps.update({"confirm_pairs": 2, "confirm_pairs_escalated": 2,
                 "confirm_budget_sec": 120, "worker_timeout_sec": 60})
    monkeypatch.setattr(leerie, "_cgroup_create", lambda *a, **k: None)

    async def _gate(caps, **_k):
        return {"waited_sec": 0.0, "timed_out": False, "psi": 1.0,
                "readable": True}
    monkeypatch.setattr(leerie, "_confirm_gate", _gate)
    calls: list[dict] = []
    checks: list[dict] = []

    async def fake_claude_p(**kw):
        calls.append(kw)
        return {"checks": checks, "excluded": []}
    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    return {"leerie": leerie, "repo": repo, "run_dir": run_dir,
            "staging": staging, "st": st, "caps": caps, "calls": calls,
            "checks": checks}


def _baseline(env):
    lr = env["leerie"]
    _run(ci_parity_baseline_to_end(
        lr, env["run_dir"], env["st"], env["caps"],
        {"ci_checks": "sonnet"}, {"ci_checks": "medium"}))
    return {c["id"]: c for c in env["st"].data["ci_parity"]["checks"]}


def _commit(env, files: dict[str, str]):
    for rel, text in files.items():
        p = env["staging"] / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    _git(env["staging"], "add", "-A")
    _git(env["staging"], "commit", "-q", "-m", "work")


def _final(env):
    return _run(env["leerie"]._run_ci_parity_final(
        env["run_dir"], env["st"], env["caps"]))


PY = "python3"


# ---- selection and provenance, in code ------------------------------------

def test_selection_is_code(leerie, env):
    env["checks"][:] = [
        _check("lint", [PY, "lint.py", "src"]),
        _check("tests", [PY, "-m", "pytest"], kind="test"),
        _check("deploy", [PY, "deploy.py"], kind="other",
               trigger=("push_default_branch",)),
        _check("e2e", [PY, "build.py"], kind="other",
               requires=("browser",)),
        _check("db", [PY, "build.py"], kind="build", requires=("database",)),
        _check("net", [PY, "flaky.py"], kind="build", requires=("network",)),
        _check("invented", [PY, "lint.py", "--fix"]),
        _check("matrix", [PY, "${{ matrix.v }}"]),
        _check("hook", [PY, "build.py"], kind="build",
               trigger=("pre_push_hook",)),
    ]
    recs = {r["id"]: r for r in leerie._ci_select(env["checks"],
                                                    env["staging"])}
    assert recs["lint"]["selected"] and recs["hook"]["selected"]
    # `database` is not an external resource (bench n6 scored it eligible).
    assert recs["db"]["selected"]
    # Nor is the network: a measurement reaches it through the egress proxy
    # (DESIGN §9 *A merge check that needs the network runs*).
    assert recs["net"]["selected"] and "reason" not in recs["net"]
    assert recs["tests"]["reason"] == "left_to_test_axis"
    assert recs["deploy"]["reason"] == "not_merge_gating"
    assert recs["e2e"]["reason"] == "external_resource"
    assert recs["invented"]["reason"] == "provenance"
    assert any("'--fix'" in p for p in recs["invented"]["problems"])
    assert recs["matrix"]["reason"] == "provenance"
    assert any("placeholder" in p for p in recs["matrix"]["problems"])


def test_provenance_checks_env_cwd_strict_and_source(leerie, env):
    tree = env["staging"]
    ok = _check("lint", [PY, "lint.py", "src"], strict=[PY, "lint.py",
                                                        "--max-warnings=0"])
    assert leerie._ci_check_problems(ok, tree) == []
    assert leerie._ci_strict_problems(ok, tree) == []
    # A strict NON-flag token from nowhere is refused; flags are free. The
    # refusal is the strict form's own: the check itself has no problem.
    bad_strict = dict(ok, strict_argv=[PY, "other_tool.py", "--strict"])
    assert leerie._ci_strict_problems(bad_strict, tree) == [
        "strict token 'other_tool.py' appears in neither the CI file nor a "
        "manifest"]
    assert leerie._ci_check_problems(bad_strict, tree) == []
    assert leerie._ci_check_problems(dict(ok, env=[{"name": "SECRET",
                                                    "value": "x"}]), tree)
    assert leerie._ci_check_problems(dict(ok, cwd="../.."), tree)
    assert leerie._ci_check_problems(dict(ok, cwd="nope"), tree)
    assert leerie._ci_check_problems(
        dict(ok, source={"file": "/etc/passwd", "job": "", "step": ""}), tree)
    assert leerie._ci_check_problems(
        dict(ok, source={"file": "missing.yml", "job": "", "step": ""}), tree)


def test_coverage_threshold_provenance(leerie, env):
    tree = env["staging"]
    (tree / "vitest.config.ts").write_text(
        "thresholds: { 'src/lib/billing/**/*.ts': { branches: 95 } }\n")
    cov = {"summary_path": "coverage/coverage-summary.json",
           "config_file": "vitest.config.ts",
           "thresholds": [{"glob": "src/lib/billing/**/*.ts",
                           "metric": "branches", "min": 95}]}
    c = _check("cov", [PY, "build.py"], kind="coverage", cov=cov)
    assert leerie._ci_check_problems(c, tree) == []
    wrong_min = json.loads(json.dumps(cov))
    wrong_min["thresholds"][0]["min"] = 90
    assert leerie._ci_check_problems(dict(c, coverage=wrong_min), tree)
    no_ths = dict(cov, thresholds=[])
    assert leerie._ci_check_problems(dict(c, coverage=no_ths), tree)


# ---- the diagnostic key and the coverage ratchet, on values ---------------

def test_diagnostic_keys_drop_positions_and_unknown_files(leerie, env):
    tree = env["staging"]
    out = (f"{tree}/src/a.txt:3:1 lint/style useOptionalChain ━━━\n"
           "src/a.txt:9:7 lint/style useOptionalChain\n"
           "  > 3 │ code frame line\n"
           "src/nope.txt:1:1 lint/style ghost\n"
           "src/old.txt\n"
           "  12:5  warning  'x' is unused  no-unused-vars\n"
           "\x1b[31msrc/a.txt:1:1 lint/x red\x1b[0m\n")
    keys = leerie._ci_diagnostic_keys(out, tree, ".")
    assert keys == {"src/a.txt\tlint/style useOptionalChain": 2,
                    "src/old.txt\twarning 'x' is unused no-unused-vars": 1,
                    "src/a.txt\tlint/x red": 1}


@pytest.mark.parametrize("final,touched,fires", [
    # The benched regression: billing branches 91.62 -> 91.53, min 95.
    (91.53, ["src/lib/billing/stripe.ts"], True),
    # Not touched by the run: never this run's regression.
    (91.53, ["src/lib/tax/x.ts"], False),
    # Inside epsilon (rounding), or not below the base.
    (91.615, ["src/lib/billing/stripe.ts"], False),
    (91.70, ["src/lib/billing/stripe.ts"], False),
    # Above the minimum: the threshold holds whatever the drop.
    (96.0, ["src/lib/billing/stripe.ts"], False),
])
def test_coverage_ratchet(leerie, final, touched, fires):
    rec = {"cwd": ".", "coverage": {"thresholds": [
        {"glob": "src/lib/billing/**/*.ts", "metric": "branches",
         "min": 95}]},
        "base": {"coverage": {"src/lib/billing/**/*.ts|branches": 91.62}}}
    got = leerie._ci_coverage_fired(
        rec, {"src/lib/billing/**/*.ts|branches": final}, touched,
        leerie.DEFAULT_CAPS["ci_coverage_epsilon_pct"])
    assert bool(got) is fires
    if fires:
        assert got[0]["base"] == 91.62 and got[0]["final"] == 91.53


def test_coverage_pcts_from_covered_and_total(leerie, tmp_path):
    tree = tmp_path
    summ = tree / "s.json"
    summ.write_text(json.dumps({
        "total": {"branches": {"covered": 0, "total": 1, "pct": 0}},
        f"{tree}/src/lib/billing/a.ts": {"branches": {"covered": 3,
                                                      "total": 4}},
        "src/lib/billing/deep/b.ts": {"branches": {"covered": 1,
                                                   "total": 4}},
        "src/lib/tax/c.ts": {"branches": {"covered": 0, "total": 10}}}))
    got = leerie._ci_coverage_pcts(summ, tree, ".", [
        {"glob": "src/lib/billing/**/*.ts", "metric": "branches"},
        {"glob": "src/none/**", "metric": "branches"}])
    assert got == {"src/lib/billing/**/*.ts|branches": 50.0,
                   "src/none/**|branches": None}


# ---- the two halves, executed ---------------------------------------------

def test_no_ci_file_spawns_no_worker(leerie, env):
    _git(env["staging"], "rm", "-q", ".github/workflows/ci.yml")
    _git(env["staging"], "commit", "-q", "-m", "drop ci")
    _baseline(env)
    assert env["calls"] == []
    assert env["st"].data["ci_parity"]["skipped"].startswith("no CI")


def test_baseline_decides_gates_by_execution(leerie, env):
    env["checks"][:] = [
        _check("lint", [PY, "lint.py", "src"],
               strict=[PY, "lint.py", "src", "--strict"]),
        _check("build", [PY, "build.py"], kind="build"),
    ]
    (env["staging"] / "src" / "old.txt").write_text("fine\n")
    _git(env["staging"], "commit", "-qam", "clean base")
    recs = _baseline(env)
    assert env["calls"][0]["schema_key"] == "ci_checks"
    assert env["calls"][0]["autonomous"] is False
    # Strict green at the baseline: the strict form is the gate.
    assert recs["lint"]["gate"] == "strict"
    assert recs["build"]["gate"] == "plain"
    # The baseline's tree is the pool's first, given back and kept for the
    # run's next measurement (#1107), never torn down per use.
    [e] = leerie._measure_pool(env["st"], False)
    assert e["path"] == leerie._helper_worktree_path(env["st"], "measure-1")
    assert e["path"].is_dir() and e["lessees"] == 0


def test_red_final_gate_is_unmet_and_drives_the_outcome(leerie, env):
    env["checks"][:] = [_check("build", [PY, "build.py"], kind="build"),
                        _check("lint", [PY, "lint.py", "src"])]
    _baseline(env)
    _commit(env, {"BROKEN": "x\n"})
    unmet = _final(env)
    assert [(u["id"], u["why"]) for u in unmet] == [("build", "red")]
    st = env["st"]
    assert leerie._ci_parity_unmet(st) == unmet
    assert st.data["ci_parity"]["final"]["b_star"]["new"] == ["build"]
    out = leerie._decide_outcome(st, any_commits=True)
    assert out == "unconverged"
    assert any("merge check" in r and "build" in r
               for r in st.data["outcome_reasons"])
    # Idempotent per final commit: no rerun on the same sha.
    st.data["ci_parity"]["final"]["unmet"] = [{"id": "sentinel"}]
    assert _final(env) == [{"id": "sentinel"}]


def test_clean_final_is_done(leerie, env):
    env["checks"][:] = [_check("build", [PY, "build.py"], kind="build")]
    _baseline(env)
    _commit(env, {"src/new.txt": "fine\n"})
    assert _final(env) == []
    assert leerie._decide_outcome(env["st"], any_commits=True) == "done"


def test_red_at_baseline_is_not_a_gate(leerie, env):
    env["checks"][:] = [_check("build", [PY, "build.py"], kind="build")]
    (env["staging"] / "BROKEN").write_text("x\n")
    _git(env["staging"], "add", "-A")
    _git(env["staging"], "commit", "-qm", "red base")
    recs = _baseline(env)
    assert recs["build"]["reason"] == "red_at_baseline"
    assert not recs["build"].get("gate")
    assert _final(env) == []


def test_flaky_red_is_resource_affected_not_unmet(leerie, env):
    env["checks"][:] = [_check("flaky", [PY, "flaky.py"], kind="other")]
    _baseline(env)
    _commit(env, {"FLAKE": "x\n"})
    assert _final(env) == []
    fin = env["st"].data["ci_parity"]["final"]
    assert fin["resource_affected"] == ["flaky"]


def test_strict_red_at_baseline_ratchets_per_diagnostic(leerie, env):
    env["checks"][:] = [_check(
        "lint", [PY, "lint.py", "src"],
        strict=[PY, "lint.py", "src", "--strict"])]
    recs = _baseline(env)
    # The base already warns (src/old.txt): plain gates, strict ratchets.
    assert recs["lint"]["gate"] == "plain"
    assert recs["lint"]["ratchet"] == "diagnostic"
    assert recs["lint"]["base"]["diagnostics"] == {
        "src/old.txt\tlint/style WARN legacy": 1}
    # The old warning moves (positions dropped: same key), and a new one
    # lands in a file the run changed: only the new one is unmet.
    _commit(env, {"src/old.txt": "\n\nWARN legacy\n",
                  "src/a.txt": "fine\nWARN fresh\n"})
    unmet = _final(env)
    assert [(u["id"], u["why"]) for u in unmet] == [("lint",
                                                     "new_diagnostics")]
    assert unmet[0]["diagnostics"] == ["src/a.txt\tlint/style WARN fresh"]


def test_new_diagnostic_in_an_untouched_file_is_not_this_runs(leerie, env):
    env["checks"][:] = [_check(
        "lint", [PY, "lint.py", "src"],
        strict=[PY, "lint.py", "src", "--strict"])]
    _baseline(env)
    # A config change makes the linter warn on src/a.txt, which the run
    # never changed: out of the touched-file scope, so not unmet (the
    # benched scope; the run's own files are what it answers for).
    _commit(env, {"STRICTER": "x\n"})
    assert _final(env) == []
    res = env["st"].data["ci_parity"]["final"]["results"]["lint"]
    assert res["strict_rc"] == 1


# ---- a strict form that fails provenance drops alone (lane PV) -------------
# barnacle 87580f62: plain `pnpm run lint` traced to the workflow, strict
# `pnpm exec biome check src --error-on-warnings` did not (`exec` is in
# neither the workflow nor a manifest), and the whole lint check was dropped
# as `provenance` — never run while the run's commits turned it red.

UNTRACED_STRICT = [PY, "exec", "lint.py", "src", "--strict"]


def test_a_strict_form_failing_provenance_drops_alone(leerie, env):
    assert "exec" not in (env["staging"] / ".github" / "workflows"
                          / "ci.yml").read_text()
    recs = {r["id"]: r for r in leerie._ci_select([
        _check("lint", [PY, "lint.py", "src"], strict=UNTRACED_STRICT),
        # The plain form still governs: an untraceable plain argv is
        # deselected whatever its strict form is.
        _check("invented", [PY, "lint.py", "--fix"],
               strict=[PY, "lint.py", "src", "--strict"]),
    ], env["staging"])}
    lint = recs["lint"]
    assert lint["selected"] is True
    assert "reason" not in lint and "problems" not in lint
    assert lint["strict_argv"] is None
    assert lint["strict_problems"] == [
        "strict token 'exec' appears in neither the CI file nor a manifest"]
    assert lint["argv"] == [PY, "lint.py", "src"]
    assert recs["invented"]["selected"] is False
    assert recs["invented"]["reason"] == "provenance"


def test_a_strict_form_traced_by_a_manifest_is_kept(leerie, env):
    # The other half of the rule, so the split cannot pass by dropping every
    # strict form: `exec` traced through a manifest beside the check keeps it.
    _commit(env, {"package.json": '{"scripts": {"x": "exec lint"}}\n'})
    recs = {r["id"]: r for r in leerie._ci_select([
        _check("lint", [PY, "lint.py", "src"], strict=UNTRACED_STRICT)],
        env["staging"])}
    assert recs["lint"]["selected"] is True
    assert recs["lint"]["strict_argv"] == UNTRACED_STRICT
    assert "strict_problems" not in recs["lint"]


def test_the_plain_check_gates_when_its_strict_form_is_untraced(
        leerie, env, capsys):
    env["checks"][:] = [_check("lint", [PY, "lint.py", "src"],
                               strict=UNTRACED_STRICT)]
    recs = _baseline(env)
    lint = recs["lint"]
    # Green on the base, judged on its plain argv; the strict form was
    # never run (it cannot be traced to anything the CI runs).
    assert lint["selected"] is True
    assert lint["gate"] == "plain"
    # Its wall is what it costs to reach a verdict (DESIGN §8 *A round's
    # checks run cheapest first*).
    base = dict(lint["base"])
    assert isinstance(base.pop("wall_sec"), float)
    assert base == {"rc": 0, "dirty": False}
    assert "ratchet" not in lint
    out = capsys.readouterr()
    assert ("lint runs on its plain argv — its strict form is dropped: "
            "provenance (strict token 'exec'") in out.out + out.err
    # The run's commits add a lint error: red on the final tree, confirmed
    # against the base, and the run is not delivered.
    _commit(env, {"src/a.txt": "fine\nERROR new\n"})
    unmet = _final(env)
    assert [(u["id"], u["why"], u["argv"]) for u in unmet] == [
        ("lint", "red", [PY, "lint.py", "src"])]
    st = env["st"]
    assert st.data["ci_parity"]["final"]["b_star"]["new"] == ["lint"]
    assert leerie._decide_outcome(st, any_commits=True) == "unconverged"


def test_check_that_writes_tracked_files_is_dropped(leerie, env):
    (env["staging"] / "fmt.py").write_text(
        "import pathlib; pathlib.Path('src/a.txt').write_text('changed')\n")
    wf = env["staging"] / ".github" / "workflows" / "ci.yml"
    wf.write_text(wf.read_text() + "      - run: python3 fmt.py\n")
    _git(env["staging"], "add", "-A")
    _git(env["staging"], "commit", "-qm", "fmt")
    env["checks"][:] = [_check("fmt", [PY, "fmt.py"], kind="format")]
    recs = _baseline(env)
    assert recs["fmt"]["reason"] == "writes_tracked_files"
    assert not recs["fmt"].get("gate")


def test_resume_does_not_rediscover(leerie, env):
    env["checks"][:] = [_check("build", [PY, "build.py"], kind="build")]
    _baseline(env)
    _baseline(env)
    assert len(env["calls"]) == 1


def test_prior_residual_hands_red_checks_to_the_next_run(leerie, env,
                                                          tmp_path):
    st = env["st"]
    runs = st.run_dir.parent
    prev = runs / "prev-run-0000"
    prev.mkdir()
    (prev / "state.json").write_text(json.dumps({
        "task": "x", "ci_parity": {"final": {"unmet": [
            {"id": "lint", "why": "new_diagnostics",
             "argv": ["pnpm", "exec", "tool", "--strict"], "cwd": ".",
             "diagnostics": ["src/a.ts\trule"]}]}}}))
    (prev / "orchestrator.exit_code").write_text("0\n")
    res = leerie._prior_delivery_residual(st)
    assert res["ci_unmet"] == [{
        "id": "lint", "why": "new_diagnostics",
        "argv": ["pnpm", "exec", "tool", "--strict"], "cwd": ".",
        "diagnostics": ["src/a.ts\trule"], "thresholds": []}]
    assert "ci_unmet" in leerie._load_prompt("planner")


def test_ci_checks_is_a_registered_judgment_worker(leerie):
    assert "ci_checks" in leerie.WORKER_TYPES
    assert "ci_checks" in leerie.PLANNING_WORKER_TYPES
    assert leerie.EFFORT_DEFAULT_PER_WORKER["ci_checks"] == "medium"
    assert "ci_checks" not in leerie.MODEL_DEFAULT_PER_WORKER
    assert "ci_checks" in leerie.SCHEMAS
    assert len(json.dumps(leerie.SCHEMAS["ci_checks"])) < 6100
    assert Path(leerie.__file__).parent.parent.joinpath(
        "prompts", "ci_checks.md").is_file()


# ---- a check is the command its file runs (lane HK) -------------------------
# funeralworks' pre-push hook runs `pnpm run typecheck` (a script that sets
# its own NODE_OPTIONS); its CI step runs `pnpm exec tsc --noEmit`. The
# worker, told to list "one entry per distinct command", kept only the CI
# step with `pre_push_hook` added to its triggers, and the hook's own
# command never ran. The worker now lists each file's commands apart; code
# merges only entries that run exactly the same thing.

HOOK = "python3 build.py\npython3 lint.py src\n"


def _hook_check(cid, argv, kind="lint", env=()):
    c = _check(cid, argv, kind=kind, trigger=("pre_push_hook",), env=env)
    c["source"] = {"file": ".husky/pre-push", "job": "pre-push", "step": cid}
    return c


def _ran_at_baseline(env, cid):
    return (env["run_dir"] / "logs" / "ci" / f"base-{cid}.log").exists()


def test_a_hook_running_what_a_ci_step_runs_runs_once(leerie, env):
    _commit(env, {".husky/pre-push": HOOK})
    env["checks"][:] = [
        _check("build", [PY, "build.py"], kind="build"),
        _hook_check("hook-build", [PY, "build.py"], kind="build"),
    ]
    recs = _baseline(env)
    assert recs["build"]["selected"] is True
    assert recs["build"]["gate"] == "plain"
    hook = recs["hook-build"]
    assert hook["selected"] is False
    assert hook["reason"] == "duplicate"
    assert hook["duplicate_of"] == "build"
    assert "base" not in hook
    assert _ran_at_baseline(env, "build")
    assert not _ran_at_baseline(env, "hook-build")
    # Its own record keeps its own file and trigger: nothing is moved onto
    # the CI step's entry.
    assert hook["source"]["file"] == ".husky/pre-push"
    assert recs["build"]["trigger"] == ["pull_request"]


def test_a_hook_running_what_a_network_ci_step_runs_runs_once(leerie, env):
    """The worker tags the workflow's step `network` and not the hook's:
    the same command, reaching the network the same way, so it runs once
    (DESIGN §9 *A merge check that needs the network runs*)."""
    _commit(env, {".husky/pre-push": HOOK})
    env["checks"][:] = [
        _check("build", [PY, "build.py"], kind="build",
               requires=("network",)),
        _hook_check("hook-build", [PY, "build.py"], kind="build"),
    ]
    recs = _baseline(env)
    assert recs["build"]["gate"] == "plain"
    assert recs["hook-build"].get("reason") == "duplicate"
    assert recs["hook-build"].get("duplicate_of") == "build"
    assert not _ran_at_baseline(env, "hook-build")


def test_a_hook_running_the_same_tool_another_way_is_its_own_check(
        leerie, env):
    # The CI step runs the linter under an environment of its own; the hook
    # runs it bare. Different commands, so both run — leerie never decides
    # that two command lines are "equivalent".
    _commit(env, {".husky/pre-push": HOOK})
    env["checks"][:] = [
        _check("lint", [PY, "lint.py", "src"],
               env=[("DATABASE_URL", "postgresql://ci@localhost:5432/ci")]),
        _hook_check("hook-lint", [PY, "lint.py", "src"]),
    ]
    recs = _baseline(env)
    for cid in ("lint", "hook-lint"):
        assert recs[cid]["selected"] is True, recs[cid]
        assert "reason" not in recs[cid] or recs[cid]["reason"] != "duplicate"
        assert "duplicate_of" not in recs[cid]
        assert _ran_at_baseline(env, cid)


def test_the_run_key_reads_what_runs_and_nothing_else(leerie):
    a = _check("a", [PY, "lint.py", "src"],
               env=[("X", "1"), ("Y", "2")])
    b = _hook_check("b", [PY, "lint.py", "src"], env=[("Y", "2"), ("X", "1")])
    b["path_filters"] = ["src/**"]
    b["notes"] = "the hook's"
    b["cwd"] = "./"
    # Same command, cwd and environment: where it was read, when it runs and
    # what it is called do not make it another check.
    assert leerie._ci_run_key(a) == leerie._ci_run_key(b)
    for field, value in (("argv", [PY, "lint.py", "src", "--fix"]),
                         ("cwd", "src"),
                         ("env", [{"name": "X", "value": "2"}]),
                         ("kind", "typecheck"),
                         ("requires", ["database"]),
                         ("prerequisites", [{"argv": [PY, "build.py"],
                                             "cwd": ".", "root": "none",
                                             "rootless_argv": []}])):
        c = dict(a, **{field: value})
        assert leerie._ci_run_key(c) != leerie._ci_run_key(a), field
    # A prerequisite that needs only root runs nothing here: not what runs.
    c = dict(a, prerequisites=[{"argv": ["sudo", "apt-get", "install", "-y",
                                         "gnupg"], "cwd": ".", "root": "all",
                                "rootless_argv": []}])
    assert leerie._ci_run_key(c) == leerie._ci_run_key(a)
    # The strict form only adds to the plain check: not what it runs.
    c = dict(a, strict_argv=[PY, "lint.py", "src", "--strict"])
    assert leerie._ci_run_key(c) == leerie._ci_run_key(a)
    # Nor does the network: a check reaches it the same way whether the
    # worker tagged it or not (DESIGN §9 *A merge check that needs the
    # network runs*). A database is what runs: the check gets its own.
    c = dict(a, requires=["network"])
    assert leerie._ci_run_key(c) == leerie._ci_run_key(a)
    assert (leerie._ci_run_key(dict(a, requires=["network", "database"]))
            == leerie._ci_run_key(dict(a, requires=["database"])))


def test_the_kept_twin_takes_the_strict_form_only_its_twin_could_trace(
        leerie, env):
    # barnacle: the workflow and the hook both run `pnpm run lint`; the
    # strict form's `exec` traces to the hook only. One lint runs, strict.
    _commit(env, {".husky/pre-push": HOOK + "# python3 exec lint.py\n"})
    recs = {r["id"]: r for r in leerie._ci_select([
        _check("lint", [PY, "lint.py", "src"], strict=UNTRACED_STRICT),
        dict(_hook_check("hook-lint", [PY, "lint.py", "src"]),
             strict_argv=UNTRACED_STRICT),
    ], env["staging"])}
    lint, hook = recs["lint"], recs["hook-lint"]
    assert lint["selected"] is True
    assert lint["strict_problems"]
    assert lint["strict_argv"] == UNTRACED_STRICT
    assert lint["strict_from"] == "hook-lint"
    assert hook["reason"] == "duplicate" and hook["duplicate_of"] == "lint"


def test_only_a_selected_check_absorbs_its_twin(leerie, env):
    # The first copy is not merge-gating (push only); the hook's copy is,
    # so the hook's runs: a duplicate is only of a check that runs.
    _commit(env, {".husky/pre-push": HOOK})
    recs = {r["id"]: r for r in leerie._ci_select([
        _check("push-build", [PY, "build.py"], kind="build",
               trigger=("push_default_branch",)),
        _hook_check("hook-build", [PY, "build.py"], kind="build"),
    ], env["staging"])}
    assert recs["push-build"]["reason"] == "not_merge_gating"
    assert recs["hook-build"]["selected"] is True
    assert "duplicate_of" not in recs["hook-build"]


# ---- database-backed checks each get a throwaway database of their own ------
# (DESIGN §6 *No database server leerie starts is ever unconfined*: the
# wrapper, `scripts/sandbox-db.sh`, runs as the check itself; here it is
# stood in for by an `env` prefix exporting the URL it would compose.)

DBCHECK = (
    "import os, sys\n"
    "sys.exit(0 if os.environ.get('DATABASE_URL', '').endswith('_test')"
    " and os.environ.get('DIRECT_URL') == os.environ['DATABASE_URL']"
    " else 1)\n")


def _fake_test_db(leerie, monkeypatch):
    made: list[tuple[str, str]] = []

    def fake_argv(st, tree, key):
        url = f"postgresql://u@localhost/leerie_{len(made)}_test"
        made.append((str(tree), key))
        return ["env", f"DATABASE_URL={url}", f"DIRECT_URL={url}"]
    monkeypatch.setattr(leerie, "_test_db_argv", fake_argv)
    return made


def test_a_database_check_runs_against_its_own_test_database(
        leerie, env, monkeypatch):
    made = _fake_test_db(leerie, monkeypatch)
    (env["staging"] / "db.py").write_text(DBCHECK)
    _git(env["staging"], "add", "-A")
    _git(env["staging"], "commit", "-qm", "db check")
    env["checks"][:] = [
        _check("db", [PY, "db.py"], kind="build", requires=("database",),
               env=[("DATABASE_URL", "postgresql://ci@localhost:5432/ci")]),
        _check("build", [PY, "build.py"], kind="build")]
    recs = _baseline(env)
    # Green only with the command's own database laid over the CI file's
    # own URL.
    assert recs["db"]["gate"] == "plain", recs["db"]
    assert recs["build"]["gate"] == "plain"
    # Only the check that requires one is wrapped, once per run of it, in
    # the run's first measurement-pool tree (#1107).
    prefix = env["st"].run_id[:12] + "-"
    assert [Path(t).name for t, _k in made] == [prefix + "measure-1"]
    _commit(env, {"src/new.txt": "fine\n"})
    assert _final(env) == []
    # The final pass takes the same pool tree, moved to its commit: a tree is
    # keyed by what it holds, not by which pass asks (DESIGN §8).
    assert [Path(t).name for t, _k in made] == [prefix + "measure-1",
                                               prefix + "measure-1"]
    # Each run of it is its own command, with its own database.
    assert len({k for _t, k in made}) == 2


def test_no_database_is_made_when_no_check_needs_one(leerie, env,
                                                     monkeypatch):
    made = _fake_test_db(leerie, monkeypatch)
    env["checks"][:] = [_check("build", [PY, "build.py"], kind="build")]
    _baseline(env)
    assert made == []


def test_a_db_reset_check_or_prerequisite_never_runs(leerie, env, tmp_path):
    repo = env["staging"]
    (repo / "package.json").write_text(json.dumps(
        {"dependencies": {"@prisma/client": "7"}}))
    (repo / "prisma").mkdir()
    (repo / "prisma" / "schema.prisma").write_text(
        'datasource db {\n  provider = "postgresql"\n}\n')
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "prisma")
    pushes = _check("push", ["sh", "-c", "prisma db push"], kind="other")
    recs = {r["id"]: r for r in leerie._ci_select([pushes], repo)}
    assert recs["push"]["reason"] == "db_reset"
    st = env["st"]
    st.repo_root = repo
    # The marker is in the check's own temp directory: a confined command
    # writes nothing beside its tree (DESIGN §6 *Leerie's runs of the
    # repository's commands are confined too*).
    def ran() -> bool:
        return bool(measured_tmp_files(st.run_dir, "RAN"))
    out = _run(leerie._ci_run(
        ["sh", "-c", 'touch "$TMPDIR/RAN"; prisma db push'], tree=repo,
        rec={"cwd": "."}, st=st, caps=env["caps"], label="t"))
    assert out["skipped"] == "db_reset" and out["rc"] is None
    assert not ran()
    # An ordinary command in the same repo still runs.
    out = _run(leerie._ci_run(["sh", "-c", 'touch "$TMPDIR/RAN"'], tree=repo,
                              rec={"cwd": "."}, st=st, caps=env["caps"],
                              label="t2"))
    assert out["rc"] == 0 and ran()


# ---- B* reruns stay inside confirm_budget_sec -----------------------------

def test_a_slow_red_gate_is_confirmed_inside_the_budget(leerie, env):
    """`_ci_confirm_red`'s reruns share `confirm_budget_sec` (DESIGN §9
    *The repository's own merge checks run too*, step 5): a gate that takes
    longer than the budget is cut at the budget, not run to its own
    `worker_timeout_sec`, and the cut never reads as the red going away.
    Nor as a confirmed red: no base/final pair finished, so the check is
    `budget_short_unsettled` — listed for human verification, never `new`
    on its first observation (review round 6 H1)."""
    env["checks"][:] = [_check("build", [PY, "build.py"], kind="build")]
    _baseline(env)
    _commit(env, {"build.py": "import sys, time\ntime.sleep(6)\n"
                              "print('ran to its end')\nsys.exit(1)\n"})
    env["caps"]["confirm_budget_sec"] = 1.5
    unmet = _final(env)
    # The final measurement ended; its rerun was started, and cut. Before
    # the fix the rerun ran its full 6 s.
    logs = {p.name: "\nran to its end\n" in "\n" + p.read_text()
            for p in env["st"].run_dir.rglob("*final*-build.log")}
    assert logs.pop("final-build.log") is True
    assert logs and not any(logs.values()), logs
    b = env["st"].data["ci_parity"]["final"]["b_star"]
    assert b["budget_exhausted"] is True and b["pairs_run"] == 0
    assert b["new"] == [] and b["budget_short_unsettled"] == ["build"]
    assert unmet == []
    gaps = [e for e in env["st"].data["needs_human_verification"]
            if e.get("source") == leerie.CONFIRM_BUDGET_GAP_SOURCE]
    assert [g["site"] for g in gaps] == ["CI parity"]
    assert "could not confirm within the budget: build" in gaps[0]["detail"]
    # Unsettled on the tree that ships: not measured there, so the run is
    # not `done` on it (DESIGN §9 step 4, #532).
    assert leerie._decide_outcome(env["st"], any_commits=True) \
        == "unconverged"
    assert env["st"].data["outcome_reasons"] == [
        "1 of the repository's own merge check(s) red on the tree that ships "
        "were not settled against the base within the B* budget: build "
        "(1 cut short by the budget; B* budget 1s)"]


def _fake_ci(leerie, monkeypatch, tmp_path, durations, fails):
    """`_ci_run` replaced by a timed fake: check `id` takes
    `durations[(side, id)]` seconds and fails on the final side when in
    `fails`. Records the timeout each run was handed."""
    seen: list[tuple[str, str, float]] = []

    async def fake_run(argv, *, tree, rec, st, caps, label,
                       kind=leerie.MEASURE_KIND):
        side = "base" if "confirm-base" in label else "final"
        t = float(caps["worker_timeout_sec"])
        seen.append((side, rec["id"], t))
        d = durations.get((side, rec["id"]), 0.0)
        await leerie.asyncio.sleep(min(d, t))
        if d > t:
            return {"rc": None, "passed": False, "timed_out": True,
                    "log": str(tmp_path / f"{label}.log")}
        bad = side == "final" and rec["id"] in fails
        return {"rc": 1 if bad else 0, "passed": not bad,
                "timed_out": False,
                "log": str(tmp_path / f"{label}.log")}

    async def fake_wt(st, name, sha):
        # A held pool tree (#1107), given back by the stub below.
        return {"path": tmp_path / name}

    async def fake_prepare(*a, **k):
        return None
    monkeypatch.setattr(leerie, "_ci_run", fake_run)
    monkeypatch.setattr(leerie, "_ci_worktree", fake_wt)
    monkeypatch.setattr(leerie, "_ci_prepare", fake_prepare)
    monkeypatch.setattr(leerie, "_release_measurement_tree", lambda e: None)
    return seen


def test_each_check_of_a_ci_rerun_gets_only_the_budget_left(
        leerie, env, monkeypatch, tmp_path, model_time):
    """Check `a` finished passing on the cut final rerun, after its own run
    failed it: the reruns disagree, `resource_affected` (never `new`). `b`,
    which the budget alone kept short with nothing finished, is
    `budget_short_unsettled` — not `no_verdict` (review round 7, R7-D5).
    Every check's timeout is what was left."""
    caps = {**env["caps"], "confirm_pairs": 2, "confirm_budget_sec": 12,
            "worker_timeout_sec": 60}
    seen = _fake_ci(leerie, monkeypatch, tmp_path,
                    {("final", "a"): 2, ("final", "b"): 50},
                    fails={"b"})
    recs = [_check("a", [PY, "a.py"]), _check("b", [PY, "b.py"])]
    v = _run(leerie._ci_confirm_red(env["st"], caps, "deadbeef",
                                    tmp_path / "final", recs))
    # b's final run was handed what a's left: the rerun shares one budget.
    assert seen == [("base", "a", 12), ("base", "b", 12),
                    ("final", "a", 12), ("final", "b", 10)]
    assert v["budget_exhausted"] is True
    assert v["new"] == [] and v["budget_short_unsettled"] == ["b"]
    assert v["resource_affected"] == ["a"] and v["no_verdict"] == []


def test_a_long_check_is_sized_out_so_it_cannot_starve_the_rest(
        leerie, env, monkeypatch, tmp_path, model_time):
    """Review round 6 H1: a long red check first in CI order used to eat
    every rerun's budget, so the short ones behind it were decided on their
    first observation. Sized by the final run's durations, the short check
    runs first and alone, gets all its pairs and is `new`; the long one is
    sized out, `budget_short_unsettled`, never run."""
    caps = {**env["caps"], "confirm_pairs": 2, "confirm_budget_sec": 2.0,
            "worker_timeout_sec": 60}
    seen = _fake_ci(leerie, monkeypatch, tmp_path,
                    {("final", "long"): 5.0, ("base", "long"): 5.0,
                     ("final", "short"): 0.05, ("base", "short"): 0.05},
                    fails={"long", "short"})
    recs = [_check("long", [PY, "l.py"]), _check("short", [PY, "s.py"])]
    v = _run(leerie._ci_confirm_red(env["st"], caps, "deadbeef",
                                    tmp_path / "final", recs,
                                    durations={"long": 5.0, "short": 0.05}))
    assert v["new"] == ["short"] and v["pairs_run"] == 2
    assert v["budget_short_unsettled"] == ["long"]
    assert v["sized_out"] == ["long"]
    assert {i for _s, i, _t in seen} == {"short"}
    # Unsized (no durations), the fixed order lets `long` starve `short`.
    v = _run(leerie._ci_confirm_red(env["st"], caps, "deadbeef",
                                    tmp_path / "final", recs))
    assert v["new"] == []


def test_a_check_timing_out_with_budget_left_is_no_verdict_not_a_cut(
        leerie, env, monkeypatch, tmp_path, model_time):
    """A check's own `worker_timeout_sec`, shorter than the budget left,
    is a real timeout: no verdict, never `new` on the strength of a cut, and
    never the flake label — no rerun disagreed (#1182)."""
    caps = {**env["caps"], "confirm_pairs": 2, "confirm_budget_sec": 60,
            "worker_timeout_sec": 0.3}
    _fake_ci(leerie, monkeypatch, tmp_path, {("final", "b"): 5.0},
             fails={"b"})
    v = _run(leerie._ci_confirm_red(env["st"], caps, "deadbeef",
                                    tmp_path / "final",
                                    [_check("b", [PY, "b.py"])]))
    assert v["budget_exhausted"] is False
    assert v["new"] == [] and v["budget_short"] == []
    assert v["resource_affected"] == [] and v["no_verdict"] == ["b"]


# ---- a prerequisite runs in the form that needs no root --------------------
# (DESIGN §9 *A prerequisite runs in the form that needs no root*: a CI
# runner has root, nothing leerie runs does.)

# Fails like a step that asks for root it does not have, else leaves its
# marker in the command's own temp directory.
MARK = ("import os, sys\n"
        "if '--as-root' in sys.argv: sys.exit('su: Authentication failure')\n"
        "open(os.path.join(os.environ['TMPDIR'], sys.argv[-1]), 'w').close()\n")
ROOT_WORKFLOW = """\
      - run: python3 mark.py NONE
      - run: python3 mark.py --as-root PART
      - run: python3 mark.py ALL
"""


def _pre(argv, root=None, rootless=()):
    p = {"argv": list(argv), "cwd": "."}
    if root is not None:
        p.update(root=root, rootless_argv=list(rootless))
    return p


@pytest.mark.parametrize("argv, form, ok", [
    (["t", "install", "--root-part", "b"], ["t", "install", "b"], True),
    (["sudo", "t", "install", "b"], ["t", "install", "b"], True),
    # Not the step's own words: one added, one changed, reordered.
    (["t", "install", "b"], ["t", "install", "b", "--x"], False),
    (["t", "install", "--root-part", "b"], ["t", "setup", "b"], False),
    (["t", "install", "--root-part", "b"], ["t", "b", "install"], False),
    # Nothing removed is no rootless form; neither is nothing at all.
    (["t", "install", "b"], ["t", "install", "b"], False),
    (["t", "install", "b"], [], False),
])
def test_a_rootless_form_only_drops_words(leerie, argv, form, ok):
    pre = _pre(argv, "part", form)
    assert leerie._ci_rootless_form(pre) == (form if ok else None)
    assert leerie._ci_prereq_argv(pre) == (form if ok else None)


def test_what_each_root_type_runs(leerie):
    argv = ["t", "install", "--root-part", "b"]
    assert leerie._ci_prereq_argv(_pre(argv, "none")) == argv
    assert leerie._ci_prereq_argv(_pre(argv, "all")) is None
    # A record from before the field runs as written.
    assert leerie._ci_prereq_argv(_pre(argv)) == argv


def test_a_part_without_its_own_words_is_a_provenance_problem(leerie, env):
    _commit(env, {".github/workflows/ci.yml": WORKFLOW + ROOT_WORKFLOW})
    good = _check("build", [PY, "build.py"], kind="build")
    good["prerequisites"] = [_pre([PY, "mark.py", "--as-root", "PART"],
                                  "part", [PY, "mark.py", "PART"])]
    assert leerie._ci_check_problems(good, env["staging"]) == []
    bad = json.loads(json.dumps(good))
    bad["prerequisites"][0]["rootless_argv"] = [PY, "mark.py", "NONE"]
    probs = leerie._ci_check_problems(bad, env["staging"])
    assert any("rootless form" in p for p in probs), probs
    recs = {r["id"]: r for r in leerie._ci_select([bad], env["staging"])}
    assert recs["build"]["reason"] == "provenance"


def test_the_baseline_runs_each_prerequisite_in_its_rootless_form(
        leerie, env):
    _commit(env, {".github/workflows/ci.yml": WORKFLOW + ROOT_WORKFLOW,
                  "mark.py": MARK})
    build = _check("build", [PY, "build.py"], kind="build")
    build["prerequisites"] = [
        _pre([PY, "mark.py", "NONE"], "none"),
        _pre([PY, "mark.py", "--as-root", "PART"], "part",
             [PY, "mark.py", "PART"]),
        _pre([PY, "mark.py", "ALL"], "all")]
    env["checks"][:] = [build]
    recs = _baseline(env)
    assert recs["build"]["gate"] == "plain", recs["build"]
    ran = {p.name for name in ("NONE", "PART", "ALL")
           for p in measured_tmp_files(env["st"].run_dir, name)}
    # `part` ran without the word that asks for root (with it, it fails and
    # leaves nothing — what the CI's form did here); `all` never ran.
    assert ran == {"NONE", "PART"}


# ---- a check that needs the network ---------------------------------------

# A build that fetches an input at build time through the proxy variables a
# standard client honours (funeralworks' `next build` and its
# `next/font/google` fonts): green only when the fetch returns the input.
FETCH = r'''
import pathlib, sys, urllib.request
url = pathlib.Path(sys.argv[1]).read_text().strip()
try:
    body = urllib.request.urlopen(url, timeout=20).read()
except Exception as e:
    print("fetch failed:", e)
    sys.exit(1)
sys.exit(0 if body == b"FONT" else 1)
'''


@needs_isolation
def test_a_check_that_needs_the_network_gates_through_the_proxy(
        leerie, env, proxy, monkeypatch):
    """DESIGN §9 *A merge check that needs the network runs*, through the
    real baseline and final halves, confined and isolated. A build the
    worker tags `requires: network` was skipped as an external resource,
    so a change that broke it was measured by nothing. Now it is selected,
    green at the baseline through the egress proxy (a direct connection
    reaches only the command's own loopback), and a change that breaks its
    fetch is a confirmed red on the final tree. A network check whose host
    the proxy refuses is red at the baseline and does not gate."""
    import http.server
    import threading
    monkeypatch.setenv(leerie.ISOLATE_ENV, "1")
    _allow_loopback(leerie, monkeypatch)
    hits: list[str] = []

    class Fonts(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(self.path)
            ok = self.path in ("/fonts.css", "/inside.css")
            self.send_response(200 if ok else 404)
            self.end_headers()
            self.wfile.write(b"FONT" if ok else b"no such font")

        def log_message(self, *a):
            pass
    # Every IPv4 address of the host's, so only the refusal keeps the
    # inside check from it.
    srv = http.server.ThreadingHTTPServer(("0.0.0.0", 0), Fonts)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    port = srv.server_address[1]
    try:
        # `127.1` is the stand-in outside host: not in `NO_PROXY`, so the
        # client asks the proxy, which resolves it to the allowed address.
        (env["staging"] / ".github" / "workflows" / "ci.yml").write_text(
            WORKFLOW + "      - run: python3 fetch.py FONT_URL\n"
            "      - run: python3 fetch.py INSIDE_URL\n")
        _commit(env, {"fetch.py": FETCH,
                      "FONT_URL": f"http://127.1:{port}/fonts.css\n",
                      "INSIDE_URL": f"http://127.0.0.2:{port}/inside.css\n"})
        env["checks"][:] = [
            _check("build", [PY, "fetch.py", "FONT_URL"], kind="build",
                   requires=("network",)),
            _check("inside", [PY, "fetch.py", "INSIDE_URL"], kind="build",
                   requires=("network",))]
        recs = _baseline(env)
        assert recs["build"]["selected"], recs["build"]
        assert recs["build"].get("gate") == "plain", recs["build"]
        assert recs["build"]["base"]["rc"] == 0, recs["build"]
        assert "/fonts.css" in hits
        # Refused by the proxy (inside the container): red at the baseline,
        # never a gate; nothing reached the stand-in for it.
        assert recs["inside"].get("reason") == "red_at_baseline", \
            recs["inside"]
        assert not recs["inside"].get("gate")
        assert proxy.refusals >= 1
        assert "/inside.css" not in hits
        n = len(hits)
        # A change that breaks the build's fetch is a confirmed red.
        _commit(env, {"FONT_URL": f"http://127.1:{port}/fonts-v2.css\n"})
        unmet = _final(env)
        assert [(u["id"], u["why"]) for u in unmet] == [("build", "red")]
        assert env["st"].data["ci_parity"]["final"]["b_star"]["new"] == [
            "build"]
        # The confirm's base reruns fetched again, through the proxy.
        assert hits[n:].count("/fonts.css") >= 1
        assert "/fonts-v2.css" in hits[n:]
    finally:
        srv.shutdown()
        srv.server_close()
