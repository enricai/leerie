"""Every repository command leaves one record (DESIGN §14 *Every repository
command leaves one record*; issue #717).

Each fact about a command — what it ran, on which tree, with which install,
for what, and how it ended — existed where leerie started it and was thrown
away, so "the same command on a tree already measured" could not be counted.
These drive the REAL spawners (`_run_streaming`, `_run_confined_capture`,
`_ts_script_run`) on real git trees and read the run's `commands.ndjson`
back, asserting values; and a rule over the source pins that every start of
a repository command declares what it is for.
"""
from __future__ import annotations

import ast
import asyncio
import hashlib
import json
import os
import sys
import types
from pathlib import Path

import pytest

from tests.conftest import REPO_ROOT, _run, init_git_repo
from tests.conftest import run_git_out as _git

LEERIE_PY = REPO_ROOT / "orchestrator" / "leerie.py"


def _open(leerie: types.ModuleType) -> tuple:
    return leerie.WorkerGrants(("/",), ())


def _records(run_dir: Path) -> list[dict]:
    path = run_dir / "commands.ndjson"
    return [json.loads(line) for line in path.read_text().splitlines()]


def _recording(leerie: types.ModuleType, monkeypatch: pytest.MonkeyPatch,
               tmp_path: Path) -> Path:
    run_dir = tmp_path / "runs" / "run-717"
    run_dir.mkdir(parents=True)
    monkeypatch.setattr(leerie, "_COMMANDS_RECORD_RUN", run_dir)
    return run_dir


def _py(code: str, *args: str) -> list[str]:
    return [sys.executable, "-c", code, *args]


async def _streamed(leerie: types.ModuleType, argv: list[str], tree: Path,
                    **kw: object) -> tuple[int, str]:
    return await leerie._run_streaming(argv, grants=_open(leerie),
                                       cwd=str(tree), verbosity="quiet", **kw)


def test_a_streamed_command_records_what_it_ran_on_and_how_it_ended(
        leerie, tmp_path, monkeypatch):
    run_dir = _recording(leerie, monkeypatch, tmp_path)
    tree = init_git_repo(tmp_path / "tree")
    want_tree = _git(tree, "rev-parse", "HEAD^{tree}")

    async def go():
        with leerie._command_purpose("measure"):
            clean = await _streamed(leerie, _py("print('ok')"), tree,
                                    label="tests")
        (tree / "a.txt").write_text("edited\n")
        with leerie._command_purpose("measure"):
            dirty = await _streamed(leerie, _py("raise SystemExit(3)"), tree,
                                    label="tests")
        return clean, dirty
    (rc0, _), (rc1, _) = _run(go())
    assert (rc0, rc1) == (0, 3)

    first, second = _records(run_dir)
    assert first["run_id"] == "run-717"
    assert first["purpose"] == "measure"
    assert first["rerun_reasons"] == []
    assert first["argv"] == _py("print('ok')")
    assert first["label"] == "tests"
    assert first["cwd"] == str(tree)
    assert first["tree"] == want_tree
    assert first["dirty"] is False
    assert (first["outcome"], first["rc"]) == ("exited", 0)
    assert first["start"] <= first["end"]
    assert first["duration_sec"] >= 0
    # The same commit, edited in place: the tree's identity is unchanged and
    # the record says it was dirty, read before the command ran.
    assert second["tree"] == want_tree
    assert second["dirty"] is True
    assert (second["outcome"], second["rc"]) == ("exited", 3)
    # No environment value is ever recorded.
    assert "env" not in first and "environment" not in first


def test_the_record_names_the_directory_inside_its_checkout(
        leerie, tmp_path, monkeypatch):
    """The directory a command ran in relative to its checkout's root, read
    by the git that names its tree: `""` at the root, the package path
    below it; the checkout's own path stays in `cwd` only (#1394)."""
    run_dir = _recording(leerie, monkeypatch, tmp_path)
    tree = init_git_repo(tmp_path / "tree")
    deep = tree / "pkg" / "sub"
    deep.mkdir(parents=True)
    (deep / "f.txt").write_text("f\n")
    _git(tree, "add", "-A")
    _git(tree, "commit", "-q", "-m", "pkg")
    want_tree = _git(tree, "rev-parse", "HEAD^{tree}")

    async def go():
        with leerie._command_purpose("install"):
            for cwd in (tree, deep):
                await _streamed(leerie, _py("pass"), cwd)
    _run(go())

    root, below = _records(run_dir)
    assert (root["subdir"], root["tree"]) == ("", want_tree)
    assert (below["subdir"], below["tree"]) == ("pkg/sub/", want_tree)
    assert below["cwd"] == str(deep)
    assert leerie._command_key(root) != leerie._command_key(below)


