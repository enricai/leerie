"""Stage 3 of a run of several repositories (IMPLEMENTATION §0.5): each
repository's steps are measured against its own tools file, provision
record and install key."""
from __future__ import annotations

import asyncio
import contextlib
import io
import json
import os
import subprocess
import tarfile
import threading
import types
from pathlib import Path

import pytest

from tests.conftest import init_git_repo, run_git_cwd_first_stdout


@pytest.fixture
def two_repos(monkeypatch):
    monkeypatch.setenv("LEERIE_REPO_ALIASES", "alpha,beta")
    monkeypatch.delenv("LEERIE_REPO_ALIAS", raising=False)


def _state(tmp_path):
    return types.SimpleNamespace(data={}, run_dir=tmp_path,
                                 save=lambda: None)


def test_tools_file_is_one_per_repository(leerie, two_repos, tmp_path):
    a = leerie._tools_file_path(tmp_path, "alpha")
    b = leerie._tools_file_path(tmp_path, "beta")
    assert a != b and a.parent == b.parent == tmp_path
    assert "alpha" in a.name and "beta" in b.name
    assert sorted(leerie._mise_tools_paths(tmp_path)) == sorted(
        [str(a), str(b)])


def test_tools_file_at_one_repository_keeps_the_plain_name(
        leerie, monkeypatch, tmp_path):
    monkeypatch.setenv("LEERIE_REPO_ALIASES", "app")
    assert leerie._tools_file_path(tmp_path) == (
        tmp_path / leerie.MISE_TOOLS_NAME)


def test_provision_record_is_bound_to_the_repository(
        leerie, two_repos, tmp_path):
    st = _state(tmp_path)
    with leerie._bound_repo("alpha"):
        leerie._provision_record(st)["tools_file"] = "A"
    with leerie._bound_repo("beta"):
        assert leerie._provision_record(st) == {}
        leerie._provision_record(st)["tools_file"] = "B"
    assert st.data["repos"]["alpha"]["provision"]["tools_file"] == "A"
    assert st.data["repos"]["beta"]["provision"]["tools_file"] == "B"


def test_install_key_moves_with_the_provider_sha(leerie, tmp_path):
    init_git_repo(tmp_path)
    tip = run_git_cwd_first_stdout(tmp_path, "rev-parse", "HEAD")
    recipe = [{"kind": "install", "command": "true"}]

    def key(p):
        return leerie._install_key(tmp_path, tip, recipe, ([], []), p)

    assert key({"beta": "1" * 40}) == key({"beta": "1" * 40})
    assert key({"beta": "1" * 40}) != key({"beta": "2" * 40})
    assert key({"beta": "1" * 40}) != key(None)


def _link(eco, package, provider="alpha"):
    return {"consumer_dir": ".", "ecosystem": eco, "package": package,
            "provider_repo": provider, "provider_subdir": "."}


@pytest.fixture
def linked_tree(leerie, two_repos, tmp_path, monkeypatch):
    """Consumer `beta`'s staging tree, with its provider `alpha`'s view at
    its peer-link path; every confined command stubbed, its argv recorded."""
    run = tmp_path / "run"
    tree = leerie._staging_path(run, "beta")
    tree.mkdir(parents=True)
    run_git_cwd_first_stdout(tree, "init", "-q")
    view = leerie._link_provider_view_path(run, "alpha", "1" * 40)
    view.mkdir(parents=True)
    st = types.SimpleNamespace(data={}, run_dir=run, run_id="r1",
                               save=lambda: None)

    async def fake_view(_st, prov, held, _tip):
        if prov != "alpha":
            return None
        held.add(str(view))
        return view

    ran, rc = [], {"rc": 0}

    async def fake_stream(argv, **kw):
        ran.append(argv)
        return rc["rc"], ""

    monkeypatch.setattr(leerie, "_link_provider_view", fake_view)
    monkeypatch.setattr(leerie, "_measurement_grants",
                        lambda *a, **k: object())
    monkeypatch.setattr(leerie, "_run_streaming", fake_stream)
    monkeypatch.setattr(leerie, "_LINK_ENV", {})
    monkeypatch.setattr(leerie, "_LINK_VIEW_REFS", {})
    return types.SimpleNamespace(st=st, tree=tree, view=view, ran=ran, rc=rc,
                                 run=run)


def _apply(leerie, lt, links, tips=None, copied=None):
    lt.st.data["repos"] = {"beta": {"provision": {"links": links}}}
    if tips is None:
        tips = {l["provider_repo"]: "1" * 40 for l in links}
    # Bound, as every measurement of a repository is (its measurement
    # directory is found in that repository's trees).
    with leerie._bound_repo("beta"):
        asyncio.run(leerie._apply_links(lt.st, "beta", lt.tree, tips=tips,
                                        log_path=lt.run / "log",
                                        verbosity="quiet", copied=copied))


def _provider_copy(leerie, lt):
    """Where provider `alpha`'s private copy lies for consumer `beta`'s
    tree: in the tree's measurement directory."""
    with leerie._bound_repo("beta"):
        return (leerie._measure_dir(lt.st, lt.tree)
                / leerie.LINK_COPIES_NAME / "alpha")


def test_a_failed_link_command_is_an_unverified_coupling(leerie, linked_tree):
    linked_tree.rc["rc"] = 1
    _apply(leerie, linked_tree, [_link("npm", "@a/b")])
    assert [a[-1] for a in linked_tree.ran] == [
        str(_provider_copy(leerie, linked_tree))]
    assert linked_tree.st.data["unverified_links"] == {
        "beta": {"-": {os.path.realpath(linked_tree.tree): ["alpha"]}}}
    assert "unverified_couplings" not in linked_tree.st.data
    env = {}
    leerie._tree_store_env(env, linked_tree.tree)
    assert "GOWORK" not in env


