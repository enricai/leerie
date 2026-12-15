"""Finalize's rebaser has the repository alias the launcher derived (#734).

The launcher is the only place an alias is derived (DESIGN §6 *The
workspace*), and it handed it to processes one at a time: `-e` for the
container, `child_env` for the remote machines, a per-command prefix for
`config --recapture`. The host-side rebaser seam in `scripts/host-finalize.sh`
was never handed it, so `run_rebaser`'s `State(...)` reached `_repo_alias()`
and raised `KeyError: 'LEERIE_REPO_ALIAS'`: every finished run skipped its
rebase onto the PR base and pushed its branch as-is ("rebaser returned no
usable status").

This drives the real launcher's host-only `finalize <run-id>` verb into the
real `host_finalize` and the real rebaser seam, loading the real
`orchestrator/leerie.py`, with every `LEERIE_*` variable stripped from the
environment, so the launcher is the only thing that can supply the alias
(pytest's own process carries one from `tests/conftest.py`, which is what
hid this). Only the process boundaries are stubbed: `claude` (the rebaser
worker, which fails, so `run_rebaser` returns its parsed `failed` verdict)
and `gh`.
"""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from tests.conftest import HAS_JQ
from tests.test_host_finalize_rebase import _make_diverged_repo, _make_stub_bin
from tests.test_host_reads_name_the_checkout import labels
from tests.test_multi_repo_finalize import _workspace

pytestmark = pytest.mark.skipif(
    not HAS_JQ,
    reason="host-only script: needs real `jq`, which the launcher guarantees "
           "on the host and the leerie image deliberately omits",
)

REPO_ROOT = Path(__file__).resolve().parent.parent
LEERIE = REPO_ROOT / "leerie"
RUN_ID = "test-run"


def _finalize(tmp_path: Path, extra_env: dict[str, str] | None = None
              ) -> tuple[subprocess.CompletedProcess, Path]:
    repo = _make_diverged_repo(tmp_path)
    state = tmp_path / "state"
    run_dir = state / "runs" / RUN_ID
    run_dir.mkdir(parents=True)
    (run_dir / "run.json").write_text(json.dumps({
        "repos": {"repo": {"branch": f"leerie/runs/{RUN_ID}"}},
        "working_branch": "main",
        "pr_base_branch": "main",
        "finished_at": "2026-07-31T00:00:00+00:00"}))
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _make_stub_bin(bin_dir, "gh", "echo https://github.com/o/r/pull/1")
    _make_stub_bin(bin_dir, "claude",
                   f'printf "%s\\n" "${{LEERIE_REPO_ALIAS-<unset>}}" >> {bin_dir}/alias.seen\n'
                   f'printf "%s\\n" "${{LEERIE_REPO_ALIASES-<unset>}}" >> {bin_dir}/aliases.seen\n'
                   'exit 1')
    env = {k: v for k, v in os.environ.items() if not k.startswith("LEERIE_")}
    env.update({"PATH": f"{bin_dir}{os.pathsep}{env['PATH']}",
                "LEERIE_STATE_DIR": str(state)})
    env.update(extra_env or {})
    r = subprocess.run(["bash", str(LEERIE), "finalize", RUN_ID],
                       cwd=repo, env=env, capture_output=True, text=True,
                       timeout=300, check=False)
    return r, run_dir / "run.json"


def _aliases_seen(tmp_path: Path) -> list[str]:
    """The `LEERIE_REPO_ALIAS` each `claude` (the rebaser worker) started
    under, one line per start."""
    f = tmp_path / "bin" / "alias.seen"
    return f.read_text().splitlines() if f.exists() else []


def _alias_lists_seen(tmp_path: Path) -> list[str]:
    """The `LEERIE_REPO_ALIASES` each `claude` started under."""
    f = tmp_path / "bin" / "aliases.seen"
    return f.read_text().splitlines() if f.exists() else []


