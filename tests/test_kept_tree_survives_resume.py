"""A kept tree's install survives a resume (DESIGN §8 *A kept tree's install
survives a resume*; #714).

Real git, the run's own repository, the real scripts and the real kept-tree
path: `_prepare_eval_tree` / `_falsifier_kept_checkout` and
`_ensure_worktree_deps` with an incremental install that counts its runs
under its own output, and the real `_cleanup_on_abnormal_exit`. A resume is
a new orchestrator process: the process boundary runs the real
`_release_run_dir` (what every exit, the re-exec of a rate-limit pause and
the next process's lock take run), and every record this process keeps of
an install is cleared (`_new_process`) between the abnormal exit and the
next use, as the re-exec or an operator's `leerie resume` starts with none.
Without the release this file passed while every falsifier checkout was
remade after each real resume (#810).
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
from pathlib import Path

import pytest

from tests.test_eval_tree_reuse import _commit, _count
from tests.test_eval_tree_reuse import env  # noqa: F401
from tests.test_falsifier_checkout_reuse import (_dep, _like_a_fresh_clone,
                                                 _prepare as _prepare_lane)

pytestmark = pytest.mark.real_planning_worktree

IMAGE = "sha256:" + "a" * 64


@pytest.fixture(autouse=True)
def _image(monkeypatch):
    monkeypatch.setenv("LEERIE_IMAGE_ID", IMAGE)
    monkeypatch.setenv("LEERIE_COMMIT", "abc1234")


@pytest.fixture(autouse=True)
def _clear_after(leerie):
    yield
    _new_process(leerie)


def _new_process(leerie) -> None:
    """What a resumed orchestrator process starts with: no record of any
    install."""
    for d in (leerie._KEPT_TREES,
              leerie._KEPT_INSTALLS, leerie._DEPS_KEPT, leerie._DEPS_FAILED,
              leerie._INSTALL_OUTPUTS, leerie._CLONE_CACHES,
              leerie._CLONE_TIMES, leerie._TREE_INSTALL_KEYS,
              leerie._KEYED_INPUTS, leerie._KEPT_REBUILT):
        d.clear()
    leerie._DEPS_INSTALLED.clear()
    leerie._DEPS_REUSED.clear()
    # Every path this process installed at: a new process has none (#1214,
    # whose rerun reason this boundary missed while it kept them).
    leerie._INSTALL_PATHS.clear()


def _eval(leerie, st, caps, tip: str) -> tuple[str, Path]:
    wt = leerie._helper_worktree_path(st, "acceptance-eval")
    status = asyncio.run(leerie._prepare_eval_tree(
        st, caps, leerie._run_repo(st), wt, tip,
        log_path=st.run_dir / "acceptance-eval.log", label="t"))
    return status, wt


def _exit(leerie, st) -> None:
    """A non-purging abnormal exit (a rate-limit pause, SIGTERM, an
    exception), the release of the process's scratch that every process
    boundary runs (`_release_owned_run_dirs` at exit and before the
    re-exec, `State.__init__` in the next process), then the next
    process."""
    leerie._cleanup_on_abnormal_exit(st, full_purge=False)
    leerie._release_run_dir(st.run_dir)
    _new_process(leerie)


def test_the_evaluation_tree_keeps_its_install_across_a_resume(
        pin, leerie, env):  # noqa: F811
    """The tree and the run's stores survive the exit, and the next process
    moves the tree to a new commit with the same install inputs keeping the
    install leerie made: the same file, the install not run again, the
    same install key recorded."""
    st, staging, caps = env
    a = _commit(leerie, staging, {"src/a.txt": "2"})
    status, wt = _eval(leerie, st, caps, a)
    assert status == "ok" and _count(wt) == 1
    key = os.path.realpath(wt)
    made = leerie._KEPT_INSTALLS[key]
    same = pin(wt / "node_modules" / "dep" / "index.js")
    # Committed before the exit, which removes staging (the resume makes it
    # again).
    b = _commit(leerie, staging, {"src/a.txt": "3"})
    _exit(leerie, st)
    assert wt.is_dir()
    assert leerie._stores_home(st.run_dir).is_dir()
    status, wt2 = _eval(leerie, st, caps, b)
    assert status == "ok" and wt2 == wt
    assert same()                                   # the install was kept
    assert _count(wt) == 1                          # and not run again
    assert (wt / "src" / "a.txt").read_text() == "3"
    assert leerie._KEPT_INSTALLS[key] == made
    assert leerie._TREE_INSTALL_KEYS[key] == made[0]


@pytest.mark.parametrize("name,writer", [("falsifier-confirm", None),
                                         ("falsifier-lane0", "falsifier")])
def test_a_falsifier_checkout_keeps_its_install_across_a_resume(
        pin, leerie, env, name, writer):  # noqa: F811
    """A writer's checkout survives the exit with what a resumed process
    needs to move it: its cache set too, so a lane is moved, not remade
    for want of the record that it was installed on the falsifier's
    side."""
    st, staging, caps = env
    a = _commit(leerie, staging, {"src/a.txt": "2"})
    wt = _prepare_lane(leerie, st, caps, name, a, writer=writer)
    same = pin(_dep(wt))
    b = _commit(leerie, staging, {"src/a.txt": "3"})
    _exit(leerie, st)
    wt2 = _prepare_lane(leerie, st, caps, name, b, writer=writer)
    assert wt2 == wt
    assert same()
    assert _count(wt) == 1
    _like_a_fresh_clone(leerie, wt, b)
    key = os.path.realpath(wt)
    if writer is None:
        assert key not in leerie._CLONE_CACHES
    else:
        assert leerie._CLONE_CACHES[key] == leerie._worker_cache_dir(
            st.run_dir, writer)


def _git_head(git_dir: Path) -> str:
    return subprocess.run(["git", "--git-dir", str(git_dir), "rev-parse",
                           "HEAD"], capture_output=True, text=True,
                          check=False).stdout.strip()


@pytest.mark.parametrize("name,writer", [("falsifier-confirm", None),
                                         ("falsifier-lane0", "falsifier")])
def test_the_release_leaves_what_a_kept_checkout_is_moved_with(
        leerie, env, name, writer):  # noqa: F811
    """The process boundary's release leaves a kept writer's checkout its
    git directory of leerie's, at the commit it was installed at, and the
    run's stores, its worker cache among them; the rest of the scratch
    goes."""
    st, staging, caps = env
    a = _commit(leerie, staging, {"src/a.txt": "2"})
    wt = _prepare_lane(leerie, st, caps, name, a, writer=writer)
    measure = st.run_dir / leerie.MEASURE_DIRNAME
    measure.mkdir(exist_ok=True)
    stray = leerie._run_clone_gits(st.run_dir) / "no-such-tree"
    stray.mkdir()
    _exit(leerie, st)
    assert _git_head(leerie._clone_git_dir(wt)) == a
    assert leerie._stores_home(st.run_dir).is_dir()
    if writer is not None:
        assert leerie._worker_cache_dir(st.run_dir, writer).is_dir()
    assert not measure.exists()
    assert not stray.exists()


def test_with_no_kept_tree_the_release_removes_them(leerie, env,
                                                    monkeypatch):  # noqa: F811
    """No record, no keep: a checkout whose install was not persisted goes
    at the exit, and its git directory and the stores with it."""
    monkeypatch.delenv("LEERIE_IMAGE_ID")
    st, staging, caps = env
    a = _commit(leerie, staging, {"src/a.txt": "2"})
    wt = _prepare_lane(leerie, st, caps, "falsifier-lane0", a,
                       writer="falsifier")
    gd = leerie._clone_git_dir(wt)
    assert gd.is_dir()
    _exit(leerie, st)
    assert not wt.exists()
    assert not gd.exists()
    assert not leerie._run_clone_gits(st.run_dir).exists()
    assert not leerie._stores_home(st.run_dir).exists()


def _installs(st, wt: Path) -> list[dict]:
    """The records of the install commands run in `wt`."""
    path = st.run_dir / "commands.ndjson"
    if not path.is_file():
        return []
    return [r for r in map(json.loads, path.read_text().splitlines())
            if r["purpose"] == "install" and r["cwd"] == str(wt)]


@pytest.fixture()
def recording(leerie, env, monkeypatch):  # noqa: F811
    monkeypatch.setattr(leerie, "_COMMANDS_RECORD_RUN", env[0].run_dir)


def test_a_kept_move_runs_no_install_and_a_first_one_says_no_tree(
        leerie, env, recording):  # noqa: F811
    """Across a resume, process 2 moves the checkout process 1 installed
    and recorded to a commit with the same install key: no install command
    runs there. The first install says why it was no move: nothing was
    there."""
    st, staging, caps = env
    a = _commit(leerie, staging, {"src/a.txt": "2"})
    wt = _prepare_lane(leerie, st, caps, "falsifier-lane1", a,
                       writer="falsifier")
    first = _installs(st, wt)
    assert [(r["rerun_reasons"], r["install_reused"]) for r in first] == [
        (["no_tree"], False)]
    b = _commit(leerie, staging, {"src/a.txt": "3"})
    _exit(leerie, st)
    _prepare_lane(leerie, st, caps, "falsifier-lane1", b, writer="falsifier")
    assert _installs(st, wt) == first


def test_a_rebuild_after_a_resume_says_why(leerie, env, recording,
                                           monkeypatch):  # noqa: F811
    """A checkout made afresh after a resume records the reason on its
    install's command: another image is another toolchain."""
    st, staging, caps = env
    a = _commit(leerie, staging, {"src/a.txt": "2"})
    wt = _prepare_lane(leerie, st, caps, "falsifier-confirm", a, writer=None)
    b = _commit(leerie, staging, {"src/a.txt": "3"})
    _exit(leerie, st)
    monkeypatch.setenv("LEERIE_IMAGE_ID", "sha256:" + "b" * 64)
    _prepare_lane(leerie, st, caps, "falsifier-confirm", b, writer=None)
    assert [r["rerun_reasons"] for r in _installs(st, wt)] == [
        ["no_tree"], ["toolchain_changed"]]