def test_a_go_link_reaches_every_command_in_the_tree(leerie, linked_tree):
    _apply(leerie, linked_tree, [_link("go", "example.com/a")])
    assert "unverified_links" not in linked_tree.st.data
    env = {}
    leerie._tree_store_env(env, linked_tree.tree / "sub")
    work = env["GOWORK"]
    body = open(work).read()
    assert f"\t{linked_tree.tree}\n" in body
    assert f"\t{linked_tree.view}\n" in body
    # The go.work lies outside the tree, in the tree's own stores.
    assert not work.startswith(str(linked_tree.tree) + "/")


def test_a_provider_with_no_view_is_unverified(leerie, linked_tree):
    _apply(leerie, linked_tree, [_link("pip", "pkg", provider="gamma")])
    assert linked_tree.ran == []
    assert linked_tree.st.data["unverified_links"] == {
        "beta": {"-": {os.path.realpath(linked_tree.tree): ["gamma"]}}}


def _git_tree(path):
    init_git_repo(path)
    return run_git_cwd_first_stdout(path, "rev-parse", "HEAD")


@pytest.mark.parametrize("bound", [None, "alpha"])
def test_a_trees_recipe_is_its_own_repositorys(leerie, two_repos, tmp_path,
                                              bound):
    # Two repositories, two recipes: what a tree in `beta` reads is beta's,
    # whichever repository is bound.
    st = _state(tmp_path)
    st.data["repos"] = {
        "alpha": {"provision": {"recipe": [
            {"kind": "install", "command": ["toola", "install"]}]}},
        "beta": {"provision": {"recipe": [
            {"kind": "install", "command": ["toolb", "sync"]}]}}}
    tree = leerie._staging_path(tmp_path, "beta")
    tree.mkdir(parents=True)
    with (leerie._bound_repo(bound) if bound else contextlib.nullcontext()):
        assert leerie._tree_recipe(st, tree) == [
            {"kind": "install", "command": ["toolb", "sync"]}]
        assert leerie._binary_install_source("toolb", str(tree), st) == (
            "the provision recipe")
        assert leerie._binary_install_source("toola", str(tree), st) == ""


@pytest.mark.parametrize("bound", [None, "alpha"])
def test_a_tree_sees_the_keyed_store_of_its_inputs_and_provider_tips(
        leerie, two_repos, tmp_path, monkeypatch, bound):
    # A subtask tree of consumer `beta` leerie did not install for: it is
    # keyed with alpha's run branch tip NOW, not the tip a recorded install
    # was made at (its run directory is named by its run id).
    run = tmp_path / "run"
    tree = leerie._run_worktrees(run, "beta") / "sub"
    head = _git_tree(tree)
    now_tip, _move = _provider_run_branch(leerie, run, "run")
    recipe = [{"kind": "install", "command": ["true"]}]
    reads = (frozenset(), frozenset())
    recorded = {"alpha": "1" * 40}
    key = leerie._install_key(tree, head, recipe, reads, {"alpha": now_tip})
    old = leerie._install_key(tree, head, recipe, reads, recorded)
    assert len({key, old, leerie._install_key(tree, head, recipe, reads,
                                              {})}) == 3
    var = sorted(leerie._KEYED_STORE_VARS)[0]
    store = leerie._keyed_store(run, key, var, "beta")
    store.mkdir(parents=True)
    leerie._keyed_store(run, old, var, "beta").mkdir(parents=True)
    monkeypatch.setattr(leerie, "_KEYED_INPUTS",
                        {old: (recipe, reads, recorded)})
    with (leerie._bound_repo(bound) if bound else contextlib.nullcontext()):
        assert leerie._visible_keyed_stores(tree) == {var: store}
    assert store.is_relative_to(leerie._run_worktrees(run, "beta"))


def test_a_prior_runs_residual_reads_every_repository(leerie, two_repos,
                                                       tmp_path):
    runs = tmp_path / "runs"
    prior, me = runs / "prior", runs / "me"
    prior.mkdir(parents=True)
    me.mkdir()
    (prior / "orchestrator.exit_code").write_text("0")
    red = {"final": {"unmet": [{"id": "lint", "why": "red"}]}}
    (prior / "state.json").write_text(json.dumps({
        "task": "t",
        "delivery_gate": {"unmet_final": [{"item_index": 2, "item": "x"}]},
        "repos": {
            "alpha": {"ci_parity": red},
            "beta": {"ci_parity": red, "delivery_redrive": {
                "unrouted_items": [{"item_index": 2, "item": "x",
                                    "reason": "no_code_target"}]}}}}))
    st = types.SimpleNamespace(data={"task": "t"}, run_dir=me,
                               save=lambda: None)

    got = leerie._prior_delivery_residual(st)

    assert [u["id"] for u in got["ci_unmet"]] == ["alpha: lint", "beta: lint"]
    assert got["unrouted_items"] == [{"item": "x",
                                      "reason": "no_code_target"}]


