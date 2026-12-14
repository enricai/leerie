"""A multi-repository run is local-runtime only, permanently.

The launcher dies before any container, image or machine step for Fly, EC2,
`chain` and `re-seed` at N>1, whichever `--runtime` occurrence names the
remote runtime. Assertions key on the stable marker `local-runtime only` (the
launcher's die text) and on the name of what was refused, not on the rest of
the prose, and on no container runtime call having been made.
"""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.launcher_stub_run import make_world, run_to_end

REPO_ROOT = Path(__file__).resolve().parent.parent
MARKER = "local-runtime only"


def _second_repo(w: dict) -> Path:
    other = w["world"] / "repo2"
    shutil.copytree(w["repo"], other)
    return other


def _two_repo_args(w: dict) -> list[str]:
    return ["--repo", f"a={w['repo']}", "--repo", f"b={_second_repo(w)}"]


def _refused(w: dict, rc: int, out: str, says: str) -> None:
    """Refused, naming what, before any container."""
    assert rc == 1, out
    assert MARKER in out and says in out, out
    assert not (w["world"] / "nerdctl.calls").exists()


@pytest.mark.parametrize("runtime", ["fly", "ec2"])
def test_remote_runtime_flag_refused(tmp_path, runtime):
    w = make_world(tmp_path)
    rc, out = run_to_end(
        w, _two_repo_args(w) + ["--runtime", runtime, "--no-push", "a task"])
    _refused(w, rc, out, f"the {runtime} runtime")


@pytest.mark.parametrize("runtime", ["fly", "ec2"])
def test_remote_runtime_env_refused(tmp_path, runtime):
    w = make_world(tmp_path)
    rc, out = run_to_end(w, _two_repo_args(w) + ["--no-push", "a task"],
                         env_extra={"LEERIE_RUNTIME": runtime})
    _refused(w, rc, out, f"the {runtime} runtime")


def test_the_last_remote_runtime_flag_is_not_the_only_one_read(tmp_path):
    """`--runtime=ec2` then `--runtime local`: a remote runtime named by any
    occurrence is refused, so conflicting flags cannot slip past by order."""
    w = make_world(tmp_path)
    rc, out = run_to_end(w, _two_repo_args(w) + [
        "--runtime=ec2", "--runtime", "local", "--no-push", "a task"])
    _refused(w, rc, out, "the ec2 runtime")


def test_chain_two_repos_refused(tmp_path):
    w = make_world(tmp_path)
    rc, out = run_to_end(w, _two_repo_args(w) + ["chain", "x"])
    _refused(w, rc, out, "leerie chain")


def test_re_seed_two_repos_refused(tmp_path):
    w = make_world(tmp_path)
    rc, out = run_to_end(w, _two_repo_args(w) + ["re-seed"])
    _refused(w, rc, out, "leerie re-seed")


@pytest.mark.parametrize("doc", ["docs/DESIGN.md", "docs/IMPLEMENTATION.md"])
def test_docs_have_no_pending_stage_5(doc):
    text = (REPO_ROOT / doc).read_text()
    assert not re.search(r"until stage 5|land in stage 5|stage 5 of the\s+roadmap was not", text, re.I)
    assert not re.search(r"^#+\s*Stage 5\b", text, re.M | re.I)


def test_implementation_roadmap_ends_at_stage_4_permanently():
    text = (REPO_ROOT / "docs/IMPLEMENTATION.md").read_text()
    assert "The roadmap ends at stage 4." in text
    assert "permanently" in text
    assert "local-runtime only" in text


def test_compiles():
    subprocess.run(["python3", "-m", "py_compile", __file__], check=True)
