"""A remote image is found by what it is built from (DESIGN §6½ *A remote
image is found by what it is built from*; #1265).

A machine on Fly or EC2 runs the code baked into its image. Fly's tag was
`<app>:<version>`, so after an edit between two releases a launch started its
machine on the code of the first push; and both runtimes built from the live
checkout, minutes after the launch had named its code.

Every case here runs the real steps on a small install: the launcher's
snapshot and Fly blocks, build-push.sh, ec2-ami.sh. Only the outside is a
stand-in: `flyctl` (it keeps what its build context holds), the registry's
answer, `aws` and `ssh`.
"""
from __future__ import annotations

import re
import shutil
import subprocess
import tarfile
from pathlib import Path

import pytest

import tests.test_ec2_ensure_ami as ec2
from tests.conftest import init_git_repo, run_bash, run_git_out
from tests.fly_stub import make_fake_flyctl
from tests.launcher_argv_extract import launch_helpers_span
from tests.repo_image_block_extract import extract_block

REPO_ROOT = Path(__file__).resolve().parent.parent
LAUNCHER = REPO_ROOT / "leerie"
VERSION = "9.9.9"
CODE = "orchestrator/leerie.py"
INPUTS = ("Dockerfile", "requirements.txt", CODE, "scripts/a-script.sh",
          "prompts/planner.md", ".claude-plugin/plugin.json")


