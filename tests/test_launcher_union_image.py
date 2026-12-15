"""The union image at N>1 (DESIGN §6 *The union image*; IMPLEMENTATION §0.5
*Stage 3*, **Union image**): the launcher's per-repo image block, run with
more than one repository (no USER_REPO), as the launch runs it.

Every repository's setup_packages go into the image sorted and
deduplicated; two repositories with their own `.leerie/Dockerfile` stop the
launch naming both; one such Dockerfile is the image's own Dockerfile,
built from that repository's committed tree, with the other repositories'
packages installed on top of it (its own setup_packages is not read, as at
N=1), and both are the image's identity. Whether a repository's
`.leerie/Dockerfile` is its own is N=1's rule: the whole sentinel line. Nothing is
logged as "base image". Same bash harness as test_launcher_per_repo_image.py
(stub nerdctl, the launcher's own block extracted verbatim)."""
from __future__ import annotations

import hashlib
import re
import subprocess
from pathlib import Path

from tests.committed_tree import commit_tree
from tests.conftest import run_git_out
from tests.repo_image_block_extract import (BUILT_DOCKERFILE,
                                            NERDCTL_IMAGE_INSPECT_STUB)
from tests.repo_image_block_extract import extract_block as _extract_block
from tests.test_launcher_per_repo_image import _HARNESS_PREFIX

REPO_ROOT = Path(__file__).resolve().parent.parent
# The launcher's image layout tag, read rather than pinned: a layout bump
# changes every tag, not what this file asserts about them.
LAYOUT = re.search(r'^REPO_IMAGE_LAYOUT="([^"]+)"',
                   (REPO_ROOT / "leerie").read_text(), re.M).group(1)

# The wrap build's Dockerfile (`-f <build dir>/wrap/Dockerfile`), copied to
# $WRAP_OUT before the launch removes its build directory.
_WRAP_CAPTURE = r'''
eval "$(declare -f _stub_build_done | /usr/bin/sed '1s/^_stub_build_done/_k_orig_build_done/')"
_stub_build_done() {
  local _a _prev=""
  for _a in "$@"; do
    case "$_prev:$_a" in
      -f:*/wrap/Dockerfile) [ -z "${WRAP_OUT:-}" ] || /usr/bin/cp "$_a" "$WRAP_OUT" ;;
    esac
    _prev="$_a"
  done
  _k_orig_build_done "$@"
}
'''


def _launch(tmp_path: Path, repos: dict[str, dict[str, str]],
            body: str = "true",
            commit_leerie: tuple[str, ...] = ()) -> subprocess.CompletedProcess:
    """Run the launcher's image block with one checkout per alias in
    `repos` (alias -> {relative path: content}), committed, `.leerie/`
    left untracked as the operator's but in the aliases `commit_leerie`
    names, whose `.leerie/` is committed too."""
    aliases, paths = [], []
    for alias, files in sorted(repos.items()):
        root = tmp_path / alias
        for rel, text in files.items():
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text(text)
        root.mkdir(exist_ok=True)
        commit_tree(root)
        if alias in commit_leerie:
            run_git_out(root, "add", "-f", ".leerie")
            run_git_out(root, "commit", "-qm", "leerie",
                        config=("user.email=t@t", "user.name=t",
                                "commit.gpgsign=false"))
        aliases.append(alias)
        paths.append(str(root))
    state = tmp_path / "state"
    state.mkdir(exist_ok=True)
    block = _extract_block((REPO_ROOT / "leerie").read_text(),
                           "# --- per-repo derived image (local nerdctl) ",
                           "\n# --- assemble auth/config mounts")
    workspace = (
        'USER_REPO=""\n'
        f'WORKSPACE_ALIASES=({" ".join(aliases)})\n'
        "WORKSPACE_PATHS=(" + " ".join(f"'{p}'" for p in paths) + ")\n")
    script = (_HARNESS_PREFIX + workspace + NERDCTL_IMAGE_INSPECT_STUB
              + _WRAP_CAPTURE + block + "\n" + body)
    env = {"PATH": "/usr/bin:/bin:/usr/local/bin", "HOME": str(tmp_path),
           "TMPDIR": str(tmp_path), "LEERIE_VERSION": "0.99.test",
           "IMAGE_TAG": "leerie:0.99.test",
           "LEERIE_STATE_HOST_DIR": str(state),
           "NERDCTL_INSPECT_RC": "1", "NERDCTL_BUILD_RC": "0",
           "FAKE_GIT_REMOTE": "",
           "FIRST_BUILD_OUT": str(tmp_path / "first-build.Dockerfile"),
           "WRAP_OUT": str(tmp_path / "wrap.Dockerfile")}
    return subprocess.run(["bash", "-c", script], env=env,
                          capture_output=True, text=True)


