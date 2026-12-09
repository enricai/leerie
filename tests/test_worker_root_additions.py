"""A repository image costs its own additions, not another copy of leerie's
base (DESIGN §6 *A repository image costs its own additions, not another copy
of leerie's base*; issue #895).

The repository image's final stage used to be `FROM <base>` and
`COPY --from=<worker stage> / /opt/leerie-worker-root/`: the worker stage is
normally the base plus the repository's packages, so that one layer held the
whole base again, written, compressed and exported on every repository image
(501 s for the COPY and 1380.7 s for its export at load ~80). Now the final
stage is the worker-root base — the base with one copy of itself at
/opt/leerie-worker-root, leerie's alone and built once per base — and one
rsync, leerie's, of the worker stage onto that copy, so the layer holds only
what the stage changed.

Here the launcher's own helpers run verbatim. The rsync is the one
`_repo_image_wrap` writes into the final stage, taken from that file and run
on a base tree and a worker stage made on disk: the result is the stage,
byte for byte, and every file the stage left alone is the base's own inode,
never rewritten. `_check_repo_image` accepts only the chain base → worker-root
base → repository image, one layer each, with the base's configuration."""
from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

from tests.conftest import FRONTEND_SH_SOURCE, LOG_SH_SOURCE
from tests.repo_image_block_extract import repo_build_functions

REPO_ROOT = Path(__file__).resolve().parent.parent
LAUNCHER = REPO_ROOT / "leerie"
BASE = "leerie:9.9.9"
WRBASE = "leerie-worker-root:9.9.9"

pytestmark = pytest.mark.skipif(shutil.which("rsync") is None,
                                reason="rsync is leerie's base's; the host "
                                       "needs it to run the final stage's step")


def _fns() -> str:
    return FRONTEND_SH_SOURCE + repo_build_functions(LAUNCHER.read_text())


def _wrap(tmp_path: Path) -> list[str]:
    out = tmp_path / "wrap" / "Dockerfile"
    r = subprocess.run(
        ["bash", "-c", _fns() + f'\n_repo_image_wrap "{out}" {BASE} '
         f"{WRBASE} leerie-worker\n"], capture_output=True, text=True,
        timeout=60, env={"PATH": "/usr/bin:/bin"})
    assert r.returncode == 0, r.stderr
    return out.read_text().splitlines()


def _final_step(lines: list[str]) -> tuple[str, list[str]]:
    """The final stage's one instruction: its `--mount` and its exec-form
    argv, read from the file `_repo_image_wrap` wrote."""
    last = lines[-1]
    assert last.startswith("RUN --mount="), lines
    mount, _, argv = last[len("RUN --mount="):].partition(" ")
    return mount, json.loads(argv)


def _tree(root: Path) -> dict[str, tuple]:
    """Every entry under <root>: its type, mode, size, whole-second mtime,
    link target and content, as the worker root is compared."""
    out = {}
    for dirpath, dirnames, filenames in os.walk(root):
        for name in dirnames + filenames:
            p = Path(dirpath) / name
            st = p.lstat()
            rel = str(p.relative_to(root))
            if stat.S_ISLNK(st.st_mode):
                out[rel] = ("l", os.readlink(p))
            elif stat.S_ISDIR(st.st_mode):
                out[rel] = ("d", stat.S_IMODE(st.st_mode))
            else:
                out[rel] = ("f", stat.S_IMODE(st.st_mode), st.st_size,
                            int(st.st_mtime), p.read_bytes(), st.st_nlink)
    return out


