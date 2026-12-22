"""#1386: every check that can roll a re-drive group back is one its
self-check runs (DESIGN §8 *Every check that can roll a group back is one
its self-check runs*).

A group's verdict runs each existing test the run changed in its BASE form
(`_round_base_form`), content the worker's tree does not hold. The
self-check held only the shown sets and probes, so a group handed anything
but a `base_form_case` note could not run that check before committing; in
5 of the 7 measured rollbacks the broken file was one the round itself had
changed. The self-check now works the base-form files out at each call from
the worker's working tree and runs their originals.

Covered on real git, the real `leerie-selfcheck` command and a real runner
(pytest), with no shown set at all: a pinned case the run's edited test no
longer pins fails through the self-check; a test file the round itself
changes (uncommitted) is run in its original form too; a file the run's
record names broken, unchanged from the base, is run; a test-case file the
base did not have is absent from the copy; naming a file runs only its
original; restoring the behaviour passes; nothing is written to the tree.
"""
from __future__ import annotations

import functools
import os
import subprocess
import sys
import types
from pathlib import Path

sys.path.insert(0, os.path.dirname(__file__))
from tests.conftest import run_git_out  # noqa: E402

_git = functools.partial(run_git_out, strip=False)


def _repo(tmp_path: Path) -> tuple[Path, str]:
    """A pytest repository whose base pins `add` in three test files, and a
    run commit that changed one of them (`test_pin.py`: its pinned value
    edited) and added a test-case file the base did not have."""
    repo = tmp_path / "repo"
    (repo / "tests").mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@t")
    _git(repo, "config", "user.name", "t")
    (repo / "calc.py").write_text("def add(a, b):\n    return a + b\n")
    (repo / ".gitignore").write_text(".leerie/runs/\n")
    (repo / ".leerie").mkdir()
    (repo / ".leerie" / "config.toml").write_text(
        'test = "python3 -m pytest -q -p no:cacheprovider"\n')
    (repo / "tests" / "test_pin.py").write_text(
        "from calc import add\n\n"
        "def test_one():\n    assert add(1, 1) == 2\n\n"
        "def test_layout():\n"
        "    import os\n"
        "    assert not os.path.exists('tests/test_added.py')\n")
    (repo / "tests" / "test_round.py").write_text(
        "from calc import add\n\n"
        "def test_round():\n    assert add(2, 3) == 5\n")
    (repo / "tests" / "test_rec.py").write_text(
        "from calc import add\n\n"
        "def test_rec():\n    assert add(0, 4) == 4\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    base = _git(repo, "rev-parse", "HEAD").strip()
    # The run's own commit: it changed what test_pin.py pins and added a
    # test-case file.
    (repo / "tests" / "test_pin.py").write_text(
        (repo / "tests" / "test_pin.py").read_text().replace(
            "add(1, 1) == 2", "add(1, 1) == 1"))
    (repo / "tests" / "test_added.py").write_text(
        "def test_added():\n    assert True\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "run")
    return repo, base


def _st(repo: Path, recorded: list[str]) -> types.SimpleNamespace:
    return types.SimpleNamespace(
        repo_root=repo, run_dir=repo / ".leerie" / "runs" / "r1",
        data={"delivery_redrive": {"base_form_open": [
            {"file": f, "key": f"base-form:{f}", "cases": []}
            for f in recorded]}})


def _run(cmd: str, *args: str, cwd: Path) -> subprocess.CompletedProcess:
    return subprocess.run([cmd, *args], cwd=cwd, capture_output=True,
                          text=True, timeout=300)


def test_a_group_with_no_shown_set_runs_the_base_forms_its_verdict_runs(
        leerie, tmp_path):
    repo, base = _repo(tmp_path)
    st = _st(repo, ["tests/test_rec.py"])
    sc = leerie._selfcheck_prepare(st, dict(leerie.DEFAULT_CAPS), repo, [],
                                   "delivery-redrive-r1-g0", base=base)
    # No shown set, no probe: the self-check exists for the base forms.
    assert sc["run_files"] == [] and sc["base_form"] is True
    assert sc["command"] and sc["name_flag"] == "-k"

    # The worker's uncommitted change breaks what the base pinned in all
    # three files, and edits test_round.py (unchanged when the round began)
    # so its own form still passes.
    (repo / "calc.py").write_text("def add(a, b):\n    return a * b\n")
    (repo / "tests" / "test_round.py").write_text(
        "from calc import add\n\n"
        "def test_round():\n    assert add(2, 3) == 6\n")
    # Run in its final form, the tree's own test_pin.py and test_round.py
    # pass: only their originals show the break.
    own = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
         "tests/test_pin.py::test_one", "tests/test_round.py"],
        cwd=repo, capture_output=True, text=True, timeout=300,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
    assert own.returncode == 0, own.stdout

    r = _run(sc["command"], cwd=repo)
    assert r.returncode == 1, r.stdout
    assert "SELF-CHECK FAILED" in r.stdout
    # Every original ran: the run's changed file, the round's own change,
    # the record's unchanged file; and the base's layout holds in the copy
    # (the test-case file the base lacked is not there).
    assert ("base form of 3 existing test file(s)" in r.stdout
            and "tests/test_pin.py" in r.stdout
            and "tests/test_round.py" in r.stdout
            and "tests/test_rec.py" in r.stdout), r.stdout
    assert "3 failed, 1 passed" in r.stdout, r.stdout
    for case in ("test_pin.py::test_one", "test_round.py::test_round",
                 "test_rec.py::test_rec"):
        assert case in r.stdout, (case, r.stdout)

    # Naming one file runs only its original.
    r = _run(sc["command"], "test_round.py", cwd=repo)
    assert r.returncode == 1 and "1 failed" in r.stdout, r.stdout
    assert "test_pin.py::test_one" not in r.stdout, r.stdout

    # Restoring the behaviour the base pinned passes; the round's edit to
    # test_round.py stays in the worker's tree and is still not what runs.
    (repo / "calc.py").write_text("def add(a, b):\n    return a + b\n")
    r = _run(sc["command"], cwd=repo)
    assert r.returncode == 0 and "4 passed" in r.stdout, r.stdout

    # Nothing was written to the worker's tree.
    assert _git(repo, "status", "--porcelain", "--untracked-files=all") \
        == " M tests/test_round.py\n"
    assert "add(2, 3) == 6" in (repo / "tests" / "test_round.py").read_text()
    calls = leerie._selfcheck_calls(sc)
    assert [c["rc"] for c in calls] == [1, 1, 0]
    assert calls[1]["base_form"] == ["tests/test_round.py"]
    leerie._selfcheck_cleanup(sc)


def test_a_falsifier_self_check_runs_no_base_form(leerie, tmp_path):
    repo, _base = _repo(tmp_path)
    sc = leerie._selfcheck_prepare(_st(repo, []), dict(leerie.DEFAULT_CAPS),
                                   repo, [], "falsifier-x-s0")
    assert sc["base_form"] is False and sc["command"] is None


def test_the_note_names_the_check_whatever_the_group_was_handed(leerie):
    note = leerie._redrive_note(
        [{"kind": "unmet_item", "key": "item:0", "item_index": 0,
          "item": "x", "evidence": "y"}],
        rnd=1, merged=[], held_names=[], defect_shape="",
        selfcheck={"command": "/sc/bin/leerie-selfcheck", "run_files": [],
                   "src": "/sc/sets", "name_flag": "-k", "probes": {},
                   "base_form": True},
        held_previous_fix=None)
    assert "SELF-CHECK OF EXISTING TESTS:" in note
    assert "  /sc/bin/leerie-selfcheck\n" in note
    # No shown set: no paragraph about one.
    assert "acceptance set is NOT in this tree" not in note
    # The manual procedure is gone.
    assert "redirected" not in note


def test_every_re_drive_group_whose_run_has_a_base_gets_one(leerie, tmp_path):
    """No shown set, no probe: the group's self-check is still prepared,
    with the run's base, so its note names the command."""
    import asyncio

    repo, base = _repo(tmp_path)
    st = _st(repo, [])
    st.repo_get = lambda k, alias=None: base if k == "base_sha" else None
    ge: dict = {}

    async def go() -> dict | None:
        async with leerie._redrive_selfcheck(
                st, dict(leerie.DEFAULT_CAPS), repo, [], [],
                "delivery-redrive-r1-g0", ge) as sc:
            return dict(sc) if sc else None
    sc = asyncio.run(go())
    assert sc is not None and sc["base_form"] is True and sc["command"]


def test_a_base_form_path_with_a_link_on_the_way_is_unmeasured(
        leerie, tmp_path):
    """The copy holds the worker's links: a base form whose path now has one
    on the way is never written through it, and the call has no verdict
    for it (exit 2), as the verdict records it unmeasured."""
    repo = tmp_path / "repo"
    (repo / "old").mkdir(parents=True)
    (repo / "tests").mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@t")
    _git(repo, "config", "user.name", "t")
    (repo / ".gitignore").write_text(".leerie/runs/\n")
    (repo / ".leerie").mkdir()
    (repo / ".leerie" / "config.toml").write_text(
        'test = "python3 -m pytest -q -p no:cacheprovider"\n')
    (repo / "old" / "test_old.py").write_text(
        "def test_old():\n    assert True\n")
    (repo / "tests" / "test_keep.py").write_text(
        "def test_keep():\n    assert True\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    base = _git(repo, "rev-parse", "HEAD").strip()
    _git(repo, "rm", "-rq", "old")
    (repo / "old").symlink_to("tests")
    sc = leerie._selfcheck_prepare(_st(repo, []), dict(leerie.DEFAULT_CAPS),
                                   repo, [], "delivery-redrive-r1-g0",
                                   base=base)
    r = _run(sc["command"], cwd=repo)
    assert r.returncode == 2, r.stdout
    assert ("SELF-CHECK UNMEASURED: old/test_old.py not run in its base "
            "form") in r.stdout, r.stdout
    # Nothing was written through the link.
    assert sorted(os.listdir(repo / "tests")) == ["test_keep.py"]
    calls = leerie._selfcheck_calls(sc)
    assert calls[0]["unmeasured"] == {"old/test_old.py":
                                      "base_form_path_taken"}
    leerie._selfcheck_cleanup(sc)