def _discovery(leerie, tmp_path, provider_manifest, consumer_lock=None):
    """Provider `alpha` publishes `@a/core` (its `package.json`, made by
    `provider_manifest`); consumer `beta`'s `web/` depends on it, beside
    the lockfile `consumer_lock` makes, if any."""
    alpha, beta = tmp_path / "alpha", tmp_path / "beta"
    alpha.mkdir(parents=True)
    (beta / "web").mkdir(parents=True)
    provider_manifest(alpha / "package.json")
    if consumer_lock:
        consumer_lock(beta / "web")
    (beta / "web" / "package.json").write_text(
        json.dumps({"dependencies": {"@a/core": "1"}}))
    st = _state(tmp_path)
    st.data["repos"] = {"alpha": {"root": str(alpha)},
                        "beta": {"root": str(beta)}}
    with leerie._bound_repo("beta"):
        return asyncio.run(leerie._discover_links(st, beta, None))


def test_links_are_found_from_the_manifest_table(leerie, two_repos,
                                                 tmp_path):
    links = _discovery(leerie, tmp_path, lambda p: p.write_text(
        json.dumps({"name": "@a/core"})))
    assert links == [{"consumer_dir": "web", "ecosystem": "npm",
                      "package": "@a/core", "provider_repo": "alpha",
                      "provider_subdir": "."}]


def test_a_manifest_reached_through_a_link_is_not_read(leerie, two_repos,
                                                       tmp_path):
    # The provider's manifest links to a file outside its repository:
    # leerie never reads through it, so it publishes nothing.
    outside = tmp_path / "outside.json"
    outside.write_text(json.dumps({"name": "@a/core"}))
    assert _discovery(leerie, tmp_path,
                      lambda p: p.symlink_to(outside)) == []


@pytest.mark.parametrize("install_rc", [None, 1])
def test_a_build_reads_the_links_whatever_the_install_path(
        leerie, linked_tree, monkeypatch, install_rc):
    # A consumer view whose install was kept, not run (None), or whose
    # install failed (1), in a process with no link environment recorded
    # (a restart): its recipe's build runs with the Go link's GOWORK.
    lt = linked_tree
    lt.st.data["repos"] = {"beta": {"provision": {
        "links": [_link("go", "example.com/a")],
        "recipe": [{"kind": "install", "command": ["inst"]},
                   {"kind": "build", "command": ["bld"]}]}}}
    key = os.path.realpath(lt.tree)
    for memo in ("_DEPS_INSTALLED", "_DEPS_REUSED", "_DEPS_KEPT",
                 "_INSTALL_REUSED", "_INSTALL_OUTPUTS", "_DEPS_FAILED",
                 "_DEPS_FAIL_REASON"):
        monkeypatch.setattr(leerie, memo, type(getattr(leerie, memo))())
    if install_rc is None:
        leerie._DEPS_REUSED.add(key)
    seen = {}

    async def stream(argv, **kw):
        lt.ran.append(argv)
        if argv[-1] == "bld":
            env = {}
            leerie._tree_store_env(env, kw["cwd"])
            seen["build"] = env.get("GOWORK")
        return (install_rc or 0) if argv[-1] == "inst" else 0, ""

    monkeypatch.setattr(leerie, "_run_streaming", stream)
    monkeypatch.setattr(leerie, "_blt_shell_argv", lambda c, _f: list(c))
    asyncio.run(leerie._ensure_worktree_deps(
        str(lt.tree), lt.st, {}, log_path=lt.run / "log",
        verbosity="quiet"))

    assert [a[-1] for a in lt.ran] == (
        ["bld"] if install_rc is None else ["inst", "bld"])
    work = seen["build"]
    assert work and f"\t{lt.view}\n" in open(work).read()


def test_a_lockfile_is_found_whatever_its_size_never_through_a_link(
        leerie, two_repos, tmp_path):
    # The manager is the lockfile's beside the manifest: one over the read
    # limit still names it (presence is never a read); one reached through
    # a link names nothing.
    def publish(p):
        p.write_text(json.dumps({"name": "@a/core"}))

    def big(d):
        (d / "pnpm-lock.yaml").write_bytes(
            b"#" * (leerie.READ_LIMIT_CONFIG + 1))

    links = _discovery(leerie, tmp_path / "big", publish, big)
    assert [l["ecosystem"] for l in links] == ["pnpm"]

    def linked(d):
        outside = tmp_path / "yarn.lock"
        outside.write_text("")
        (d / "yarn.lock").symlink_to(outside)

    links = _discovery(leerie, tmp_path / "link", publish, linked)
    assert [l["ecosystem"] for l in links] == ["npm"]


def _tgz(path, version):
    """An `npm pack` tarball of `lib` at `version`."""
    body = json.dumps({"name": "lib", "version": version}).encode()
    with tarfile.open(path, "w:gz") as t:
        info = tarfile.TarInfo("package/package.json")
        info.size = len(body)
        t.addfile(info, io.BytesIO(body))


def test_a_repacked_provider_is_the_one_extracted(leerie, linked_tree,
                                                  monkeypatch):
    # The tree's pack directory holds the tarball of the provider's earlier
    # version; the link packs the new one and extracts exactly it.
    lt = linked_tree
    packdir = (leerie._tree_stores_dir(lt.tree)[1]
               / leerie.LINK_SCRATCH_NAME / "lib")
    packdir.mkdir(parents=True)
    _tgz(packdir / "lib-1.0.0.tgz", "1.0.0")

    async def stream(argv, **kw):
        lt.ran.append(argv)
        if argv[:2] == ["npm", "pack"]:
            _tgz(packdir / "lib-2.0.0.tgz", "2.0.0")
            return 0, ""
        # The rendered extract, run as it is.
        return subprocess.run(argv, cwd=kw["cwd"]).returncode, ""

    monkeypatch.setattr(leerie, "_run_streaming", stream)
    _apply(leerie, lt, [_link("pnpm", "lib")])

    assert "unverified_links" not in lt.st.data
    assert sorted(p.name for p in packdir.iterdir()) == ["lib-2.0.0.tgz"]
    got = json.loads((lt.tree / "node_modules" / "lib" / "package.json")
                     .read_text())
    assert got["version"] == "2.0.0"


