"""A checkout that borrows objects through `objects/info/alternates` is
mounted whole (DESIGN §6 *A user repository that borrows objects is mounted
whole*, #600).

`git clone --reference` (and `--shared`, `submodule update --reference`)
leaves part of a repository's objects in another repository's object
directory. Only the checkout was mounted, so in the container git could not
resolve the entry and the run repository's creation fetch stopped the run
with "not our ref". The launcher now mounts every borrowed object directory,
read-only, at the path git in the container resolves the entry to.

Real git and real bash: the launcher's step 1c and its helper are lifted
verbatim. The real-path proof builds a stand-in for the container's view (the
checkout copied to a `/work/<alias>`-like directory, each launcher mount put
in place as a symlink, which git resolves to its real path as it reads a bind
mount) and runs the real `_ensure_run_repo` over it. The real image runs only
when LEERIE_TEST_CONTAINER_IMAGE names one (`nerdctl` on PATH).
"""
from __future__ import annotations

import os
import shlex
import shutil
import subprocess
from pathlib import Path

import pytest
from tests.conftest import PerRepoFields, per_repo, run_git_at
from tests.launcher_argv_extract import extract_run_argv

REPO_ROOT = Path(__file__).resolve().parent.parent
LAUNCHER = REPO_ROOT / "leerie"
RUN_ID = "r600alt0001"

_git = run_git_at


_STEP_1C_END = "  unset _alt_i _alt_repo _alt_common _alt _alt_ctr\nfi\n"
_STEP_1C_MOUNT = '"/work/${WORKSPACE_ALIASES[$_alt_i]}"'


def _step_1c() -> str:
    """The launcher's step 1c verbatim: the helper and the loop that fills
    ALTERNATE_MOUNTS."""
    src = LAUNCHER.read_text()
    start = src.index("ALTERNATE_MOUNTS=()\n")
    end = src.index(_STEP_1C_END, start)
    return src[start:end + len(_STEP_1C_END)]


def _launcher_mounts_of(repos: list[tuple[Path, str]],
                        runtime: str = "local") -> list[str]:
    """ALTERNATE_MOUNTS as step 1c leaves it for a workspace of `repos`
    ((checkout, its mount) each; the mounts share one parent, the launcher's
    `/work`, which a test may move), one argv word per element."""
    roots = {str(Path(m).parent) for _, m in repos}
    assert len(roots) == 1, roots
    step = _step_1c()
    assert step.count(_STEP_1C_MOUNT) == 1
    step = step.replace(_STEP_1C_MOUNT,
                        f'"{roots.pop()}/${{WORKSPACE_ALIASES[$_alt_i]}}"')
    arrays = ("WORKSPACE_PATHS=(" + " ".join(
        shlex.quote(str(u)) for u, _ in repos) + ")\nWORKSPACE_ALIASES=("
        + " ".join(shlex.quote(Path(m).name) for _, m in repos) + ")\n")
    script = (arrays + step
              + '\nprintf "%s\\0" "${ALTERNATE_MOUNTS[@]+"${ALTERNATE_MOUNTS[@]}"}"\n')
    r = subprocess.run(
        ["bash", "-c", script], env={**os.environ, "RUNTIME": runtime},
        capture_output=True, timeout=60, cwd="/")
    assert r.returncode == 0, r.stderr.decode()
    return [w for w in r.stdout.decode().split("\0") if w]


def _launcher_mounts(user: Path, mount: str,
                     runtime: str = "local") -> list[str]:
    """ALTERNATE_MOUNTS for a workspace of the one checkout `user`."""
    return _launcher_mounts_of([(user, mount)], runtime)