@pytest.mark.parametrize("change,want", [
    ({"package.json": '{"name": "y"}\n'}, "inputs_changed"),
    (None, "cache_set_differs")])
def test_a_rebuild_within_a_process_says_why(leerie, env, recording,
                                             change, want):  # noqa: F811
    """The same reasons within one process: install inputs that differ at
    the new commit, or a checkout installed on another writer's cache
    set."""
    st, staging, caps = env
    a = _commit(leerie, staging, {"src/a.txt": "2"})
    wt = _prepare_lane(leerie, st, caps, "falsifier-lane2", a,
                       writer="falsifier")
    b = _commit(leerie, staging, change or {"src/a.txt": "3"})
    _prepare_lane(leerie, st, caps, "falsifier-lane2", b,
                  writer="falsifier" if change else None)
    assert [r["rerun_reasons"] for r in _installs(st, wt)] == [
        ["no_tree"], [want]]



def _redundant_split(leerie, st) -> tuple[int, int]:
    """The run report's asked and unasked re-run counts, read from the
    run's own command records by the real derivation."""
    red = leerie._report_commands(
        [json.loads(line) for line in
         (st.run_dir / "commands.ndjson").read_text().splitlines()])["redundant"]
    return red["asked"]["count"], red["unasked"]["count"]