# --- review round 2 (lane R2A): provider moves, views, copies -------------

def _provider_run_branch(leerie, run, run_id):
    """Provider `alpha`'s run repository with its run branch at a first
    commit: (that tip, a function moving the branch to a new commit and
    returning its SHA)."""
    repo = leerie._run_repo_path(run, "alpha")
    init_git_repo(repo)
    branch = leerie._compute_run_branch(run_id)
    run_git_cwd_first_stdout(repo, "branch", branch)

    def move():
        run_git_cwd_first_stdout(repo, "commit", "--allow-empty", "-q",
                                 "-m", "moved")
        run_git_cwd_first_stdout(repo, "branch", "-f", branch, "HEAD")
        return run_git_cwd_first_stdout(repo, "rev-parse", "HEAD")

    return run_git_cwd_first_stdout(repo, "rev-parse", branch), move


def _fresh_install_memos(leerie, monkeypatch):
    for memo in ("_DEPS_INSTALLED", "_DEPS_REUSED", "_DEPS_KEPT",
                 "_INSTALL_REUSED", "_INSTALL_OUTPUTS", "_DEPS_FAILED",
                 "_DEPS_FAIL_REASON", "_DEPS_PROVIDER_TIPS"):
        monkeypatch.setattr(leerie, memo, type(getattr(leerie, memo))())
    monkeypatch.setattr(leerie, "_blt_shell_argv", lambda c, _f: list(c))


def _deps(leerie, lt):
    return asyncio.run(leerie._ensure_worktree_deps(
        str(lt.tree), lt.st, {}, log_path=lt.run / "log", verbosity="quiet"))


def test_a_moved_provider_installs_and_links_the_consumer_again(
        leerie, linked_tree, monkeypatch):
    # Consumer beta's staging, measured as it is: installed once, a memo hit
    # while alpha's run branch stands, installed and linked again once it
    # moves.
    lt = linked_tree
    first, move = _provider_run_branch(leerie, lt.run, lt.st.run_id)
    lt.st.data["repos"] = {"beta": {"provision": {
        "links": [_link("go", "example.com/a")],
        "recipe": [{"kind": "install", "command": ["inst"]}]}}}
    _fresh_install_memos(leerie, monkeypatch)
    applied = []
    real = leerie._apply_links

    async def counting(*a, **k):
        applied.append(a[2])
        return await real(*a, **k)

    monkeypatch.setattr(leerie, "_apply_links", counting)
    assert _deps(leerie, lt) is True and _deps(leerie, lt) is True
    assert [a[-1] for a in lt.ran] == ["inst"] and len(applied) == 1
    key = os.path.realpath(lt.tree)
    assert leerie._DEPS_PROVIDER_TIPS[key] == {"alpha": first}

    second = move()
    assert _deps(leerie, lt) is True
    assert [a[-1] for a in lt.ran] == ["inst", "inst"] and len(applied) == 2
    assert leerie._DEPS_PROVIDER_TIPS[key] == {"alpha": second}


def test_a_view_whose_provider_moved_is_not_kept(leerie, two_repos, tmp_path,
                                                 monkeypatch):
    # A committed view is a tree of the measurement pool (DESIGN §8 *A view
    # is held only by the measurement that asks for it*), put at its tip by
    # the kept-tree move. The consumer's own tip stands; alpha's moves: the
    # install key, which holds the provider tips, is no longer the one its
    # install was made from, so the tree is made again rather than moved.
    # The provider tips are read off the event loop.
    run = tmp_path / "run"
    wt = leerie._run_worktrees(run, "beta") / "r1-measure-1"
    wt.mkdir(parents=True)
    st = types.SimpleNamespace(data={}, run_dir=run, run_id="r1",
                               save=lambda: None)
    tip = "a" * 40
    tips = {"now": {"alpha": "1" * 40}}
    on_loop = []

    def fake_tips(_st, _tree):
        on_loop.append(threading.current_thread() is threading.main_thread())
        return dict(tips["now"])

    def install_keys(_repo, _tip, _recipe, _reads, provider_tips):
        return (f"key-{provider_tips['alpha']}", "listing")

    added = []

    async def add(_st, path, sha, repo=None):
        added.append(sha)
        path.mkdir(parents=True, exist_ok=True)
        return types.SimpleNamespace(returncode=0, stderr="")

    moved = []
    monkeypatch.setattr(leerie, "_tips_for_tree", fake_tips)
    monkeypatch.setattr(leerie, "_install_keys", install_keys)
    monkeypatch.setattr(leerie, "_move_view",
                        lambda *_a: moved.append(_a[2]) or True)
    monkeypatch.setattr(leerie, "_kept_teardown", lambda *_a: None)
    monkeypatch.setattr(leerie, "_persist_kept_install", lambda *_a: None)
    monkeypatch.setattr(leerie, "_worktree_add_detached_async", add)
    _fresh_install_memos(leerie, monkeypatch)
    key = os.path.realpath(wt)
    monkeypatch.setitem(leerie._KEPT_INSTALLS, key,
                        (f"key-{'1' * 40}", ((), b"", ""),
                         (frozenset(), frozenset()), "listing"))

    with leerie._bound_repo("beta"):
        assert asyncio.run(leerie._reuse_or_rebuild_kept_tree(
            st, run / "reg", wt, tip)) is None
        assert (moved, added) == ([tip], [])
        tips["now"] = {"alpha": "2" * 40}
        got = asyncio.run(leerie._reuse_or_rebuild_kept_tree(
            st, run / "reg", wt, tip))
    assert got is not None and got.returncode == 0
    assert (moved, added) == ([tip], [tip])
    assert leerie._KEPT_REBUILT[key] == "inputs_changed"
    assert on_loop and not any(on_loop)
    leerie._KEPT_TREES.pop(key, None)
    leerie._KEPT_REBUILT.pop(key, None)