def _install(tmp_path: Path) -> Path:
    """A leerie install: every input of the image, and the real scripts a
    remote launch runs."""
    inst = tmp_path / "install"
    shutil.copytree(REPO_ROOT / "scripts", inst / "scripts",
                    ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy(REPO_ROOT / "fly.toml", inst)
    for rel in INPUTS:
        (inst / rel).parent.mkdir(parents=True, exist_ok=True)
        (inst / rel).write_text(f"# {rel}, as released\n")
    (inst / ".claude-plugin/plugin.json").write_text(
        f'{{\n  "name": "leerie",\n  "version": "{VERSION}"\n}}\n')
    (inst / ".gitignore").write_text(".DS_Store\n")
    # The registry's answer for a pushed tag: a digest of the tag's name.
    (inst / "scripts/remote/registry_image.py").write_text(
        "import hashlib, sys\n"
        "print('sha256:' + hashlib.sha256(sys.argv[2].encode()).hexdigest())\n")
    return init_git_repo(inst)


def _commit(inst: Path) -> None:
    run_git_out(inst, "add", "-A")
    run_git_out(inst, "commit", "-q", "-m", "x")


def _flyctl(tmp_path: Path) -> Path:
    """`flyctl`: the app exists, and `deploy` keeps its build context under
    its image label."""
    bindir = tmp_path / "bin"
    if not bindir.exists():
        bindir.mkdir()
        make_fake_flyctl(bindir, (
            'if [ "$SUB" = apps ]; then echo \'[{"Name": "testapp"}]\'; fi\n'
            'if [ "$FIRST" = deploy ]; then\n'
            f'  echo "$l" >> "{tmp_path}/pushes"\n'
            f'  mkdir -p "{tmp_path}/built"\n'
            f'  cp -R . "{tmp_path}/built/$l"\n'
            "fi\nexit 0\n"),
            extra_preamble='FIRST="$1"; for l in "$@"; do :; done\n')
    return bindir


def _launch_env(tmp_path: Path) -> dict[str, str]:
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    return {"PATH": f"{_flyctl(tmp_path)}:/usr/bin:/bin", "HOME": str(home),
            "TMPDIR": str(tmp_path), "GIT_CEILING_DIRECTORIES": str(tmp_path),
            "LEERIE_FLY_APP": "testapp"}


def _launch(tmp_path: Path, inst: Path, *, then: str = "") -> dict[str, str]:
    """One Fly launch, from its snapshot of the install to the image its
    machine starts from; `then` is bash run right after the snapshot, as an
    edit made while the launch works would land."""
    src = LAUNCHER.read_text()
    job = src[src.index('_BUILD_JOB_PID=""\n_build_job() {'):]
    job = job[:job.index("\n}\n", job.index("_build_job_end() {")) + 3]
    script = (
        "set -euo pipefail\n"
        f'LEERIE_REPO="{inst}"; RUNTIME=fly\n'
        "LEERIE_VERSION=\"$(awk -F'\"' '/\"version\"/ {print $4; exit}' "
        '"$LEERIE_REPO/.claude-plugin/plugin.json")"\n'
        '. "$LEERIE_REPO/scripts/remote/_log.sh"\n'
        '. "$LEERIE_REPO/scripts/leerie-source.sh"\n'
        + extract_block(src, "# --- the leerie code this launch runs ---",
                        "# --- refuse a command line before any image step")
        + f'\n_code_dir="$_code_snapshot"\n{then}\n'
        + launch_helpers_span() + job
        + extract_block(src, "# --- remote: resolve Fly.io image tag ---",
                        "\n# --- run ---")
        + '\ntag="$(resolve_fly_image_tag)"\nensure_image "$tag"\n'
        'printf "%s\\n" "$tag" "$FLY_IMAGE_REF" "$LEERIE_COMMIT"\n')
    r = subprocess.run(["/bin/bash", "-c", script], env=_launch_env(tmp_path),
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr
    tag, ref, commit = r.stdout.splitlines()[-3:]
    return {"tag": tag, "ref": ref, "commit": commit}


def _pushes(tmp_path: Path) -> list[str]:
    log = tmp_path / "pushes"
    return log.read_text().splitlines() if log.exists() else []


def _built(tmp_path: Path, launch: dict[str, str], rel: str) -> str:
    """What the image the launch's machine starts from was built with."""
    label = launch["tag"].rsplit(":", 1)[1]
    return (tmp_path / "built" / label / rel).read_text()


@pytest.mark.parametrize("committed", [True, False])
@pytest.mark.parametrize("rel", INPUTS)
def test_an_edit_between_releases_runs_in_the_next_machine(
        tmp_path, rel, committed):
    """The issue's sequence, for every input: launch, change one file (no
    release), launch again. The second machine starts from an image built
    with the change; a third launch builds nothing; and the first code is
    still found under the first tag."""
    inst = _install(tmp_path)
    first = _launch(tmp_path, inst)
    released = (inst / rel).read_text()
    edited = released.replace("leerie", "leerie2") + "\n"
    (inst / rel).write_text(edited)
    if committed:
        _commit(inst)
    second = _launch(tmp_path, inst)
    assert _built(tmp_path, second, rel) == edited
    assert second["ref"] != first["ref"]
    assert len(_pushes(tmp_path)) == 2
    assert _launch(tmp_path, inst)["ref"] == second["ref"]
    (inst / rel).write_text(released)
    assert _launch(tmp_path, inst)["ref"] == first["ref"]
    assert len(_pushes(tmp_path)) == 2
    assert first["tag"].startswith(f"registry.fly.io/testapp:{VERSION}-")


def test_a_script_that_became_executable_is_another_image(tmp_path):
    """COPY keeps the executable bit, so it is an input too."""
    inst = _install(tmp_path)
    first = _launch(tmp_path, inst)
    (inst / "scripts/a-script.sh").chmod(0o755)
    assert _launch(tmp_path, inst)["ref"] != first["ref"]


def test_an_edit_made_while_the_launch_works_is_the_next_launchs(tmp_path):
    """The image is built from the launch's snapshot, never the checkout: an
    edit after the snapshot is not in the image, whose tag and LEERIE_COMMIT
    name the code before it. The next launch builds the edit."""
    inst = _install(tmp_path)
    before = (inst / CODE).read_text()
    first = _launch(tmp_path, inst,
                    then=f'echo "# edited meanwhile" >> "$LEERIE_REPO/{CODE}"')
    assert _built(tmp_path, first, CODE) == before
    assert first["commit"] == run_git_out(inst, "rev-parse", "--short", "HEAD")
    second = _launch(tmp_path, inst)
    assert _built(tmp_path, second, CODE) == before + "# edited meanwhile\n"
    assert "-dirty." in second["commit"]


def _build_push(tmp_path: Path, inst: Path, *args: str
                ) -> subprocess.CompletedProcess:
    return subprocess.run(
        [str(inst / "scripts/remote/build-push.sh"), "--push", *args],
        env=_launch_env(tmp_path), cwd=tmp_path, capture_output=True, text=True,
        timeout=60)


def test_build_push_publishes_the_tag_a_launch_looks_for(tmp_path):
    """An operator who publishes by hand (--no-auto-publish) pushes under the
    tag a launch of the same checkout resolves, edits included and a file git
    ignores left out; nothing of the snapshot it took stays."""
    inst = _install(tmp_path)
    (inst / CODE).write_text("# edited\n")
    (inst / "scripts/.DS_Store").write_text("junk")
    r = _build_push(tmp_path, inst)
    assert r.returncode == 0, r.stderr
    launched = _launch(tmp_path, inst)
    label = launched["tag"].rsplit(":", 1)[1]
    assert _pushes(tmp_path) == [label, label]
    assert f"image tag:    {launched['tag']}\n" in r.stdout
    assert _built(tmp_path, launched, CODE) == "# edited\n"
    assert not (tmp_path / "built" / label / "scripts/.DS_Store").exists()
    assert not list(tmp_path.glob("leerie-source.*"))


@pytest.mark.parametrize("args", [
    ("--dockerfile", "/x/Dockerfile"), ("--context", "bin"),
    ("--build-arg", "BASE_IMAGE=x")])
def test_build_push_refuses_the_default_tag_for_another_build(tmp_path, args):
    """The default tag names leerie's own image; a build of anything else
    under it would be found by every later launch."""
    r = _build_push(tmp_path, _install(tmp_path), *args)
    assert r.returncode == 1
    assert "need --tag" in r.stderr
    assert _pushes(tmp_path) == []


def _ami_script(inst: Path) -> Path:
    return inst / "scripts/remote/ec2-ami.sh"


def _ami_hash(inst: Path, env: dict[str, str]) -> str:
    r = run_bash(f"source {_ami_script(inst)}; ec2_ami_source_hash", env=env)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def test_an_ami_holds_the_files_its_tag_names(tmp_path, monkeypatch):
    """The checkout is edited while the bake instance boots: what is shipped
    is what was hashed, so no later launch finds that edit under the hash of
    the code before it."""
    inst = _install(tmp_path)
    before = (inst / CODE).read_text()
    edit = f'echo "# edited meanwhile" >> "{inst / CODE}"'
    hang = '  "ec2 run-instances")\n'
    count = 'n=$(wc -c | tr -d " "); echo "$n" >> "$T/ssh_stdin_bytes"\n'
    assert hang in ec2.AWS and count in ec2.SSH
    monkeypatch.setattr(ec2, "AWS", ec2.AWS.replace(hang, f"{hang}    {edit}\n"))
    monkeypatch.setattr(ec2, "SSH", ec2.SSH.replace(
        count, 'case "$*" in *"tar -xzC"*) cat > "$T/shipped.tgz" ;; '
               "*) cat >/dev/null ;; esac\n"))
    r = subprocess.run(
        ["bash", "-c", f"source {_ami_script(inst)}; ensure_ami"],
        capture_output=True, text=True, stdin=subprocess.DEVNULL,
        env=ec2._ensure_ami_env(tmp_path, TMPDIR=str(tmp_path)), timeout=120)
    assert r.returncode == 0, r.stderr
    assert r.stdout == "ami-baked\n"
    assert (inst / CODE).read_text() == before + "# edited meanwhile\n"
    shipped = tmp_path / "shipped"
    with tarfile.open(tmp_path / "shipped.tgz") as t:
        t.extractall(shipped, filter="data")
    assert (shipped / CODE).read_text() == before
    tagged = re.search(r"ResourceType=image,Tags=.*?source-hash,Value=(\w+)",
                       (tmp_path / "calls").read_text()).group(1)
    assert tagged == _ami_hash(inst, {"LEERIE_EC2_AMI_ROOT": str(shipped)})
    assert not list(tmp_path.glob("leerie-ami.*"))


def test_a_file_git_ignores_does_not_make_prune_delete_the_current_ami(
        tmp_path):
    """`leerie prune` keeps the AMI whose hash is the install's. It has no
    launch's snapshot, and must still name the AMI a launch would."""
    inst = _install(tmp_path)
    env = {"TMPDIR": str(tmp_path)}
    launchs = tmp_path / "launchs"
    launchs.mkdir()
    r = run_bash(f'source {_ami_script(inst)}; '
                 f'_snapshot_leerie_code "{inst}" "{launchs}"', env=env)
    assert r.returncode == 0, r.stderr
    (inst / "scripts/.DS_Store").write_text("junk")
    launch_hash = _ami_hash(inst, {"LEERIE_EC2_AMI_ROOT": str(launchs)})
    assert re.fullmatch("[0-9a-f]{64}", launch_hash)
    assert _ami_hash(inst, env) == launch_hash


def test_a_missing_input_is_no_key(tmp_path):
    inst = _install(tmp_path)
    (inst / "requirements.txt").unlink()
    r = run_bash(f'source {inst}/scripts/leerie-source.sh; '
                 f'leerie_source_key "{inst}"; echo "rc=$?"')
    assert r.stdout == "rc=1\n"
    assert "requirements.txt" in r.stderr


@pytest.mark.repo_guard
def test_every_file_the_dockerfile_copies_is_an_input():
    """The converse of the key: a file the image is built from that
    LEERIE_SOURCE_PATHS lacks would fail every remote build."""
    r = run_bash(f'source {REPO_ROOT}/scripts/leerie-source.sh; '
                 'printf "%s\\n" "${LEERIE_SOURCE_PATHS[@]}"')
    paths = r.stdout.splitlines()
    text = (REPO_ROOT / "Dockerfile").read_text()
    copied = [words[-2].rstrip("/")
              for words in (line.split() for line in
                            re.findall(r"^(?:COPY|ADD) .*$", text, re.M))
              if not any(w.startswith("--from=") for w in words)]
    assert "requirements.txt" in copied and "scripts" in copied
    assert [c for c in copied if c.split("/")[0] not in paths] == []
    assert {p for p in paths if p != "Dockerfile"} == \
        {c.split("/")[0] for c in copied}