def test_the_record_never_rehashes_the_tree(leerie, tmp_path, monkeypatch):
    """The record's dirty reading is I1's without the fresh-index rehash,
    whose cost is the tree's size: an untracked file still reads dirty,
    and recording never calls `_fresh_status`, while I1's own checker
    still does."""
    run_dir = _recording(leerie, monkeypatch, tmp_path)
    tree = init_git_repo(tmp_path / "tree")
    (tree / "new.txt").write_text("untracked\n")
    calls: list[str] = []
    real = leerie._fresh_status

    async def counted(prefix, env):
        calls.append("fresh")
        return await real(prefix, env)
    monkeypatch.setattr(leerie, "_fresh_status", counted)

    async def go():
        with leerie._command_purpose("measure"):
            await _streamed(leerie, _py("pass"), tree)
        return await leerie._tree_dirt(str(tree))
    dirt = _run(go())

    (rec,) = _records(run_dir)
    assert rec["dirty"] is True
    assert rec["tree"] == _git(tree, "rev-parse", "HEAD^{tree}")
    assert dirt == ["?? new.txt"]
    assert calls == ["fresh"]  # I1's checker only, never the record


def test_a_rerun_on_a_measured_tree_is_a_query_over_the_records(
        leerie, tmp_path, monkeypatch):
    """The needless-test question becomes mechanical: the same argv on the
    same clean tree twice, the second with no reason, is one rerun nothing
    asked for; a commit moves the tree and is a new measurement."""
    run_dir = _recording(leerie, monkeypatch, tmp_path)
    tree = init_git_repo(tmp_path / "tree")
    cmd = _py("print('suite')")

    async def go():
        with leerie._command_purpose("measure"):
            await _streamed(leerie, cmd, tree)
            await _streamed(leerie, cmd, tree)
            with leerie._command_purpose(reason="confirm"):
                await _streamed(leerie, cmd, tree)
        (tree / "b.txt").write_text("b\n")
        _git(tree, "add", "b.txt")
        _git(tree, "commit", "-q", "-m", "b")
        with leerie._command_purpose("measure"):
            await _streamed(leerie, cmd, tree)
    _run(go())

    recs = _records(run_dir)
    seen: set = set()
    unasked: list[int] = []
    for i, r in enumerate(recs):
        key = (tuple(r["argv"]), r["tree"])
        if key in seen and not r["rerun_reasons"] and r["dirty"] is False:
            unasked.append(i)
        seen.add(key)
    assert unasked == [1]
    assert recs[2]["rerun_reasons"] == ["confirm"]
    assert recs[3]["tree"] != recs[0]["tree"]
    assert recs[3]["tree"] == _git(tree, "rev-parse", "HEAD^{tree}")


def test_reasons_stack_outermost_first_and_purpose_is_innermost(
        leerie, tmp_path, monkeypatch):
    run_dir = _recording(leerie, monkeypatch, tmp_path)
    tree = init_git_repo(tmp_path / "tree")

    async def go():
        with leerie._command_purpose("measure", reason="unloaded_rerun"):
            with leerie._command_purpose("failing_ids", reason="confirm"):
                # A task started inside inherits the declaration.
                await asyncio.gather(_streamed(leerie, _py("pass"), tree))
        await _streamed(leerie, _py("pass"), tree)
    _run(go())

    inner, outside = _records(run_dir)
    assert inner["purpose"] == "failing_ids"
    assert inner["rerun_reasons"] == ["unloaded_rerun", "confirm"]
    assert (outside["purpose"], outside["rerun_reasons"]) == (None, [])


def test_a_timeout_is_recorded_as_one(leerie, tmp_path, monkeypatch):
    run_dir = _recording(leerie, monkeypatch, tmp_path)
    tree = init_git_repo(tmp_path / "tree")

    async def go():
        with leerie._command_purpose("measure"):
            await _streamed(leerie, _py("import time; time.sleep(30)"), tree,
                            timeout=0.5)
    try:
        _run(go())
    except leerie.subprocess.TimeoutExpired:
        pass
    else:
        raise AssertionError("the command did not time out")

    (rec,) = _records(run_dir)
    assert (rec["outcome"], rec["rc"]) == ("timeout", None)
    assert 0.4 <= rec["duration_sec"] < 30


