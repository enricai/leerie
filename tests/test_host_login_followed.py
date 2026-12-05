"""A run on the host's login follows the host's login (DESIGN §6 *Credential
strategy*, *The host refreshes; the run follows*; issue #652).

The launcher staged the host's Claude login once, and every worker copied
that snapshot, so when the host renewed its login (rotating the refresh
token) the run's copy died at its own `expiresAt` while the host's was still
valid: eight concurrent runs stopped together with "OAuth session expired and
could not be refreshed", and a resume — which re-stages from the host — was
all each needed.

Pinned here, each on the real code path:

- the real launcher (stub `nerdctl`): while the container runs, the staged
  login becomes the host's new one when the host's changes, and never carries
  a refresh token (the host is the only refresher);
- the real `_invoke` (only the process spawn stubbed): the CLI a worker starts
  reads the host's later login from its configuration, not the stale copy
  it was made with; a staged login no later than the worker's own leaves it;
  and while the worker runs, its copy takes a later one the host relays.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.launcher_stub_run import launch, make_world, reap, run_argv

HOUR_MS = 3600 * 1000


def _login(token: str, refresh: str | None, expires_at: int) -> dict:
    o = {"accessToken": token, "expiresAt": expires_at,
         "scopes": ["user:inference"]}
    if refresh is not None:
        o["refreshToken"] = refresh
    return {"claudeAiOauth": o}


def _write(path: Path, blob: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".t")
    tmp.write_text(json.dumps(blob))
    tmp.chmod(0o600)
    os.replace(tmp, path)


# --- the launcher -------------------------------------------------------------

def _stage_of(w: dict) -> Path | None:
    for a in run_argv(w):
        if a.endswith(":/opt/leerie-home-src:ro"):
            return Path(a[:-len(":/opt/leerie-home-src:ro")])
    return None


def _wait_for(pred, timeout: float):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        got = pred()
        if got:
            return got
        time.sleep(0.1)
    return pred()


def _read_json(p: Path) -> dict | None:
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return None


@pytest.mark.skipif(not sys.platform.startswith("linux"),
                    reason="the stub launch reads /proc")
def test_the_staged_login_follows_the_host_while_the_container_runs(
        tmp_path: Path):
    w = make_world(tmp_path)
    host = w["home"] / ".claude" / ".credentials.json"
    now = int(time.time() * 1000)
    _write(host, _login("at-launch", "rt-launch", now + 10 * HOUR_MS))
    proc = launch(w, ["--no-push", "a task"],
                  env_extra={"STUB_RUN_SECONDS": "60",
                             "LEERIE_LOGIN_RELAY_SEC": "1",
                             "CLAUDE_CODE_OAUTH_TOKEN": "",
                             "CLAUDE_CODE_OAUTH_TOKENS": ""},
                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                  stdin=subprocess.DEVNULL)
    try:
        stage = _wait_for(lambda: _stage_of(w), 90)
        assert stage is not None, "the launch never reached the container"
        staged = stage / "cli" / ".claude" / ".credentials.json"
        # The launch's copy: the host's login, its refresh token left out.
        assert _read_json(staged) == _login("at-launch", None,
                                            now + 10 * HOUR_MS)

        # The host renews its login (a new access token, a rotated refresh
        # token, a later expiry) while the container runs.
        _write(host, _login("at-renewed", "rt-renewed", now + 18 * HOUR_MS))
        renewed = _wait_for(
            lambda: (_read_json(staged) or {}).get("claudeAiOauth", {})
            .get("accessToken") == "at-renewed", 20)
        assert renewed, (
            f"the staged login stayed {_read_json(staged)!r} after the "
            f"host's changed")
        assert _read_json(staged) == _login("at-renewed", None,
                                            now + 18 * HOUR_MS)
        assert (staged.stat().st_mode & 0o777) == 0o600
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.kill(proc.pid, signal.SIGTERM)
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=60)
        reap(w["mark"])


# --- the orchestrator ---------------------------------------------------------

class _Stream:
    async def readline(self):
        return b""

    async def read(self, *a):
        return b""


class _Proc:
    def __init__(self, run_for: float):
        self.pid = 2 ** 22 + 7
        self.returncode = None
        self.stdin = None
        self.stdout = _Stream()
        self.stderr = _Stream()
        self._run_for = run_for

    async def wait(self):
        await asyncio.sleep(self._run_for)
        self.returncode = 0
        return 0

    def kill(self):
        pass

    def send_signal(self, *a):
        pass


@pytest.fixture
def relayed(leerie, tmp_path, monkeypatch):
    """A staged host login (`_HOST_LOGIN` under a stand-in `HOME_SRC`) and a
    worker configuration holding the copy the run started with."""
    home_src = tmp_path / "home-src"
    host = home_src / "cli" / ".claude" / ".credentials.json"
    monkeypatch.setattr(leerie, "HOME_SRC", home_src)
    monkeypatch.setattr(leerie, "_HOST_LOGIN", host)
    config = tmp_path / "workers" / "w1" / "config"
    config.mkdir(parents=True)
    os.chmod(config, 0o700)
    return host, config


def _invoke(leerie, monkeypatch, tmp_path, config: Path, *, run_for: float,
            during=None) -> list[dict | None]:
    """Run the real `_invoke` with the spawn stubbed: the stub records the
    credentials the CLI would read from its `CLAUDE_CONFIG_DIR` at start.
    `during(config)` runs while the stub process is running."""
    seen: list[dict | None] = []

    async def spawn(*args, **kwargs):
        cfg = Path(kwargs["env"]["CLAUDE_CONFIG_DIR"])
        seen.append(_read_json(cfg / ".credentials.json"))
        return _Proc(run_for)

    monkeypatch.setattr(leerie.asyncio, "create_subprocess_exec", spawn)
    monkeypatch.delenv("LEERIE_WORKER_DEBUG", raising=False)

    async def go():
        side = None
        if during is not None:
            side = asyncio.create_task(during(config))
        try:
            await leerie._invoke(
                ["claude", "-p"], cwd=str(tmp_path), timeout=60,
                sid="w1", leerie_dir=tmp_path, verbosity="quiet",
                env_extra={"CLAUDE_CONFIG_DIR": str(config)},
                grants=leerie.WorkerGrants(("/",), ()))
        except Exception:
            # No envelope from the stub stream; only what the CLI read
            # and what its configuration holds matter here.
            pass
        if side is not None:
            await side

    asyncio.run(go())
    return seen


def test_a_worker_starts_on_the_hosts_later_login(
        leerie, relayed, monkeypatch, tmp_path):
    host, config = relayed
    now = int(time.time() * 1000)
    _write(config / ".credentials.json",
           _login("at-launch", None, now - HOUR_MS))      # the run's stale copy
    _write(host, _login("at-renewed", None, now + 6 * HOUR_MS))
    seen = _invoke(leerie, monkeypatch, tmp_path, config, run_for=0)
    assert seen == [_login("at-renewed", None, now + 6 * HOUR_MS)]
    assert (os.stat(config / ".credentials.json").st_mode & 0o777) == 0o600


def test_a_staged_login_no_later_than_the_workers_own_leaves_it(
        leerie, relayed, monkeypatch, tmp_path):
    host, config = relayed
    now = int(time.time() * 1000)
    own = _login("at-own", None, now + 6 * HOUR_MS)
    _write(config / ".credentials.json", own)
    _write(host, _login("at-older", None, now + 2 * HOUR_MS))
    seen = _invoke(leerie, monkeypatch, tmp_path, config, run_for=0)
    assert seen == [own]
    assert _read_json(config / ".credentials.json") == own


def test_a_running_worker_takes_the_hosts_later_login(
        leerie, relayed, monkeypatch, tmp_path):
    host, config = relayed
    now = int(time.time() * 1000)
    start = _login("at-start", None, now + HOUR_MS)
    _write(config / ".credentials.json", start)
    _write(host, start)
    monkeypatch.setattr(leerie, "LOGIN_RELAY_SEC", 0.05)
    later = _login("at-relayed", None, now + 9 * HOUR_MS)
    held: list[dict | None] = []

    async def during(cfg: Path):
        await asyncio.sleep(0.2)
        _write(host, later)                # the launcher relays a renewal
        await asyncio.sleep(0.5)
        held.append(_read_json(cfg / ".credentials.json"))

    seen = _invoke(leerie, monkeypatch, tmp_path, config, run_for=1.2,
                   during=during)
    assert seen == [start]
    assert held == [later], "the running worker's copy was never renewed"


def test_a_renewal_that_cannot_write_leaves_the_worker_running(
        leerie, relayed, monkeypatch, tmp_path, capsys):
    """A later login that cannot be written (the configuration made
    unwritable here; a full disk alike) is logged, and the worker starts on
    the copy it had: renewal never ends the worker it renews."""
    host, config = relayed
    now = int(time.time() * 1000)
    own = _login("at-own", None, now + HOUR_MS)
    _write(config / ".credentials.json", own)
    _write(host, _login("at-renewed", None, now + 6 * HOUR_MS))
    os.chmod(config, 0o500)
    try:
        seen = _invoke(leerie, monkeypatch, tmp_path, config, run_for=0)
    finally:
        os.chmod(config, 0o700)
    assert seen == [own]
    assert _read_json(config / ".credentials.json") == own
    assert "could not give" in capsys.readouterr().out
