"""Host finalize of a run over more than one repository, repo by repo.

`host_finalize` in `scripts/host-finalize.sh` hands a run whose state.json
`repos` holds more than one alias to `_host_finalize_workspace`: every run
branch is brought back from its own run repository (`repo.<alias>`), a
repository with no commit past its base is `unchanged` and gets no PR, each
changed one is `gh`-preflighted per remote host, then
rebased, pushed and given a PR. Each repository succeeds or fails on its
own, recorded under run.json's `repos` map (DESIGN §5 *Partial failure and
retry*), never in the flat single-repo fields. `leerie finalize` retries only
the repositories that did not land.

These drive the real script with real git; only `gh` and the rebaser's
`python3` seam are stubbed. `_workspace` and `_finalize` are reused by
`tests/test_multi_repo_linked_prs.py`.
"""
from __future__ import annotations

import functools
import json
import re
import subprocess
from pathlib import Path

import pytest

from tests.conftest import HAS_JQ, run_git_out
from tests.test_host_finalize_rebase import (
    HOST_FINALIZE_SH, REPO_ROOT, _make_stub_bin, _make_stub_python3,
)

pytestmark = pytest.mark.skipif(
    not HAS_JQ, reason="host-only script: needs real `jq`")

RUN_ID = "test-run"
BRANCH = f"leerie/runs/{RUN_ID}"
LEERIE = REPO_ROOT / "leerie"

# `gh`: `auth status` succeeds unless `bad-host-<host>` exists; `pr create`
# records its argv and body, fails when `fail-pr-<alias>` exists, and prints a
# URL derived from the alias in the title's trailing "(<alias>)"; `pr view`
# and `pr edit` read and write the stored body.
_GH = r'''
d="__BIN__"
echo "$*" >> "$d/gh.calls"
# The checkout each call is made against (gh finds it by GIT_WORK_TREE).
echo "$1 $2 $3 ${GIT_WORK_TREE:-}" >> "$d/gh.worktrees"
case "$1 $2" in
  "auth status")
    host=""; while [ $# -gt 0 ]; do [ "$1" = "--hostname" ] && host="$2"; shift; done
    [ ! -e "$d/bad-host-$host" ] ;;
  "pr create")
    title=""; args="$*"
    while [ $# -gt 0 ]; do [ "$1" = "--title" ] && title="$2"; shift; done
    alias="$(printf '%s' "$title" | sed -n 's/.*(\([a-z0-9-]*\))$/\1/p')"
    echo "$args" >> "$d/pr-create.$alias"
    echo "$title" > "$d/title.$alias"
    cat > "$d/body.$alias"
    if [ -e "$d/fail-pr-$alias" ]; then echo "GraphQL: boom" ; exit 1; fi
    echo "https://github.com/o/$alias/pull/1" ;;
  "pr view")
    url="$3"; alias="$(printf '%s' "$url" | sed 's#.*/o/\([a-z0-9-]*\)/pull.*#\1#')"
    case "$*" in
      *isDraft*)
        draft=false; grep -q -- --draft "$d/pr-create.$alias" && draft=true
        jq -Rs --argjson dr "$draft" '{body: ., isDraft: $dr}' < "$d/body.$alias" ;;
      *state*) echo OPEN ;;
      *) cat "$d/body.$alias" ;;
    esac ;;
  "pr ready")
    echo "$3" >> "$d/ready" ;;
  "pr edit")
    url="$3"; alias="$(printf '%s' "$url" | sed 's#.*/o/\([a-z0-9-]*\)/pull.*#\1#')"
    cat > "$d/body.$alias" ;;
  *) exit 0 ;;
esac
'''


_git = functools.partial(run_git_out, config=("user.email=t@x", "user.name=t"))