def test_one_link_view_is_made_once_for_concurrent_consumers(
        leerie, two_repos, tmp_path, monkeypatch):
    run = tmp_path / "run"
    st = types.SimpleNamespace(data={}, run_dir=run, run_id="r1",
                               save=lambda: None)
    tip = "1" * 40
    view = leerie._link_provider_view_path(run, "alpha", tip)
    inflight = {"now": 0, "most": 0}
    adds = []

    async def ref_sha(_repo, _ref):
        return tip

    async def head(path):
        return tip if (Path(path) / "made").is_file() else None

    async def add(_st, path, sha, repo):
        inflight["now"] += 1
        inflight["most"] = max(inflight["most"], inflight["now"])
        await asyncio.sleep(0.01)
        path.mkdir(parents=True, exist_ok=True)
        (path / "made").write_text("")
        adds.append(path)
        inflight["now"] -= 1
        return types.SimpleNamespace(returncode=0)

    monkeypatch.setattr(leerie, "_ref_sha", ref_sha)
    monkeypatch.setattr(leerie, "_branch_head_sha", head)
    monkeypatch.setattr(leerie, "_worktree_add_detached_async", add)
    monkeypatch.setattr(leerie, "_remove_peer_view", lambda *a: None)

    async def both():
        return await asyncio.gather(
            leerie._link_provider_view(st, "alpha", set(), tip),
            leerie._link_provider_view(st, "alpha", set(), tip))

    assert asyncio.run(both()) == [view, view]
    assert adds == [view] and inflight["most"] == 1


@pytest.mark.parametrize("recipe", [
    [{"kind": "install", "command": ["inst"]}],   # after the install entry
    [{"kind": "build", "command": ["bld"]}],      # before the first build
    [],                                           # at the end
])
def test_a_link_step_that_raises_is_an_unverified_coupling(
        leerie, linked_tree, monkeypatch, recipe):
    lt = linked_tree
    lt.st.data["repos"] = {"beta": {"provision": {
        "links": [_link("go", "example.com/a")], "recipe": recipe}}}
    _fresh_install_memos(leerie, monkeypatch)

    async def boom(*_a, **_k):
        raise RuntimeError("the link step broke")

    monkeypatch.setattr(leerie, "_link_provider_view", boom)
    assert _deps(leerie, lt) is True
    assert lt.st.data["unverified_links"] == {
        "beta": {"-": {os.path.realpath(lt.tree): ["alpha"]}}}


def _cargo_metadata(monkeypatch, leerie, crate, provider_dir, cwds=None):
    """`cargo metadata` stubbed: `crate` resolved to the path package under
    `provider_dir`; each run's directory appended to `cwds`."""
    async def meta(argv, **kw):
        if cwds is not None:
            cwds.append(kw["cwd"])
        out = json.dumps({"packages": [{
            "name": crate, "source": None,
            "manifest_path": str(Path(provider_dir) / "Cargo.toml")}]})
        return subprocess.CompletedProcess(argv, 0, stdout=out, stderr="")

    monkeypatch.setattr(leerie, "_run_confined_capture", meta)
    monkeypatch.setattr(leerie, "_blt_shell_argv", lambda c, _f: list(c))


def test_the_cargo_config_names_only_the_current_links(leerie, linked_tree,
                                                       monkeypatch):
    lt = linked_tree
    _cargo_metadata(monkeypatch, leerie, "core", lt.view)
    _apply(leerie, lt, [_link("cargo", "core")])
    cfg = leerie._tree_home_layer(lt.tree) / ".cargo" / "config.toml"
    assert str(lt.view) in cfg.read_text()
    assert "unverified_links" not in lt.st.data

    # The provider's view cannot be had now: no patch, and the config no
    # longer names the view (`_drop_unheld_link_views` may remove it).
    async def no_view(_st, _prov, _held, _tip):
        return None

    monkeypatch.setattr(leerie, "_link_provider_view", no_view)
    _apply(leerie, lt, [_link("cargo", "core")])
    assert cfg.read_text() == ""
    assert lt.st.data["unverified_links"] == {
        "beta": {"-": {os.path.realpath(lt.tree): ["alpha"]}}}


def test_each_cargo_patch_is_verified_in_its_own_consumer_dir(
        leerie, linked_tree, monkeypatch):
    lt = linked_tree
    for d in ("a", "b"):
        (lt.tree / d).mkdir()
    cwds = []
    _cargo_metadata(monkeypatch, leerie, "core", lt.view, cwds)
    _apply(leerie, lt, [{**_link("cargo", "core"), "consumer_dir": "a"},
                        {**_link("cargo", "core"), "consumer_dir": "b"}])
    assert cwds == [str(lt.tree / "a"), str(lt.tree / "b")]


# A measurement-pool tree (`measure-<n>`) is kept across uses, its install
# (and the link views it reads) with it; it is removed only when a take moves
# it to a key its install no longer serves, by `_kept_teardown`
# (`_reuse_or_rebuild_kept_tree`). That removal, like every other, lets the
# tree's link views go.
@pytest.mark.parametrize("remove", [
    "_forget_installs", "_kept_teardown", "_remove_acceptance_checkout"])
