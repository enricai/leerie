"""An image the store holds is read where it is (DESIGN §6; #1233).

containerd's content store already holds every image a build writes. A
repository image's first build used to leave it anyway: `nerdctl save -o
<build dir>/export.tar`, unpacked there as an OCI layout, which the second
build's client then uploaded back as `oci-layout://` — about 1 GB written
twice and read once, in the launch's build directory under the state root.
On Colima that directory is the host's home directory behind the VM's
virtiofs mount: the save alone took about 15 minutes of a new version's
first launch. The second build now reads the first's result where BuildKit
wrote it, `docker-image://<export name>@<digest>`, so the first export is
held until the second's result is moved out.

The nerdctl stub (tests/test_build_export_outlives_lease.py's model of
BuildKit's image exporter) is the process boundary; above it runs the
launcher's real per-repo block, `build_repo_image` and the export helpers of
scripts/dockerfile-frontend.sh. Every nerdctl call also records each file the
launch's build directories hold at that moment, so a written archive or
layout is seen even though the launch removes it before it ends.
"""
from __future__ import annotations

import re
from pathlib import Path

from tests.repo_image_block_extract import extract_block
from tests.test_build_export_outlives_lease import (EXPORT, _calls, _launcher,
                                                    _repo, _run)

DIGEST = "sha256:" + "c" * 64


def _export(build: str) -> str:
    """The export name a build is given (`-t`), not one its context names."""
    return re.search(r" -t (" + EXPORT.pattern + ") ", build).group(1)

# Every nerdctl call first lists the files under the build directories.
_WATCH = r'''
eval "_stub_nerdctl_inner () $(declare -f nerdctl | /usr/bin/tail -n +2)"
nerdctl() {
  /usr/bin/find "$LEERIE_STATE_HOST_DIR/.image-build" -type f \
    >> "$NERDCTL_LOG.files" 2>/dev/null || true
  _stub_nerdctl_inner "$@"
}
'''


def _block() -> str:
    return extract_block(_launcher(),
                         "# --- per-repo derived image (local nerdctl) ",
                         "\n# --- assemble auth/config mounts")


def _build(tmp_path: Path, body: str = "", env: dict[str, str] | None = None):
    repo = _repo(tmp_path)
    state = tmp_path / "state"
    state.mkdir()
    r = _run(tmp_path, _WATCH + body + _block() + "\necho BUILT\n",
             {"USER_REPO": str(repo), "LEERIE_STATE_HOST_DIR": str(state),
              "NERDCTL_INSPECT_RC": "1", **(env or {})})
    files = tmp_path / "nerdctl.log.files"
    return r, (files.read_text().splitlines() if files.exists() else [])


def test_the_second_build_reads_the_first_where_buildkit_wrote_it(tmp_path):
    """The worker stage is the first export by name and its one manifest's
    digest; no archive and no layout is ever written to the build directory,
    and nothing is saved or loaded. On origin/main: `oci-layout://<build
    dir>/worker`, after `save -o <build dir>/export.tar`."""
    r, files = _build(tmp_path)
    assert r.returncode == 0 and "BUILT" in r.stdout, r.stderr[-3000:]
    calls = _calls(tmp_path)
    builds = [c for c in calls if c.startswith("--namespace leerie build ")]
    assert len(builds) == 2, calls
    first, second = (_export(b) for b in builds)
    assert first != second
    ctx = re.findall(r"--build-context (\S+)", builds[1])
    assert ctx == [f"leerie-worker=docker-image://{first}@{DIGEST}"], builds[1]
    assert "--build-context" not in builds[0]
    assert not [c for c in calls if re.search(r" (save|load) ", f" {c} ")], calls
    assert not [f for f in files
                if f.endswith((".tar", "/index.json", "/oci-layout"))], files
    # The digest is read where the first export is, before the second build.
    inspect = (f"--namespace default image inspect --mode native -f "
               "{{.Image.Target.MediaType}} {{.Image.Target.Digest}} "
               f"{{{{.Image.Target.Size}}}} {first}")
    assert calls.index(inspect) < calls.index(builds[1]), calls


def test_the_first_export_is_held_until_the_seconds_result_is_moved_out(
        tmp_path):
    """The first export's name and lock outlive the second build's begin:
    its name is removed only after the second build ran and its result was
    tagged in leerie's namespace, and every export's lock is gone at the
    end. A launch that ended an export at the next one's begin would remove
    the image the second build reads."""
    r, _ = _build(tmp_path)
    assert r.returncode == 0, r.stderr[-3000:]
    calls = _calls(tmp_path)
    builds = [c for c in calls if c.startswith("--namespace leerie build ")]
    first, second = (_export(b) for b in builds)
    tag = next(i for i, c in enumerate(calls)
               if c.startswith("--namespace leerie tag ") and "leerie-repo/" in c)
    for name in (first, second):
        rm = calls.index(f"--namespace default image rm {name}")
        assert rm > calls.index(builds[1]) and rm > tag, calls
    assert not list((tmp_path / "host" / "image-exports").iterdir())