# After the launch's block (which removed its build directory): prepares the
# same image again and prints its tag and what its build context holds.
_PREPARED = ('_repo_image_prepare; echo "PREPARED $REPO_IMAGE_TAG '
             '$(cd "$_REPO_BUILD_CTX" && echo $(/usr/bin/find . -type f '
             '-printf "%P\\n" | /usr/bin/sort))"; _repo_build_done')

OWN_DF = "ARG BASE_IMAGE\nFROM $BASE_IMAGE\nCOPY marker.txt /marker.txt\n"


def test_setup_packages_are_unioned_sorted_and_deduplicated(tmp_path):
    r = _launch(tmp_path, {
        "web": {".leerie/config.toml": 'setup_packages = "zlib1g-dev, curl"\n'},
        "api": {".leerie/config.toml": 'setup_packages = "curl,bash"\n'},
    }, BUILT_DOCKERFILE)
    assert r.returncode == 0, r.stderr
    assert ("the image holds the union of their setup_packages "
            "(bash,curl,zlib1g-dev)") in r.stderr
    # The generated Dockerfile installs each once, in sorted order.
    lines = [ln.strip() for ln in r.stdout.splitlines()]
    pkgs = [ln.rstrip(" \\") for ln in lines
            if ln.rstrip(" \\") in ("bash", "curl", "zlib1g-dev")]
    assert pkgs == ["bash", "curl", "zlib1g-dev"], r.stdout
    assert "base image" not in r.stderr


def test_two_own_dockerfiles_stop_the_launch_naming_both(tmp_path):
    r = _launch(tmp_path, {
        "api": {".leerie/Dockerfile": OWN_DF, "marker.txt": "a\n"},
        "web": {".leerie/Dockerfile": OWN_DF, "marker.txt": "w\n"},
    }, "echo reached-the-end")
    assert r.returncode == 1
    assert "more than one repository has its own .leerie/Dockerfile (api,web)" \
        in r.stderr
    assert "reached-the-end" not in r.stdout
    assert not (tmp_path / "first-build.Dockerfile").exists()


def test_one_own_dockerfile_is_the_build_input_with_the_union_on_top(tmp_path):
    """web's own Dockerfile is what the first build is given, from web's
    committed tree (its COPY source exists only there: built from api's tree
    the context export fails); the other repositories' packages are
    installed on top in the worker stage, web's own setup_packages
    (zlib1g-dev) not read, as at N=1; the image's identity carries both."""
    web_df = OWN_DF + "# web's own\n"
    r = _launch(tmp_path, {
        "api": {".leerie/config.toml": 'setup_packages = "curl, bash"\n'},
        "web": {".leerie/Dockerfile": web_df, "marker.txt": "w\n",
                ".leerie/config.toml": 'setup_packages = "zlib1g-dev,curl"\n'},
    }, 'echo "TAG=$REPO_IMAGE_TAG"')
    assert r.returncode == 0, r.stderr
    assert (tmp_path / "first-build.Dockerfile").read_text() == web_df
    wrap = (tmp_path / "wrap.Dockerfile").read_text().splitlines()
    apt = ('RUN ["/bin/sh", "-c", "apt-get update && apt-get install -y '
           '--no-install-recommends bash curl && rm -rf '
           '/var/lib/apt/lists/*"]')
    assert apt in wrap, wrap
    assert not any("zlib1g-dev" in ln for ln in wrap), wrap
    # Installed in the worker stage, on top of the repository's build.
    assert wrap.index("FROM leerie-worker AS leerie-stage") < wrap.index(apt)
    assert ("the image is built from web's own .leerie/Dockerfile, with the "
            "union of the setup_packages of the other repositories "
            "(bash,curl) installed on top") in r.stderr
    assert ("note: repository 'web': its own .leerie/Dockerfile is built as "
            "written; its .leerie/config.toml's setup_packages is not read "
            "while it is there") in r.stderr
    assert "base image" not in r.stderr
    assert "generating the repository image's Dockerfile" not in r.stderr
    tag = next(ln[4:] for ln in r.stdout.splitlines() if ln.startswith("TAG="))
    key = tag.split("/", 1)[1].split(":", 1)[0]
    record = (tmp_path / "state" / "host" / "image-records" / key).read_text()
    inputs = record.split()[0]
    df_sha = hashlib.sha256(web_df.encode()).hexdigest()
    assert re.fullmatch(rf"{re.escape(LAYOUT)}:.*:{df_sha}:[0-9a-f]{{64}}"
                        r":bash,curl", inputs), inputs
    assert hashlib.sha256(inputs.encode()).hexdigest()[:12] == key