def _pairs(words: list[str]) -> list[tuple[str, str]]:
    """(host, container) of each `-v host:container:ro` in `words`."""
    assert words[::2] == ["-v"] * (len(words) // 2), words
    out = []
    for spec in words[1::2]:
        assert spec.endswith(":ro"), spec
        host, ctr = spec[:-len(":ro")].split(":")
        out.append((host, ctr))
    return out


def _repo(path: Path, text: str = "x\n") -> str:
    _git(path.parent, "init", "-q", "-b", "main", path.name)
    (path / "f").write_text(text)
    _git(path, "add", "f")
    _git(path, "-c", "user.email=t@x", "-c", "user.name=t", "commit",
         "-qm", "base")
    return _git(path, "rev-parse", "HEAD")


def _borrowing_clone(ref: Path, dest: Path) -> None:
    """A transport clone with `--reference`: every object stays in `ref`
    (a local-path clone would copy them and borrow nothing)."""
    _git(dest.parent, "clone", "-q", "--reference", str(ref),
         f"file://{ref}", dest.name)


def _alternates(repo_git: Path, text: str) -> None:
    (repo_git / "objects" / "info" / "alternates").write_text(text)


MOUNT = "/work/u"


# ------------------------------------------------------ mounts, by value

def test_a_reference_clone_mounts_the_borrowed_directory_at_its_own_path(
        tmp_path):
    ref = tmp_path / "ref"
    _repo(ref)
    user = tmp_path / "user"
    _borrowing_clone(ref, user)
    objs = str((ref / ".git" / "objects").resolve())
    assert _launcher_mounts(user, MOUNT) == ["-v", f"{objs}:{objs}:ro"]


def test_a_relative_entry_is_mounted_where_it_resolves_in_the_container(
        tmp_path):
    ref = tmp_path / "ref"
    _repo(ref)
    user = tmp_path / "user"
    _borrowing_clone(ref, user)
    # From user/.git/objects, three levels up is tmp_path on the host and
    # `/work` in the container.
    _alternates(user / ".git", "../../../ref/.git/objects\n")
    assert _git(user, "cat-file", "-t", "HEAD") == "commit"
    assert _pairs(_launcher_mounts(user, MOUNT)) == [
        (str((ref / ".git" / "objects").resolve()), "/work/ref/.git/objects")]


def test_each_repository_of_a_workspace_is_mounted_whole_at_its_own_mount(
        tmp_path):
    """Several repositories: each one's borrowed directories, the relative
    entries resolved against its own `/work/<alias>`, not another's."""
    for name in ("ref-a", "ref-b"):
        _repo(tmp_path / name)
    # api sits a level deeper on the host than its mount: four levels up
    # is tmp_path there and `/` in the container.
    app, api = tmp_path / "app", tmp_path / "nest" / "api"
    api.parent.mkdir()
    _borrowing_clone(tmp_path / "ref-a", app)
    _borrowing_clone(tmp_path / "ref-b", api)
    _alternates(app / ".git", "../../../ref-a/.git/objects\n")
    _alternates(api / ".git", "../../../../ref-b/.git/objects\n")
    for repo in (app, api):
        assert _git(repo, "cat-file", "-t", "HEAD") == "commit"
    assert _pairs(_launcher_mounts_of([(app, "/work/app"),
                                       (api, "/work/api")])) == [
        (str((tmp_path / "ref-a" / ".git" / "objects").resolve()),
         "/work/ref-a/.git/objects"),
        (str((tmp_path / "ref-b" / ".git" / "objects").resolve()),
         "/ref-b/.git/objects")]


def test_comments_blank_lines_and_a_quoted_entry_are_read_as_git_reads_them(
        tmp_path):
    ref = tmp_path / "r e\tf"
    _repo(ref)
    user = tmp_path / "user"
    _borrowing_clone(ref, user)
    objs = str((ref / ".git" / "objects").resolve())
    quoted = '"' + objs.replace("\t", "\\t") + '"'
    _alternates(user / ".git", f"# borrowed\n\n{quoted}\n")
    assert _git(user, "cat-file", "-t", "HEAD") == "commit"
    assert _pairs(_launcher_mounts(user, MOUNT)) == [(objs, objs)]


def test_a_borrowed_directory_that_borrows_in_turn_is_mounted_too(tmp_path):
    ref = tmp_path / "ref"
    _repo(ref)
    mid = tmp_path / "mid.git"
    _git(tmp_path, "init", "-q", "--bare", "mid.git")
    ref_objs = str((ref / ".git" / "objects").resolve())
    _alternates(mid, ref_objs + "\n")
    user = tmp_path / "user"
    _borrowing_clone(ref, user)
    _alternates(user / ".git", "../../../mid.git/objects\n")
    assert _git(user, "cat-file", "-t", "HEAD") == "commit"
    assert _pairs(_launcher_mounts(user, MOUNT)) == [
        (str((mid / "objects").resolve()), "/work/mid.git/objects"),
        (ref_objs, ref_objs)]


def test_a_submodule_that_borrows_is_mounted(tmp_path):
    sub = tmp_path / "sub"
    _repo(sub, "sub\n")
    top = tmp_path / "top"
    _repo(top)
    _git(top, "-c", "protocol.file.allow=always", "submodule", "add", "-q",
         f"file://{sub}", "s")
    _git(top, "-c", "user.email=t@x", "-c", "user.name=t", "commit", "-qm",
         "sub")
    user = tmp_path / "user"
    _git(tmp_path, "-c", "protocol.file.allow=always", "clone", "-q",
         f"file://{top}", "user")
    _git(user, "-c", "protocol.file.allow=always", "submodule", "update",
         "-q", "--init", "--reference", str(sub))
    objs = str((sub / ".git" / "objects").resolve())
    assert (user / ".git" / "modules" / "s" / "objects" / "info"
            / "alternates").read_text().strip() == objs
    assert _pairs(_launcher_mounts(user, MOUNT)) == [(objs, objs)]


def test_an_entry_inside_the_checkout_or_unresolvable_mounts_nothing(
        tmp_path):
    user = tmp_path / "user"
    _repo(user)
    _git(tmp_path, "init", "-q", "--bare", str(user / "inner.git"))
    _alternates(user / ".git", "../../inner.git/objects\n"
                f"{tmp_path / 'gone' / 'objects'}\n")
    assert _launcher_mounts(user, MOUNT) == []


def test_a_plain_clone_and_another_runtime_mount_nothing(tmp_path):
    ref = tmp_path / "ref"
    _repo(ref)
    plain = tmp_path / "plain"
    _git(tmp_path, "clone", "-q", f"file://{ref}", "plain")
    assert _launcher_mounts(plain, MOUNT) == []
    user = tmp_path / "user"
    _borrowing_clone(ref, user)
    # Fly/EC2 seed from a bundle made on the host, which reads them there.
    assert _launcher_mounts(user, MOUNT, runtime="fly") == []


def test_the_run_argv_passes_the_borrowed_directories():
    argv = extract_run_argv()
    assert '\n    ${ALTERNATE_MOUNTS[@]+"${ALTERNATE_MOUNTS[@]}"}\n' in argv
    # Step 1c runs before the argv is built, at top level.
    src = LAUNCHER.read_text()
    assert src.index("ALTERNATE_MOUNTS=()\n") < src.index(argv)


# ------------------------------------------- the real path: run repository

class _St(PerRepoFields):
    def __init__(self, user: Path, run_dir: Path):
        self.repo_root = user
        self.run_dir = run_dir
        self.run_id = run_dir.name
        self.data: dict = per_repo(working_branch="main")

    def save(self) -> None:
        pass


def _container_view(tmp_path: Path, user: Path,
                    mounts: list[tuple[str, str]]) -> Path:
    """A stand-in for the container: `<root>/work/u` is the checkout, and
    each launcher mount's container path (relative to `/`) is a link to its
    host source. Git resolves a link to its real path, as it reads a bind
    mount."""
    root = tmp_path / "ctr"
    work = root / "work" / "u"
    shutil.copytree(user, work, symlinks=True)
    for host, ctr in mounts:
        target = root / ctr.lstrip("/")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.symlink_to(host)
    return work


def _borrowing_checkout(tmp_path: Path) -> tuple[Path, str]:
    """A checkout whose every object is in `host/ref`, borrowed through a
    relative entry that leaves the checkout."""
    host = tmp_path / "host"
    host.mkdir()
    sha = _repo(host / "ref")
    user = host / "u"
    _borrowing_clone(host / "ref", user)
    _alternates(user / ".git", "../../../ref/.git/objects\n")
    assert not any((user / ".git" / "objects" / "pack").iterdir())
    return user, sha


def test_the_run_repository_is_built_from_a_borrowing_checkout(
        leerie, tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
    user, sha = _borrowing_checkout(tmp_path)
    work_root = tmp_path / "ctr" / "work"
    mounts = _pairs(_launcher_mounts(user, str(work_root / "u")))
    # The mount maps the host's borrowed directory to where the relative
    # entry resolves beside the stand-in checkout.
    assert mounts == [(str((tmp_path / "host" / "ref" / ".git"
                            / "objects").resolve()),
                       str(work_root / "ref" / ".git" / "objects"))]
    work = _container_view(tmp_path, user,
                           [(h, str(Path(c).relative_to(tmp_path / "ctr")))
                            for h, c in mounts])
    run_dir = tmp_path / "state" / "runs" / RUN_ID
    run_dir.mkdir(parents=True)
    repo = leerie._ensure_run_repo(_St(work, run_dir))
    at = ["--git-dir", str(repo)]
    assert _git(tmp_path, *at, "rev-parse",
                f"{leerie._USER_HEAD_REF}^{{commit}}") == sha
    assert _git(tmp_path, *at, "rev-parse", "refs/heads/main") == sha
    # Self-contained: the objects were copied, nothing is borrowed.
    assert not (repo / "objects" / "info" / "alternates").exists()
    assert _git(tmp_path, *at, "cat-file", "-p", f"{sha}:f") == "x"


def test_without_the_mounts_the_run_repository_cannot_be_built(
        leerie, tmp_path, monkeypatch):
    """The control: the same stand-in with only the checkout fails as #600
    reported (its message cut before git's "not our ref"), so the test
    above is not passing by accident."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
    user, _sha = _borrowing_checkout(tmp_path)
    work = _container_view(tmp_path, user, [])
    run_dir = tmp_path / "state" / "runs" / RUN_ID
    run_dir.mkdir(parents=True)
    with pytest.raises(leerie.RunRepoError,
                       match="unable to normalize alternate object path"):
        leerie._ensure_run_repo(_St(work, run_dir))


@pytest.mark.skipif(not os.environ.get("LEERIE_TEST_CONTAINER_IMAGE")
                    or shutil.which("nerdctl") is None,
                    reason="set LEERIE_TEST_CONTAINER_IMAGE to a leerie image")
def test_the_real_container_fetches_from_a_borrowing_checkout(tmp_path):
    """The real image: the checkout at `/work/u:ro` plus step 1c's mounts,
    the creation fetch after the entry's rootless privilege drop."""
    image = os.environ["LEERIE_TEST_CONTAINER_IMAGE"]
    ref = tmp_path / "ref"
    sha = _repo(ref)
    user = tmp_path / "user"
    _borrowing_clone(ref, user)
    for p in [tmp_path, *tmp_path.rglob("*")]:
        p.chmod(p.stat().st_mode | 0o055)
    inner = ('u=$(id -u leerie); g=$(id -g leerie); mkdir -m 777 /tmp/r; '
             'unshare --user --map-user="$u" --map-group="$g" sh -c '
             '\'git init -q --bare /tmp/r/r.git && git --git-dir /tmp/r/r.git'
             ' fetch -q /work/u "+HEAD:refs/leerie/user-head" && '
             'echo "GOT $(git --git-dir /tmp/r/r.git rev-parse '
             'refs/leerie/user-head)"\'')
    rootless = Path(f"/run/user/{os.getuid()}/containerd-rootless/child_pid")
    sec = (["--security-opt", "seccomp=unconfined"]
           if rootless.is_file() else [])
    r = subprocess.run(
        ["nerdctl", "run", "--rm", *sec, "--entrypoint", "bash",
         "-v", f"{user}:{MOUNT}:ro", *_launcher_mounts(user, MOUNT),
         image, "-c", inner],
        capture_output=True, text=True, timeout=300)
    assert f"GOT {sha}" in r.stdout, r.stdout + r.stderr