def test_a_removed_tree_lets_its_link_views_go(leerie, two_repos, tmp_path,
                                               monkeypatch, remove):
    run = tmp_path / "run"
    st = types.SimpleNamespace(data={}, run_dir=run, run_id="r1",
                               save=lambda: None)
    gone = leerie._link_provider_view_path(run, "alpha", "1" * 40)
    kept = leerie._link_provider_view_path(run, "alpha", "2" * 40)
    for v in (gone, kept):
        v.mkdir(parents=True)
    trees = leerie._run_worktrees(run, "beta")
    removed, other = trees / "measure-1", trees / "staging"
    for t in (removed, other):
        t.mkdir(parents=True)
    monkeypatch.setattr(leerie, "_LINK_VIEW_REFS", {
        os.path.realpath(removed): {str(gone)},
        os.path.realpath(other): {str(kept)}})
    monkeypatch.setattr(leerie, "_LINK_ENV", {
        os.path.realpath(removed): {"GOWORK": "x"}})
    monkeypatch.setattr(leerie, "_drop_kept_install_record", lambda _t: None)
    with leerie._bound_repo("beta"):
        fn = getattr(leerie, remove)
        if remove == "_forget_installs":
            fn(removed)
        elif remove == "_kept_teardown":
            fn(tmp_path / "run-repo.git", removed)
        else:
            fn(st, removed)
        asyncio.run(leerie._drop_unheld_link_views(st))
    assert not gone.exists() and kept.is_dir()
    assert leerie._LINK_ENV == {}


def test_a_link_command_installs_from_a_private_copy_of_the_view(
        leerie, linked_tree):
    lt = linked_tree
    (lt.view / "pyproject.toml").write_text("[project]\nname = 'core'\n")
    (lt.view / ".git").write_text("gitdir: elsewhere\n")
    _apply(leerie, lt, [_link("pip", "core")])
    src = Path(lt.ran[0][-1])
    assert lt.ran[0][:3] == ["pip", "install", "--no-deps"]
    assert src == _provider_copy(leerie, lt)
    assert (src / "pyproject.toml").read_text() == (
        "[project]\nname = 'core'\n")
    assert not (src / ".git").exists()
    assert "unverified_links" not in lt.st.data


def test_no_coroutine_reads_provider_tips_on_the_event_loop():
    # `_provider_tips` runs git: a coroutine hands it to a thread (the
    # function as an argument of `asyncio.to_thread`), never calls it.
    import ast
    src = (Path(__file__).resolve().parent.parent / "orchestrator"
           / "leerie.py").read_text()
    names = {"_tips_for_tree", "_provider_tips", "_run_branch_tips"}
    called, handed = [], []
    for fn in ast.walk(ast.parse(src)):
        if not isinstance(fn, ast.AsyncFunctionDef):
            continue
        for c in ast.walk(fn):
            if isinstance(c, ast.Call) and isinstance(c.func, ast.Name) \
                    and c.func.id in names:
                called.append(fn.name)
            if isinstance(c, ast.Call) and any(
                    isinstance(a, ast.Name) and a.id in names
                    for a in c.args):
                handed.append(fn.name)
    assert called == []
    # A committed view reads none itself: it is put at its tip by the
    # kept-tree move (`_reuse_or_rebuild_kept_tree`; #1127).
    assert {"_ensure_worktree_deps",
            "_reuse_or_rebuild_kept_tree"} <= set(handed)


# --- review round 3 (lane R3): link records per tree, tips, grants --------

def test_a_provider_with_no_run_branch_yet_reads_as_not_cut(
        leerie, two_repos, tmp_path):
    # "" (no run branch yet: no unmerged change) is told apart from `-` (a
    # run repository git cannot read).
    run = tmp_path / "run"
    repo = init_git_repo(leerie._run_repo_path(run, "alpha"))
    assert leerie._run_branch_tips(run, "r1", ["alpha", "gamma"]) == {
        "alpha": "", "gamma": "-"}
    run_git_cwd_first_stdout(repo, "branch", leerie._compute_run_branch("r1"))
    head = run_git_cwd_first_stdout(repo, "rev-parse", "HEAD")
    assert leerie._run_branch_tips(run, "r1", ["alpha"]) == {"alpha": head}


def test_a_provider_is_linked_once_its_run_branch_is_cut_never_before(
        leerie, linked_tree, monkeypatch):
    # An install before `phase_execute` cuts alpha's run branch: no link,
    # nothing recorded. Once it is cut, the consumer is installed and linked
    # again, at the tip its install recorded.
    lt = linked_tree
    repo = init_git_repo(leerie._run_repo_path(lt.run, "alpha"))
    lt.st.data["repos"] = {"beta": {"provision": {
        "links": [_link("go", "example.com/a")],
        "recipe": [{"kind": "install", "command": ["inst"]}]}}}
    _fresh_install_memos(leerie, monkeypatch)
    asked = []

    async def view_at(_st, prov, held, tip):
        asked.append(tip)
        if not tip or tip == "-":
            return None
        held.add(str(lt.view))
        return lt.view

    monkeypatch.setattr(leerie, "_link_provider_view", view_at)

    def gowork():
        env = {}
        leerie._tree_store_env(env, lt.tree)
        return env.get("GOWORK")

    assert _deps(leerie, lt) is True
    assert asked == [] and gowork() is None
    assert "unverified_links" not in lt.st.data

    run_git_cwd_first_stdout(repo, "branch",
                             leerie._compute_run_branch(lt.st.run_id))
    tip = run_git_cwd_first_stdout(repo, "rev-parse", "HEAD")
    assert _deps(leerie, lt) is True
    assert [a[-1] for a in lt.ran] == ["inst", "inst"]
    key = os.path.realpath(lt.tree)
    assert asked == [tip] == [leerie._DEPS_PROVIDER_TIPS[key]["alpha"]]
    assert gowork() and "unverified_links" not in lt.st.data