def test_one_own_dockerfile_and_no_packages_adds_nothing(tmp_path):
    web_df = OWN_DF
    r = _launch(tmp_path, {
        "api": {"README": "a\n"},
        "web": {".leerie/Dockerfile": web_df, "marker.txt": "w\n"},
    }, 'echo "TAG=$REPO_IMAGE_TAG"')
    assert r.returncode == 0, r.stderr
    assert (tmp_path / "first-build.Dockerfile").read_text() == web_df
    assert "apt-get" not in (tmp_path / "wrap.Dockerfile").read_text()
    tag = next(ln[4:] for ln in r.stdout.splitlines() if ln.startswith("TAG="))
    key = tag.split("/", 1)[1].split(":", 1)[0]
    record = (tmp_path / "state" / "host" / "image-records" / key).read_text()
    # The N=1 shape: "...:<dockerfile sha>:<context sha>", nothing after.
    df_sha = hashlib.sha256(web_df.encode()).hexdigest()
    assert re.fullmatch(rf"{re.escape(LAYOUT)}:.*:{df_sha}:[0-9a-f]{{64}}",
                        record.split()[0]), record


def test_a_bad_package_name_names_its_repository(tmp_path):
    r = _launch(tmp_path, {
        "api": {".leerie/config.toml": 'setup_packages = "curl"\n'},
        "web": {".leerie/config.toml": 'setup_packages = "curl && rm"\n'},
    }, "echo reached-the-end")
    assert r.returncode == 1
    assert ("repository 'web': .leerie/config.toml's setup_packages holds "
            "'&&', which is not a Debian package name") in r.stderr
    assert "reached-the-end" not in r.stdout


def test_no_inputs_logs_no_base_image(tmp_path):
    r = _launch(tmp_path, {"api": {"README": "a\n"}, "web": {"README": "w\n"}},
                'echo "TAG=[$REPO_IMAGE_TAG]"')
    assert r.returncode == 0, r.stderr
    assert "TAG=[]" in r.stdout
    assert "base image" not in r.stderr
    assert "no repository declares setup_packages" in r.stderr


def test_the_union_alone_is_generated_and_is_the_images_identity(tmp_path):
    """No repository's own Dockerfile: leerie generates one Dockerfile
    installing the union, the log names the packages as the union of the
    workspace's repositories', and the image's inputs are N=1's shape over
    the generated bytes (no `:<packages>` suffix: they are in the
    Dockerfile)."""
    r = _launch(tmp_path, {
        "api": {".leerie/config.toml": 'setup_packages = "curl, bash"\n'},
        "web": {".leerie/config.toml": 'setup_packages = "zlib1g-dev,curl"\n'},
    }, 'echo "TAG=$REPO_IMAGE_TAG"')
    assert r.returncode == 0, r.stderr
    assert ("generating the run's image Dockerfile from the union of the "
            "workspace's repositories' setup_packages (bash,curl,zlib1g-dev)"
            ) in r.stderr
    assert "from .leerie/config.toml (setup_packages=" not in r.stderr
    built = (tmp_path / "first-build.Dockerfile").read_bytes()
    pkgs = [ln.strip().rstrip(" \\") for ln in built.decode().splitlines()
            if ln.strip().rstrip(" \\") in ("bash", "curl", "zlib1g-dev")]
    assert pkgs == ["bash", "curl", "zlib1g-dev"], built
    tag = next(ln[4:] for ln in r.stdout.splitlines() if ln.startswith("TAG="))
    key = tag.split("/", 1)[1].split(":", 1)[0]
    record = (tmp_path / "state" / "host" / "image-records" / key).read_text()
    inputs = record.split()[0]
    df_sha = hashlib.sha256(built).hexdigest()
    assert re.fullmatch(rf"{re.escape(LAYOUT)}:.*:{df_sha}:[0-9a-f]{{64}}",
                        inputs), inputs
    assert hashlib.sha256(inputs.encode()).hexdigest()[:12] == key


def test_a_bad_package_name_beside_an_own_dockerfile_is_not_read(tmp_path):
    """The repository with its own Dockerfile contributes no setup_packages,
    so a word there that is no package name is never checked (as at N=1)
    and never reaches an apt line."""
    r = _launch(tmp_path, {
        "api": {".leerie/config.toml": 'setup_packages = "curl"\n'},
        "web": {".leerie/Dockerfile": OWN_DF, "marker.txt": "w\n",
                ".leerie/config.toml": 'setup_packages = "curl && rm"\n'},
    }, "echo reached-the-end")
    assert r.returncode == 0, r.stderr
    assert "reached-the-end" in r.stdout
    assert "not a Debian package name" not in r.stderr
    wrap = (tmp_path / "wrap.Dockerfile").read_text()
    assert ("apt-get install -y --no-install-recommends curl && rm -rf "
            "/var/lib/apt/lists/*") in wrap, wrap