def _workspace(tmp_path: Path, aliases: list[str], *, changed: list[str] | None = None,
               order: list[str] | None = None, outcome: str = "") -> dict:
    """A finished run over `aliases`. Each has a host checkout cloned from a
    bare origin, and a run repository `repo.<alias>` holding the run branch:
    one commit past base for the aliases in `changed` (default all), at base
    for the rest."""
    changed = aliases if changed is None else changed
    state_dir = tmp_path / "state"
    run_dir = state_dir / "runs" / RUN_ID
    run_dir.mkdir(parents=True)
    repos_state: dict[str, dict] = {}
    checkouts: dict[str, Path] = {}
    origins: dict[str, Path] = {}
    for a in aliases:
        origin = tmp_path / f"{a}-origin.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)],
                       check=True, capture_output=True)
        co = tmp_path / "checkouts" / a
        co.mkdir(parents=True)
        _git(co, "init", "-q", "-b", "main")
        _git(co, "remote", "add", "origin", str(origin))
        (co / "a.txt").write_text("a\n")
        _git(co, "add", ".")
        _git(co, "commit", "-q", "-m", "base")
        _git(co, "push", "-q", "-u", "origin", "main")
        base = _git(co, "rev-parse", "HEAD")
        _git(co, "checkout", "-q", "-b", BRANCH)
        if a in changed:
            (co / f"{a}.txt").write_text(a + "\n")
            _git(co, "add", ".")
            _git(co, "commit", "-q", "-m", f"run: {a}")
        subprocess.run(["git", "clone", "-q", "--bare", str(co),
                        str(run_dir / f"repo.{a}")],
                       check=True, capture_output=True)
        _git(co, "checkout", "-q", "main")
        _git(co, "branch", "-q", "-D", BRANCH)  # only the run repo has it
        repos_state[a] = {"run_repo": f"repo.{a}", "base_sha": base,
                          "working_branch": "main", "pr_base_branch": "main"}
        checkouts[a] = co
        origins[a] = origin
    state = {"repos": repos_state, "task": "do it"}
    if order is not None:
        state["repo_merge_order"] = order
    (run_dir / "state.json").write_text(json.dumps(state))
    # Each repository's own PR text, as `_compose_pr_via_llm` writes it at
    # N>1; a run-level flat title is no repository's and must not be read.
    run = {"repos": {a: {"pr_title": f"the {a} change",
                         "pr_body": f"what the {a} change does"}
                     for a in aliases},
           "pr_title": "a flat title no repository owns"}
    if outcome:
        run["outcome"] = outcome
    (run_dir / "run.json").write_text(json.dumps(run))
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _make_stub_bin(bin_dir, "gh", _GH.replace("__BIN__", str(bin_dir)))
    _make_stub_bin(bin_dir, "sleep", "exit 0")
    _make_stub_python3(bin_dir, json.dumps({"status": "failed"}))
    return {"tmp": tmp_path, "run_dir": run_dir, "bin": bin_dir,
            "checkouts": checkouts, "origins": origins, "aliases": aliases}


def _finalize(ws: dict, *, fresh: bool = False) -> subprocess.CompletedProcess:
    repos = "\n".join(f"{a}={p}" for a, p in ws["checkouts"].items())
    env = {
        "PATH": f"{ws['bin']}:/usr/bin:/bin",
        "HOME": str(ws["tmp"]),
        "WORKSPACE_REPOS": repos,
        "LEERIE_REPO": str(REPO_ROOT),
        "LEERIE_STATE_HOST_DIR": str(ws["tmp"] / "state"),
    }
    if not fresh:
        env["LEERIE_SKIP_FRESHNESS_CHECK"] = "1"
    return subprocess.run(
        ["bash", "-c",
         f"set -uo pipefail; . {HOST_FINALIZE_SH}; host_finalize {ws['run_dir']}"],
        env=env, capture_output=True, text=True, timeout=300)


def _run_json(ws: dict) -> dict:
    return json.loads((ws["run_dir"] / "run.json").read_text())


def _gh_calls(ws: dict) -> list[str]:
    p = ws["bin"] / "gh.calls"
    return p.read_text().splitlines() if p.exists() else []


def _origin_has_branch(ws: dict, alias: str) -> bool:
    r = subprocess.run(["git", "--git-dir", str(ws["origins"][alias]),
                        "rev-parse", "--verify", "-q", f"refs/heads/{BRANCH}"],
                       capture_output=True, text=True)
    return r.returncode == 0


def test_every_changed_repo_is_brought_back_pushed_and_given_a_pr(tmp_path):
    ws = _workspace(tmp_path, ["api", "web"], order=["api", "web"])
    r = _finalize(ws)
    assert r.returncode == 0, r.stderr
    for a in ("api", "web"):
        # Bring-back: the host checkout now holds the run branch, taken from
        # that alias's own run repository.
        tip = _git(ws["checkouts"][a], "rev-parse", f"refs/heads/{BRANCH}")
        run_repo_tip = subprocess.run(
            ["git", "--git-dir", str(ws["run_dir"] / f"repo.{a}"),
             "rev-parse", f"refs/heads/{BRANCH}"],
            capture_output=True, text=True, check=True).stdout.strip()
        assert tip == run_repo_tip
        assert _origin_has_branch(ws, a)
        # Exactly one PR create per repository.
        assert (ws["bin"] / f"pr-create.{a}").read_text().count("pr create") == 1
    assert len([c for c in _gh_calls(ws) if c.startswith("pr create")]) == 2
    # The rebase step ran once per repository.
    assert r.stderr.count("attempting rebase") == 2