def _base_and_stage(tmp_path: Path) -> tuple[Path, Path, Path]:
    """A base tree, the worker root's copy of it (the worker-root base), and
    a worker stage built on it that adds, rewrites, removes and relinks."""
    base = tmp_path / "base"
    for d in ("usr/bin", "usr/share/doc/pkg", "etc", "var/lib/gone"):
        (base / d).mkdir(parents=True)
    (base / "usr/bin/tool").write_bytes(b"#!/bin/sh\necho tool\n")
    (base / "usr/bin/kept").write_bytes(b"kept bytes\n")
    (base / "usr/share/doc/pkg/README").write_text("docs\n")
    (base / "etc/version").write_text("13.1\n")
    (base / "var/lib/gone/state").write_text("x\n")
    (base / "etc/becomes-file").mkdir()
    (base / "etc/becomes-file/inner").write_text("i\n")
    os.utime(base / "etc/version", (1_700_000_000, 1_700_000_000))
    dest = tmp_path / "opt-leerie-worker-root"
    shutil.copytree(base, dest, symlinks=True)
    os.utime(dest / "etc/version", (1_700_000_000, 1_700_000_000))
    stage = tmp_path / "stage"
    shutil.copytree(base, stage, symlinks=True)
    os.utime(stage / "etc/version", (1_700_000_000, 1_700_000_000))
    # Added: a package's files, a hard link and a symlink.
    (stage / "usr/local/lib").mkdir(parents=True)
    (stage / "usr/local/lib/libnew.so").write_bytes(b"\x7fELF" + b"n" * 4096)
    os.link(stage / "usr/local/lib/libnew.so", stage / "usr/local/lib/libnew.so.1")
    (stage / "usr/local/lib/libnew.so.0").symlink_to("libnew.so.1")
    # Rewritten with the same size in the same whole second: a layer keeps
    # whole-second mtimes, so only the content tells it apart.
    (stage / "etc/version").write_text("13.2\n")
    os.utime(stage / "etc/version", (1_700_000_000, 1_700_000_000))
    # Removed, and a directory replaced by a file; a mode changed.
    (stage / "usr/bin/tool").unlink()
    shutil.rmtree(stage / "usr/share/doc")
    shutil.rmtree(stage / "var/lib/gone")
    shutil.rmtree(stage / "etc/becomes-file")
    (stage / "etc/becomes-file").write_text("now a file\n")
    os.chmod(stage / "usr/bin/kept", 0o700)
    return base, dest, stage


