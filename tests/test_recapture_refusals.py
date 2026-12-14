"""`run_recapture_deps` on the runs it cannot capture (#1200; DESIGN §6½
*Auto-capture of repo dependencies*).

The real entrypoint, the real `State` (and its run-directory flock), with
only `capture_repo_deps` replaced:

- a named run that is not there stops the recapture, naming it, and no
  capture runs;
- a run whose capture fails is logged and skipped: every other finished
  run is still captured, and nothing escapes;
- a run another orchestrator holds is skipped, and the others captured.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from tests.test_config_recapture import _make_finished_run


@pytest.fixture()
def runs(tmp_path, monkeypatch, leerie):
    monkeypatch.delenv("LEERIE_CAPTURE_DEPS", raising=False)
    state = tmp_path / "state"
    repo = tmp_path / "repo"
    repo.mkdir()
    a = _make_finished_run(state, "run-001", "2026-01-01T10:00:00")
    b = _make_finished_run(state, "run-002", "2026-01-02T10:00:00")
    captured: list[str] = []
    logged: list[str] = []
    monkeypatch.setattr(leerie, "log", lambda msg, *a, **k: logged.append(
        str(msg)))
    return state, repo, (a, b), captured, logged


def test_a_named_run_that_is_not_there_stops_the_recapture(
        leerie, runs, monkeypatch, capsys):
    state, repo, _dirs, captured, _logged = runs

    async def capture(repo_root, st, **kw):
        captured.append(Path(st.run_dir).name)
    monkeypatch.setattr(leerie, "capture_repo_deps", capture)
    with pytest.raises(SystemExit) as e:
        leerie.run_recapture_deps(state, repo, run_id="run-absent")
    assert e.value.code == 1
    err = capsys.readouterr().err
    assert "recapture: run 'run-absent' not found" in err
    assert str(state / "runs") in err
    assert captured == []


def test_a_capture_that_fails_skips_only_its_run(leerie, runs, monkeypatch):
    state, repo, (a, b), captured, logged = runs

    async def capture(repo_root, st, **kw):
        name = Path(st.run_dir).name
        captured.append(name)
        if name == b.name:          # newest first: the first one tried
            raise RuntimeError("worker exploded")
    monkeypatch.setattr(leerie, "capture_repo_deps", capture)
    leerie.run_recapture_deps(state, repo)
    assert captured == [b.name, a.name]
    assert (f"recapture: error during dep_capture for {b.name}: "
            "worker exploded") in logged
    # One run captured: not the "nothing to do" summary.
    assert not any("already captured" in m for m in logged)


def test_a_run_another_orchestrator_owns_is_skipped(leerie, runs,
                                                    monkeypatch):
    state, repo, (a, b), captured, logged = runs

    async def capture(repo_root, st, **kw):
        captured.append(Path(st.run_dir).name)
    monkeypatch.setattr(leerie, "capture_repo_deps", capture)
    owner = leerie.State(state, b.name, repo_root=repo)
    try:
        leerie.run_recapture_deps(state, repo)
    finally:
        owner.release_lock()
    assert captured == [a.name]
    assert any(m.startswith(f"recapture: skipping {b.name!r}: another "
                            "orchestrator owns the run") for m in logged)
