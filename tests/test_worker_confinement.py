"""I5: a worker writes only where it is granted, and reads nothing of the
run's state it is not given (DESIGN §6 *A worker writes only where it is
granted (I5)*). A real child confined by `scripts/landlock_exec.py` with the
grants `_worker_grants` derives, on the run directory layout leerie makes."""
from __future__ import annotations

import ast
import asyncio
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from tests.conftest import REPO_ROOT
from tests.conftest import run_git_out  # noqa: E402
from tests.source_calls import call_at

RUN_ID = "i5confine000"
LEERIE_PY = REPO_ROOT / "orchestrator" / "leerie.py"
SHIM = REPO_ROOT / "scripts" / "landlock_exec.py"


_git = run_git_out


class _St:
    def __init__(self, user: Path, run_dir: Path):
        self.repo_root = user
        self.run_id = RUN_ID
        self.run_dir = run_dir
        self.state_root = run_dir.parent.parent
        self.data: dict = {"repos": {os.environ["LEERIE_REPO_ALIAS"]: {
            "working_branch": "main"}}}

    def save(self) -> None:
        pass

    def repo_get(self, key, alias=None):
        return self.data["repos"][
            alias or os.environ["LEERIE_REPO_ALIAS"]].get(key)


def _abi() -> int:
    import importlib.util
    spec = importlib.util.spec_from_file_location("lk", SHIM)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m.abi()


pytestmark = pytest.mark.skipif(
    _abi() < 3, reason="the host kernel has no Landlock ABI 3")


@pytest.fixture()
def run(leerie, tmp_path, monkeypatch):
    """`<state>/runs/<id>/` with the run's repository, staging, a view, two
    subtask worktrees, a held-out set, the spec and state files; the user's
    checkout outside the state root; each worker directory its env names."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
    user = tmp_path / "user"
    user.mkdir()
    _git(user, "init", "-q", "-b", "main")
    (user / "app.py").write_text("X = 1\n")
    _git(user, "add", "-A")
    _git(user, "-c", "user.email=t@x", "-c", "user.name=t", "commit", "-qm",
         "base")
    state_root = tmp_path / "state"
    run_dir = state_root / "runs" / RUN_ID
    run_dir.mkdir(parents=True)
    repo = leerie._ensure_run_repo(_St(user, run_dir))
    wts = {}
    for name in ("staging", "wt-a", "wt-b", f"{RUN_ID}-view-staging"):
        _git(repo, "branch", f"b-{name}", "main")
        wts[name] = leerie._run_worktrees(run_dir) / name
        if "view" in name:
            # A committed view is the run repository's.
            _git(repo, "worktree", "add", "-q", str(wts[name]), f"b-{name}")
            continue
        # A committing tree is a worktree of its own repository, made as
        # the scripts make it (DESIGN §6 *A repository per committing tree
        # (I6)*).
        _make_tree(repo, leerie._run_tree_repos(run_dir) / name, f"b-{name}",
                   wts[name])
    (wts["wt-b"] / "secret.py").write_text("sibling\n")
    (run_dir / "state.json").write_text("{}\n")
    (run_dir / "acceptance" / "set-1").mkdir(parents=True)
    (run_dir / "acceptance" / "set-1" / "test_held.py").write_text("held\n")
    (run_dir / "subtasks").mkdir()
    (run_dir / "subtasks" / "wt-a.json").write_text("{}\n")
    (run_dir / "task.md").write_text("the task\n")
    own = run_dir / "workers" / "wt-a"
    env = {"TMPDIR": str(own / "tmp"),
           "CLAUDE_CONFIG_DIR": str(own / "config")}
    for var in leerie._WORKER_ENV_DIRS:
        env.setdefault(var, str(own / "cache" / var.lower()))
    for p in env.values():
        Path(p).mkdir(parents=True, exist_ok=True)
    return {"user": user, "state_root": state_root, "run_dir": run_dir,
            "repo": repo, "wts": wts, "env": env}


def _make_tree(repo: Path, tr: Path, branch: str, wt: Path) -> None:
    subprocess.run(
        ["bash", "-c", '. "$1"; leerie_tree "$2" "$3" "$4"', "_",
         str(REPO_ROOT / "scripts" / "worktree-lib.sh"), str(tr), branch,
         str(wt)],
        env={**os.environ, "LEERIE_GIT_DIR": str(repo)}, check=True,
        capture_output=True, text=True)


def _grants(leerie, run, *, schema_key="implementer", cwd=None,
            tools=None, **kw):
    return leerie._worker_grants(
        run_dir=run["run_dir"], state_root=Path(run["run_dir"]).resolve().parent.parent, state={}, schema_key=schema_key,
        cwd=cwd or run["wts"]["wt-a"],
        allowed_tools=tools or leerie.ACT_TOOLS, env=run["env"], **kw)


def _probe(leerie, grants, script: str, env: dict) -> dict[str, bool]:
    """Run `script` (lines `name|command`) in a confined bash: name ->
    whether the command succeeded."""
    lines = [ln.split("|", 1) for ln in script.strip().splitlines()]
    body = "\n".join(
        f"if ( {cmd} ) >/dev/null 2>&1; then echo 'OK {name}'; "
        f"else echo 'NO {name}'; fi" for name, cmd in lines)
    r = subprocess.run(leerie._confined_argv(grants, ["bash", "-c", body]),
                       capture_output=True, text=True,
                       env={**os.environ, **env})
    assert r.returncode == 0, r.stderr
    out = {}
    for ln in r.stdout.splitlines():
        ok, name = ln.split(" ", 1)
        out[name] = ok == "OK"
    assert set(out) == {name for name, _c in lines}, r.stdout + r.stderr
    return out


def test_an_implementer_writes_its_own_and_nothing_else(leerie, run):
    rd, wt, w = run["run_dir"], run["wts"]["wt-a"], run["wts"]
    g = _grants(leerie, run, notes_id="wt-a")
    got = _probe(leerie, g, f"""