def test_run_json_carries_only_the_repos_map_no_flat_fields(tmp_path):
    ws = _workspace(tmp_path, ["api", "web"], order=["api", "web"])
    assert _finalize(ws).returncode == 0
    run = _run_json(ws)
    for a in ("api", "web"):
        entry = run["repos"][a]
        assert entry["branch"] == BRANCH
        assert entry["pushed_at"]
        assert entry["pr_url"] == f"https://github.com/o/{a}/pull/1"
        assert not entry.get("push_error")
        assert not entry.get("pr_error")
    for flat in ("branch", "pushed_at", "pr_url", "push_error", "pr_error",
                 "pr_refresh"):
        assert flat not in run, f"flat run.json field {flat!r} written"


def test_unchanged_repo_gets_no_pr_and_no_push(tmp_path):
    ws = _workspace(tmp_path, ["api", "web"], changed=["api"],
                    order=["api", "web"])
    r = _finalize(ws)
    assert r.returncode == 0, r.stderr
    assert "repository web: unchanged" in r.stderr
    assert not (ws["bin"] / "pr-create.web").exists()
    assert not _origin_has_branch(ws, "web")
    run = _run_json(ws)
    assert not run["repos"]["web"].get("pr_url")
    assert not run["repos"]["web"].get("pushed_at")
    assert run["repos"]["api"]["pr_url"]


def test_no_repo_changed_delivers_nothing_and_says_so(tmp_path):
    ws = _workspace(tmp_path, ["api", "web"], changed=[])
    r = _finalize(ws)
    assert r.returncode == 0, r.stderr
    assert "no repository has changes to deliver" in r.stderr
    assert not any(c.startswith("pr create") for c in _gh_calls(ws))


def test_gh_auth_is_preflighted_per_remote_host_not_per_repo(tmp_path):
    ws = _workspace(tmp_path, ["api", "web"], order=["api", "web"])
    # Both repos' origin URL is on one host; pushes still go to the bare repo.
    for a in ("api", "web"):
        co = ws["checkouts"][a]
        _git(co, "remote", "set-url", "origin", f"https://github.example.com/o/{a}.git")
        _git(co, "remote", "set-url", "--push", "origin", str(ws["origins"][a]))
    r = _finalize(ws)
    auth = [c for c in _gh_calls(ws) if c.startswith("auth status")]
    assert auth == ["auth status --hostname github.example.com"], r.stderr


def test_unauthenticated_host_fails_only_the_repos_on_it(tmp_path):
    ws = _workspace(tmp_path, ["api", "web"], order=["api", "web"])
    _git(ws["checkouts"]["api"], "remote", "set-url", "origin",
         "https://ghe.example.com/o/api.git")
    _git(ws["checkouts"]["api"], "remote", "set-url", "--push", "origin",
         str(ws["origins"]["api"]))
    (ws["bin"] / "bad-host-ghe.example.com").write_text("")
    r = _finalize(ws)
    assert r.returncode != 0
    assert "gh auth login --hostname ghe.example.com" in r.stderr
    run = _run_json(ws)
    assert "not authenticated for ghe.example.com" in run["repos"]["api"]["push_error"]
    assert not _origin_has_branch(ws, "api")
    # The other repository (a local origin: no host to authenticate) landed.
    assert run["repos"]["web"]["pr_url"]
    assert _origin_has_branch(ws, "web")


def test_failed_push_is_recorded_for_that_repo_and_others_still_land(tmp_path):
    ws = _workspace(tmp_path, ["api", "web"], order=["api", "web"])
    hook = ws["origins"]["api"] / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\necho rejected-by-test >&2\nexit 1\n")
    hook.chmod(0o755)
    r = _finalize(ws)
    assert r.returncode != 0
    assert "not every repository was delivered" in r.stderr
    run = _run_json(ws)
    assert "rejected-by-test" in run["repos"]["api"]["push_error"]
    assert not run["repos"]["api"].get("pushed_at")
    assert not run["repos"]["api"].get("pr_url")
    assert run["repos"]["web"]["pr_url"]
    assert not (ws["bin"] / "pr-create.api").exists()


def test_failed_pr_is_recorded_as_pr_error_and_the_branch_stays_pushed(tmp_path):
    ws = _workspace(tmp_path, ["api", "web"], order=["api", "web"])
    (ws["bin"] / "fail-pr-web").write_text("")
    r = _finalize(ws)
    run = _run_json(ws)
    assert run["repos"]["web"]["pushed_at"]
    assert "boom" in run["repos"]["web"]["pr_error"]
    assert not run["repos"]["web"].get("pr_url")
    assert run["repos"]["api"]["pr_url"]
    assert _origin_has_branch(ws, "web")


