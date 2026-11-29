"""A repository image is named by its build inputs, not by the checkout.

Drives the launcher's real extracted functions and decision block in real
bash, with real git checkouts and the real `leerie_lock`, all under the
test's own `tmp_path`. Contract: checkouts with identical Dockerfile bytes,
committed context, base image id and layout share one image, built once per
host under the host lock; any differing input gives another tag.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

from tests import test_resolve_repo_image_tag as T

DF = "ARG BASE_IMAGE\nFROM $BASE_IMAGE\n"
GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}


def _checkout(root: Path, name: str, origin: str, df: str = DF,
              files: dict | None = None) -> Path:
    repo = root / name
    (repo / ".leerie").mkdir(parents=True)
    (repo / ".leerie" / "Dockerfile").write_text(df)
    for rel, text in (files or {}).items():
        (repo / rel).write_text(text)
    env = {"PATH": "/usr/bin:/bin:/usr/local/bin", "HOME": str(root), **GIT_ENV}
    for argv in (["init", "-q"], ["remote", "add", "origin", origin],
                 ["add", "-A"], ["commit", "-q", "-m", "c"]):
        subprocess.run(["git", "-C", str(repo), *argv], check=True, env=env,
                       capture_output=True)
    return repo


# build_repo_image is replaced by a counter: one line per image build.
_BODY = r'''
build_repo_image() { echo "$1" >> "$BUILD_LOG"; _stub_build_done; }
echo "TAG=$REPO_IMAGE_TAG"
'''


def _launch(tmp_path: Path, repo: Path, *, inspect_rc: str = "0",
            extra: dict | None = None,
            unset_host_dir: bool = False
            ) -> tuple[str, subprocess.CompletedProcess]:
    host = tmp_path / "host"
    host.mkdir(exist_ok=True)
    log = tmp_path / "builds.log"
    env = {"USER_REPO": str(repo), "LEERIE_STATE_HOST_DIR": str(host),
           "FAKE_GIT_REMOTE": "", "NERDCTL_INSPECT_RC": inspect_rc,
           "BUILD_LOG": str(log), "TMPDIR": str(tmp_path),
           **(extra or {})}
    # The replacement is defined after the harness, before the block runs.
    body = ("unset _leerie_host_dir\n" if unset_host_dir else "") \
        + _BODY.split("echo \"TAG")[0] + T._extract_rebuild_decision_block() \
        + '\necho "TAG=$REPO_IMAGE_TAG"\n'
    r = T._run(body, env=env)
    assert r.returncode == 0, r.stderr
    tag = [l for l in r.stdout.splitlines() if l.startswith("TAG=")][-1][4:]
    return tag, r


def _builds(tmp_path: Path) -> int:
    log = tmp_path / "builds.log"
    return len(log.read_text().splitlines()) if log.exists() else 0


def test_identical_inputs_share_one_image_built_once(tmp_path: Path):
    a = _checkout(tmp_path / "x", "alpha", "https://example.invalid/one/a.git")
    b = _checkout(tmp_path / "y" / "deeper", "beta", "git@example.invalid:two/b.git")
    tag_a, _ = _launch(tmp_path, a)
    assert _builds(tmp_path) == 1
    tag_b, rb = _launch(tmp_path, b)
    assert tag_a == tag_b and tag_a.startswith("leerie-repo/")
    assert _builds(tmp_path) == 1, "second launch rebuilt the shared image"
    assert "up-to-date" in rb.stderr


def test_name_holds_no_basename_origin_or_user_repo_hash(tmp_path: Path):
    a = _checkout(tmp_path, "distinctive-name", "https://example.invalid/own/er.git")
    tag, _ = _launch(tmp_path, a)
    assert T.re.fullmatch(T.TAG_RE + r"0\.99\.test", tag), tag
    assert "distinctive" not in tag and "owner" not in tag
    # Not a hash of the checkout path either: its key differs from the
    # identical checkout's elsewhere only if the path were an input.
    other = _checkout(tmp_path / "z", "q", "https://example.invalid/else.git")
    assert _launch(tmp_path, other)[0] == tag


def test_differing_inputs_resolve_distinct_tags(tmp_path: Path):
    cp = DF + "COPY data.txt /data.txt\n"
    o = "https://example.invalid/a.git"
    tags = {
        "base": _launch(tmp_path, _checkout(tmp_path, "r0", o))[0],
        "dockerfile": _launch(tmp_path, _checkout(
            tmp_path, "r1", o, df=DF + "RUN true\n"))[0],
        "ctx1": _launch(tmp_path, _checkout(
            tmp_path, "r2", o, df=cp, files={"data.txt": "one"}))[0],
        "ctx2": _launch(tmp_path, _checkout(
            tmp_path, "r3", o, df=cp, files={"data.txt": "two"}))[0],
    }
    assert len(set(tags.values())) == len(tags), tags


def test_the_base_image_id_changes_the_tag(tmp_path: Path):
    """Through the launcher: the base image's id, as nerdctl reports it, is
    an input (a rebuilt base under the same tag is another image)."""
    repo = _checkout(tmp_path, "r", "https://example.invalid/a.git")
    one, _ = _launch(tmp_path, repo, extra={"STUB_BASE_ID": "sha256:" + "1" * 64})
    two, _ = _launch(tmp_path, repo, extra={"STUB_BASE_ID": "sha256:" + "2" * 64})
    again, _ = _launch(tmp_path, repo, extra={"STUB_BASE_ID": "sha256:" + "1" * 64})
    assert one != two and one == again, (one, two, again)


def test_the_layout_and_the_version_change_the_tag(tmp_path: Path):
    """Through the launcher's own `_repo_image_key`: REPO_IMAGE_LAYOUT and
    leerie's version are inputs."""
    def key(layout: str, version: str) -> str:
        r = T._run(f'REPO_IMAGE_LAYOUT={layout}\nLEERIE_VERSION={version}\n'
                   'echo "K=$(_repo_image_key dfsha ctxsha sha256:b)"')
        assert r.returncode == 0, r.stderr
        return r.stdout.strip().removeprefix("K=")
    keys = {key("l1", "1.0.0"), key("l2", "1.0.0"), key("l1", "1.0.1")}
    assert len(keys) == 3, keys
    assert key("l1", "1.0.0") == key("l1", "1.0.0")


