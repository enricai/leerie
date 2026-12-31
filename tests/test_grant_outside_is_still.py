"""A grant a test builds twice reads the same world twice (#1464, #1517).

A grant names everything outside a root by listing each directory on the
root's path (`_beside`). In production that path starts at `/`, which nothing
changes during a run. A test's temp root lies beneath directories — TMPDIR,
`/tmp`, pytest's basetemp root, the xdist session — other workers and other
suites write into: `_fresh_status`'s `leerie-index-*` directory in another
worker made two grants of one test differ by its path when the root lay
beneath the temp root (#1464), and another worker's `mktemp` file in `/tmp`
did when the root lay above it, `SHARED_TMP` for `_reads_outside(tmp=False)`
(#1517).

`tests/conftest.py::_outside_the_world_is_still` lists every directory above
the test's temp root once per test, and every grant of the test reads that one
listing, whatever root it walks to: a snapshot per root instead made two roots
of one test (the state root, then a tree) see two worlds above it, taken at two
moments. A link there keeps the target it had when its directory was listed.
Everything beneath the temp root, which the test makes, is listed live.
docs/TESTING.md *The directories above a test's temp root are still*.

The test's world itself is read the same wherever its temp root lies: beneath
`SHARED_TMP` (GitHub's runners, `/tmp`), which no grant names, conftest's
`reading_the_test_world` adds it as the real grant reads a directory outside
`/tmp`, a directory the grant also writes among it (docs/TESTING.md *A test's
world is read the same wherever its temp root lies*)."""
from __future__ import annotations

import os
import uuid
from pathlib import Path

import pytest

from tests.test_measurement_grant_lifetime import _add, layout  # noqa: F401  (fixture)
from tests.test_worker_confinement import _St, run  # noqa: F401  (fixture)


@pytest.fixture
def above(tmp_path_factory):
    """A directory `up` levels above this test's temp root, where another
    process (here, the test playing one) writes: removed after."""
    made: list[Path] = []

    def make(up: int = 1) -> Path:
        d = (Path(os.path.realpath(tmp_path_factory.getbasetemp())).parents[
                 up - 1] / f"leerie-index-{uuid.uuid4().hex[:8]}")
        d.mkdir()
        made.append(d)
        return d
    yield make
    for d in made:
        d.rmdir()


def test_a_file_made_above_the_world_changes_no_grant(leerie, tmp_path,
                                                      above):
    root = tmp_path / "state"
    root.mkdir()
    first = leerie._reads_outside(root)
    other = above()
    second = leerie._reads_outside(root)
    assert str(other) not in second
    assert second == first


def test_the_world_above_is_read_as_it_was_first(leerie, tmp_path, above):
    """Frozen, not blind: what was there at the test's first read is in
    every grant of the test, as it is in the real listing."""
    root = tmp_path / "state"
    root.mkdir()
    there = above()
    first = leerie._reads_outside(root)
    assert str(there) in first
    assert leerie._reads_outside(root) == first


def test_what_the_test_makes_is_listed_live(leerie, tmp_path):
    root = tmp_path / "state"
    root.mkdir()
    first = leerie._reads_outside(root)
    mine = tmp_path / "user"
    mine.mkdir()
    second = leerie._reads_outside(root)
    assert str(mine) not in first
    assert set(second) - set(first) == {str(mine)}


def test_an_install_and_a_measurement_grant_alike_across_a_write_above(
        leerie, run, above):  # noqa: F811
    """#1464's comparison, with another process's file made between the
    two grants."""
    st = _St(run["user"], run["run_dir"])
    tree = run["wts"][f"{run['run_dir'].name}-view-staging"]
    m = leerie._measurement_grants(st, tree, leerie.MEASURE_KIND)
    above()
    i = leerie._measurement_grants(st, tree, leerie.INSTALL_KIND)
    assert (i.rw, i.ro, dict(i.env)) == (m.rw, m.ro, dict(m.env))


@pytest.fixture
def world(leerie, layout, tmp_path,  # noqa: F811
          monkeypatch) -> tuple[object, Path]:
    """`test_measurement_grant_lifetime.py`'s layout, with a home and a
    `MISE_DATA_DIR` in the test's world, and one view tree."""
    lay = layout
    for name, var in (("home", "HOME"), ("mise-data", "MISE_DATA_DIR")):
        (tmp_path / name).mkdir()
        monkeypatch.setenv(var, str(tmp_path / name))
    tree = _add(lay.repo,
                leerie._run_worktrees(lay.run_dir) / "lifetime0001-p")
    return lay.st, tree


@pytest.mark.parametrize("kind", ["MEASURE_KIND", "INSTALL_KIND",
                                  "SETUP_HOOK_KIND", "TOOLCHAIN_KIND"])
def test_the_world_is_read_the_same_wherever_the_temp_root_lies(
        leerie, tmp_path, tmp_path_factory, monkeypatch, world, kind):
    """A grant reads what the test made the same whether its temp root lies
    outside the directory no grant names (`SHARED_TMP`: a local run under
    `/home`) or beneath it (GitHub's runners, under `/tmp`). Where it lies
    beneath, `_reads_outside` lists none of it, and conftest's
    `reading_the_test_world` adds it as the real grant reads a directory
    outside `/tmp`: a directory the kind also writes (the toolchain kind's
    `MISE_DATA_DIR`) is read too. Before #1464's second fix it was left out
    there, so the toolchain grant's reads differed from the others' on
    GitHub alone."""
    st, tree = world
    k = getattr(leerie, kind)
    mine = str(tmp_path.resolve()) + "/"

    def reads() -> list[str]:
        return sorted(p for p in leerie._measurement_grants(st, tree, k).ro
                      if p.startswith(mine))
    outside = reads()
    monkeypatch.setattr(leerie, "SHARED_TMP", Path(os.path.realpath(
        tmp_path_factory.getbasetemp())).parent)
    beneath = reads()
    assert beneath == outside
    assert str((tmp_path / "mise-data").resolve()) in beneath
    assert str((tmp_path / "user").resolve()) in beneath


