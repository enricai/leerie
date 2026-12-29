"""A grant a test builds twice reads the same world twice (#1464).

A grant names everything outside the state root by listing each directory on
the root's path (`_beside`). In production that path is `/`, which nothing
changes during a run. A test's state root lies beneath its temp root, whose
ancestors — TMPDIR, pytest's basetemp root, the xdist session — other
workers and other suites write into: `_fresh_status`'s `leerie-index-*`
directory in another worker made two grants of one test differ by its path.

`tests/conftest.py::_outside_the_world_is_still` lists the directories above
the test's temp root once per test; everything beneath it, which the test
makes, is listed live. docs/TESTING.md *A test's world is its own, not the
host's*.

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
    """A directory above this test's temp root, where another process (here,
    the test playing one) writes: removed after."""
    made: list[Path] = []

    def make() -> Path:
        d = (Path(os.path.realpath(tmp_path_factory.getbasetemp())).parent
             / f"leerie-index-{uuid.uuid4().hex[:8]}")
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
