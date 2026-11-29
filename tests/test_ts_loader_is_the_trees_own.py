"""The AST scripts' `typescript` is the tree's own or the bundled copy, never
one Node's lookup finds outside the tree (DESIGN §8 *Delivery detection*).

`require.resolve('typescript', {paths: [tree]})` walks every `node_modules`
above the tree and the global folders (`NODE_PATH`, `~/.node_modules`), so a
package above the tree — an operator's `~/node_modules` — loaded as if it
were the tree's (#525). Each case builds its own layout under `tmp_path`, so
it reads the same on every host, and drives the real loader through the real
`_ts_resolvable` and `_falsifier_coupling` (real `node`, confined as in a
run)."""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from tests.conftest import run_git_out
from tests.test_delivery_detection import _held, _ts_dir

pytestmark = pytest.mark.skipif(
    _ts_dir() is None, reason="node or the typescript package unavailable")

LIB = ("export function publicFn() {}\n"
       "export function internalHelper() {}\n")
APP = "import { publicFn } from './lib';\npublicFn();\n"


def _grants(leerie):
    return leerie.WorkerGrants(("/",), ())


def _tree(root: Path) -> tuple[Path, str]:
    tree = root / "tree"
    (tree / "src").mkdir(parents=True)
    (tree / "src" / "lib.ts").write_text(LIB)
    (tree / "src" / "app.ts").write_text(APP)
    run_git_out(root, "init", "-q", str(tree))
    run_git_out(tree, "add", "-A")
    run_git_out(tree, "-c", "user.email=t@t", "-c", "user.name=t", "commit",
                "-qm", "b")
    return tree, run_git_out(tree, "rev-parse", "HEAD")


def _outside(tmp_path: Path, monkeypatch, where: str) -> Path:
    """A `typescript` with the compiler API that is not the tree's: in a
    `node_modules` of a directory above the tree, or a `NODE_PATH` folder."""
    nm = tmp_path / "outer" / "node_modules"
    nm.mkdir(parents=True)
    os.symlink(_ts_dir(), nm / "typescript")
    if where == "NODE_PATH":
        monkeypatch.setenv("NODE_PATH", str(nm))
        return tmp_path / "elsewhere"
    return tmp_path / "outer"


def _loader(leerie, tree: Path) -> subprocess.CompletedProcess:
    return subprocess.run(["node", str(leerie.TS_LOADER)], cwd=tree,
                          env=leerie._ts_script_env(), capture_output=True,
                          text=True, check=False)


def _coupling(leerie, tree: Path, sha: str) -> dict:
    facts = {"reach_src": [], "reads": [], "execs": [], "evals": [],
             "vm_import": False,
             "imports": [{"spec": "../src/lib", "imported": "internalHelper",
                          "typeOnly": False}]}
    return _held(leerie, leerie._falsifier_coupling, facts, "probe/x.test.ts",
                 tree, sha, "", tree=tree, grants=_grants(leerie))


@pytest.mark.parametrize("where", ["above the tree", "NODE_PATH"])
def test_a_typescript_outside_the_tree_is_not_the_trees(leerie, tmp_path,
                                                        monkeypatch, where):
    root = _outside(tmp_path, monkeypatch, where)
    tree, sha = _tree(root)
    monkeypatch.setattr(leerie, "BUNDLED_TYPESCRIPT", tmp_path / "none")
    # The layout does put a package in Node's own lookup from the tree.
    found = subprocess.run(
        ["node", "-e", "console.log(require.resolve('typescript', "
         "{paths: [process.cwd()]}))"], cwd=tree, capture_output=True,
        text=True, check=False)
    assert found.returncode == 0 and not found.stdout.startswith(
        str(tree)), found
    r = _loader(leerie, tree)
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert "the tree's does not resolve" in r.stderr
    assert _held(leerie, leerie._ts_resolvable, tree,
                 grants=_grants(leerie)) is False
    assert _coupling(leerie, tree, sha) == {
        "coupled": None, "reasons": [],
        "error": "facts_failed: symbol references"}


@pytest.mark.parametrize("where", ["above the tree", "NODE_PATH"])
def test_the_trees_own_node_modules_is_loaded(leerie, tmp_path, monkeypatch,
                                              where):
    """Its own package, a symlink into a store as pnpm lays it out: loaded
    as the tree's, and the R3 read runs on it."""
    root = _outside(tmp_path, monkeypatch, where)
    tree, sha = _tree(root)
    (tree / "node_modules").mkdir()
    os.symlink(_ts_dir(), tree / "node_modules" / "typescript")
    monkeypatch.setattr(leerie, "BUNDLED_TYPESCRIPT", tmp_path / "none")
    r = _loader(leerie, tree)
    assert (r.returncode, r.stdout.strip()) == (0, "tree"), r.stderr
    assert _held(leerie, leerie._ts_resolvable, tree,
                 grants=_grants(leerie)) is True
    assert _coupling(leerie, tree, sha) == {
        "coupled": True, "reasons": ["R3 internalHelper from src/lib.ts"]}


@pytest.mark.parametrize("where", ["above the tree", "NODE_PATH"])
def test_no_tree_typescript_falls_back_to_the_bundled_copy(leerie, tmp_path,
                                                           monkeypatch,
                                                           where):
    """With the bundled copy present, the tree's missing package loads it,
    not the one outside the tree; the facts read as from any JS-API tree."""
    root = _outside(tmp_path, monkeypatch, where)
    tree, sha = _tree(root)
    monkeypatch.setattr(leerie, "BUNDLED_TYPESCRIPT", Path(_ts_dir()))
    r = _loader(leerie, tree)
    assert (r.returncode, r.stdout.strip()) == (0, "bundled"), r.stderr
    assert _coupling(leerie, tree, sha)["coupled"] is True


def test_a_ts7_tree_below_a_typescript_takes_the_bundled_copy(leerie,
                                                              tmp_path,
                                                              monkeypatch):
    """The tree's own package lacks the compiler API (the TypeScript 7
    native port): the bundled copy, never the one above the tree; with no
    bundled copy, nothing."""
    root = _outside(tmp_path, monkeypatch, "above the tree")
    tree, _ = _tree(root)
    pkg = tree / "node_modules" / "typescript"
    (pkg / "lib").mkdir(parents=True)
    (pkg / "package.json").write_text(json.dumps({
        "name": "typescript", "version": "7.0.2",
        "exports": {".": "./lib/version.cjs"}}))
    (pkg / "lib" / "version.cjs").write_text(
        "module.exports = { version: '7.0.2' };\n")
    monkeypatch.setattr(leerie, "BUNDLED_TYPESCRIPT", Path(_ts_dir()))
    r = _loader(leerie, tree)
    assert (r.returncode, r.stdout.strip()) == (0, "bundled"), r.stderr
    monkeypatch.setattr(leerie, "BUNDLED_TYPESCRIPT", tmp_path / "none")
    r = _loader(leerie, tree)
    assert r.returncode == 1 and "the tree's has none" in r.stderr, r