def test_a_trees_link_record_is_replaced_by_its_next_application(
        leerie, linked_tree):
    lt = linked_tree
    lt.rc["rc"] = 1
    _apply(leerie, lt, [_link("npm", "@a/b")])
    assert lt.st.data["unverified_links"] == {
        "beta": {"-": {os.path.realpath(lt.tree): ["alpha"]}}}
    lt.rc["rc"] = 0
    _apply(leerie, lt, [_link("npm", "@a/b")])
    assert "unverified_links" not in lt.st.data


def test_a_tree_with_no_stores_records_its_links_unapplied(
        leerie, two_repos, tmp_path):
    # Outside every run tree: measured unlinked, and recorded so.
    st = types.SimpleNamespace(data={"repos": {"beta": {"provision": {
        "links": [_link("go", "example.com/a")]}}}},
        run_dir=tmp_path / "run", run_id="r1", save=lambda: None)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    asyncio.run(leerie._apply_links(st, "beta", elsewhere,
                                    tips={"alpha": "1" * 40},
                                    log_path=tmp_path / "log",
                                    verbosity="quiet"))
    assert st.data["unverified_links"] == {
        "beta": {"-": {os.path.realpath(elsewhere): ["alpha"]}}}


# The record of consumer `beta`'s links: two physical trees at the tree that
# ships, one at another tree, one whose committed tree could not be read.
_UNLINKED = {"beta": {
    "T-ship": {"/t/view": ["alpha"], "/t/held-out": ["delta"]},
    "T-other": {"/t/ci": ["gamma"]},
    "-": {"/t/unread": ["eps"]}}}


@pytest.mark.parametrize("branch,ships,reported", [
    # Every physical tree at the tree that ships, and one whose committed
    # tree could not be read (whether it ships is unknown).
    ("cut", "T-ship", ["alpha", "delta", "eps"]),
    ("cut", "T-other", ["eps", "gamma"]),
    ("cut", "", ["alpha", "delta", "eps", "gamma"]),   # tree cannot be read
    ("unread", "", ["alpha", "delta", "eps", "gamma"]),
    ("none", "", []),                                  # nothing ships for it
])
def test_the_outcome_names_the_links_unapplied_in_the_tree_that_ships(
        leerie, monkeypatch, tmp_path, branch, ships, reported):
    monkeypatch.setenv("LEERIE_REPO_ALIASES", "alpha,beta,gamma,delta,eps")
    monkeypatch.delenv("LEERIE_REPO_ALIAS", raising=False)
    run = tmp_path / "run"
    run.mkdir()
    if branch != "unread":
        repo = init_git_repo(leerie._run_repo_path(run, "beta"))
        if branch == "cut":
            run_git_cwd_first_stdout(repo, "branch",
                                     leerie._compute_run_branch("r1"))
    st = types.SimpleNamespace(data={
        "unverified_couplings": [["gamma", "alpha"]],
        "unverified_links": json.loads(json.dumps(_UNLINKED))},
        run_dir=run, run_id="r1", save=lambda: None)
    monkeypatch.setattr(leerie, "_shipping_trees", lambda _st: {
        "alpha": "A", "gamma": "G", **({"beta": ships} if ships else {})})
    leerie._decide_outcome(st, any_commits=True)
    lines = [r for r in st.data["outcome_reasons"]
             if r.startswith("cross-repo package coupling")]
    assert lines == [leerie._coupling_line(p) for p in
                     [["gamma", "alpha"], *[[q, "beta"] for q in reported]]]


def test_trees_at_one_committed_tree_keep_their_own_link_records(
        leerie, linked_tree, monkeypatch):
    # The committed view and a held-out evaluation tree stand at the same
    # committed tree: the one linked does not erase the other's failure.
    lt = linked_tree
    other = leerie._run_worktrees(lt.run, "beta") / "held-out"
    other.mkdir(parents=True)
    run_git_cwd_first_stdout(other, "init", "-q")

    async def same(_tree):
        return "T-same"

    monkeypatch.setattr(leerie, "_committed_tree_sha", same)
    lt.rc["rc"] = 1
    _apply(leerie, lt, [_link("npm", "@a/b")])
    lt.rc["rc"] = 0
    tree, lt.tree = lt.tree, other
    _apply(leerie, lt, [_link("npm", "@a/b")])
    assert lt.st.data["unverified_links"] == {
        "beta": {"T-same": {os.path.realpath(tree): ["alpha"]}}}
    # Its own next application that links replaces its entry, and the
    # emptied keys go.
    lt.tree = tree
    _apply(leerie, lt, [_link("npm", "@a/b")])
    assert "unverified_links" not in lt.st.data


def test_a_link_step_that_raises_leaves_the_tree_holding_what_it_got(
        leerie, linked_tree, monkeypatch):
    lt = linked_tree
    root = os.path.realpath(lt.tree)
    leerie._LINK_VIEW_REFS[root] = {"/old/view"}

    def boom(*_a, **_k):
        raise RuntimeError("render broke")

    monkeypatch.setattr(leerie, "_link_step", lambda: types.SimpleNamespace(
        INSTALLED_FROM_COPY=frozenset(), render_links=boom))
    with pytest.raises(RuntimeError):
        _apply(leerie, lt, [_link("go", "example.com/a")])
    assert leerie._LINK_VIEW_REFS[root] == {str(lt.view)}


