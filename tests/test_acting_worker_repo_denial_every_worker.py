"""Every acting worker is denied every one of the user's checkouts (DESIGN §12
*Acting-worker isolation — the same deny, scoped to a path*).

An acting worker runs with `--dangerously-skip-permissions`, which erases the
CLI's working-directory boundary; the path-scoped deny rule is the one control
that survives it. `claude_p` appends `_repo_write_denials(root, run_dir)` to
`--disallowedTools` for every root `_user_checkouts(st)` names — each
repository of a workspace run, not only the first — and a root reached through
a symlink is denied in both forms, since the CLI matches the path the worker
was handed, not its realpath.

`tests/test_repo_write_denial.py::TestReachesTheArgv` drives one worker
(`implementer`) at one root. This module derives the worker set from
`ACTING_WORKER_TYPES` and the checkout set from the run's shape, so a worker
added to the acting set, a second repository, or a symlinked root is covered
without editing the test.
"""
from __future__ import annotations

import asyncio
import contextlib
import os
import types
from pathlib import Path

import pytest

from tests.conftest import fake_run_dir, fake_state_root


def _single(tmp_path: Path, monkeypatch: pytest.MonkeyPatch
            ) -> tuple[dict, list[str], str | None]:
    """One repository at a plain path."""
    monkeypatch.delenv("LEERIE_REPO_ALIASES", raising=False)
    root = tmp_path / "svc-a"
    root.mkdir()
    return {"repo_root": str(root)}, [str(root)], None


def _single_symlinked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch
                      ) -> tuple[dict, list[str], str]:
    """One repository handed to the run through a symlink, as the host's
    checkout path can be for the rebaser."""
    monkeypatch.delenv("LEERIE_REPO_ALIASES", raising=False)
    real = tmp_path / "real-a"
    real.mkdir()
    link = tmp_path / "svc-a"
    link.symlink_to(real)
    return {"repo_root": str(link)}, [str(link)], str(link)


def _workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch
               ) -> tuple[dict, list[str], str]:
    """Two repositories under the workspace, the second reached through a
    symlink."""
    monkeypatch.setenv("LEERIE_REPO_ALIASES", "svc-a,svc-b")
    ws = tmp_path / "ws"
    (ws / "svc-a").mkdir(parents=True)
    real_b = tmp_path / "real-b"
    real_b.mkdir()
    (ws / "svc-b").symlink_to(real_b)
    roots = [str(ws / "svc-a"), str(ws / "svc-b")]
    # The run records each repository's root as `_run_phases` does; other
    # readers in claude_p (the worker's grants) take them from there.
    repos = {a: {"root": r} for a, r in zip(("svc-a", "svc-b"), roots)}
    return ({"repo_root": str(ws), "config_root": ws, "repos": repos}, roots,
            str(ws / "svc-b"))


RUN_SHAPES = {
    "single-repo": _single,
    "single-repo-symlinked": _single_symlinked,
    "two-repo-workspace": _workspace,
}


def _argv(leerie, monkeypatch: pytest.MonkeyPatch, schema_key: str,
          st_fields: dict) -> list[str]:
    """The argv `claude_p`'s build() closure produces for one worker. The
    capture pattern is `test_repo_write_denial.py::_argv_for`'s."""
    captured: dict = {}

    async def fake_invoke(cmd, cwd, timeout, sid, leerie_dir, verbosity,
                          stdin_data=None, **_kw):
        captured["cmd"] = list(cmd)
        return {"type": "result", "subtype": "success", "is_error": False,
                "result": "{}", "structured_output": {"categories": []}}

    fields = dict(st_fields)
    data = {"verbosity": "quiet"}
    if "repos" in fields:
        data["repos"] = fields.pop("repos")
    st = types.SimpleNamespace(
        path=fake_run_dir() / "state.json",
        state_root=fake_state_root(),
        run_dir=fake_run_dir(),
        data=data, run_id="r1",
        bump_workers=lambda *a, **k: None,
        add_telemetry=lambda *a, **k: None,
        **fields,
    )
    monkeypatch.setattr(leerie, "_invoke", fake_invoke)
    monkeypatch.setattr(leerie, "_capture_call", lambda *a, **k: None)
    monkeypatch.setattr(
        leerie, "_append_system_prompt_file_supported", lambda: False)
    # An acting worker acts on one repository, bound as the run binds it;
    # the deny must still name every other checkout of the workspace.
    bound = (leerie._bound_repo(leerie._repo_aliases()[0])
             if leerie._multi_repo() else contextlib.nullcontext())
    with bound:
        asyncio.run(leerie.claude_p(
            "u", "s", schema_key=schema_key,
            cwd=str(fake_run_dir() / "worktrees" / "w"),
            allowed_tools="Read", max_turns=40, autonomous=True,
            caps=dict(leerie.DEFAULT_CAPS), st=st, model="sonnet", sid="t"))
    return captured["cmd"]


def _denied(argv: list[str]) -> set[str]:
    return set(argv[argv.index("--disallowedTools") + 1].split(","))


@pytest.mark.covers(
    "check:acting-worker-isolation-the-same-deny-scoped-to-a-path")
@pytest.mark.parametrize("shape", sorted(RUN_SHAPES))
def test_every_acting_worker_is_denied_every_checkout(
        leerie, tmp_path, monkeypatch, shape):
    st_fields, roots, symlinked = RUN_SHAPES[shape](tmp_path, monkeypatch)
    # The denial is deliberately skipped when the run dir is inside a
    # checkout; this test is about the layout where it must be emitted.
    run = fake_run_dir().resolve()
    for r in roots:
        real = Path(r).resolve()
        assert run != real and real not in run.parents, (run, r)
    # A symlinked root's realpath is a second, different form to deny.
    if symlinked is not None:
        assert os.path.realpath(symlinked) != symlinked
    expected = {f"Edit(/{r}/**)" for r in roots}
    expected |= {f"Edit(/{os.path.realpath(r)}/**)" for r in roots}

    workers = sorted(leerie.ACTING_WORKER_TYPES)
    assert workers, "no acting worker to check"
    missing = {}
    for worker in workers:
        argv = _argv(leerie, monkeypatch, worker, st_fields)
        assert "--dangerously-skip-permissions" in argv, worker
        gap = expected - _denied(argv)
        if gap:
            missing[worker] = sorted(gap)
    assert missing == {}