SENTINEL = ("# leerie-generated: do not edit (regenerated from "
            ".leerie/config.toml)")


def test_a_committed_generated_copy_stops_the_launch_naming_it(tmp_path):
    """N=1's rule per repository: a committed `.leerie/Dockerfile` whose first
    line is the whole sentinel stops the launch, naming the repository."""
    r = _launch(tmp_path, {
        "api": {".leerie/config.toml": 'setup_packages = "curl"\n'},
        "web": {".leerie/Dockerfile": SENTINEL + "\n" + OWN_DF},
    }, "echo reached-the-end", commit_leerie=("web",))
    assert r.returncode == 1, r.stderr
    assert "reached-the-end" not in r.stdout
    assert ("error: repository 'web': .leerie/Dockerfile is committed, and its "
            "first line is leerie's mark") in r.stderr, r.stderr


def test_an_untracked_generated_copy_is_not_read_and_said(tmp_path):
    """An untracked marked copy is not the repository's own: warned about,
    and that repository's setup_packages joins the union."""
    r = _launch(tmp_path, {
        "api": {".leerie/config.toml": 'setup_packages = "curl"\n'},
        "web": {".leerie/Dockerfile": SENTINEL + "\nRUN echo stale\n",
                ".leerie/config.toml": 'setup_packages = "bash"\n'},
    }, BUILT_DOCKERFILE)
    assert r.returncode == 0, r.stderr
    assert ("is a file an earlier leerie generated; it is not read"
            ) in r.stderr, r.stderr
    assert "the image holds the union of their setup_packages (bash,curl)" \
        in r.stderr
    assert "RUN echo stale" not in r.stdout


def test_a_first_line_only_starting_like_the_mark_is_an_own_dockerfile(
        tmp_path):
    """The whole sentinel line decides, not its prefix: a Dockerfile whose
    first line merely starts `# leerie-generated: ` is the repository's own,
    so two of them are two own Dockerfiles and stop the launch."""
    mine = "# leerie-generated: no, mine\n" + OWN_DF
    r = _launch(tmp_path, {
        "api": {".leerie/Dockerfile": OWN_DF, "marker.txt": "a\n"},
        "web": {".leerie/Dockerfile": mine, "marker.txt": "w\n"},
    }, "echo reached-the-end")
    assert r.returncode == 1, r.stderr
    assert "more than one repository has its own .leerie/Dockerfile (api,web)" \
        in r.stderr


def test_the_unions_image_reads_no_repositorys_tree(tmp_path):
    """A Dockerfile generated from the union belongs to no repository, so no
    repository's files reach its context or its key (#1270: the first in alias
    order stood in for the missing one, and its `.dockerignore` named the
    run's image). Its tag is the same whichever repository commits one."""
    cfg = {".leerie/config.toml": 'setup_packages = "curl"\n', "a.txt": "a\n"}
    ignore = {**cfg, ".dockerignore": "*\n"}
    seen = {}
    for name, api, web in (("none", cfg, cfg), ("first", ignore, cfg),
                           ("second", cfg, ignore)):
        (tmp_path / name).mkdir()
        r = _launch(tmp_path / name, {"api": api, "web": web}, _PREPARED)
        assert r.returncode == 0, r.stderr
        seen[name] = r.stdout.split("PREPARED ", 1)[1].splitlines()[0]
    tag, _, context = seen["none"].partition(" ")
    assert tag.startswith("leerie-repo/"), seen
    assert context == "", seen
    assert set(seen.values()) == {seen["none"]}, seen


def test_one_repositorys_dockerignore_is_in_its_own_images_context(tmp_path):
    """The control: the image's own repository's tree is read."""
    r = _launch(tmp_path, {
        "api": {".leerie/config.toml": 'setup_packages = "curl"\n',
                ".dockerignore": "api\n"},
        "web": {".leerie/Dockerfile": OWN_DF, "marker.txt": "w\n",
                ".dockerignore": "web\n"}}, _PREPARED)
    assert r.returncode == 0, r.stderr
    assert r.stdout.split("PREPARED ", 1)[1].splitlines()[0].split()[1:] == [
        ".dockerignore", "marker.txt"], r.stdout