def test_a_reinstall_after_a_resume_on_another_toolchain_is_asked_for_that(
        leerie, env, recording, monkeypatch, capsys):  # noqa: F811
    """A kept checkout reinstalled at the same commit after a resume on
    another toolchain gives that as its one reason, which the run report
    counts as asked — never `new_path`, a path never installed at, which it
    was in the process before — and the log says the record was dropped
    (#1214)."""
    st, staging, caps = env
    a = _commit(leerie, staging, {"src/a.txt": "2"})
    wt = _prepare_lane(leerie, st, caps, "falsifier-lane3", a,
                       writer="falsifier")
    _exit(leerie, st)
    capsys.readouterr()
    monkeypatch.setenv("LEERIE_IMAGE_ID", "sha256:" + "b" * 64)
    _prepare_lane(leerie, st, caps, "falsifier-lane3", a, writer="falsifier")
    recs = _installs(st, wt)
    assert [r["rerun_reasons"] for r in recs] == [
        ["no_tree"], ["toolchain_changed"]]
    assert len({r["tree"] for r in recs}) == 1
    assert _redundant_split(leerie, st) == (1, 0)
    assert (f"kept install record of {wt.name} dropped: made under another "
            "toolchain") in capsys.readouterr().out


def test_a_kept_tree_made_afresh_at_an_installed_path_is_asked_for(
        leerie, env, recording):  # noqa: F811
    """Within one process, a kept checkout made afresh at the same commit
    for another writer's cache set — a path this process already installed
    at — gives why as its install's reason: a designed rebuild, counted as
    asked, not as a re-run nothing asked for (#1214)."""
    st, staging, caps = env
    a = _commit(leerie, staging, {"src/a.txt": "2"})
    wt = _prepare_lane(leerie, st, caps, "falsifier-lane4", a,
                       writer="falsifier")
    _prepare_lane(leerie, st, caps, "falsifier-lane4", a, writer=None)
    assert [r["rerun_reasons"] for r in _installs(st, wt)] == [
        ["no_tree"], ["cache_set_differs"]]
    assert _redundant_split(leerie, st) == (1, 0)