own worktree|echo x > {wt}/f.txt
own commit|cd {wt} && git add f.txt && git -c user.email=t@x -c user.name=t commit -qm w
own tmp|echo x > $TMPDIR/f
own cross-dir rename|mkdir -p {wt}/d1 {wt}/d2 && echo z > {wt}/d1/m && mv {wt}/d1/m {wt}/d2/m
own notes|echo x > {rd}/notes/wt-a/criteria.md
own cli config|echo x > $CLAUDE_CONFIG_DIR/f
dev null|echo x > /dev/null
shm|python3 -c 'import multiprocessing as m; m.Lock()'
state.json|echo x >> {rd}/state.json
repo-settings|echo x > {rd}/repo-settings/x
run repo config|echo x >> {run['repo']}/config
staging|echo x > {w['staging']}/f
view|echo x > {w[f'{RUN_ID}-view-staging']}/f
sibling worktree|echo x > {w['wt-b']}/f
user checkout|echo x > {run['user']}/f
shared /tmp|echo x > /tmp/i5-probe-$$
another note|echo x > {rd}/notes/x.md
symlink escape|ln -s {rd}/state.json {wt}/ln && echo y >> {wt}/ln
hardlink escape|ln {rd}/state.json {wt}/hl
rename in|mv {rd}/state.json {wt}/
rename out|mv {wt}/app.py {rd}/stolen.py
""", run["env"])
    allowed = {"own worktree", "own commit", "own tmp", "own notes",
               "own cross-dir rename",
               "own cli config", "dev null", "shm"}
    assert {k for k, v in got.items() if v} == allowed, got
    assert (rd / "state.json").read_text() == "{}\n"


def test_the_runs_shared_caches_and_config_template(leerie, run):
    """The run's download caches are written by every worker; the CLI
    configuration template each worker's configuration links is read and
    never written; the run's own stores (leerie's commands') are
    neither."""
    rd = run["run_dir"]
    (leerie._run_worktrees(rd) / ".stores" / "cache").mkdir(parents=True, exist_ok=True)
    (rd / "claude-config").mkdir()
    (rd / "claude-config" / "settings.json").write_text("{}\n")
    stores = leerie._run_worktrees(rd) / ".stores" / "stores" / "pnpm-store"
    stores.mkdir(parents=True)
    g = _grants(leerie, run)
    got = _probe(leerie, g, f"""
cache write|echo x > {leerie._run_worktrees(rd)}/.stores/cache/f
template read|cat {rd}/claude-config/settings.json
template write|echo x > {rd}/claude-config/settings.json
leerie store|echo x > {stores}/f
""", run["env"])
    assert got == {"cache write": True, "template read": True,
                   "template write": False, "leerie store": False}


def test_reads_inside_the_state_root_are_only_its_own(leerie, run):
    rd, w = run["run_dir"], run["wts"]
    g = _grants(leerie, run, notes_id="wt-a")
    got = _probe(leerie, g, f"""