def test_the_install_a_tree_holds_is_recorded(leerie, tmp_path, monkeypatch):
    """Its key, from the install memo `_record_view_install` keeps, and
    whether it ran over what a moved view kept (`_INSTALL_REUSED`, set where
    the install consumes `_DEPS_KEPT`)."""
    run_dir = _recording(leerie, monkeypatch, tmp_path)
    tree = init_git_repo(tmp_path / "view")
    key = os.path.realpath(tree)
    monkeypatch.setitem(leerie._KEPT_INSTALLS, key, ("ikey-1", None, None))
    monkeypatch.setitem(leerie._INSTALL_REUSED, key, True)

    async def go():
        with leerie._command_purpose("measure"):
            await _streamed(leerie, _py("pass"), tree)
    _run(go())
    leerie._forget_installs(tree)
    _run(go())

    kept, forgotten = _records(run_dir)
    assert (kept["install_key"], kept["install_reused"]) == ("ikey-1", True)
    # A tree made again at the path installs afresh: nothing stale is read.
    assert (forgotten["install_key"],
            forgotten["install_reused"]) == (None, None)
    assert key not in leerie._INSTALL_REUSED


def test_held_out_placed_files_are_recorded_by_content(leerie, tmp_path):
    tree = init_git_repo(tmp_path / "tree")
    held = tmp_path / "held" / "probe.test.ts"
    held.parent.mkdir()
    held.write_bytes(b"held-out case\n")
    base = tmp_path / "held" / "base.test.ts"
    base.write_bytes(b"base form\n")
    link = tmp_path / "held" / "link.ts"
    link.symlink_to(held)
    sb = leerie.HeldOutSandbox(
        view=str(tree), place=((str(held), "t/probe.test.ts"),
                               (str(link), "t/link.ts")),
        replace=((str(base), "t/existing.test.ts"),), remove=("t/gone.ts",))

    facts = _run(leerie._command_facts(str(tree), sb))

    assert facts["placed"] == {
        "t/probe.test.ts": hashlib.sha256(b"held-out case\n").hexdigest(),
        # Never read through a link.
        "t/link.ts": None}
    assert facts["replaced"] == {
        "t/existing.test.ts": hashlib.sha256(b"base form\n").hexdigest()}
    assert facts["removed"] == ["t/gone.ts"]


def test_a_captured_command_records_too(leerie, tmp_path, monkeypatch):
    run_dir = _recording(leerie, monkeypatch, tmp_path)
    tree = init_git_repo(tmp_path / "tree")

    async def go():
        with leerie._command_purpose("toolchain_query"):
            return await leerie._run_confined_capture(
                _py("print('registry')"), grants=_open(leerie),
                cwd=str(tree), env=os.environ, timeout=60,
                label="mise registry")
    r = _run(go())

    assert (r.returncode, r.stdout.strip()) == (0, "registry")
    (rec,) = _records(run_dir)
    assert rec["purpose"] == "toolchain_query"
    assert rec["label"] == "mise registry"
    assert rec["tree"] == _git(tree, "rev-parse", "HEAD^{tree}")
    assert (rec["outcome"], rec["rc"]) == ("exited", 0)


def test_an_ast_script_records_from_off_the_event_loop(
        leerie, tmp_path, monkeypatch):
    """`_ts_script_run` is synchronous: a coroutine reaches it off the loop
    (DESIGN §14 *Nothing waits on the event loop's thread*), its facts read
    on a loop of their own in that thread, the caller's declarations (the
    execution lock, the purpose) carried there."""
    run_dir = _recording(leerie, monkeypatch, tmp_path)
    tree = init_git_repo(tmp_path / "tree")

    async def go():
        async with leerie._exec_lock().shared():
            with leerie._command_purpose(reason="ratchet_watch"):
                return await leerie._off_loop(
                    leerie._ts_script_run,
                    _py("print('ast')"), tree=tree, grants=_open(leerie),
                    timeout=60, text=True)
    r = _run(go())

    assert r.stdout.strip() == "ast"
    (rec,) = _records(run_dir)
    assert rec["purpose"] == "ast_script"
    assert rec["rerun_reasons"] == ["ratchet_watch"]
    assert rec["tree"] == _git(tree, "rev-parse", "HEAD^{tree}")
    assert rec["dirty"] is False
    assert (rec["outcome"], rec["rc"]) == ("exited", 0)