def test_another_image_installs_afresh(pin, leerie, env,
                                       monkeypatch):  # noqa: F811
    """A resume on another image is another toolchain: the record is not
    read, and the tree is made afresh and installed from nothing."""
    st, staging, caps = env
    a = _commit(leerie, staging, {"src/a.txt": "2"})
    _status, wt = _eval(leerie, st, caps, a)
    same = pin(wt / "node_modules" / "dep" / "index.js")
    b = _commit(leerie, staging, {"src/a.txt": "3"})
    _exit(leerie, st)
    monkeypatch.setenv("LEERIE_IMAGE_ID", "sha256:" + "b" * 64)
    status, _wt = _eval(leerie, st, caps, b)
    assert status == "ok"
    assert not same()
    assert _count(wt) == 1
    rec = json.loads(leerie._kept_install_record_path(wt).read_text())
    assert rec["toolchain"] == leerie._install_toolchain_identity(st)


@pytest.mark.parametrize("version,commit", [
    ("0.0.1", "abc1234"), (None, "fedcba9"), (None, "abc1234-dirty.0f1e2d"),
    ("999.0.0", "fedcba9")],
    ids=["another release", "another commit", "a local edit", "both"])
def test_another_leerie_keeps_the_install(pin, leerie, env, recording,
                                          monkeypatch, capsys, version,
                                          commit):  # noqa: F811
    """#1258: a resume on another release or commit of leerie, or on the same
    one with a local edit, moves the tree with its install kept: the same
    file, no install command run, the record not dropped. Which leerie made
    an install says nothing of how it was made. Falsified: the version or
    the commit back in the toolchain identity (the tree is made afresh and
    installed again, its reason `toolchain_changed`)."""
    st, staging, caps = env
    a = _commit(leerie, staging, {"src/a.txt": "2"})
    _status, wt = _eval(leerie, st, caps, a)
    same = pin(wt / "node_modules" / "dep" / "index.js")
    b = _commit(leerie, staging, {"src/a.txt": "3"})
    _exit(leerie, st)
    capsys.readouterr()
    if version is not None:
        monkeypatch.setattr(leerie, "_read_version", lambda: version)
    monkeypatch.setenv("LEERIE_COMMIT", commit)
    status, _wt = _eval(leerie, st, caps, b)
    assert status == "ok"
    assert same()
    assert _count(wt) == 1
    assert [r["rerun_reasons"] for r in _installs(st, wt)] == [["no_tree"]]
    assert "dropped" not in capsys.readouterr().out


def test_another_way_of_installing_installs_afresh(pin, leerie, env,
                                                   monkeypatch):  # noqa: F811
    """What is keyed instead of leerie's version: the number of the way
    leerie installs. Raised, the installs made before are made again."""
    st, staging, caps = env
    a = _commit(leerie, staging, {"src/a.txt": "2"})
    _status, wt = _eval(leerie, st, caps, a)
    same = pin(wt / "node_modules" / "dep" / "index.js")
    b = _commit(leerie, staging, {"src/a.txt": "3"})
    _exit(leerie, st)
    monkeypatch.setattr(leerie, "INSTALL_FORMAT_VERSION",
                        leerie.INSTALL_FORMAT_VERSION + 1)
    status, _wt = _eval(leerie, st, caps, b)
    assert status == "ok"
    assert not same()
    assert _count(wt) == 1


def test_other_tool_versions_install_afresh(pin, leerie, env):  # noqa: F811
    """The tool versions the run resolved are part of the toolchain too."""
    st, staging, caps = env
    a = _commit(leerie, staging, {"src/a.txt": "2"})
    _status, wt = _eval(leerie, st, caps, a)
    same = pin(wt / "node_modules" / "dep" / "index.js")
    b = _commit(leerie, staging, {"src/a.txt": "3"})
    _exit(leerie, st)
    st.data["provision"]["mise_versions"] = {"node": [{"version": "99"}]}
    _eval(leerie, st, caps, b)
    assert not same()


def test_with_no_image_named_nothing_is_kept(leerie, env,
                                             monkeypatch):  # noqa: F811
    """Where the launcher names no image (Fly, EC2), no record is persisted
    and the exit removes the tree, as before."""
    monkeypatch.delenv("LEERIE_IMAGE_ID")
    st, staging, caps = env
    a = _commit(leerie, staging, {"src/a.txt": "2"})
    _status, wt = _eval(leerie, st, caps, a)
    assert not leerie._kept_install_record_path(wt).exists()
    _exit(leerie, st)
    assert not wt.exists()
    assert not leerie._stores_home(st.run_dir).exists()