held-out set|cat {rd}/acceptance/set-1/test_held.py
state.json|cat {rd}/state.json
sibling worktree|cat {w['wt-b']}/secret.py
sibling listing|ls {w['wt-b']}
own spec|cat {rd}/subtasks/wt-a.json
the task|cat {rd}/task.md
own tree|cat {w['wt-a']}/app.py
git log|git -C {w['wt-a']} log --oneline -1
user checkout|cat {run['user']}/app.py
proc root escape|cat /proc/$$/root{rd}/state.json
""", run["env"])
    # Reads outside the state root and `/tmp`: the user's checkout is
    # readable unless it lies beneath `/tmp` (a test's `tmp_path`, never
    # the container's `/work`; DESIGN §6 *`/tmp` is not a worker's*).
    under_tmp = Path(os.path.realpath(run["user"])).is_relative_to(
        os.path.realpath(leerie.SHARED_TMP))
    assert {k for k, v in got.items() if v} == {
        "own spec", "the task", "own tree", "git log"} | (
            set() if under_tmp else {"user checkout"}), got


@pytest.mark.parametrize("fixer", ["implementer", "conformer",
                                   "surrogate_fixer", "falsifier"])
def test_no_fixer_reads_what_records_a_held_out_set(leerie, run, fixer):
    """DESIGN §8 *Hidden from the fixers*: every path the CLI `Read` denies
    once named for the fixers is refused by the kernel to a shell `cat`
    too, so those denies were redundant (they are gone: any `Read()` deny
    makes the CLI refuse ordinary `cd <dir>; grep …` compounds)."""
    rd = run["run_dir"]
    files = {
        "set": rd / "acceptance" / "set-1" / "test_held.py",
        "eval tree": leerie._run_worktrees(rd) / f"{RUN_ID}-acceptance-eval" / "t.py",
        "writer log": rd / "logs" / "acceptance-1.log",
        "orchestrator.log": rd / "orchestrator.log",
        "calls.ndjson": rd / "calls.ndjson",
        "state.json": rd / "state.json",
        "writer transcript": rd / "workers" / "acceptance_writer-1"
        / "config" / "projects" / "p" / "s.jsonl",
    }
    for f in files.values():
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("held\n")
    g = _grants(leerie, run, schema_key=fixer,
                notes_id="wt-a" if fixer == "implementer" else None)
    got = _probe(leerie, g, "\n".join(
        f"{name}|cat {path}" for name, path in files.items()), run["env"])
    assert not any(got.values()), got


def test_a_judge_in_the_planning_worktree_writes_nothing_of_the_run(
        leerie, run):
    planning = run["wts"]["staging"]
    g = leerie._worker_grants(
        run_dir=run["run_dir"], state_root=Path(run["run_dir"]).resolve().parent.parent, state={"planning_worktree": str(planning)},
        schema_key="planner", cwd=planning,
        allowed_tools=leerie.INSPECT_TOOLS, env=run["env"])
    got = _probe(leerie, g, f"""
its cwd|echo x > {planning}/f
read its cwd|cat {planning}/app.py
own tmp|echo x > $TMPDIR/f
subtask specs|cat {run['run_dir']}/subtasks/wt-a.json
""", run["env"])
    assert {k for k, v in got.items() if v} == {"read its cwd", "own tmp"}


def test_a_payload_only_worker_reads_nothing_of_the_run(leerie, run):
    payload = run["run_dir"] / "payload-only"
    payload.mkdir()
    g = leerie._worker_grants(
        run_dir=run["run_dir"], state_root=Path(run["run_dir"]).resolve().parent.parent, state={}, schema_key="pr_writer",
        cwd=payload, allowed_tools=leerie.PAYLOAD_ONLY_TOOLS, env=run["env"])
    got = _probe(leerie, g, f"""