def test_the_rebaser_runs_and_its_status_is_parsed(tmp_path: Path) -> None:
    r, run_json = _finalize(tmp_path)
    out = r.stdout + r.stderr
    assert r.returncode == 0, out[-4000:]
    assert "KeyError" not in out, out[-4000:]
    assert "rebaser python seam failed" not in out, out[-4000:]
    assert "no usable status" not in out, out[-4000:]
    # The verdict the worker's failure produces, parsed and acted on: the
    # `irreconcilable|failed` arm ran, not the `*)` arm of an unusable one.
    assert "finalize: rebase not applied (failed)" in out, out[-4000:]
    rec = json.loads(run_json.read_text())
    # Only an unusable verdict is recorded here (main recorded "unusable").
    assert rec.get("rebase_disposition_status") is None, rec
    assert (rec.get("repos") or {}).get("repo", {}).get("pushed_at"), rec
    # The alias the rebaser worker ran under: the launcher's, derived from
    # the repository's directory name.
    assert set(_aliases_seen(tmp_path)) == {"repo"}, out[-4000:]
    # The seam's own log lines carry the run's name (#1270).
    assert "[leerie] [repo]   [rebaser" in out, out[-4000:]
    assert labels(out) == {"repo"}, out[-4000:]


def test_each_repositorys_rebaser_logs_under_the_runs_name(
        tmp_path: Path) -> None:
    """With two repositories the rebaser is a second seam, one start per
    repository, each under its own alias; its log lines carry the
    workspace's name, as every line of the run does (#1270: it was never
    told one, and the launcher had none to tell)."""
    ws = _workspace(tmp_path, ["api", "web"])
    bin_dir = tmp_path / "bin"
    (bin_dir / "python3").unlink()  # the real seam, not the stub's
    _make_stub_bin(bin_dir, "claude",
                   f'printf "%s\\n" "$LEERIE_REPO_ALIAS" >> {bin_dir}/alias.seen\n'
                   'exit 1')
    run_json = ws["run_dir"] / "run.json"
    run_json.write_text(json.dumps({
        **json.loads(run_json.read_text()),
        "finished_at": "2026-07-31T00:00:00+00:00"}))
    env = {k: v for k, v in os.environ.items() if not k.startswith("LEERIE_")}
    env.update({"PATH": f"{bin_dir}{os.pathsep}{env['PATH']}",
                "LEERIE_STATE_DIR": str(tmp_path / "state")})
    repos = [x for a in ("api", "web")
             for x in ("--repo", str(ws["checkouts"][a]))]
    r = subprocess.run(["bash", str(LEERIE), *repos, "finalize", RUN_ID],
                       cwd=tmp_path, env=env, capture_output=True, text=True,
                       timeout=300, check=False)
    out = r.stdout + r.stderr
    assert r.returncode == 0, out[-4000:]
    assert set(_aliases_seen(tmp_path)) == {"api", "web"}, out[-4000:]
    assert "[leerie] [api+web]   [rebaser" in out, out[-4000:]
    assert labels(out) == {"api+web"}, out[-4000:]


def test_an_alias_in_the_operators_environment_is_the_launchers(
        tmp_path: Path) -> None:
    """The launcher's alias replaces one the operator's environment carries
    (a stale value names no repository of this run): the repository here is
    `repo`, and the rebaser runs under `repo`, not the operator's `zzz`."""
    r, _ = _finalize(tmp_path, {"LEERIE_REPO_ALIAS": "zzz"})
    out = r.stdout + r.stderr
    assert r.returncode == 0, out[-4000:]
    assert "finalize: rebase not applied (failed)" in out, out[-4000:]
    assert set(_aliases_seen(tmp_path)) == {"repo"}, out[-4000:]


def test_an_alias_list_in_the_operators_environment_is_the_launchers(
        tmp_path: Path) -> None:
    """The alias list, which `_repo_aliases()` reads before the alias, is
    the launcher's too: a stale `LEERIE_REPO_ALIASES` in the operator's
    environment would make a run of one repository a run of two in every
    host process. The rebaser runs under the list `repo` and the alias
    `repo`, and finalize reaches its verdict."""
    r, _ = _finalize(tmp_path, {"LEERIE_REPO_ALIASES": "zzz,yyy",
                                "LEERIE_REPO_ALIAS": "zzz"})
    out = r.stdout + r.stderr
    assert r.returncode == 0, out[-4000:]
    assert "finalize: rebase not applied (failed)" in out, out[-4000:]
    assert set(_alias_lists_seen(tmp_path)) == {"repo"}, out[-4000:]
    assert set(_aliases_seen(tmp_path)) == {"repo"}, out[-4000:]
