"""Each repository's PR text in a run of several repositories, and the
run.json a run of several repositories reads and leaves (IMPLEMENTATION §0.5
*Stage 4: delivery*, **PR text**, **The `repos` map**, **Unchanged
repositories**).

`_compose_pr_via_llm` runs `pr_writer` once per changed repository, bound to
it, and writes `repos.<alias>.pr_title` / `pr_body`; an unchanged repository
gets none. A run-level flat delivery field is no repository's entry at N>1,
on either side: `_run_json_repos` reads none, and the host's
`_host_finalize_upgrade_run_json` moves none under a made-up alias.

Real repositories, run repositories and staging worktrees, as a run leaves
them; only the worker (`claude_p`) is stubbed.
"""
from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path

import pytest

from tests.conftest import HAS_JQ, relocate_into_run_repo, run_git_cwd_first_stdout
from tests.test_host_finalize_rebase import HOST_FINALIZE_SH

ALIASES = ("alpha", "beta", "gamma")
CHANGED = ("alpha", "beta")
RUN_ID = "r-pr-text"


def _user_repo(root: Path, alias: str, changed: bool) -> None:
    """`root` with `main` at a base commit and the run branch, one commit
    ahead adding `<alias>.py` when `changed`, else at base."""
    git = run_git_cwd_first_stdout
    root.mkdir(parents=True)
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "user.email", "t@t")
    git(root, "config", "user.name", "t")
    (root / "README.md").write_text(f"# {alias}\n")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "base")
    git(root, "checkout", "-qb", f"leerie/runs/{RUN_ID}")
    if changed:
        (root / f"{alias}.py").write_text(f"NAME = '{alias}'\n")
        git(root, "add", "-A")
        git(root, "commit", "-qm", f"{alias}: the change")
    git(root, "checkout", "-q", "main")


@pytest.fixture
def ws(leerie, tmp_path, monkeypatch):
    monkeypatch.setenv("LEERIE_REPO_ALIASES", ",".join(ALIASES))
    monkeypatch.setenv("LEERIE_REPO_ALIAS", ALIASES[0])
    work = tmp_path / "work"
    for a in ALIASES:
        _user_repo(work / a, a, a in CHANGED)
    st = leerie.State(tmp_path / "state", RUN_ID, repo_root=work)
    st.data = {
        "task": "x", "answers": {"source_of_truth": "codebase"},
        "verbosity": "quiet", "worker_count": 0,
        "repos": {a: {"root": str(work / a), "working_branch": "main"}
                  for a in ALIASES},
    }
    st.save()
    (st.run_dir / "logs").mkdir(exist_ok=True)
    (st.run_dir / "plan.json").write_text(json.dumps({"subtasks": {
        f"s-{a}": {"title": f"{a} subtask", "repo": a} for a in ALIASES}}))
    for a in ALIASES:
        with leerie._bound_repo(a):
            staging = leerie._staging_path(st.run_dir)
            staging.parent.mkdir(parents=True)
            run_git_cwd_first_stdout(work / a, "worktree", "add", "-q",
                                     str(staging), f"leerie/runs/{RUN_ID}")
            relocate_into_run_repo(leerie, st)
    st.save()
    saved = leerie.claude_p
    yield st
    leerie.claude_p = saved
    st.release_lock()


def _compose(leerie, st) -> list[dict]:
    """Run the real `_compose_pr_via_llm` over the run; the stub worker
    titles each PR by the file its diff adds. Returns the payloads."""
    seen: list[dict] = []

    async def _writer(**kw):
        payload = json.loads(kw["user_prompt"])
        seen.append(payload)
        name = next(a for a in ALIASES if f"{a}.py" in payload["diff_stat"])
        return {"title": f"the {name} change", "body": f"{name} body",
                "used_template": None}

    leerie.claude_p = _writer
    asyncio.run(leerie._compose_pr_via_llm(
        st, dict(leerie.DEFAULT_CAPS), {}, {}, None))
    return seen


def test_each_changed_repository_gets_its_own_pr_text(leerie, ws):
    seen = _compose(leerie, ws)
    run = json.loads((ws.run_dir / "run.json").read_text())
    repos = run["repos"]
    for a in CHANGED:
        assert repos[a]["pr_title"] == f"the {a} change"
        assert repos[a]["pr_body"].startswith(f"{a} body")
    # The unchanged repository gets no worker call and no PR text.
    assert "pr_title" not in repos.get("gamma", {})
    assert len(seen) == len(CHANGED)
    # Nothing is written as the run's one PR.
    assert "pr_title" not in run and "pr_body" not in run


