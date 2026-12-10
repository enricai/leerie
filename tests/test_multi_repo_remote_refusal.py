"""A multi-repository run is local-runtime only, permanently.

The launcher dies before any container, image or machine step for Fly, EC2
and `chain` at N>1. Assertions key on the stable marker `local-runtime only`
(the launcher's die text), not on the surrounding prose.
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


@pytest.mark.parametrize("runtime", ["fly", "ec2"])
def test_remote_runtime_flag_refused(tmp_path, runtime):
    w = make_world(tmp_path)
    rc, out = run_to_end(
        w, _two_repo_args(w) + ["--runtime", runtime, "--no-push", "a task"])
    assert rc != 0
    assert MARKER in out


@pytest.mark.parametrize("runtime", ["fly", "ec2"])
def test_remote_runtime_env_refused(tmp_path, runtime):
    w = make_world(tmp_path)
    rc, out = run_to_end(w, _two_repo_args(w) + ["--no-push", "a task"],
                         env_extra={"LEERIE_RUNTIME": runtime})
    assert rc != 0
    assert MARKER in out


def test_chain_two_repos_refused(tmp_path):
    w = make_world(tmp_path)
    rc, out = run_to_end(w, _two_repo_args(w) + ["chain", "x"])
    assert rc != 0
    assert MARKER in out


def test_re_seed_two_repos_refused(tmp_path):
    w = make_world(tmp_path)
    rc, out = run_to_end(w, _two_repo_args(w) + ["re-seed"])
    assert rc != 0
    assert MARKER in out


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