def test_retry_touches_only_the_repos_that_did_not_land(tmp_path):
    ws = _workspace(tmp_path, ["api", "web"], order=["api", "web"])
    hook = ws["origins"]["web"] / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    assert _finalize(ws).returncode != 0
    first = _run_json(ws)
    api_pushed_at = first["repos"]["api"]["pushed_at"]
    api_creates = (ws["bin"] / "pr-create.api").read_text().count("pr create")
    # The cause is fixed; `leerie finalize` runs again.
    hook.unlink()
    r = _finalize(ws)
    assert r.returncode == 0, r.stderr
    run = _run_json(ws)
    assert run["repos"]["web"]["pr_url"]
    assert not run["repos"]["web"].get("push_error")
    assert _origin_has_branch(ws, "web")
    # The repo that landed was left as it was: no second PR, same push record.
    assert (ws["bin"] / "pr-create.api").read_text().count("pr create") == api_creates
    assert run["repos"]["api"]["pushed_at"] == api_pushed_at
    assert run["repos"]["api"]["pr_url"] == first["repos"]["api"]["pr_url"]


def test_draft_is_run_wide_and_nothing_is_merged(tmp_path):
    ws = _workspace(tmp_path, ["api", "web"], order=["api", "web"],
                    outcome="unconverged")
    assert _finalize(ws).returncode == 0
    for a in ("api", "web"):
        assert "--draft" in (ws["bin"] / f"pr-create.{a}").read_text()
    assert not any(" merge" in c or c.startswith("pr merge") for c in _gh_calls(ws))


def test_converged_run_opens_no_draft_pr(tmp_path):
    ws = _workspace(tmp_path, ["api", "web"], order=["api", "web"])
    assert _finalize(ws).returncode == 0
    for a in ("api", "web"):
        assert "--draft" not in (ws["bin"] / f"pr-create.{a}").read_text()


def _launcher_outcome_line(run_json: dict) -> str:
    """The `finalize outcome:` jq of the launcher's finalize verb, run on a
    run.json: the same filter, read out of `leerie` itself."""
    src = LEERIE.read_text()
    m = re.search(r"_fin_outcome\(\) \{\n\s+jq -r '(.*?)' \\\n", src, re.S)
    assert m, "launcher's _fin_outcome filter not found"
    return m.group(1)


def test_outcome_line_names_landed_and_not_landed_repos(tmp_path):
    flt = _launcher_outcome_line({})
    run = {"repos": {
        "api": {"pr_url": "https://x/1"},
        "web": {"pushed_at": "t", "pr_error": "boom"},
        "lib": {"push_error": "rejected"},
    }}
    p = tmp_path / "run.json"
    p.write_text(json.dumps(run))
    out = subprocess.run(["jq", "-r", flt, str(p)], capture_output=True,
                         text=True, check=True).stdout.strip()
    assert out == "landed: api; not landed: lib,web"


def test_outcome_line_when_everything_landed_or_nothing_did(tmp_path):
    flt = _launcher_outcome_line({})
    p = tmp_path / "run.json"
    p.write_text(json.dumps({"repos": {"a": {"pr_url": "u"}, "b": {"pr_url": "v"}}}))
    out = subprocess.run(["jq", "-r", flt, str(p)], capture_output=True,
                         text=True, check=True).stdout.strip()
    assert out == "landed: a,b; not landed: none"
    p.write_text(json.dumps({"repos": {"a": {}, "b": {"push_error": "x"}}}))
    out = subprocess.run(["jq", "-r", flt, str(p)], capture_output=True,
                         text=True, check=True).stdout.strip()
    assert out == "landed: none; not landed: a,b"


def test_a_finalize_after_every_repo_landed_delivers_nothing_again(tmp_path):
    ws = _workspace(tmp_path, ["api", "web"], order=["api", "web"])
    assert _finalize(ws).returncode == 0
    first = _run_json(ws)
    r = _finalize(ws)
    assert r.returncode == 0, r.stderr
    for a in ("api", "web"):
        assert f"repository {a}: already landed; skipping" in r.stderr
        assert (ws["bin"] / f"pr-create.{a}").read_text().count("pr create") == 1
        assert _run_json(ws)["repos"][a]["pushed_at"] == first["repos"][a]["pushed_at"]
    assert "every changed repository already landed; nothing to retry" in r.stderr
    assert "attempting rebase" not in r.stderr