def test_each_pr_writer_call_sees_only_its_repositorys_subtasks(leerie, ws):
    seen = _compose(leerie, ws)
    by_repo = {next(a for a in ALIASES if f"{a}.py" in p["diff_stat"]):
               p["subtask_titles"] for p in seen}
    assert by_repo == {"alpha": ["alpha subtask"], "beta": ["beta subtask"]}


def test_a_flat_delivery_field_is_no_repositorys_entry_at_n_over_one(
        leerie, monkeypatch):
    flat = {"branch": "leerie/runs/x", "pushed_at": "t"}
    monkeypatch.setenv("LEERIE_REPO_ALIASES", "alpha,beta")
    assert leerie._run_json_repos(flat) == {}
    # Control: a run of one repository reads the same fields as its entry.
    monkeypatch.setenv("LEERIE_REPO_ALIASES", "alpha")
    monkeypatch.setenv("LEERIE_REPO_ALIAS", "alpha")
    assert leerie._run_json_repos(flat) == {"alpha": flat}


def _upgrade(run_dir: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", "-c", f". {HOST_FINALIZE_SH}; "
                       f"_host_finalize_upgrade_run_json {run_dir}"],
        env={"PATH": "/usr/bin:/bin", "HOME": str(run_dir)},
        capture_output=True, text=True)


@pytest.mark.skipif(not HAS_JQ, reason="host-only script: needs real `jq`")
@pytest.mark.parametrize("aliases,upgraded", [
    (("alpha", "beta"), False),
    (("alpha",), True),
])
def test_the_host_moves_flat_fields_only_for_a_run_of_one_repository(
        tmp_path, aliases, upgraded):
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (run_dir / "state.json").write_text(json.dumps(
        {"repos": {a: {"base_sha": "b"} for a in aliases}}))
    before = {"run_id": "x", "branch": "leerie/runs/x", "pushed_at": "t"}
    (run_dir / "run.json").write_text(json.dumps(before))
    r = _upgrade(run_dir)
    assert r.returncode == 0, r.stderr
    after = json.loads((run_dir / "run.json").read_text())
    if upgraded:
        assert after == {"run_id": "x", "repos": {"alpha": {
            "branch": "leerie/runs/x", "pushed_at": "t"}}}
    else:
        assert after == before


def _host(call: str, run_dir: Path, **env: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", "-c", f"set -euo pipefail; . {HOST_FINALIZE_SH}; {call}"],
        env={"PATH": "/usr/bin:/bin", "HOME": str(run_dir), **env},
        capture_output=True, text=True)


@pytest.mark.skipif(not HAS_JQ, reason="host-only script: needs real `jq`")
def test_a_run_whose_repository_is_unknown_gets_no_made_up_entry(tmp_path):
    """No alias in run.json, in state.json or from the launcher: the host
    says so and writes no per-repository field under a name of its own
    (#1289). Run-level fields need no alias, and the launcher's is used when
    there is one."""
    rj = tmp_path / "run.json"
    before = {"run_id": "x", "branch": "leerie/runs/x", "pushed_at": "t"}
    rj.write_text(json.dumps(before))
    for call in (f"_host_finalize_upgrade_run_json {tmp_path}",
                 f'_host_finalize_update_run_json {rj} "note=n" "pr_url=u"'):
        r = _host(call, tmp_path)
        assert r.returncode == 1, (call, r.stderr)
        assert "the run's repository is unknown" in r.stderr
        assert json.loads(rj.read_text()) == before
    assert [p.name for p in tmp_path.iterdir()] == ["run.json"]

    r = _host(f'_host_finalize_update_run_json {rj} "brought_back_sha=s"',
              tmp_path)
    assert (r.returncode, r.stderr) == (0, "")
    assert json.loads(rj.read_text()) == {**before, "brought_back_sha": "s"}

    r = _host(f"_host_finalize_upgrade_run_json {tmp_path}", tmp_path,
              LEERIE_REPO_ALIAS="alpha")
    assert r.returncode == 0, r.stderr
    assert json.loads(rj.read_text()) == {
        "run_id": "x", "brought_back_sha": "s",
        "repos": {"alpha": {"branch": "leerie/runs/x", "pushed_at": "t"}}}


def test_flat_fields_with_no_resolved_alias_are_no_made_up_entry(
        leerie, monkeypatch):
    monkeypatch.delenv("LEERIE_REPO_ALIASES", raising=False)
    monkeypatch.delenv("LEERIE_REPO_ALIAS", raising=False)
    with pytest.raises(KeyError, match="LEERIE_REPO_ALIAS"):
        leerie._run_json_repos({"branch": "leerie/runs/x"})