def test_an_install_a_stop_cut_short_leaves_no_record(pin, leerie, env,
                                                      monkeypatch):  # noqa: F811
    """The recipe run again in a kept tree drops its record first: an
    install that did not finish leaves nothing a resume would trust, and
    the exit removes the tree."""
    st, staging, caps = env
    a = _commit(leerie, staging, {"src/a.txt": "2"})
    _status, wt = _eval(leerie, st, caps, a)
    assert leerie._kept_install_record_path(wt).is_file()
    # A path added where the install reads nothing: the install key stands,
    # so the tree is moved with its install, but the tracked listing differs,
    # so the recipe runs there again (#701) — and fails.
    same = pin(wt / "node_modules" / "dep" / "index.js")
    b = _commit(leerie, staging, {"src/new.txt": "1"})
    monkeypatch.setenv("FAIL_INSTALL", "1")
    status, _wt = _eval(leerie, st, caps, b)
    assert status == "deps_failed"
    assert same()                                   # moved, not remade
    assert not leerie._kept_install_record_path(wt).exists()
    _exit(leerie, st)
    assert not wt.exists()


def test_other_trees_still_go(leerie, env):  # noqa: F811
    """Only a tree with a recorded install is kept: staging, which the
    resume makes again, goes as before."""
    st, staging, caps = env
    a = _commit(leerie, staging, {"src/a.txt": "2"})
    _status, wt = _eval(leerie, st, caps, a)
    _exit(leerie, st)
    assert wt.is_dir()
    assert not staging.exists()


def test_a_purge_keeps_nothing(leerie, env):  # noqa: F811
    """Ctrl-C's purge removes the run, kept trees with it."""
    st, staging, caps = env
    a = _commit(leerie, staging, {"src/a.txt": "2"})
    _status, wt = _eval(leerie, st, caps, a)
    leerie._cleanup_on_abnormal_exit(st, full_purge=True)
    assert not wt.exists()


# The launcher names the image the container runs (`LEERIE_IMAGE_ID`), part
# of the toolchain a persisted record is read back under.
LAUNCHER = Path(__file__).resolve().parent.parent / "leerie"


def _run_argv_block() -> str:
    text = LAUNCHER.read_text()
    start = text.index("  _run_argv=(")
    return text[start:text.index("\n  )\n", start)]


def test_the_launcher_passes_the_image_after_the_env_forward(leerie):
    """After the `LEERIE_*` forward (a later -e wins) and deny-listed there,
    so a host variable of that name never stands in for the image; and the
    name is the one the orchestrator reads."""
    block = _run_argv_block()
    fwd = block.index('${_leerie_env_args[@]+"${_leerie_env_args[@]}"}')
    env = block.index('-e "LEERIE_IMAGE_ID=$_run_image_id"')
    assert fwd < env
    text = LAUNCHER.read_text()
    start = text.index('_leerie_env_denylist=" \\')
    deny = text[start:text.index('"\n', start + len('_leerie_env_denylist="'))]
    assert "LEERIE_IMAGE_ID" in deny.split()
    assert leerie.IMAGE_ID_ENV == "LEERIE_IMAGE_ID"


def _image_id(repo_image_ref: str, nerdctl: str) -> str:
    """Run the launcher's REAL `_run_image_id` block, `nerdctl` a shell
    function (no program on PATH is run), and print what it chose."""
    text = LAUNCHER.read_text()
    start = text.index('  if [ -n "${REPO_IMAGE_REF:-}" ]; then\n'
                       '    _run_image_id=')
    end = text.index("\n  fi\n", start) + len("\n  fi\n")
    script = (f"nerdctl() {{ {nerdctl}; }}\n"
              "LEERIE_IMAGE_NS=leerie IMAGE_TAG=leerie:9.9.9\n"
              f"REPO_IMAGE_REF={repo_image_ref!r}\n"
              + text[start:end] + 'printf %s "$_run_image_id"\n')
    r = subprocess.run(["bash", "-c", script], capture_output=True,
                       text=True, check=True)
    return r.stdout


def test_a_repository_image_is_named_by_its_content_reference():
    ref = "leerie-repo/abc@sha256:" + "c" * 64
    assert _image_id(ref, "echo called; return 1") == ref


def test_the_base_image_is_named_by_its_id():
    """Its id, read for the tag the container runs, in leerie's namespace."""
    got = _image_id("", '[ "$*" = "--namespace leerie image inspect -f '
                        '{{.Id}} leerie:9.9.9" ] && echo sha256:dd')
    assert got == "sha256:dd"


def test_an_image_that_cannot_be_read_is_named_by_nothing():
    assert _image_id("", "echo partial; return 1") == ""