def test_the_name_is_the_digest_of_the_record_it_is_checked_against(
        tmp_path: Path):
    """One computation: the record a launch writes holds the input string
    whose sha256 the tag's key is, for every input varied, so the name and
    the staleness check cannot drift apart."""
    cp = DF + "COPY data.txt /data.txt\n"
    seen = set()
    for i, (df, files, base) in enumerate([
            (DF, None, "sha256:" + "1" * 64),
            (DF + "RUN true\n", None, "sha256:" + "1" * 64),
            (cp, {"data.txt": "one"}, "sha256:" + "1" * 64),
            (cp, {"data.txt": "one"}, "sha256:" + "2" * 64)]):
        repo = _checkout(tmp_path, f"r{i}", "https://example.invalid/a.git",
                         df=df, files=files)
        tag, _ = _launch(tmp_path, repo, extra={"STUB_BASE_ID": base})
        key = tag.removeprefix("leerie-repo/").split(":")[0]
        rec = tmp_path / "host" / "image-records" / key
        inputs = rec.read_text().split()[0]
        assert T.hashlib.sha256(inputs.encode()).hexdigest()[:12] == key
        assert inputs.split(":")[0] == "0.99.test"
        seen.add(key)
    assert len(seen) == 4, seen


def test_the_generated_dockerfile_is_an_input(tmp_path: Path):
    """A Dockerfile leerie generates from `setup_packages` names the image by
    its generated bytes: other packages, another tag; the same, the same."""
    from tests.test_dockerfile_autogen import _run_harness

    def tag(name: str, packages: str) -> str:
        repo = tmp_path / name
        (repo / ".leerie").mkdir(parents=True)
        (repo / ".leerie" / "config.toml").write_text(
            f'setup_packages = "{packages}"\n')
        state = tmp_path / f"{name}-state"
        state.mkdir()
        r = _run_harness('echo "TAG=$REPO_IMAGE_TAG"', env={
            "USER_REPO": str(repo), "LEERIE_STATE_HOST_DIR": str(state),
            "HOME": str(tmp_path / "home"), "NERDCTL_INSPECT_RC": "1",
            "NERDCTL_BUILD_RC": "0", "FAKE_GIT_REMOTE": ""})
        assert r.returncode == 0, r.stderr
        return [l for l in r.stdout.splitlines() if l.startswith("TAG=")][-1][4:]
    git, curl, git2 = tag("a", "git"), tag("b", "curl"), tag("c", "git")
    assert git.startswith("leerie-repo/"), git
    assert git != curl and git == git2, (git, curl, git2)


def test_lock_and_record_live_under_the_host_dir(tmp_path: Path):
    repo = _checkout(tmp_path, "r", "https://example.invalid/a.git")
    tag, _ = _launch(tmp_path, repo)
    key = tag.removeprefix("leerie-repo/").split(":")[0]
    host = tmp_path / "host"
    assert (host / "image-records" / key).is_file()
    assert (host / "image-builds").is_dir()
    assert not (repo / ".leerie" / "image-records").exists()
    assert not any("image-records" in str(p) or "image-builds" in str(p)
                   for p in repo.rglob("*") if ".git" not in p.parts)


def test_a_tag_retagged_to_another_digest_is_still_rebuilt(tmp_path: Path):
    repo = _checkout(tmp_path, "r", "https://example.invalid/a.git")
    _launch(tmp_path, repo)
    assert _builds(tmp_path) == 1
    _launch(tmp_path, repo, extra={"STUB_REPO_DIGEST": "sha256:" + "d" * 64})
    assert _builds(tmp_path) == 2


def test_without_a_host_dir_the_block_rebuilds_and_records_nothing(
        tmp_path: Path):
    """The per-repo block reads no variable it requires another part of the
    launcher to set: with `_leerie_host_dir` unset it still names and builds
    the image, takes no lock, writes no record anywhere, and so rebuilds on
    the next launch rather than reuse an image it cannot vouch for."""
    repo = _checkout(tmp_path, "r", "https://example.invalid/a.git")
    home = tmp_path / "home"
    tag1, _ = _launch(tmp_path, repo, extra={"HOME": str(home)},
                      unset_host_dir=True)
    tag2, r2 = _launch(tmp_path, repo, extra={"HOME": str(home)},
                       unset_host_dir=True)
    assert tag1 == tag2 and tag1.startswith("leerie-repo/")
    assert _builds(tmp_path) == 2, "reused with no record to vouch for it"
    assert "up-to-date" not in r2.stderr
    assert not [p for p in tmp_path.rglob("*")
                if "image-records" in p.parts or "image-builds" in p.parts]