def test_a_failed_second_build_removes_both_exports(tmp_path):
    """The second build fails: the launch stops, and both exports — the
    first one it held for that build, and the second — are removed with
    their locks (`_repo_build_fail` → `_repo_build_done` →
    `leerie_export_end`)."""
    fail_wrap = r'''
eval "_stub_nerdctl_watched () $(declare -f nerdctl | /usr/bin/tail -n +2)"
nerdctl() {
  case "$*" in
    *" build "*/wrap/Dockerfile*) echo "$*" >> "$NERDCTL_LOG"; return 1 ;;
  esac
  _stub_nerdctl_watched "$@"
}
'''
    r, _ = _build(tmp_path, fail_wrap)
    assert r.returncode == 1 and "BUILT" not in r.stdout, r.stdout
    assert "per-repo container image build failed" in r.stderr
    calls = _calls(tmp_path)
    builds = [c for c in calls if c.startswith("--namespace leerie build ")]
    assert len(builds) == 2, calls
    for b in builds:
        name = _export(b)
        assert f"--namespace default image rm {name}" in calls, calls
    assert not list((tmp_path / "host" / "image-exports").iterdir())


def _held(tmp_path: Path, body: str, env: dict[str, str] | None = None):
    return _run(tmp_path,
                "LEERIE_BUILDKIT_WORKER_NS=default\n"
                f'H="{tmp_path}/host"\n' + body, env or {})


def test_a_shell_holds_every_export_it_began_until_it_ends(tmp_path):
    """Two begins: both names held, both locks held by live holders; one
    end removes both names, lets both locks go and removes their files."""
    r = _held(tmp_path,
              'leerie_export_begin "$H"; A="$LEERIE_EXPORT_NAME"\n'
              'leerie_export_begin "$H"; B="$LEERIE_EXPORT_NAME"\n'
              'echo "A=$A B=$B"\n'
              'while read -r h n l; do [ -n "$n" ] || continue\n'
              '  kill -0 "$h" && [ -e "$l" ] && echo "HELD $n"; done <<EOF\n'
              '$LEERIE_EXPORTS_HELD\nEOF\n'
              'P="$(printf "%s\\n" "$LEERIE_EXPORTS_HELD" | /usr/bin/cut -d" " -f1)"\n'
              "leerie_export_end\n"
              'for p in $P; do kill -0 "$p" 2>/dev/null && echo "ALIVE $p"; done\n'
              'echo "LEFT=[$LEERIE_EXPORTS_HELD] NAME=[$LEERIE_EXPORT_NAME]"\n')
    assert r.returncode == 0, r.stderr
    m = re.search(r"A=(\S+) B=(\S+)", r.stdout)
    assert m and m.group(1) != m.group(2), r.stdout
    a, b = m.group(1), m.group(2)
    assert f"HELD {a}\nHELD {b}\n" in r.stdout, r.stdout
    assert "ALIVE" not in r.stdout, r.stdout
    assert "LEFT=[] NAME=[]" in r.stdout
    calls = _calls(tmp_path)
    assert calls == [f"--namespace default image rm {a}",
                     f"--namespace default image rm {b}"], calls
    assert not list((tmp_path / "host" / "image-exports").iterdir())


def test_the_ref_is_the_one_manifest_the_export_holds(tmp_path):
    """`leerie_export_ref`: the export's name pinned to the one manifest it
    holds where BuildKit wrote it; a name whose inspect gives two different
    descriptors is no one image, and the ref is refused, never guessed."""
    body = ('leerie_export_begin "$H"\n'
            'echo "default $LEERIE_EXPORT_NAME" >> "$_STUB_EXPORTS"\n'
            'if leerie_export_ref; then echo "REF=$LEERIE_EXPORT_REF"; '
            'else echo "ERR=$LEERIE_EXPORT_ERROR"; fi\n'
            'echo "NAME=$LEERIE_EXPORT_NAME"\nleerie_export_end\n')
    one = _held(tmp_path, body)
    assert one.returncode == 0, one.stderr
    name = re.search(r"NAME=(\S+)", one.stdout).group(1)
    assert f"REF={name}@{DIGEST}\n" in one.stdout, one.stdout
    two = _held(tmp_path, 'STUB_MANIFEST_DESC="$STUB_MANIFEST_DESC\n'
                'application/vnd.oci.image.manifest.v1+json sha256:'
                + "d" * 64 + ' 99"\n' + body)
    assert two.returncode == 0, two.stderr
    assert "REF=" not in two.stdout, two.stdout
    assert "is not one image with one manifest" in two.stdout, two.stdout
