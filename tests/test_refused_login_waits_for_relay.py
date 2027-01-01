"""A refused login is terminal only once the relay has had its chance (DESIGN
§6 *Credential strategy*, *A refused login is terminal only once the relay has
had its chance*; issue #949).

The host's refresh revokes the access token it replaces at once, so a worker
still holding it is refused ("OAuth token revoked") up to one relay cadence
before the launcher's `_login_relay` stages the host's new login. `claude_p`
used to decide "terminal" against the copy it had at that moment and stop the
run with EXIT_LOCKED, though the host's new login was valid and about to
arrive.

Pinned here, on the real code path:

- the real `claude_p` (only `_invoke`, the CLI process, stubbed — the stub
  reads the credentials the CLI would read from its `CLAUDE_CONFIG_DIR`): a
  worker refused while the relay stages a later login moments after is run
  again on that login and its result is returned; a login the worker's copy
  already took after the refusal counts; with no later login, or no relay,
  the run still stops with the verbatim message; a re-run refused again with
  nothing newer stops;
- the real launcher (stub `nerdctl`): the container is told the relay's
  cadence exactly when a relay runs.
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

from tests.launcher_stub_run import launch, make_world, run_argv
from tests.model_time import until

HOUR_MS = 3600 * 1000

_REVOKED = {
    "type": "result",
    "subtype": "success",
    "is_error": True,
    "api_error_status": None,
    "terminal_reason": "api_error",
    "result": ("Failed to authenticate: OAuth token revoked. Please log in "
               "again or contact your administrator."),
    "structured_output": None,
}

_VALID = {
    "type": "result",
    "subtype": "success",
    "is_error": False,
    "result": "{}",
    "structured_output": {"categories": ["feature-implementation"]},
}


def _login(token: str, expires_at: int) -> dict:
    return {"claudeAiOauth": {"accessToken": token, "expiresAt": expires_at,
                              "scopes": ["user:inference"]}}


def _write(path: Path, blob: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".t")
    tmp.write_text(json.dumps(blob))
    tmp.chmod(0o600)
    os.replace(tmp, path)


def _read_json(p: Path) -> dict | None:
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return None


class _FakeState:
    """Minimal State stand-in for claude_p, with a run directory, so the
    worker gets its own real CLI configuration (`_confined_cli_env`)."""

    def __init__(self, tmp_path: Path):
        self.path = tmp_path / "runs" / "r1" / "state.json"
        self.run_dir = self.path.parent
        self.state_root = tmp_path
        self.repo_root = "/leerie-test-user-repo"
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.run_id = "r1"
        self.data = {"verbosity": "quiet"}

    def bump_workers(self, *a, **k):
        pass

    def add_telemetry(self, *a, **k):
        pass


@pytest.fixture
def world(leerie, tmp_path, monkeypatch):
    """The operator's CLI configuration holding the login the run launched
    with (the worker's configuration is copied from it), and the staged host
    login (`_HOST_LOGIN` under a stand-in `HOME_SRC`) the relay keeps."""
    now = int(time.time() * 1000)
    launched = _login("at-launch", now + HOUR_MS)
    operator = tmp_path / "operator-claude"
    _write(operator / ".credentials.json", launched)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(operator))
    home_src = tmp_path / "home-src"
    host = home_src / "cli" / ".claude" / ".credentials.json"
    _write(host, launched)
    monkeypatch.setattr(leerie, "HOME_SRC", home_src)
    monkeypatch.setattr(leerie, "_HOST_LOGIN", host)
    monkeypatch.setattr(leerie, "LOGIN_POLL_SEC", 0.05)
    monkeypatch.setattr(leerie, "LOGIN_RELAY_SLACK_SEC", 0)
    monkeypatch.setenv(leerie.LOGIN_RELAY_EVERY_ENV, "1")
    monkeypatch.setattr(leerie, "_capture_call", lambda *a, **k: None)
    return {"now": now, "host": host, "launched": launched}


def _drive(leerie, monkeypatch, model_time, tmp_path, on_spawn):
    """Run the real `claude_p` with `_invoke` replaced by a CLI that reads
    its login from its configuration and lets `on_spawn(n, token, config)`
    decide the envelope. Returns (result, exception, tokens seen, seconds)."""
    seen: list[str | None] = []

    async def fake_invoke(cmd, cwd, timeout, sid, leerie_dir, verbosity,
                          **kwargs):
        config = Path(kwargs["env_extra"]["CLAUDE_CONFIG_DIR"])
        login = _read_json(config / ".credentials.json") or {}
        token = login.get("claudeAiOauth", {}).get("accessToken")
        seen.append(token)
        return on_spawn(len(seen), token, config)

    monkeypatch.setattr(leerie, "_invoke", fake_invoke)

    async def run():
        return await leerie.claude_p(
            "classify this task", "you are a classifier",
            schema_key="classifier", cwd="/work", allowed_tools="Read",
            max_turns=60, autonomous=False, caps=dict(leerie.DEFAULT_CAPS),
            st=_FakeState(tmp_path), model="sonnet", sid="classifier")

    start = model_time.now
    try:
        result, exc = asyncio.run(run()), None
    except BaseException as e:  # noqa: BLE001 - TerminalAuthFailure is one
        result, exc = None, e
    return result, exc, seen, model_time.now - start


def test_a_worker_refused_in_the_relays_lag_runs_again_on_the_hosts_later_login(
        leerie, world, monkeypatch, model_time, tmp_path):
    """The #949 shape: the host refreshed (revoking the worker's token) and
    the relay stages the new login a moment after the refusal."""
    renewed = _login("at-renewed", world["now"] + 8 * HOUR_MS)

    def on_spawn(n, token, config):
        if token == "at-launch":
            # The relay lands 0.3 s after the refusal.
            asyncio.get_running_loop().call_later(
                0.3, _write, world["host"], renewed)
            return dict(_REVOKED)
        return dict(_VALID)

    result, exc, seen, _ = _drive(
        leerie, monkeypatch, model_time, tmp_path, on_spawn)
    assert exc is None, f"the run stopped: {exc!r}"
    assert seen == ["at-launch", "at-renewed"]
    assert result == {"categories": ["feature-implementation"]}


_DROP = {
    "type": "result",
    "subtype": "success",
    "is_error": True,
    "terminal_reason": "api_error",
    "api_error_status": None,
    "result": ("API Error: Connection closed mid-response. "
               "The response above may be incomplete."),
    "structured_output": None,
}


def test_a_backoff_retry_refused_in_the_relays_lag_runs_again_too(
        leerie, world, monkeypatch, model_time, tmp_path):
    """Every spawn of the call follows the rule, a backoff retry's included:
    a transport drop enters the backoff loop, whose retry is refused while
    the relay stages a later login a moment after; the worker runs again on
    it and its result is returned (tenacity does not sleep before its first
    retry)."""
    renewed = _login("at-renewed", world["now"] + 8 * HOUR_MS)

    def on_spawn(n, token, config):
        if n == 1:
            return dict(_DROP)
        if token == "at-launch":
            asyncio.get_running_loop().call_later(
                0.3, _write, world["host"], renewed)
            return dict(_REVOKED)
        return dict(_VALID)

    result, exc, seen, _ = _drive(
        leerie, monkeypatch, model_time, tmp_path, on_spawn)
    assert exc is None, f"the run stopped: {exc!r}"
    assert seen == ["at-launch", "at-launch", "at-renewed"]
    assert result == {"categories": ["feature-implementation"]}


def test_a_later_login_the_workers_copy_took_after_the_refusal_counts(
        leerie, world, monkeypatch, model_time, tmp_path):
    """The worker's copy was renewed (the running worker's own renewal tick)
    after its token was refused but before it exited: the copy on disk is
    already later than the login the attempt started on, so it is run on
    it rather than judged against itself."""
    renewed = _login("at-renewed", world["now"] + 8 * HOUR_MS)

    def on_spawn(n, token, config):
        if token == "at-launch":
            _write(world["host"], renewed)
            _write(config / ".credentials.json", renewed)
            return dict(_REVOKED)
        return dict(_VALID)

    result, exc, seen, _ = _drive(
        leerie, monkeypatch, model_time, tmp_path, on_spawn)
    assert exc is None, f"the run stopped: {exc!r}"
    assert seen == ["at-launch", "at-renewed"]
    assert result == {"categories": ["feature-implementation"]}


def test_with_no_later_login_the_run_still_stops_with_the_message(
        leerie, world, monkeypatch, model_time, tmp_path):
    result, exc, seen, took = _drive(
        leerie, monkeypatch, model_time, tmp_path,
        lambda n, t, c: dict(_REVOKED))
    assert isinstance(exc, leerie.TerminalAuthFailure), repr(exc)
    assert exc.raw_message == _REVOKED["result"]
    assert seen == ["at-launch"]
    # It waited the relay's chance (one cadence: 1 s here) before stopping.
    assert took >= 1


def test_with_no_relay_the_run_stops_at_once(
        leerie, world, monkeypatch, model_time, tmp_path):
    """No relay runs (a remote runtime, a long-lived token): nothing later
    can come, so nothing is waited for."""
    monkeypatch.delenv(leerie.LOGIN_RELAY_EVERY_ENV)
    result, exc, seen, took = _drive(
        leerie, monkeypatch, model_time, tmp_path,
        lambda n, t, c: dict(_REVOKED))
    assert isinstance(exc, leerie.TerminalAuthFailure), repr(exc)
    assert exc.raw_message == _REVOKED["result"]
    assert seen == ["at-launch"]
    assert took == 0


def test_a_rerun_refused_again_with_nothing_newer_stops(
        leerie, world, monkeypatch, model_time, tmp_path):
    """Each re-run needs a login strictly later than the one its refused
    attempt started on: refused again on the relayed login, with no later
    one coming, the run stops after the second spawn."""
    renewed = _login("at-renewed", world["now"] + 8 * HOUR_MS)

    def on_spawn(n, token, config):
        if token == "at-launch":
            asyncio.get_running_loop().call_later(
                0.2, _write, world["host"], renewed)
        return dict(_REVOKED)

    result, exc, seen, _ = _drive(
        leerie, monkeypatch, model_time, tmp_path, on_spawn)
    assert isinstance(exc, leerie.TerminalAuthFailure), repr(exc)
    assert seen == ["at-launch", "at-renewed"]


def test_the_relay_cadence_is_read_only_as_a_positive_integer(
        leerie, monkeypatch):
    for raw, want in (("7", 7), ("0", None), ("-3", None), ("x", None),
                      ("", None)):
        monkeypatch.setenv(leerie.LOGIN_RELAY_EVERY_ENV, raw)
        assert leerie._login_relay_every_sec() == want, raw
    monkeypatch.delenv(leerie.LOGIN_RELAY_EVERY_ENV)
    assert leerie._login_relay_every_sec() is None


# --- the launcher -------------------------------------------------------------

def _relay_env_args(argv: list[str]) -> list[str]:
    return [a for a in argv if a.startswith("LEERIE_LOGIN_RELAY_EVERY_SEC=")]


def _launch_and_read_argv(tmp_path: Path, env_extra: dict) -> list[str]:
    w = make_world(tmp_path)
    host = w["home"] / ".claude" / ".credentials.json"
    host.parent.mkdir(parents=True, exist_ok=True)
    host.write_text(json.dumps(_login(
        "at-launch", int(time.time() * 1000) + 10 * HOUR_MS)))
    host.chmod(0o600)
    proc = launch(w, ["--no-push", "a task"],
                  env_extra={"STUB_RUN_SECONDS": "2", **env_extra},
                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                  stdin=subprocess.DEVNULL)
    try:
        # The stub publishes its argv whole (#1571): once it is there, or
        # the launch ended without it, it is read once.
        until(lambda: (w["world"] / "run.argv").exists()
              or proc.poll() is not None)
        return run_argv(w)
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.kill(proc.pid, signal.SIGTERM)
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=60)


@pytest.mark.skipif(not sys.platform.startswith("linux"),
                    reason="the stub launch reads /proc")
def test_the_container_is_told_the_relays_cadence(tmp_path: Path):
    argv = _launch_and_read_argv(tmp_path, {
        "LEERIE_LOGIN_RELAY_SEC": "7",
        "CLAUDE_CODE_OAUTH_TOKEN": "", "CLAUDE_CODE_OAUTH_TOKENS": ""})
    assert argv, "the launch never reached the container"
    assert _relay_env_args(argv) == ["LEERIE_LOGIN_RELAY_EVERY_SEC=7"]
    # Named among the launcher's own variables, kept from repo commands.
    launcher_env = [a for a in argv if a.startswith("LEERIE_LAUNCHER_ENV=")]
    assert launcher_env and "LEERIE_LOGIN_RELAY_EVERY_SEC" in \
        launcher_env[0].split("=", 1)[1].split(",")


@pytest.mark.skipif(not sys.platform.startswith("linux"),
                    reason="the stub launch reads /proc")
def test_no_relay_no_cadence_and_no_host_value_gets_in(tmp_path: Path):
    """A long-lived token: no relay runs, so the container is told none —
    and a host variable of the same name never reaches it."""
    argv = _launch_and_read_argv(tmp_path, {
        "CLAUDE_CODE_OAUTH_TOKEN": "sk-ant-oat01-test-not-a-real-token",
        "CLAUDE_CODE_OAUTH_TOKENS": "",
        "LEERIE_LOGIN_RELAY_EVERY_SEC": "5"})
    assert argv, "the launch never reached the container"
    assert _relay_env_args(argv) == []