def test_a_synchronous_spawn_records_the_declared_install(
        leerie, tmp_path, monkeypatch):
    """`_ts_script_run` reads its facts in the thread it runs in: the install a
    caller declared (`_command_install`) still reaches its record, as it
    does a streamed command's, and wins over the memo of its directory
    (#804)."""
    run_dir = _recording(leerie, monkeypatch, tmp_path)
    tree = init_git_repo(tmp_path / "tree")
    monkeypatch.setitem(leerie._KEPT_INSTALLS, os.path.realpath(tree),
                        ("memo-key", None, None))

    async def go():
        async with leerie._exec_lock().shared():
            with leerie._command_purpose("install"), \
                    leerie._command_install("declared-key", True):
                await leerie._off_loop(
                    leerie._ts_script_run,
                    _py("pass"), tree=tree, grants=_open(leerie),
                    timeout=60, text=True)
                await _streamed(leerie, _py("pass"), tree)
    _run(go())

    assert [(r["install_key"], r["install_reused"])
            for r in _records(run_dir)] == [("declared-key", True)] * 2


def test_the_entry_names_the_run_and_a_resume_appends(
        leerie, tmp_path, monkeypatch):
    """The run is named by the confinement check every entry runs (fresh,
    `resume`, `--phase`); a second entry for the same run appends."""
    monkeypatch.setattr(leerie, "_COMMANDS_RECORD_RUN", None)
    for name in ("_require_landlock", "_require_state_root_apart",
                 "_require_heldout_sandbox", "_require_worker_view"):
        monkeypatch.setattr(leerie, name, lambda *a, **k: None)
    run_dir = tmp_path / "runs" / "run-9"
    run_dir.mkdir(parents=True)
    tree = init_git_repo(tmp_path / "tree")

    async def one(tag: str):
        with leerie._command_purpose("measure"):
            await _streamed(leerie, _py("pass", tag), tree)

    _run(one("before"))  # no entry yet: nothing is recorded anywhere
    assert not (run_dir / "commands.ndjson").exists()
    for tag in ("fresh", "resumed"):
        leerie._require_confinement(run_dir, tmp_path, tree)
        _run(one(tag))

    assert [r["argv"][-1] for r in _records(run_dir)] == ["fresh", "resumed"]


# --- the rule over the source ------------------------------------------------

_SPAWNERS = {"_run_streaming", "_run_contained", "_run_confined_capture"}
# `_confined_argv` builds every confined spawn; besides the recording
# spawners only the worker spawn (`calls.ndjson`) and the entry's own probes.
_CONFINED_ARGV_CALLERS = {"_run_streaming", "_run_confined_capture",
                          "_ts_script_run", "_invoke",
                          "_require_worker_view", "_require_heldout_sandbox"}


def _calls_in_source() -> list[tuple[str, str, list[ast.AST]]]:
    """(enclosing function, callee, enclosing nodes) per call by name."""
    out: list = []

    def walk(node: ast.AST, fn: str | None, stack: list) -> None:
        for ch in ast.iter_child_nodes(node):
            f = fn
            if isinstance(ch, (ast.FunctionDef, ast.AsyncFunctionDef)):
                f = fn or ch.name
            if isinstance(ch, ast.Call) and isinstance(ch.func, ast.Name):
                out.append((f, ch.func.id, list(stack)))
            walk(ch, f, stack + [ch])
    walk(ast.parse(LEERIE_PY.read_text()), None, [])
    return out


def _declares_purpose(node: ast.AST) -> bool:
    if not isinstance(node, (ast.With, ast.AsyncWith)):
        return False
    for item in node.items:
        c = item.context_expr
        if (isinstance(c, ast.Call) and isinstance(c.func, ast.Name)
                and c.func.id == "_command_purpose"
                and (c.args or any(k.arg == "purpose" for k in c.keywords))):
            return True
    return False


def test_every_start_of_a_repository_command_declares_its_purpose():
    undeclared = sorted(
        f"{fn} -> {callee}" for fn, callee, stack in _calls_in_source()
        if callee in _SPAWNERS and fn not in _SPAWNERS
        and not any(_declares_purpose(n) for n in stack))
    assert undeclared == [], (
        "these start a repository command with no `_command_purpose(...)` "
        "around them, so their records say nothing of why they ran (DESIGN "
        f"§14 *Every repository command leaves one record*): {undeclared}")


def test_confined_spawns_go_through_a_recording_spawner():
    callers = {fn for fn, callee, _s in _calls_in_source()
               if callee == "_confined_argv"} - {"_confined_argv"}
    assert callers == _CONFINED_ARGV_CALLERS