def _run_final_step(argv: list[str], stage: Path, dest: Path) -> None:
    """The final stage's argv, its two paths — the worker stage's mount and
    the worker root — pointed at the trees on disk."""
    assert argv[-2:] == ["/mnt/", "/opt/leerie-worker-root/"], argv
    r = subprocess.run(argv[:-2] + [f"{stage}/", f"{dest}/"],
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr


def test_the_final_stage_is_the_worker_root_base_and_one_rsync(tmp_path):
    """No layer of the repository image copies the worker stage whole: the
    final stage is the worker-root base, and its one step reads the worker
    stage read-only and writes the worker root."""
    lines = _wrap(tmp_path)
    assert lines[:-2] == [
        "# leerie: the repository image (DESIGN §6 *One image, two roots*).",
        f"FROM {BASE} AS leerie-baseenv",
        'RUN ["/bin/sh", "-c", "env -0 > /.leerie-base-env"]',
        "FROM leerie-worker AS leerie-stage",
        "USER root",
        "COPY --from=leerie-baseenv /.leerie-base-env /.leerie-base-env",
        'RUN ["/bin/sh", "-c", "env -0 > /.leerie-worker-env"]']
    assert lines[-2] == f"FROM {WRBASE}"
    assert not any(l.startswith("COPY --from=leerie-stage") for l in lines)
    mount, argv = _final_step(lines)
    assert mount == "type=bind,from=leerie-stage,target=/mnt"
    assert argv == ["rsync", "-aHAX", "--numeric-ids", "--checksum",
                    "--delete", "/mnt/", "/opt/leerie-worker-root/"]


def test_the_worker_root_is_the_stage_and_only_its_changes_are_written(
        tmp_path):
    """Run on disk, the final stage's step makes the worker root the stage
    exactly — what it added (hard link and symlink kept), what it rewrote
    with the same size in the same second, what it removed or turned from a
    directory into a file, a mode it changed — and leaves every file the
    stage did not touch as the base's own inode: nothing of the base is
    written again, so the layer BuildKit records is the stage's changes."""
    _, dest, stage = _base_and_stage(tmp_path)
    kept_inode = (dest / "etc").stat().st_ino, \
        (dest / "usr/share").stat().st_ino
    untouched = dest / "usr/bin/kept"
    untouched_before = untouched.stat()
    _, argv = _final_step(_wrap(tmp_path))
    _run_final_step(argv, stage, dest)
    assert _tree(dest) == _tree(stage)
    assert (dest / "etc/version").read_text() == "13.2\n"
    assert not (dest / "usr/bin/tool").exists()
    assert not (dest / "var/lib/gone").exists()
    assert (dest / "etc/becomes-file").read_text() == "now a file\n"
    assert (dest / "usr/local/lib/libnew.so").stat().st_ino \
        == (dest / "usr/local/lib/libnew.so.1").stat().st_ino
    assert os.readlink(dest / "usr/local/lib/libnew.so.0") == "libnew.so.1"
    # Only its mode changed: rsync changes it in place, the content is the
    # base's inode, not a rewritten copy.
    assert untouched.stat().st_ino == untouched_before.st_ino
    assert stat.S_IMODE(untouched.stat().st_mode) == 0o700
    assert ((dest / "etc").stat().st_ino,
            (dest / "usr/share").stat().st_ino) == kept_inode


def test_a_file_the_stage_left_alone_is_never_rewritten(tmp_path):
    """Every regular file the stage did not change keeps the inode it had in
    the worker-root base."""
    base, dest, stage = _base_and_stage(tmp_path)
    (dest / "usr/share/big").write_bytes(b"b" * 65536)
    (stage / "usr/share/big").write_bytes(b"b" * 65536)
    st = (dest / "usr/share/big").stat()
    os.utime(stage / "usr/share/big", ns=(st.st_atime_ns, st.st_mtime_ns))
    before = {p: p.stat().st_ino for p in dest.rglob("*") if p.is_file()
              and not p.is_symlink()}
    _, argv = _final_step(_wrap(tmp_path))
    _run_final_step(argv, stage, dest)
    rewritten = {"etc/version"}
    for p, ino in before.items():
        rel = str(p.relative_to(dest))
        if p.exists() and rel not in rewritten:
            assert p.stat().st_ino == ino, rel
    assert (dest / "etc/version").stat().st_ino != before[dest / "etc/version"]


def test_the_worker_root_base_is_the_base_and_one_copy_of_it(tmp_path):
    out = tmp_path / "rootbase" / "Dockerfile"
    r = subprocess.run(
        ["bash", "-c", _fns() + f'\n_worker_root_base_file "{out}" {BASE}\n'],
        capture_output=True, text=True, timeout=60,
        env={"PATH": "/usr/bin:/bin"})
    assert r.returncode == 0, r.stderr
    assert out.read_text().splitlines()[1:] == [
        f"FROM {BASE}", f"COPY --from={BASE} / /opt/leerie-worker-root/"]
    assert out.read_text().startswith("# leerie: the worker-root base")


CFG = '{"Entrypoint":["/opt/leerie-image/scripts/container-entry.sh"],"Image":"%s"}'


def _check(tmp_path: Path, wrbase_ns: str, base: str, wrbase: str,
           repo: str, cfg_repo: str = CFG % "leerie-repo/x:1"
           ) -> subprocess.CompletedProcess:
    """`_check_repo_image leerie-repo/x:1` with each image's layers as
    nerdctl reports them in its own namespace: the base and the repository
    image in `leerie`, the worker-root base in `default`."""
    stub = f'''
nerdctl() {{
  local ns=""
  [ "$1" = --namespace ] && {{ ns="$2"; shift 2; }}
  if [ "$1" = image ] && [ "$2" = inspect ]; then
    case "$ns:$5:$4" in
      leerie:{BASE}:*RootFS*) echo '{base}' ;;
      leerie:{BASE}:*Config*) echo '{CFG % BASE}' ;;
      default:{WRBASE}:*RootFS*) echo '{wrbase}' ;;
      default:{WRBASE}:*Config*) echo '{CFG % WRBASE}' ;;
      leerie:leerie-repo/x:1:*RootFS*) echo '{repo}' ;;
      leerie:leerie-repo/x:1:*Config*) echo '{cfg_repo}' ;;
      *) return 1 ;;
    esac
    return 0
  fi
  if [ "$1" = image ] && [ "$2" = rm ]; then echo "removed $3" >> "{tmp_path}/rm.log"; fi
  return 0
}}
'''
    script = ("set -euo pipefail\n"
              + 'remote_log() { echo "$*" >&2; }\n'
              + _fns() + stub + f"\nIMAGE_TAG={BASE}\n"
              f"WORKER_ROOT_BASE_TAG={WRBASE}\n"
              f"_WORKER_ROOT_BASE_NS={wrbase_ns}\n"
              "_check_repo_image leerie-repo/x:1 && echo OK\n")
    return subprocess.run(["bash", "-c", script], capture_output=True,
                          text=True, timeout=60, env={"PATH": "/usr/bin:/bin"})


@pytest.mark.parametrize("wrbase_ns, wrbase, repo, cfg, ok", [
    ("default", '["b1","b2","c"]', '["b1","b2","c","w"]', None, True),
    # The old layout, the base plus the whole worker root: not leerie's now.
    ("default", '["b1","b2","c"]', '["b1","b2","w"]', None, False),
    # A worker-root base that is not on the base.
    ("default", '["b1","zz","c"]', '["b1","zz","c","w"]', None, False),
    # A layer more than the worker-root base plus one.
    ("default", '["b1","b2","c"]', '["b1","b2","c","w","x"]', None, False),
    # The worker-root base's layer is not the one under the image.
    ("default", '["b1","b2","c"]', '["b1","b2","d","w"]', None, False),
    # Another configuration.
    ("default", '["b1","b2","c"]', '["b1","b2","c","w"]',
     '{"Entrypoint":["/bin/sh"],"Image":"x"}', False),
    # No worker-root base found: nothing to check it against.
    ("", '["b1","b2","c"]', '["b1","b2","c","w"]', None, False),
])
def test_the_image_is_the_base_its_worker_root_base_and_one_layer(
        tmp_path, wrbase_ns, wrbase, repo, cfg, ok):
    r = _check(tmp_path, wrbase_ns, '["b1","b2"]', wrbase, repo,
               *([cfg] if cfg else []))
    assert ("OK" in r.stdout) is ok, r.stderr
    assert (tmp_path / "rm.log").exists() is not ok


# --- the real build (opt-in) ------------------------------------------------

_REAL = os.environ.get("LEERIE_TEST_REPO_IMAGE")


@pytest.mark.skipif(
    not _REAL or not shutil.which("nerdctl"),
    reason="LEERIE_TEST_REPO_IMAGE=<base image, in the `leerie` namespace and "
           "the BuildKit worker's> builds a real repository image (the "
           "worker-root base once: minutes, ~2.4 GB)")
def test_a_real_repository_image_costs_only_what_its_stage_changed(tmp_path):
    """The launcher's own build_repo_image, on the host's BuildKit: the
    repository image is the base, the worker-root base's layer and one more,
    and that last layer is the stage's 3 MB addition and the removals, not
    another copy of the base (about 1 GB compressed); the worker root is
    the stage (its file present, the base's removed files absent) and the
    image's own root is still the base's."""
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / ".leerie").mkdir()
    (repo / ".leerie" / "Dockerfile").write_text(
        "ARG BASE_IMAGE\nFROM $BASE_IMAGE\nUSER root\n"
        "RUN head -c 3000000 /dev/urandom > /added && rm /usr/bin/rsync "
        "&& rm -rf /usr/share/doc\n")
    subprocess.run(["git", "-C", str(repo), "add", ".leerie/Dockerfile"],
                   check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.email=a@b", "-c",
                    "user.name=a", "commit", "-qm", "i"], check=True)
    state = tmp_path / "state"
    state.mkdir()
    tag = "leerie-test-895:1"
    text = LAUNCHER.read_text()
    build = text[text.index("build_repo_image() {"):]
    build = build[:build.index("\n}\n") + 3]
    script = ("set -euo pipefail\n" + LOG_SH_SOURCE + FRONTEND_SH_SOURCE
              + 'remote_log() { echo "$*" >&2; }\n'
              + repo_build_functions(text) + "\n" + build
              + f"IMAGE_TAG={_REAL}\n_repo_image_prepare\n"
              f"build_repo_image {tag}\n_repo_build_done\n"
              'echo "WRB=$WORKER_ROOT_BASE_TAG NS=$_WORKER_ROOT_BASE_NS"\n')
    ns = ["nerdctl", "--namespace", "leerie"]
    try:
        r = subprocess.run(["bash", "-c", script], capture_output=True,
                           text=True, timeout=7200,
                           env={**os.environ, "USER_REPO": str(repo),
                                "LEERIE_STATE_HOST_DIR": str(state)})
        assert r.returncode == 0, r.stderr[-4000:]
        layers = json.loads(subprocess.run(
            ns + ["image", "inspect", "--mode", "native", "-f",
                  "{{json .Manifest.Layers}}", tag],
            capture_output=True, text=True, timeout=300, check=True).stdout)
        base = json.loads(subprocess.run(
            ns + ["image", "inspect", "-f", "{{json .RootFS.Layers}}", _REAL],
            capture_output=True, text=True, timeout=300, check=True).stdout)
        assert len(layers) == len(base) + 2, (len(layers), len(base))
        assert layers[-2]["size"] > 500_000_000, layers[-2]
        assert 2_900_000 < layers[-1]["size"] < 20_000_000, layers[-1]
        out = subprocess.run(
            ns + ["run", "--rm", "--network", "none", "--user", "0",
                  "--entrypoint", "/bin/sh", tag, "-c",
                  "cd /opt/leerie-worker-root && wc -c < added; "
                  "test -e usr/bin/rsync || echo no-rsync; "
                  "test -e usr/share/doc || echo no-doc; "
                  "test -e /added || echo base-clean; "
                  "test -x /usr/bin/rsync && echo base-rsync"],
            capture_output=True, text=True, timeout=1800).stdout.split()
        assert out == ["3000000", "no-rsync", "no-doc", "base-clean",
                       "base-rsync"], out
    finally:
        subprocess.run(ns + ["image", "rm", tag], capture_output=True)