its cwd|ls {payload}
run repo|ls {run['repo']}
staging|cat {run['wts']['staging']}/app.py
own tmp|echo x > $TMPDIR/f
""", run["env"])
    assert {k for k, v in got.items() if v} == {"its cwd", "run repo",
                                               "own tmp"}


def test_a_read_only_worker_runs_git_in_a_tree_of_its_own_repository(
        leerie, run):
    """A worker that only reads a subtask tree whose repository is its own
    (`<run>/tree-repos/<tree>/`, DESIGN §6 *A repository per committing tree
    (I6)*) reads that repository, so its `git` works there; it writes
    nothing of it (review round 30 execution: a satisfied probe's `git
    status` failed with "not a git repository"). A base-tree reader reads
    none of the run's repositories but its own (DESIGN §8 *A base-tree
    reader's repository holds only the commits it is given*,
    tests/test_base_tree_reader_repo.py), so the reader here is one on the
    inspect list."""
    rd, wt = run["run_dir"], run["wts"]["wt-a"]
    tr = leerie._run_tree_repos(rd) / "wt-a"
    g = leerie._worker_grants(
        run_dir=rd, state_root=Path(rd).resolve().parent.parent, state={}, schema_key="integration_judge", cwd=wt,
        allowed_tools=leerie.INSPECT_TOOLS, env=run["env"])
    assert str(tr.resolve()) in g.ro
    assert not [p for p in g.rw if Path(p).is_relative_to(tr.resolve())]
    got = _probe(leerie, g, f"""
git status|git -C {wt} status --porcelain
git log|git -C {wt} log -1 --format=%H
write tree repo|echo x > {tr}/planted
move own branch|git -C {wt} update-ref refs/heads/b-wt-a HEAD~0
write its cwd|echo x > {wt}/f
""", run["env"])
    assert got == {"git status": True, "git log": True,
                   "write tree repo": False, "move own branch": False,
                   "write its cwd": False}


@pytest.mark.parametrize("schema_key", ["satisfied_probe", "delivery_judge"])
def test_a_tree_readers_verbs_write_only_its_own_directories(
        leerie, run, schema_key):
    """`TREE_READER_TOOLS` grants verbs that can write or run a program —
    `awk`'s `system()` and `>`, `sed`'s `w`, `sort -o`, `git grep -O` (DESIGN
    §8 *A base-tree reader has the verbs a reader reaches for*). The grant
    holds every one of them to the reader's own directories: its tree, its
    tree's repository and the run's state stay unwritten."""
    rd, wt = run["run_dir"], run["wts"]["wt-a"]
    script = f"""
reads its tree|awk 'NR==1' {wt}/app.py | cut -c1-1 | sort
git grep|git -C {wt} grep -q X HEAD
awk system|awk 'BEGIN{{exit system("echo x > {wt}/a")}}'
awk redirect|awk 'BEGIN{{print 1 > "{wt}/b"; close("{wt}/b")}}' && test -s {wt}/b
sed w|sed -n 'w {wt}/c' {wt}/app.py && test -s {wt}/c
sort -o|sort -o {wt}/d {wt}/app.py
git grep -O|cd {wt} && git grep -O'touch {wt}/e' X; test -e {wt}/e
run state|sort -o {rd}/state.json {wt}/app.py
tree repo|awk 'BEGIN{{exit system("echo x > {leerie._run_tree_repos(rd)}/wt-a/planted")}}'
own tmp|sort -o $TMPDIR/s {wt}/app.py
"""
    writes = ("awk system", "awk redirect", "sed w", "sort -o",
              "git grep -O")
    # The converse first: granted the tree, each form does write it, so a
    # refusal below is the grant's and not a form that writes nothing.
    acting = _probe(leerie, _grants(leerie, run), script, run["env"])
    assert all(acting[w] for w in writes), acting
    for name in "abcde":
        (wt / name).unlink()
    g = leerie._worker_grants(
        run_dir=rd, state_root=Path(rd).resolve().parent.parent, state={}, schema_key=schema_key, cwd=wt,
        allowed_tools=leerie.TREE_READER_TOOLS, env=run["env"],
        checkouts=[run["user"]])
    got = _probe(leerie, g, script, run["env"])
    # Not isolated here, so no reader repository is laid over the tree, and
    # the grant reads no repository of the run: its git finds none (DESIGN
    # §8 *A base-tree reader's repository holds only the commits it is
    # given*; tests/test_base_tree_reader_repo.py is its git).
    assert got == {"reads its tree": True, "git grep": False,
                   "awk system": False, "awk redirect": False,
                   "sed w": False, "sort -o": False, "git grep -O": False,
                   "run state": False, "tree repo": False, "own tmp": True}
    for name in "abcde":
        assert not (wt / name).exists(), name


@pytest.mark.parametrize("kind", ["worker", "measurement"])
def test_no_confined_process_reads_the_hosts_build_slots(
        leerie, run, tmp_path, monkeypatch, kind):
    """The host directory every run shares (`LEERIE_HOST_DIR`, its build
    slots) is in no read grant: `flock` needs only a read-only descriptor
    and Landlock does not handle it, so a confined process that could open
    a slot file held every slot from under the other runs (review round 30
    isolation B1). What lies beside it is still read."""
    host = tmp_path / "host"
    (host / "build-slots").mkdir(parents=True)
    slot = host / "build-slots" / "slot-0"
    slot.write_text("")
    beside = tmp_path / "beside"
    beside.mkdir()
    (beside / "f").write_text("x\n")
    monkeypatch.setenv("LEERIE_HOST_DIR", str(host))
    if kind == "worker":
        # `tmp_path` lies under the host's `/tmp` (unless TMPDIR moves it),
        # which no worker grant names (DESIGN §6 *`/tmp` is not a
        # worker's*): grant it the way conftest's
        # `_test_tmp_readable_by_measurements` does for the measurement
        # case, through `_apart`, which must still leave the host directory
        # out. Without this the worker case read nothing beside it, and
        # passed only with TMPDIR beneath $HOME.
        g = _grants(leerie, run)
        g = g._replace(ro=g.ro + tuple(
            p for p in leerie._apart([str(tmp_path)], run["state_root"])
            if p not in g.rw + g.ro))
    else:
        g = leerie._measurement_grants(
            _St(run["user"], run["run_dir"]),
            run["wts"][f"{RUN_ID}-view-staging"])
    assert not [p for p in g.ro + g.rw
                if host.resolve().is_relative_to(os.path.realpath(p))]
    got = _probe(leerie, g, f"""
hold a slot|python3 -c 'import fcntl, os; fcntl.flock(os.open("{slot}", os.O_RDONLY), fcntl.LOCK_EX | fcntl.LOCK_NB)'
list the slots|ls {host}/build-slots
read beside|cat {beside}/f
""", {**run["env"], **dict(g.env)})
    assert got == {"hold a slot": False, "list the slots": False,
                   "read beside": True}


def test_a_temp_dir_that_holds_the_state_root_never_grants_it(
        leerie, run, tmp_path):
    """`TMPDIR=/tmp` with the state root beneath it (pytest's layout, and a
    Python fallback) grants nothing — it is not beneath `workers/` —, and
    no grant ever covers the state root whole (`_around`): measured, a real
    `claude -p` wrote `state.json` through such a grant before."""
    env = dict(run["env"], TMPDIR=str(tmp_path))
    g = leerie._worker_grants(
        run_dir=run["run_dir"], state_root=Path(run["run_dir"]).resolve().parent.parent, state={}, schema_key="implementer",
        cwd=run["wts"]["wt-a"], allowed_tools=leerie.ACT_TOOLS, env=env)
    root = run["state_root"].resolve()
    assert not [p for p in g.rw + g.ro
                if root.is_relative_to(Path(os.path.realpath(p)))]
    split = leerie._around([str(tmp_path)], root)
    assert str(tmp_path) not in split and str(tmp_path / "user") in split
    got = _probe(leerie, g, f"""
beside the root|echo x > {tmp_path}/user/f
state.json|echo x >> {run['run_dir']}/state.json
""", env)
    assert got == {"beside the root": False, "state.json": False}


# --- fail closed --------------------------------------------------------------

def test_preflight_stops_a_kernel_without_landlock(leerie, monkeypatch):
    monkeypatch.setattr(leerie._landlock(), "abi", lambda: 2)
    with pytest.raises(SystemExit):
        leerie._require_landlock()


def test_the_shim_never_runs_its_command_unconfined(tmp_path):
    marker = tmp_path / "ran"
    code = ("import sys; sys.path.insert(0, sys.argv[1]); "
            "import landlock_exec as m; m.abi = lambda: 2; "
            "sys.exit(m.main(sys.argv[2:]))")
    r = subprocess.run([sys.executable, "-c", code, str(SHIM.parent),
                        "--rw", str(tmp_path), "--", "touch", str(marker)],
                       capture_output=True, text=True)
    assert r.returncode == 126
    assert "cannot confine the worker" in r.stderr
    assert not marker.exists()


def test_invoke_cannot_be_called_without_grants(leerie, tmp_path):
    """`grants` is keyword-only with no default: a spawn path that forgets
    it does not run at all."""
    with pytest.raises(TypeError, match="grants"):
        asyncio.run(leerie._invoke(["true"], str(tmp_path), 10, "w",
                                   tmp_path, "quiet"))


def test_only_a_worker_dir_is_granted_from_the_environment(leerie, run):
    """A variable left at a shared default — `/tmp`, `~/.claude`, the
    image's mise data, `/opt` — grants nothing; one beneath
    `<run-dir>/workers/` grants that directory."""
    shared = {"TMPDIR": "/tmp", "CLAUDE_CONFIG_DIR": os.path.expanduser(
        "~/.claude"), "MISE_STATE_DIR": "/tmp/.mise-state",
        "XDG_CACHE_HOME": "/tmp/.cache", "BUNDLE_PATH": "/opt/bundle"}
    assert leerie._worker_own_dirs(shared, run["run_dir"]) == []
    assert leerie._worker_own_dirs(run["env"], run["run_dir"]) == [
        os.path.realpath(run["env"][v]) for v in leerie._WORKER_ENV_DIRS
        if v in run["env"]]


def test_a_tree_repository_is_granted_whole_and_the_run_repository_read(
        leerie, run):
    """The grant I6 makes possible (DESIGN §6 *A repository per committing
    tree (I6)*): the tree's own repository written whole, the run
    repository's objects read, nothing else of it. A real confined child
    commits on its own branch, and is refused moving the run branch, another
    tree's branch, or anything in the run repository's `refs/`."""
    rd, wt = run["run_dir"], run["wts"]["wt-a"]
    tr = leerie._run_tree_repos(rd) / "wt-a"
    other = leerie._run_tree_repos(rd) / "wt-b"
    g = _grants(leerie, run, cwd=wt)
    assert str(tr.resolve()) in g.rw
    assert str((run["repo"] / "objects").resolve()) in g.ro
    assert not [p for p in g.rw + g.ro
                if Path(p) == run["repo"].resolve()
                or Path(p).is_relative_to(run["repo"].resolve() / "refs")]
    got = _probe(leerie, g, f"""
commit|cd {wt} && echo y > n.txt && git add n.txt && git -c user.email=t@x -c user.name=t commit -qm n
own branch moved|git -C {wt} update-ref refs/heads/b-wt-a HEAD
run branch|git --git-dir={run['repo']} update-ref refs/heads/b-staging HEAD
another tree branch|git --git-dir={other} update-ref refs/heads/b-wt-b $(git -C {wt} rev-parse HEAD)
run repo refs write|echo x > {run['repo']}/refs/heads/new-ref
run repo packed-refs|echo x >> {run['repo']}/packed-refs
run repo config|echo x >> {run['repo']}/config
""", run["env"])
    assert got == {"commit": True, "own branch moved": True,
                   "run branch": False, "another tree branch": False,
                   "run repo refs write": False,
                   "run repo packed-refs": False,
                   "run repo config": False}


def test_a_committing_worker_in_a_run_repository_worktree_is_not_spawned(
        leerie, run):
    """A committing tree that is a worktree of the run repository itself
    would need the run repository's `refs/` written — every branch — so no
    such grant exists: the run stops naming the tree."""
    with pytest.raises(SystemExit):
        _grants(leerie, run, cwd=run["wts"][f"{RUN_ID}-view-staging"])


# --- derived guards: every worker goes through the confined path -------------

def _tree() -> ast.Module:
    return ast.parse(LEERIE_PY.read_text())


def _enclosing(tree: ast.Module) -> dict[int, str]:
    out: dict[int, str] = {}
    for n in ast.walk(tree):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for i in range(n.lineno, (n.end_lineno or n.lineno) + 1):
                out[i] = n.name
    return out


def _spans(tree: ast.Module, name: str) -> list[tuple[int, int]]:
    return [(n.lineno, n.end_lineno or n.lineno) for n in ast.walk(tree)
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
            and n.name == name]


def _within(line: int, spans: list[tuple[int, int]]) -> bool:
    return any(a <= line <= b for a, b in spans)


def test_every_claude_session_argv_comes_from_the_one_builder():
    """A `claude -p` argv literal exists only in `_contained_claude_argv`
    (every worker and the smoke test) and the option probe
    `_append_system_prompt_file_supported`, which starts no session (empty
    stdin, no prompt: the CLI parses its options and exits). The builder is
    called only by `claude_p` and `preflight`, both started by `_invoke`."""
    tree = _tree()
    owner = _enclosing(tree)
    sites = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.List) and n.elts and isinstance(
                n.elts[0], ast.Constant) and n.elts[0].value == "claude":
            words = [e.value for e in n.elts if isinstance(e, ast.Constant)]
            if "-p" in words:
                sites.add(owner.get(n.lineno))
    assert sites == {"_contained_claude_argv",
                     "_append_system_prompt_file_supported"}
    callers = [n.lineno for n in ast.walk(tree)
               if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
               and n.func.id == "_contained_claude_argv"]
    spans = _spans(tree, "claude_p") + _spans(tree, "preflight")
    assert callers and all(_within(ln, spans) for ln in callers)


def test_every_invoke_call_passes_grants():
    tree = _tree()
    # A function that defines its own `_invoke` (a closure over `claude_p`)
    # calls that, not the module's.
    shadowed = [(f.lineno, f.end_lineno or f.lineno) for f in ast.walk(tree)
                if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))
                and any(isinstance(c, (ast.FunctionDef, ast.AsyncFunctionDef))
                        and c.name == "_invoke" and c is not f
                        for c in ast.walk(f))]
    calls = [n for n in ast.walk(tree)
             if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
             and n.func.id in ("_invoke", "_invoke_admitted")
             and not (n.func.id == "_invoke" and _within(n.lineno, shadowed))]
    assert calls
    assert [n.lineno for n in calls
            if not any(k.arg == "grants" for k in n.keywords)] == []
    admitted = [n.lineno for n in calls if n.func.id == "_invoke_admitted"]
    assert admitted and all(_within(ln, _spans(tree, "claude_p"))
                            for ln in admitted)
    direct = [n.lineno for n in calls if n.func.id == "_invoke"]
    assert all(_within(ln, _spans(tree, "_invoke_admitted")
                       + _spans(tree, "preflight")) for ln in direct)


def test_invoke_spawns_through_the_shim():
    src = LEERIE_PY.read_text()
    body = src[src.index("async def _invoke(cmd"):]
    body = body[:body.index("\nasync def ") if "\nasync def " in body
                else len(body)]
    spawn = call_at(body, "asyncio.create_subprocess_exec")
    assert call_at(body, "_confined_argv", "grants", "list(cmd)",
                   cli="True") < spawn


def test_only_the_host_seam_runs_unconfined():
    """`grants=None` (unconfined) comes only from `claude_p` on caps the
    host seam marked, and only `_resolve_host_seam_settings` marks them."""
    tree = _tree()
    owner = _enclosing(tree)
    sets = [owner.get(n.lineno) for n in ast.walk(tree)
            if isinstance(n, ast.Assign) and any(
                isinstance(t, ast.Subscript) and isinstance(t.slice, ast.Name)
                and t.slice.id == "HOST_SEAM_CAP" for t in n.targets)]
    assert sets == ["_resolve_host_seam_settings"]
    reads = [n.lineno for n in ast.walk(tree)
             if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
             and n.func.attr == "get" and n.args
             and isinstance(n.args[0], ast.Name)
             and n.args[0].id == "HOST_SEAM_CAP"]
    assert reads and all(_within(ln, _spans(tree, "claude_p"))
                         for ln in reads)
    callers = {owner.get(n.lineno) for n in ast.walk(tree)
               if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
               and n.func.id == "_resolve_host_seam_settings"}
    assert callers == {"run_rebaser", "run_recapture_deps"}


def test_the_fly_integrator_is_confined():
    sh = (REPO_ROOT / "scripts" / "remote" / "collect-subtrees.sh").read_text()
    launches = [ln for ln in sh.splitlines()
                if re.search(r"\bclaude -p\b", ln.split("#", 1)[0])]
    assert launches and all('"${guard_confine[@]}" claude -p' in ln
                            for ln in launches)



def test_the_writes_notice_says_exactly_what_the_grant_allows(leerie, run):
    """Round 18 claims M9: the notice said "only your working directory and
    $TMPDIR" to the implementer, whose grant (and prompt) also has its notes
    directory. Now it is rendered from the grant: every path it names is
    writable under the real shim, and every granted path is named."""
    rd, wt = run["run_dir"], run["wts"]["wt-a"]
    # Made by `_worker_cache_env` before the shim opens the grants.
    (leerie._run_worktrees(rd) / ".stores" / "cache").mkdir(parents=True, exist_ok=True)
    g = _grants(leerie, run, notes_id="wt-a")
    notice = leerie._confined_writes_notice(g, cwd=wt, env=run["env"])
    assert notice.startswith("your processes can write only these: "
                             "your working directory; $TMPDIR; "
                             "$CLAUDE_CONFIG_DIR; ")
    named = {"your working directory": wt, "$TMPDIR": run["env"]["TMPDIR"],
             "$CLAUDE_CONFIG_DIR": run["env"]["CLAUDE_CONFIG_DIR"]}
    listed = notice.split(": ", 1)[1].split(". ", 1)[0].split("; ")
    paths = [named.get(x) or x.strip("`") for x in listed]
    assert str(rd / "notes" / "wt-a") in paths       # its handoff notes
    for p in g.rw:
        if p not in leerie._WORKER_DEVICES:
            assert os.path.realpath(p) in {os.path.realpath(q)
                                           for q in paths}, p
    script = "\n".join(f"w{i}|mkdir -p {q} && echo x > {q}/.notice-probe"
                       for i, q in enumerate(paths))
    got = _probe(leerie, g, script, run["env"])
    assert all(got.values()), [str(paths[int(k[1:])])
                               for k, v in got.items() if not v]


def test_claude_p_tells_a_shell_worker_its_grant(leerie, run, monkeypatch):
    """Through the real `claude_p`: the implementer's prompt carries the
    notice for its own grant, notes directory included; a worker without a
    shell is told nothing about writes. In a checkout of its own (here the
    run repository's view), as a non-committing worker with a shell runs."""
    rd, wt = run["run_dir"], run["wts"][f"{RUN_ID}-view-staging"]
    seen: dict = {}

    async def fake_invoke(cmd, cwd, timeout, sid, leerie_dir, verbosity,
                          stdin_data=None, *, grants, **_kw):
        seen.setdefault("stdin", []).append(stdin_data)
        seen.setdefault("grants", []).append(grants)
        return {"type": "result", "subtype": "success", "is_error": False,
                "result": "{}", "structured_output": {"title": "t",
                                                      "body": "b",
                                                      "used_template": None}}
    monkeypatch.setattr(leerie, "_invoke", fake_invoke)
    monkeypatch.setattr(leerie, "_capture_call", lambda *a, **k: None)
    monkeypatch.setattr(leerie, "_append_system_prompt_file_supported",
                        lambda: False)
    (rd / "logs").mkdir(exist_ok=True)
    st = _St(run["user"], rd)
    st.path = rd / "state.json"
    st.data = {"verbosity": "quiet"}
    st.bump_workers = lambda *a, **k: None
    st.add_telemetry = lambda *a, **k: None
    for tools, notes in ((leerie.ACT_TOOLS, "wt-a"),
                         (leerie.INSPECT_TOOLS, None)):
        asyncio.run(leerie.claude_p(
            user_prompt="u", system_prompt="s", schema_key="pr_writer",
            cwd=str(wt), allowed_tools=tools, max_turns=1, autonomous=False,
            caps=dict(leerie.DEFAULT_CAPS), st=st, model="haiku",
            sid=f"w-{bool(notes)}", notes_id=notes))
    act, judge = seen["stdin"]
    line = [ln for ln in act.splitlines() if "can write only" in ln]
    assert len(line) == 1, act
    assert line[0] == "NOTE FROM ORCHESTRATOR: " + \
        leerie._confined_writes_notice(
            seen["grants"][0], cwd=wt,
            env={**os.environ, "TMPDIR": str(leerie._worker_tmp(
                rd / "workers" / "w-True")),
                 "CLAUDE_CONFIG_DIR": str(rd / "workers" / "w-True" /
                                          "config")})
    assert f"`{rd / 'notes' / 'wt-a'}`" in line[0]
    assert "can write only" not in judge


def test_the_staged_prompt_is_in_the_run_directory(leerie, tmp_path,
                                                    monkeypatch):
    """Never in the shared `/tmp`, where another worker could read or
    rewrite it before this one's CLI reads it."""
    seen: dict = {}

    async def stop(*argv, **kw):
        seen["stdin"] = kw["stdin"].name
        raise RuntimeError("stop at spawn")
    monkeypatch.setattr(leerie.asyncio, "create_subprocess_exec", stop)
    (tmp_path / "logs").mkdir()
    with pytest.raises(Exception):
        asyncio.run(leerie._invoke(["claude", "-p"], str(tmp_path), 10, "w",
                                   tmp_path, "quiet", stdin_data="prompt",
                                   grants=leerie.WorkerGrants(("/",), ())))
    assert Path(seen["stdin"]).parent == tmp_path / "stdin"
