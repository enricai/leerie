"""A reader of the run's change is told where the run started (DESIGN §8,
issue #645): the delivery judge and its enumerator read the commit the run
ships, and what they verify is the run's change. Their payload named no
commit to compare against, so each judge looked for one in history — `git
log --oneline -8`, then `git diff HEAD~8 --stat` — and `git log` is refused
to them by discipline (1), so every such turn was lost.

These drive the real `_delivery_judge_unmet` over a real git tree, with
only `claude_p` stubbed. Inside the stub, in the reader's real working
directory, the base each prompt names is diffed with the command the grant
already holds: it must show exactly the run's change."""
from __future__ import annotations

import asyncio
import functools
import os
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(__file__))
from stub_helpers import _delivery_tree, _judge_verdict  # noqa: E402
from tests.conftest import run_git_out  # noqa: E402


_git = functools.partial(run_git_out, config=("user.email=t@t", "user.name=t"))

RUN_FILE = "run_change.txt"


def _run_with_one_change(leerie, tmp_path, *, record_base: bool):
    """A staging tree whose run branch was cut at one commit (the cited
    file) and then committed one more file: the run's whole change."""
    st = leerie.State(tmp_path / "state", "r")
    st.data = {"task": "t", "worker_count": 0}
    staging = _delivery_tree(leerie._staging_path(st.run_dir))
    base = _git(staging, "rev-parse", "HEAD")
    if record_base:
        st.repo_set("base_sha", base)
    (staging / RUN_FILE).write_text("the run's change\n")
    _git(staging, "add", RUN_FILE)
    _git(staging, "commit", "-qm", "run change")
    return st, staging, base


def _drive(leerie, st, staging, monkeypatch) -> list[dict]:
    seen: list[dict] = []

    async def reader(**kw):
        named = re.findall(r"RUN BASE: ([0-9a-f]{40})", kw["user_prompt"])
        changed = None
        if len(named) == 1:
            # The command the reader's grant holds (`Bash(git diff:*)`),
            # run where the reader runs.
            changed = subprocess.run(
                ["git", "diff", "--name-only", named[0]], cwd=kw["cwd"],
                capture_output=True, text=True, check=True).stdout.split()
        seen.append({"key": kw["schema_key"], "named": named,
                     "changed": changed,
                     "allowed": kw["allowed_tools"]})
        if kw["schema_key"] == "delivery_enumerator":
            return {"sets": []}
        return {"verdicts": [_judge_verdict(0, True)]}

    monkeypatch.setattr(leerie, "claude_p", reader)
    asyncio.run(leerie._delivery_judge_unmet(
        "t", [{"item": "the feature exists"}], staging, st,
        {**leerie.DEFAULT_CAPS}, {}, {}, "final"))
    return seen


def test_each_reader_is_named_the_base_and_its_diff_is_the_runs_change(
        leerie, tmp_path, monkeypatch):
    st, staging, base = _run_with_one_change(leerie, tmp_path,
                                             record_base=True)
    seen = _drive(leerie, st, staging, monkeypatch)
    assert [s["key"] for s in seen] == ["delivery_enumerator",
                                        "delivery_judge"]
    for s in seen:
        # The base named is the commit the run branch was cut from, not a
        # guess: diffed from the reader's own checkout it is exactly the
        # run's change.
        assert s["named"] == [base]
        assert s["changed"] == [RUN_FILE]
        # Answered by the grant it already holds; no history verb added.
        assert s["allowed"] == leerie.TREE_READER_TOOLS
        assert "Bash(git diff:*)" in s["allowed"].split(",")
        assert "git log" not in s["allowed"]


def test_a_run_with_no_base_names_none(leerie, tmp_path, monkeypatch):
    st, staging, _base = _run_with_one_change(leerie, tmp_path,
                                              record_base=False)
    seen = _drive(leerie, st, staging, monkeypatch)
    assert [s["key"] for s in seen] == ["delivery_enumerator",
                                        "delivery_judge"]
    assert all(s["named"] == [] for s in seen)


def test_the_section_states_the_diff_forms_against_the_base(leerie):
    base = "a" * 40
    text = leerie._run_base_section(base)
    assert text.startswith(f"RUN BASE: {base} ")
    for form in (f"git diff --stat {base}", f"git diff {base} -- <path>",
                 f"git diff -S'<text>' --stat {base}"):
        assert f"`{form}`" in text
    assert leerie._run_base_section(None) is None
    assert leerie._run_base_section("") is None