def test_a_re_decided_outcome_refreshes_each_repos_own_pr(tmp_path):
    """After the PRs opened as drafts, the run's outcome was re-decided:
    each repository's open PR gets the new end state in place of the one it
    was opened with, through its own checkout, and is marked ready."""
    ws = _workspace(tmp_path, ["api", "web"], order=["api", "web"],
                    outcome="unconverged")
    assert _finalize(ws).returncode == 0
    run = _run_json(ws)
    run["outcome"] = "done"
    run["pr_end_state"] = "## End state\n\nevery required item holds"
    for a in ("api", "web"):
        run["repos"][a]["pr_refresh"] = {
            "end_state_was": f"what the {a} change does", "outcome": "done"}
    (ws["run_dir"] / "run.json").write_text(json.dumps(run))
    r = _finalize(ws)
    assert r.returncode == 0, r.stderr
    calls = (ws["bin"] / "gh.worktrees").read_text().splitlines()
    for a in ("api", "web"):
        url = f"https://github.com/o/{a}/pull/1"
        body = (ws["bin"] / f"body.{a}").read_text()
        assert "every required item holds" in body
        assert f"what the {a} change does" not in body
        assert f"pr edit {url} {ws['checkouts'][a]}" in calls
        assert _run_json(ws)["repos"][a].get("pr_refresh") is None
    assert (ws["bin"] / "ready").read_text().split() == [
        "https://github.com/o/api/pull/1", "https://github.com/o/web/pull/1"]


def test_a_run_stopped_mid_wave_is_refused_with_the_resume_hint(tmp_path):
    """The refusal is one repository's (`_host_finalize_unfinished_waves`),
    and nothing is pushed; once every wave has integrated it delivers."""
    ws = _workspace(tmp_path, ["api", "web"], order=["api", "web"])
    state_json = ws["run_dir"] / "state.json"
    state = json.loads(state_json.read_text())
    state_json.write_text(json.dumps(
        {**state, "waves": [["a"], ["b"], ["c"]], "completed_waves": 1}))
    r = _finalize(ws)
    run_id = ws["run_dir"].name
    assert r.returncode == 1
    assert f"refusing to finalize run {run_id}: only 1 of 3 waves" in r.stderr
    assert f"leerie resume {run_id}" in r.stderr
    for a in ("api", "web"):
        assert not _run_json(ws)["repos"][a].get("pushed_at")
    state_json.write_text(json.dumps(
        {**state, "waves": [["a"], ["b"], ["c"]], "completed_waves": 3}))
    assert _finalize(ws).returncode == 0
    for a in ("api", "web"):
        assert _run_json(ws)["repos"][a].get("pushed_at")


def _outcome_of(ws: dict) -> str:
    return subprocess.run(
        ["jq", "-r", _launcher_outcome_line({}), str(ws["run_dir"] / "run.json")],
        capture_output=True, text=True, check=True).stdout.strip()


def test_outcome_line_lists_an_unchanged_repo_apart_from_an_undelivered_one(
        tmp_path):
    """`lib` has nothing past its base; `web` changed but its push was
    refused. Only `lib` is unchanged."""
    ws = _workspace(tmp_path, ["api", "lib", "web"], changed=["api", "web"],
                    order=["api", "lib", "web"])
    hook = ws["origins"]["web"] / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    assert _finalize(ws).returncode != 0
    assert _run_json(ws)["repos"]["lib"]["unchanged"] == "true"
    assert _outcome_of(ws) == "landed: api; not landed: web; unchanged: lib"


def test_a_repo_with_no_pr_text_gets_the_fallback_body_and_end_state(tmp_path):
    ws = _workspace(tmp_path, ["api", "web"], order=["api", "web"])
    run = _run_json(ws)
    del run["repos"]["web"]["pr_body"]
    run["pr_end_state"] = "## End state\n\nthe run's end state"
    (ws["run_dir"] / "run.json").write_text(json.dumps(run))
    assert _finalize(ws).returncode == 0
    web = (ws["bin"] / "body.web").read_text()
    assert "Repository: `web`" in web
    assert "the run's end state" in web
    # A body the writer composed is sent as written, with no second end state.
    api = (ws["bin"] / "body.api").read_text()
    assert api.startswith("what the api change does")
    assert "the run's end state" not in api


def test_fly_and_ec2_die_for_a_multi_repo_run():
    """A multi-repository run is local-runtime only: the finalize verb names
    that and exits 1 for any other runtime."""
    src = LEERIE.read_text()
    assert 'if [ "$_fin_runtime" != "local" ]; then' in src
    assert "a multi-repository run is local-runtime only" in src