def test_a_tree_with_no_stores_holds_no_link_view(leerie, two_repos,
                                                  tmp_path, monkeypatch):
    st = types.SimpleNamespace(data={"repos": {"beta": {"provision": {
        "links": [_link("go", "example.com/a")]}}}},
        run_dir=tmp_path / "run", run_id="r1", save=lambda: None)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.setattr(leerie, "_LINK_VIEW_REFS", {
        os.path.realpath(elsewhere): {"/old/view"}})
    asyncio.run(leerie._apply_links(st, "beta", elsewhere,
                                    tips={"alpha": "1" * 40},
                                    log_path=tmp_path / "log",
                                    verbosity="quiet"))
    assert leerie._LINK_VIEW_REFS == {}


def test_the_link_view_is_of_the_tip_the_install_recorded(
        leerie, two_repos, tmp_path, monkeypatch):
    run = tmp_path / "run"
    st = types.SimpleNamespace(data={}, run_dir=run, run_id="r1",
                               save=lambda: None)
    recorded, moved = "1" * 40, "2" * 40

    async def ref_sha(_repo, _ref):
        return moved

    async def head(_path):
        return None

    async def add(_st, path, sha, repo):
        path.mkdir(parents=True, exist_ok=True)
        return types.SimpleNamespace(returncode=0)

    monkeypatch.setattr(leerie, "_ref_sha", ref_sha)
    monkeypatch.setattr(leerie, "_branch_head_sha", head)
    monkeypatch.setattr(leerie, "_worktree_add_detached_async", add)
    monkeypatch.setattr(leerie, "_remove_peer_view", lambda *a: None)
    got = asyncio.run(leerie._link_provider_view(st, "alpha", set(),
                                                 recorded))
    assert got == leerie._link_provider_view_path(run, "alpha", recorded)


@pytest.mark.parametrize("other_holds", [True, False])
def test_an_unread_view_head_never_removes_a_view_another_tree_holds(
        leerie, two_repos, tmp_path, monkeypatch, other_holds):
    run = tmp_path / "run"
    st = types.SimpleNamespace(data={}, run_dir=run, run_id="r1",
                               save=lambda: None)
    tip = "1" * 40
    view = leerie._link_provider_view_path(run, "alpha", tip)
    view.mkdir(parents=True)
    (view / "kept").write_text("")
    mine: set[str] = set()
    refs = {"/x/me": mine}
    if other_holds:
        refs["/x/other"] = {str(view)}
    monkeypatch.setattr(leerie, "_LINK_VIEW_REFS", refs)
    removed, added = [], []

    async def head(_path):
        return None   # a transient failure reading its HEAD

    async def add(_st, path, sha, repo):
        added.append(sha)
        path.mkdir(parents=True, exist_ok=True)
        return types.SimpleNamespace(returncode=0)

    def remove(_run, _alias, v):
        removed.append(v)
        (v / "kept").unlink()

    monkeypatch.setattr(leerie, "_branch_head_sha", head)
    monkeypatch.setattr(leerie, "_worktree_add_detached_async", add)
    monkeypatch.setattr(leerie, "_remove_peer_view", remove)
    got = asyncio.run(leerie._link_provider_view(st, "alpha", mine, tip))
    if other_holds:
        assert got is None and removed == [] and added == []
        assert (view / "kept").is_file()
    else:
        assert got == view and removed == [view] and added == [tip]


def test_the_provider_copy_is_made_once_per_install(leerie, linked_tree,
                                                    monkeypatch):
    # Two install entries apply the links twice: one copy, both link
    # commands installing from it.
    lt = linked_tree
    (lt.view / "pyproject.toml").write_text("[project]\nname = 'core'\n")
    lt.st.data["repos"] = {"beta": {"provision": {
        "links": [_link("pip", "core")],
        "recipe": [{"kind": "install", "command": ["one"]},
                   {"kind": "install", "command": ["two"]}]}}}
    _fresh_install_memos(leerie, monkeypatch)
    real, made = leerie._fresh_link_copy, []

    def counting(run_dir, view, copy):
        made.append(copy)
        return real(run_dir, view, copy)

    monkeypatch.setattr(leerie, "_fresh_link_copy", counting)
    with leerie._bound_repo("beta"):
        assert _deps(leerie, lt) is True
    copy = _provider_copy(leerie, lt)
    assert made == [copy]
    assert [a[-1] for a in lt.ran] == ["one", str(copy), "two", str(copy)]


def test_each_provider_tip_is_read_once_per_keyed_store_lookup(
        leerie, two_repos, tmp_path, monkeypatch):
    run = tmp_path / "run"
    tree = leerie._run_worktrees(run, "beta") / "sub"
    _git_tree(tree)
    _provider_run_branch(leerie, run, "run")
    recipe = [{"kind": "install", "command": ["true"]}]
    reads = (frozenset(), frozenset())
    monkeypatch.setattr(leerie, "_KEYED_INPUTS", {
        "k1": (recipe, reads, {"alpha": "1" * 40}),
        "k2": (recipe + recipe, reads, {"alpha": "2" * 40})})
    real, asked = leerie._run_branch_tips, []

    def counting(run_dir, run_id, providers):
        providers = list(providers)
        asked.append(providers)
        return real(run_dir, run_id, providers)

    monkeypatch.setattr(leerie, "_run_branch_tips", counting)
    with leerie._bound_repo("beta"):
        assert leerie._visible_keyed_stores(tree) == {}
    assert asked == [["alpha"]]