def test_the_kinds_read_alike_beneath_the_unnamed_temp_root(
        leerie, tmp_path_factory, monkeypatch, world):
    """`test_measurement_grant_lifetime.py`'s whole-grant comparison where
    the temp root lies beneath `SHARED_TMP`, as on GitHub's runners: the
    hook's and the toolchain's reads are the plain grant's."""
    st, tree = world
    monkeypatch.setattr(leerie, "SHARED_TMP", Path(os.path.realpath(
        tmp_path_factory.getbasetemp())).parent)
    h = leerie._measurement_grants(st, tree, leerie.SETUP_HOOK_KIND)
    t = leerie._measurement_grants(st, tree, leerie.TOOLCHAIN_KIND)
    m = leerie._measurement_grants(st, tree)
    assert h.ro == m.ro
    assert t.ro == m.ro


def _unnamed_beneath(leerie, tmp_path_factory, monkeypatch) -> Path:
    """`SHARED_TMP` pointed at the temp root's parent, as on GitHub's
    runners, where the temp root lies beneath `/tmp`."""
    shared = Path(os.path.realpath(tmp_path_factory.getbasetemp())).parent
    monkeypatch.setattr(leerie, "SHARED_TMP", shared)
    return shared


def test_a_file_made_above_the_unnamed_temp_root_changes_no_grant(
        leerie, tmp_path, tmp_path_factory, monkeypatch, above):
    """#1517: with the root beneath `SHARED_TMP`, `_reads_outside(tmp=False)`
    lists every directory down to `SHARED_TMP`, a root above the test's temp
    root: a file another process makes there (GitHub's `/tmp`) between two
    reads is in neither."""
    _unnamed_beneath(leerie, tmp_path_factory, monkeypatch)
    root = tmp_path / "state"
    root.mkdir()
    first = leerie._reads_outside(root, tmp=False)
    other = above(2)
    second = leerie._reads_outside(root, tmp=False)
    assert str(other) not in second
    assert second == first


def test_the_kinds_read_alike_across_a_write_above_the_unnamed_temp_root(
        leerie, tmp_path_factory, monkeypatch, world, above):
    """#1517's comparison, with another process's file (seed-repo.sh's
    `mktemp -t leerie-reseed-*`, in `/tmp`) made between the grants."""
    st, tree = world
    _unnamed_beneath(leerie, tmp_path_factory, monkeypatch)
    h = leerie._measurement_grants(st, tree, leerie.SETUP_HOOK_KIND)
    other = above(2)
    t = leerie._measurement_grants(st, tree, leerie.TOOLCHAIN_KIND)
    m = leerie._measurement_grants(st, tree)
    assert str(other) not in m.ro
    assert h.ro == m.ro
    assert t.ro == m.ro


def test_a_root_beside_the_world_is_still_above_it(leerie, tmp_path_factory,
                                                   above):
    """A root off the temp root's path that shares its ancestors (a
    directory beside the test's temp root) reads the directories above the
    temp root once too; what the test makes beneath that root is listed
    live."""
    beside = above(1)
    root = beside / "state"
    root.mkdir()
    try:
        first = leerie._beside(Path("/"), root)
        other = above(2)
        mine = beside / "mine"
        mine.mkdir()
        try:
            second = leerie._beside(Path("/"), root)
        finally:
            mine.rmdir()
    finally:
        root.rmdir()
    assert str(other) not in second
    assert set(second) - set(first) == {str(mine)}


def test_two_roots_of_one_test_read_one_world_above_its_temp_root(
        leerie, tmp_path, tmp_path_factory, monkeypatch, above):
    """Every grant of a test reads the same directories above its temp root,
    whatever root each lists to: a directory another process makes there
    after one root's listing is in no later listing of another root —
    beneath the temp root (a worktree beside the state root) or above it
    (`SHARED_TMP`) — and the two agree on every entry above the temp root."""
    world = Path(os.path.realpath(tmp_path_factory.getbasetemp()))
    state = tmp_path / "state"
    tree = tmp_path / "w" / "st"
    state.mkdir()
    tree.mkdir(parents=True)
    first = leerie._beside(Path("/"), state)
    made = [above(1), above(2)]
    second = leerie._beside(Path("/"), tree)
    _unnamed_beneath(leerie, tmp_path_factory, monkeypatch)
    third = leerie._reads_outside(state, tmp=False)
    assert not set(map(str, made)) & set(second)
    assert not set(map(str, made)) & set(third)

    def up(paths: list[str]) -> list[str]:
        return [p for p in paths if world.is_relative_to(Path(p).parent)
                and Path(p).parent != world]
    assert up(second) == up(first)


def test_a_link_above_the_temp_root_repointed_during_a_test_is_read_as_it_was(
        leerie, tmp_path, tmp_path_factory, above):
    """A link above the temp root that resolves onto a root's path is left
    out of its grant (pytest's `pytest-current`); another session repointing
    it during the test (to its own basetemp) changes no later grant."""
    world = Path(os.path.realpath(tmp_path_factory.getbasetemp()))
    link = world.parent / f"leerie-current-{uuid.uuid4().hex[:8]}"
    link.symlink_to(world)
    try:
        root = tmp_path / "state"
        root.mkdir()
        first = leerie._beside(Path("/"), root)
        link.unlink()
        link.symlink_to(above(1))
        second = leerie._beside(Path("/"), tmp_path / "w")
    finally:
        link.unlink()
    assert str(link) not in first
    assert str(link) not in second
